"""MCP server (stdio) that drives Windows desktop GUIs like a human would.

Built for TIA Portal V18 and WinCC Classic 7.4. Reads the UI through
Windows UI Automation (pywinauto 'uia' backend), with the classic Win32
window tree ('win32' backend) and screenshot + coordinates as fallbacks
for old controls.

Every tool call is logged to logs/actions.jsonl. Clicks and key presses
are checked by gui_mcp.guard; risky ones are refused until repeated with
confirmed=true (which the agent must only do after the user said yes).

Run: .venv\\Scripts\\python.exe -m gui_mcp.server
"""
from __future__ import annotations

import ctypes
import functools
import io
import itertools
import json
from pathlib import Path
import time

# Must be set before any window coordinates are read, so that UIA rectangles,
# mouse coordinates and screenshots all use the same physical pixels.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

import mss
import psutil
from PIL import Image as PILImage
from pywinauto import Desktop, keyboard, mouse
from pywinauto.uia_defines import IUIA, get_elem_interface
from pywinauto.uia_element_info import UIAElementInfo
from pywinauto.win32_element_info import HwndElementInfo
from pywinauto.controls.uiawrapper import UIAWrapper

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import background as bg
from .actionlog import ROOT, SHOT_DIR, log_action, now_stamp
from .guard import Verdict, check_combo, check_texts, normalize_combo

mcp = MCPServer(
    "gui-control",
    instructions=(
        "Drives TIA Portal / WinCC Classic GUIs. Prefer get_ui_tree element ids over coordinates. "
        "Use coordinates only (with the shot_id of a screenshot) when the UI tree is empty or useless. "
        "If a tool answers BLOCKED, stop, tell the user exactly what you were about to do and wait "
        "for an explicit yes before repeating the call with confirmed=true. Never set confirmed=true "
        "on your own initiative. Only operate on copies of TIA/WinCC projects. "
        "Work in the background by default: screenshot(handle) captures a window even when it is "
        "covered or minimized, and click/type_text with background=true act through UI Automation "
        "or window messages without moving the mouse or stealing focus. Use focus_window and "
        "foreground clicks only when a background action reports it is not supported."
    ),
)

# element id -> element info, filled by get_ui_tree; screenshot id -> geometry.
_elements: dict[str, UIAElementInfo | HwndElementInfo] = {}
_shots: dict[str, dict] = {}
_ids = itertools.count(1)


def tool(fn):
    """Register an MCP tool whose exceptions reach the model as readable messages.

    The SDK hides any exception that is not a ToolError behind 'Error executing tool',
    so wrap them: the message names the exception type and text, and it is logged.
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            log_action(fn.__name__, outcome="error", error=msg)
            raise ToolError(msg) from e
    return mcp.tool()(wrapper)


# Per-application quirks (app_quirks.json, keyed by process name, reloaded on use).
QUIRKS_FILE = ROOT / "app_quirks.json"


def _quirk(hwnd: int | None, key: str, default=None):
    if not hwnd:
        return default
    try:
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        quirks = json.loads(QUIRKS_FILE.read_text(encoding="utf-8-sig"))
        return quirks.get(_process_name(pid.value).lower(), {}).get(key, default)
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- helpers

def _process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except Exception:
        return "?"


def _window_info(handle: int) -> UIAElementInfo:
    return UIAElementInfo(handle)


def _top_title(info) -> str:
    """Title of the top-level window that contains this element."""
    try:
        top = info
        while top.parent is not None and top.parent.parent is not None:
            top = top.parent
        return top.name or ""
    except Exception:
        return ""


def _named_context(info, levels: int = 2) -> list[str]:
    """The element's name, plus the nearest named parent if it has none."""
    names = []
    try:
        if info.name:
            names.append(info.name)
        else:
            p = info.parent
            for _ in range(levels):
                if p is None:
                    break
                if p.name and getattr(p, "control_type", "") != "Window":
                    names.append(p.name)
                    break
                p = p.parent
    except Exception:
        pass
    return names


def _describe(info) -> str:
    ct = getattr(info, "control_type", None) or getattr(info, "class_name", "")
    return f"{ct} '{info.name}'"


