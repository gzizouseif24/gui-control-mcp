"""Background-mode smoke test over MCP stdio, against its own WinForms test window.

    .venv\\Scripts\\python.exe tests\\smoke_background.py

Checks that screenshot captures a covered and a minimized window without
restoring it or stealing focus, that a foreground point click on a minimized
window is refused, and that background point clicks (posted mouse messages)
press a button and select a list item without moving the mouse or changing focus.
The test window (tests/bg_target_app.ps1) is started and killed by the test.
(No Notepad: Windows 11 Notepad restores the user's open tabs. No Tk: Tk reads
the real cursor position, so it ignores posted clicks.)
"""
import asyncio
import ctypes
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # same pixel space as the server

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gui_mcp.background import dpi_ratio, window_rect  # noqa: E402

TITLE = "GUI-MCP background test target"
user32 = ctypes.windll.user32
user32.GetForegroundWindow.restype = wintypes.HWND


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


def structured(res) -> dict:
    return getattr(res, "structured_content", None) or getattr(res, "structuredContent", None) or {}


def cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def image_point(h: int, cx: int, cy: int) -> tuple[int, int]:
    """Logical client coords of the test form -> pixel coords in its (scale 1) screenshot."""
    r = dpi_ratio(h)
    p = wintypes.POINT(round(cx * r), round(cy * r))
    user32.ClientToScreen(h, ctypes.byref(p))
    left, top, _, _ = window_rect(h)
    return p.x - left, p.y - top


async def main() -> int:
    log = Path(tempfile.mkdtemp()) / "clicks.txt"
    app = subprocess.Popen(["powershell", "-NoProfile", "-File", str(ROOT / "tests" / "bg_target_app.ps1"), str(log)])
    for _ in range(60):
        if user32.FindWindowW(None, TITLE):
            break
        time.sleep(0.25)
    time.sleep(1.0)
    failures = []

    def check(cond, label):
        print(("PASS " if cond else "FAIL ") + label)
        if not cond:
            failures.append(label)

    def logged() -> list[str]:
        return log.read_text().split() if log.exists() else []

    try:
        params = StdioServerParameters(command=sys.executable, args=["-m", "gui_mcp.server"], cwd=str(ROOT))
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            wins = structured(await s.call_tool("list_windows", {"title_contains": TITLE})).get("result", [])
            check(len(wins) == 1 and "minimized" in wins[0], "list_windows finds target, reports minimized flag")
            if len(wins) != 1:
                return 1
            h = wins[0]["handle"]

            # 1. Background capture + background clicks (window visible, maybe covered).
            fg, mouse0 = user32.GetForegroundWindow(), cursor()
            meta = text_of(await s.call_tool("screenshot", {"handle": h}))
            print("  ", meta)
            check("mode=background" in meta and "WARNING" not in meta and "scale=1.000" in meta,
                  "background capture, not blank, 1:1 scale")
            sid = meta.split()[0].split("=")[1]

            bx, by = image_point(h, 95, 50)  # centre of 'Press me'
            out = text_of(await s.call_tool("click", {"x": bx, "y": by, "shot_id": sid, "background": True}))
            print("  ", out[:150])
            time.sleep(0.6)
            check(out.startswith("Clicked in background") and "Press me" in out,
                  "background click resolves the element under the point ('Press me')")
            check("clicked" in logged(), "button really pressed")
            lx, ly = image_point(h, 260, 55)  # second list row
            await s.call_tool("click", {"x": lx, "y": ly, "shot_id": sid, "background": True})
            time.sleep(0.6)
            check("selected:Process" in logged(), f"list item 'Process' really selected: {logged()}")
            check(cursor() == mouse0, "mouse cursor did not move")
            check(user32.GetForegroundWindow() == fg, "foreground window unchanged after clicks")

            # 2. Minimized while another window is in front: captured, stays minimized, focus unchanged.
            user32.ShowWindow(h, 6)  # SW_MINIMIZE: Windows activates the next window
            time.sleep(1.5)
            fg = user32.GetForegroundWindow()
            print(f"   foreground before capture: {fg} (target {h})")
            meta = text_of(await s.call_tool("screenshot", {"handle": h}))
            time.sleep(0.5)
            print("  ", meta)
            check("was minimized" in meta and "WARNING" not in meta, "minimized window captured, not blank")
            check(bool(user32.IsIconic(h)), "window still minimized afterwards")
            check(user32.GetForegroundWindow() == fg and fg != h, "foreground window unchanged after capture")
            sid = meta.split()[0].split("=")[1]
            out = text_of(await s.call_tool("click", {"x": bx, "y": by, "shot_id": sid}))
            check(out.startswith("Refused"), f"foreground click on minimized window refused: {out[:60]}")
            out = text_of(await s.call_tool("click", {"x": bx, "y": by, "shot_id": sid, "background": True}))
            check(out.startswith("Refused"), f"background point click on minimized window refused: {out[:60]}")
            check(logged().count("clicked") == 1, "no extra click reached the minimized window")
    finally:
        app.kill()
    print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