def _element_at(x: int, y: int) -> UIAElementInfo | None:
    try:
        iuia = IUIA()
        el = iuia.iuia.ElementFromPoint(iuia.UIA_dll.tagPOINT(x, y))
        return UIAElementInfo(el)
    except Exception:
        return None


def _focused() -> UIAElementInfo | None:
    try:
        return UIAElementInfo(IUIA().iuia.GetFocusedElement())
    except Exception:
        return None


def _foreground_title() -> str:
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    try:
        return UIAElementInfo(hwnd).name or ""
    except Exception:
        return ""


def _guard(tool: str, verdict: Verdict, confirmed: bool, window: str, target: str, **details) -> str | None:
    """Returns a BLOCKED message (and logs it) if the action must not run yet."""
    if verdict.allowed or confirmed:
        return None
    log_action(tool, window=window, target=target, outcome="blocked",
               guard=verdict.category, matched=verdict.matched, **details)
    return verdict.message()


def _outcome(verdict: Verdict) -> dict:
    """Log fields for an executed action: 'confirmed' if the guard had to be overridden."""
    if verdict.allowed:
        return {"outcome": "ok"}
    return {"outcome": "confirmed", "guard": verdict.category, "matched": verdict.matched}


def _root_handle(info) -> int | None:
    """Handle of the top-level window containing a UIA/win32 element."""
    try:
        h = info.handle
        if not h:
            p = info.parent
            while p is not None and not getattr(p, "handle", None):
                p = p.parent
            h = p.handle if p is not None else None
        return bg.user32.GetAncestor(h, bg.GA_ROOT) if h else None
    except Exception:
        return None


def _uia_at_in_window(hwnd: int, x: int, y: int, max_depth: int = 25) -> UIAElementInfo | None:
    """Deepest UIA element of window `hwnd` containing screen point (x, y), even if covered."""
    try:
        node = UIAElementInfo(hwnd)
    except Exception:
        return None
    for _ in range(max_depth):
        nxt = None
        try:
            for c in node.children():
                r = c.rectangle
                if r.left <= x < r.right and r.top <= y < r.bottom:
                    nxt = c  # last match wins: later siblings are drawn on top
        except Exception:
            break
        if nxt is None:
            break
        node = nxt
    return node


def _bg_activate(info, button: str, double: bool) -> str:
    """Click-equivalent through UI Automation patterns, without mouse or focus. Returns pattern used."""
    if button != "left":
        raise ValueError("Background right-click is not possible through UI Automation; "
                         "use background=false (after focus_window), or a point click with background=true.")
    if isinstance(info, HwndElementInfo):  # element from a win32 tree: same control seen through UIA
        info = UIAElementInfo(info.handle)
    w = UIAWrapper(info)

    def legacy():
        # pywinauto 0.6.9 has no iface_legacy_iaccessible wrapper; fetch the pattern directly.
        acc = get_elem_interface(info.element, "LegacyIAccessible")
        if not acc.CurrentDefaultAction:
            raise NotImplementedError("element has no default action")
        acc.DoDefaultAction()

    def select():
        w.iface_selection_item.Select()

    def invoke():
        w.iface_invoke.Invoke()

    def toggle():
        w.iface_toggle.Toggle()

    def expand():
        ec = w.iface_expand_collapse
        (ec.Collapse if ec.CurrentExpandCollapseState == 1 else ec.Expand)()

    # Single click ~ select/press; double click ~ default action (open), else expand.
    order = ([("default-action", legacy), ("invoke", invoke), ("expand/collapse", expand)] if double else
             [("select", select), ("invoke", invoke), ("toggle", toggle), ("default-action", legacy)])
    errors = []
    for name, fn in order:
        try:
            fn()
            return name
        except Exception as e:  # pattern not supported by this element
            errors.append(f"{name}: {e.__class__.__name__}")
    raise RuntimeError("No UI Automation pattern could click this element in the background "
                       f"({'; '.join(errors)}). Use a point click with background=true, or focus_window "
                       "and click with background=false.")


def _resolve_element(element_id: str):
    info = _elements.get(element_id)
    if info is None:
        raise ValueError(f"Unknown element id {element_id!r}; call get_ui_tree again.")
    return info


# ---------------------------------------------------------------- tools

@tool
def list_windows(title_contains: str = "") -> list[dict]:
    """List visible top-level windows: handle, title, process, class, rectangle,
    and whether each is minimized or in the foreground (screenshot works on both in the background)."""
    out = []
    for w in Desktop(backend="uia").windows():
        info = w.element_info
        title = info.name or ""
        if title_contains.lower() not in title.lower():
            continue
        r = info.rectangle
        out.append({
            "handle": info.handle, "title": title, "process": _process_name(info.process_id),
            "pid": info.process_id, "class": info.class_name,
            "rect": [r.left, r.top, r.right, r.bottom],
            "minimized": bg.is_minimized(info.handle), "foreground": bg.is_foreground(info.handle),
        })
    log_action("list_windows", target=title_contains or None, count=len(out))
    return out


@tool
def focus_window(handle: int) -> str:
    """Bring a top-level window (handle from list_windows) to the foreground."""
    info = _window_info(handle)
    w = UIAWrapper(info)
    if w.is_minimized():
        w.restore()
    w.set_focus()
    log_action("focus_window", window=info.name, target=str(handle))
    return f"Focused: {info.name}"


@tool
def screenshot(handle: int | None = None, max_width: int = 1600, background: bool = True) -> list:
    """Capture a window (by handle) or the whole screen.

    With a handle and background=true (default) the window is rendered off-screen,
    so it is captured correctly even when covered by other windows or minimized,
    and it is NOT brought to the front. background=false grabs the screen pixels
    in the window's rectangle (whatever is on top there).

    Returns the image plus a shot_id. To click on something seen in the image,
    call click(x, y, shot_id=...) with pixel coordinates measured in the image;
    coordinates stay valid if the window is moved afterwards.
    """
    note, minimized, hwnd = "", False, None
    if handle and background:
        hwnd = handle
        img, (left, top, _, _), minimized = bg.capture(handle)
        title = _window_info(handle).name
        box = {"left": left, "top": top}
        if bg.looks_blank(img):
            note = (" WARNING: capture is blank (this window does not render off-screen); "
                    "use focus_window then screenshot(background=false).")
        mode = "background" + (", was minimized and stayed minimized" if minimized else "")
    else:
        with mss.mss() as sct:
            if handle:
                hwnd = handle
                info = _window_info(handle)
                r = info.rectangle
                box = {"left": r.left, "top": r.top, "width": r.width(), "height": r.height()}
                title = info.name
            else:
                mon = sct.monitors[0]  # virtual screen spanning all monitors
                box = {k: mon[k] for k in ("left", "top", "width", "height")}
                title = "<screen>"
            raw = sct.grab(box)
        img = PILImage.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        mode = "screen pixels"
    scale = min(1.0, max_width / img.width)
    if scale < 1.0:
        img = img.resize((round(img.width * scale), round(img.height * scale)), PILImage.LANCZOS)

    shot_id = f"s{next(_ids)}"
    _shots[shot_id] = {"left": box["left"], "top": box["top"], "scale": scale, "hwnd": hwnd}
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOT_DIR / f"{now_stamp()}_{shot_id}.png"
    img.save(path)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    log_action("screenshot", window=title, target=shot_id, file=str(path), mode=mode)
    meta = (f"shot_id={shot_id} window={title!r} image={img.width}x{img.height} "
            f"screen_origin=({box['left']},{box['top']}) scale={scale:.3f} mode={mode}{note}")
    return [meta, Image(data=buf.getvalue(), format="png")]


@tool
def get_ui_tree(handle: int, backend: str = "uia", max_depth: int = 6, max_nodes: int = 400,
                name_contains: str = "") -> str:
    """Dump the UI elements of a window as an indented list with element ids.

    backend='uia' (UI Automation, default) or 'win32' (classic child windows, for
    old apps like WinCC Graphics Designer that expose little through UIA).
    name_contains filters which lines are printed (the tree is still walked).
    Element ids are valid for click/type_text until the next get_ui_tree on that window.
    """
    root = UIAElementInfo(handle) if backend == "uia" else HwndElementInfo(handle)
    for k in [k for k in _elements if k.startswith(f"{handle}:")]:
        del _elements[k]

    lines, count, truncated = [], 0, False
    stack = [(root, 0)]
    while stack:
        info, depth = stack.pop()
        if count >= max_nodes:
            truncated = True
            break
        count += 1
        eid = f"{handle}:{count}"
        _elements[eid] = info
        try:
            r = info.rectangle
            ctype = getattr(info, "control_type", None) or info.class_name
            auto_id = getattr(info, "automation_id", "") or ""
            name = info.name or ""
            if not name_contains or name_contains.lower() in name.lower():
                flags = "" if info.enabled else " [disabled]"
                aid = f" id={auto_id!r}" if auto_id else ""
                lines.append(f"{'  ' * depth}[{eid}] {ctype} {name!r}{aid} "
                             f"@({r.left},{r.top},{r.right},{r.bottom}){flags}")
            if depth < max_depth:
                kids = info.children()
                stack.extend((c, depth + 1) for c in reversed(kids))
        except Exception as e:  # elements can vanish while walking
            lines.append(f"{'  ' * depth}[{eid}] <unreadable: {e.__class__.__name__}>")

    title = root.name or ""
    log_action("get_ui_tree", window=title, target=str(handle), backend=backend, nodes=count)
    head = f"Window {title!r} backend={backend} nodes={count}{' (TRUNCATED: raise max_nodes or narrow down)' if truncated else ''}"
    return "\n".join([head, *lines])


@tool
def click(element_id: str | None = None, x: int | None = None, y: int | None = None,
          shot_id: str | None = None, button: str = "left", double: bool = False,
          background: bool = False, confirmed: bool = False) -> str:
    """Click an element (element_id from get_ui_tree) or a point.

    Point: (x, y) are image pixels of screenshot `shot_id`, or absolute screen
    pixels if shot_id is omitted. Risky targets (download, online, delete, close...)
    are BLOCKED until the user says yes; then repeat with confirmed=true.

    background=true acts without moving the mouse or bringing the window forward:
    an element is clicked through UI Automation (select / invoke / toggle; a double
    click runs the default action, e.g. opens a tree item); a point of a window
    screenshot gets posted mouse messages (classic Win32 controls; not minimized
    windows). A foreground click on a covered window is refused, because the real
    mouse would hit the window on top.
    """
    hwnd = None
    if element_id:
        info = _resolve_element(element_id)
        r = info.rectangle
        sx, sy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        hwnd = _root_handle(info)
        target = f"{_describe(info)} [{element_id}] at ({sx},{sy})"
    elif x is not None and y is not None:
        if shot_id:
            s = _shots.get(shot_id)
            if s is None:
                raise ValueError(f"Unknown shot_id {shot_id!r}")
            hwnd = s.get("hwnd")
            ox, oy = s["left"], s["top"]
            if hwnd and not bg.is_minimized(hwnd):
                ox, oy, _, _ = bg.window_rect(hwnd)  # follow the window if it moved since the shot
            sx, sy = ox + round(x / s["scale"]), oy + round(y / s["scale"])
        else:
            sx, sy = x, y
            if background:
                raise ValueError("A background point click needs the shot_id of a window screenshot.")
        if background or (hwnd and bg.root_at(sx, sy) != hwnd):
            info = _uia_at_in_window(hwnd, sx, sy) if hwnd else None
        else:
            info = _element_at(sx, sy)
        target = f"point ({sx},{sy}) -> {_describe(info) if info else 'unknown element'}"
    else:
        raise ValueError("Give element_id, or x and y.")

    window = _top_title(info) if info else _foreground_title()
    texts = (_named_context(info) if info else []) + [window]
    verdict = check_texts(texts)
    blocked = _guard("click", verdict, confirmed, window, target, button=button, double=double)
    if blocked:
        return blocked
    if info is None or not info.name:
        target += " (UNVERIFIED: no element name readable at this point)"

    if background:
        if element_id:
            how = _bg_activate(info, button, double)
        else:
            if bg.is_minimized(hwnd):
                return ("Refused: the window is minimized, so a background point click has nothing to hit. "
                        "Use element_id with background=true, or focus_window first.")
            mode = _quirk(hwnd, "posted_click_coords", "auto")
            child = bg.post_click(hwnd, sx, sy, button=button, double=double, dpi_scale=(mode != "physical"))
            how = f"posted mouse messages to child window {child} (coords {mode})"
        log_action("click", window=window, target=target, button=button, double=double,
                   background=how, **_outcome(verdict))
        return f"Clicked in background ({how}): {target} in {window!r}"

    if hwnd and (bg.is_minimized(hwnd) or bg.root_at(sx, sy) != hwnd):
        log_action("click", window=window, target=target, outcome="refused", reason="window covered")
        return (f"Refused: {window!r} is minimized or covered at ({sx},{sy}); a real mouse click would land "
                "on another window. Use background=true, or focus_window first.")
    if double:
        mouse.double_click(button=button, coords=(sx, sy))
    else:
        mouse.click(button=button, coords=(sx, sy))
    log_action("click", window=window, target=target, button=button, double=double, **_outcome(verdict))
    return f"Clicked {target} in {window!r}"


_SEND_KEYS_SPECIAL = set("+^%~(){}")


@tool
def type_text(text: str, element_id: str | None = None, background: bool = False) -> str:
    """Type literal text into the focused control, or into element_id (clicked first).

    background=true (needs element_id) sets the element's value through UI Automation
    instead, without clicking or focusing; it REPLACES the whole field content.
    Newlines are refused: use press_keys('enter') so Enter goes through the guard.
    """
    if "\n" in text or "\r" in text:
        return "Refused: text contains a newline. Type the text, then use press_keys('enter')."
    if background:
        if not element_id:
            return "Refused: background typing needs an element_id (there is no focus in the background)."
        info = _resolve_element(element_id)
        window, target = _top_title(info), f"{_describe(info)} [{element_id}]"
        verdict = check_texts(_named_context(info) + [window])
        if not verdict.allowed:
            log_action("type_text", window=window, target=target, outcome="blocked",
                       guard=verdict.category, matched=verdict.matched, text=text)
            return verdict.message() + " (Background typing has no confirmed override; ask the user.)"
        uinfo = UIAElementInfo(info.handle) if isinstance(info, HwndElementInfo) else info
        try:
            UIAWrapper(uinfo).iface_value.SetValue(text)
        except Exception as e:
            return (f"Background typing not supported by {target} ({e.__class__.__name__}): "
                    "focus_window, then type_text without background.")
        log_action("type_text", window=window, target=target, text=text, background="value-pattern")
        return f"Set value ({len(text)} chars) of {target} in {window!r} in background"
    if element_id:
        info = _resolve_element(element_id)
        window, target = _top_title(info), f"{_describe(info)} [{element_id}]"
        # Typing into an element clicks it first, so the click must pass the guard too.
        verdict = check_texts(_named_context(info) + [window])
        if not verdict.allowed:
            log_action("type_text", window=window, target=target, outcome="blocked",
                       guard=verdict.category, matched=verdict.matched, text=text)
            return verdict.message() + " (Use click with confirmed=true, then type_text without element_id.)"
        r = info.rectangle
        mouse.click(coords=((r.left + r.right) // 2, (r.top + r.bottom) // 2))
    else:
        f = _focused()
        window, target = _foreground_title(), (_describe(f) if f else "focused control")
    escaped = "".join(f"{{{c}}}" if c in _SEND_KEYS_SPECIAL else c for c in text)
    keyboard.send_keys(escaped, with_spaces=True, with_tabs=True, pause=0.01)
    log_action("type_text", window=window, target=target, text=text)
    return f"Typed {len(text)} chars into {target} in {window!r}"


_KEY_NAMES = {
    "enter": "ENTER", "tab": "TAB", "esc": "ESC", "space": "SPACE", "backspace": "BACKSPACE",
    "delete": "DELETE", "insert": "INSERT", "home": "HOME", "end": "END",
    "pageup": "PGUP", "pagedown": "PGDN", "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
    "apps": "APPS", "menu": "APPS", **{f"f{i}": f"F{i}" for i in range(1, 13)},
}
_MOD_CODES = {"ctrl": "^", "alt": "%", "shift": "+"}


def _combo_to_send_keys(combo: str) -> str:
    parts = normalize_combo(combo).split("+")
    mods, key = parts[:-1], parts[-1]
    if "win" in mods:
        raise ValueError("Windows-key combos are not supported.")
    if key in _KEY_NAMES:
        k = "{%s}" % _KEY_NAMES[key]
    elif len(key) == 1:
        k = "{%s}" % key if key in _SEND_KEYS_SPECIAL else key
    else:
        raise ValueError(f"Unknown key {key!r}")
    return "".join(_MOD_CODES[m] for m in mods) + k


@tool
def press_keys(keys: list[str], confirmed: bool = False) -> str:
    """Press key combos in order, e.g. ["ctrl+s"], ["alt", "down", "enter"], ["f2"].

    Risky combos (Ctrl+L download, Ctrl+K go online, Delete, Alt+F4...) and Enter/Space
    on a risky focused button or dialog are BLOCKED until the user says yes.
    """
    window = _foreground_title()
    focused = _focused()
    target = _describe(focused) if focused else "?"
    codes = [_combo_to_send_keys(c) for c in keys]  # reject unknown keys before pressing any
    worst = Verdict(True)
    for combo in keys:
        verdict = check_combo(combo)
        if verdict.allowed and normalize_combo(combo) in ("enter", "space"):
            verdict = check_texts((_named_context(focused) if focused else []) + [window])
        blocked = _guard("press_keys", verdict, confirmed, window, f"{combo} on {target}", keys=keys)
        if blocked:
            return blocked
        if not verdict.allowed:
            worst = verdict
    for code in codes:
        keyboard.send_keys(code, pause=0.02)
        time.sleep(0.05)
    log_action("press_keys", window=window, target=target, keys=keys, **_outcome(worst))
    return f"Pressed {keys} in {window!r}"


# ---------------------------------------------------------------- TIA -> WinCC pipeline tools

_state: dict = {"plc": None, "tia_project": None, "wincc": None, "plans": {}}
PLAN_DIR = ROOT / "logs" / "plans"


def _need(key: str, hint: str):
    if _state[key] is None:
        raise ToolError(f"No {key} loaded yet: call {hint} first.")
    return _state[key]


def _wincc_project_dir() -> Path:
    """Real folder of the project open in WinCC (resolves the WinCC_Project_* share)."""
    import win32com.client as wc
    import win32net
    name = str(wc.Dispatch("Grafexe.Application").ProjectName)
    if name.startswith("\\\\"):
        share = name.split("\\")[3]
        return Path(win32net.NetShareGetInfo(None, share, 2)["path"])
    return Path(name).parent


@tool
def tia_read_model(project_path: str, out_dir: str = "") -> str:
    """Read a TIA Portal V18 project through Openness (read-only, no TIA window, ~2 min).

    Opens the .ap18 (it must not be open in TIA), lists blocks, memory layout and PLC IPs,
    exports DBs/UDTs, computes standard-access offsets. Result is kept for audit/plan tools.
    """
    from .model import leaves
    from .tia_model import read_project
    out = Path(out_dir) if out_dir else Path(project_path).parent.parent / "_tia_export"
    plcs, raw = read_project(project_path, out)
    plc = plcs[0]
    _state.update(plc=plc, tia_project=project_path, plans={})
    lines = [f"PLC {plc.name} (IP {', '.join(raw[0].get('addresses') or ['?'])}), export in {out}"]
    for b in sorted(plc.blocks, key=lambda b: (b.kind, b.number or 0)):
        access = "" if b.optimized is None else (" optimized" if b.optimized else " STANDARD access")
        n_vars = f", {sum(1 for _ in leaves(b.members))} variables" if b.members and b.kind == "DB" else ""
        lines.append(f"  {b.kind}{b.number} {b.name} [{b.language}]{access}{n_vars}")
    log_action("tia_read_model", target=project_path, blocks=len(plc.blocks))
    return "\n".join(lines)


@tool
def wincc_read_tags() -> str:
    """Read connections, groups and tags of the project open in WinCC (Configuration Studio COM).

    Read-only; shows the Configuration Studio window. Result is kept for audit/plan tools.
    """
    from .wincc_tags import read_live
    db = read_live()
    _state.update(wincc=db, plans={})
    conns = "; ".join(f"{c.name} ({c.channel}, {c.unit}) {c.s7_params()}" for c in db.connections)
    log_action("wincc_read_tags", count=len(db.tags))
    return (f"Connections: {conns}\nGroups: {db.groups}\n{len(db.tags)} tags:\n" +
            "\n".join(f"  {t.group}/{t.name}: {t.type} @ {t.address}" for t in db.tags))


@tool
def audit_compare(db_names: list[str] | None = None) -> str:
    """Compare PLC variables (standard-access DBs) with WinCC tags: markdown table + counts."""
    from .audit import compare, to_markdown
    rows = compare(_need("plc", "tia_read_model"), _need("wincc", "wincc_read_tags"), db_names)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.match] = counts.get(r.match, 0) + 1
    log_action("audit_compare", counts=counts)
    return f"{counts}\n\n{to_markdown(rows)}"


@tool
def wincc_plan(db_name: str = "DB_HMI", connection: str = "", mimic: str = "") -> str:
    """Dry run: plan the WinCC tags and a GEN_ screen for one standard-access DB. Changes nothing.

    mimic: empty -> template grid screen (GEN_<db>.pdl). A name from the mimics/ folder (e.g.
    "tank_filler") -> process picture (tank, pumps, pipes, valve, live level, sequence, alarms)
    with the bindings from that file, resolved to the WinCC tags the audit matched.
    Returns a plan_id and a summary; show the summary to the user before wincc_apply.
    """
    from .generate import load_mimic, plan_mimic, plan_screen, plan_tags, summarize
    plc, tags = _need("plc", "tia_read_model"), _need("wincc", "wincc_read_tags")
    block = plc.block(db_name)
    if block is None or block.kind != "DB":
        raise ToolError(f"No DB named {db_name!r}")
    if block.optimized:
        raise ToolError(f"{db_name} uses optimized access: WinCC's S7 Protocol Suite needs absolute addresses.")
    conn = connection or (tags.connections[0].name if tags.connections else "")
    if mimic:
        spec = load_mimic(mimic)
        if spec.get("db", db_name) != db_name:
            raise ToolError(f"mimic {mimic!r} is for {spec['db']}, not {db_name}")
        screens = plan_mimic(block, tags, spec)
    else:
        screens = [plan_screen(block, tags)]
    plan = {"db": db_name, "ops": plan_tags(block, tags, conn) + screens}
    plan_id = f"p{next(_ids)}"
    _state["plans"][plan_id] = plan
    PLAN_DIR.mkdir(parents=True, exist_ok=True)
    (PLAN_DIR / f"{now_stamp()}_{plan_id}.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    log_action("wincc_plan", target=db_name, plan=plan_id, ops=len(plan["ops"]))
    return f"plan_id={plan_id}\n{summarize(plan)}"


@tool
def wincc_apply(plan_id: str, confirmed: bool = False) -> str:
    """Apply a plan from wincc_plan to the project open in WinCC. WRITES to the WinCC project.

    Only on working copies (guard_rules.json write_project_patterns). Without confirmed=true it
    answers BLOCKED with what it would do: show that to the user, and only after their explicit
    yes repeat with confirmed=true. Backs up the screens (GraCS) first. Tag creation is not
    automated yet: missing tags are listed in the result, not created.
    """
    from .generate import apply_screen, backup, summarize
    from .guard import project_writable
    plan = _state["plans"].get(plan_id)
    if plan is None:
        raise ToolError(f"Unknown plan_id {plan_id!r}: run wincc_plan again (plans are per session).")
    project_dir = _wincc_project_dir()
    ok, why = project_writable(str(project_dir))
    if not ok:
        log_action("wincc_apply", target=str(project_dir), outcome="refused", reason=why)
        return f"REFUSED: {why}"
    if not confirmed:
        log_action("wincc_apply", target=str(project_dir), outcome="blocked", plan=plan_id)
        return (f"BLOCKED (project_write): would change WinCC project {project_dir}:\n{summarize(plan)}\n"
                "Ask the user; only after they say yes, repeat with confirmed=true.")
    bak = backup(project_dir)
    results = [f"backup: {bak}"]
    missing = [op for op in plan["ops"] if op["op"] == "create_tag"]
    if missing:
        results.append(f"{len(missing)} tags NOT created (automatic tag creation not implemented yet): "
                       + ", ".join(op["name"] for op in missing))
    for op in plan["ops"]:
        if op["op"] == "write_screen":
            results.append(apply_screen(op, project_dir))
    log_action("wincc_apply", target=str(project_dir), plan=plan_id, outcome="confirmed", results=results)
    return "\n".join(results)


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
