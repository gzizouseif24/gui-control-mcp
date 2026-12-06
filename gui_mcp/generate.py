"""Plan and apply WinCC Classic objects generated from the TIA model.

plan_*  : pure functions, no WinCC needed; output is plain dicts (JSON-serialisable).
apply_* : write to WinCC through Graphics Designer COM. Callers must have passed the
          safety checks (copy-only project, user confirmation): see server.py.

Screen layout (template grid, mapping_rules.json):
  title across the top; one framed block per Struct/UDT instance (P1, P2, ...), then one
  block for the remaining scalars; inside a block one row per member: label + widget.
Everything generated is named with the screen prefix (GEN_), so a re-run replaces only
generated screens and never touches screens drawn by hand.
"""
from __future__ import annotations

import json
import re
import shutil
import time
import zipfile
from datetime import datetime
from pathlib import Path

from .actionlog import ROOT
from .audit import compare
from .model import Block, Member, leaves, wincc_address, wincc_type
from .wincc_tags import WinccTagDb

RULES_FILE = ROOT / "mapping_rules.json"
BACKUP_DIR = ROOT / "backups"


def load_rules() -> dict:
    return json.loads(RULES_FILE.read_text(encoding="utf-8-sig"))


def _widget_rule(m: Member, rules: dict) -> dict:
    for r in rules["widgets"]:
        if r["datatype"] not in ("*", m.datatype) and r["datatype"].lower() != m.datatype.lower():
            continue
        if re.search(r["match"], m.name, re.I):
            return r
    return {"widget": "value"}


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


# ------------------------------------------------------------------ tags

def tag_map(block: Block, tags: WinccTagDb) -> dict[str, str]:
    """PLC member path -> WinCC tag name: the existing tag when the audit matched it, else a planned name."""
    out = {}
    for row in compare_rows(block, tags):
        path = row.plc_var.split(".", 1)[1] if "." in row.plc_var else row.plc_var
        out[path] = row.wincc_tag if row.match == "yes" else _safe(path)
    return out


def compare_rows(block: Block, tags: WinccTagDb):
    from .model import Plc
    return [r for r in compare(Plc("tmp", [block]), tags, [block.name]) if r.plc_var]


def plan_tags(block: Block, tags: WinccTagDb, connection: str, rules: dict | None = None) -> list[dict]:
    """Tags to create for PLC variables that have no correct WinCC tag yet ('missing' rows only)."""
    rules = rules or load_rules()
    rows = compare_rows(block, tags)
    want = {r.plc_var.split(".", 1)[1]: r for r in rows if r.match == "missing"}
    # Follow the project's convention: members of a UDT instance go to the group where the
    # already-mapped instances of the same UDT live (e.g. UDT_pump -> Pumps).
    group_of_tag = {t.name: t.group for t in tags.tags}
    udt_group: dict[str, str] = {}
    for r in rows:
        if r.match == "yes" and r.plc_var.count(".") >= 2:
            inst = next((m for m in block.members if m.name == r.plc_var.split(".")[1]), None)
            if inst is not None and group_of_tag.get(r.wincc_tag):
                udt_group.setdefault(inst.datatype, group_of_tag[r.wincc_tag])
    ops = []
    for path, m in leaves(block.members):
        if path in want:
            inst = next((s for s in block.members if s.is_struct and path.startswith(s.name + ".")), None)
            group = udt_group.get(inst.datatype) if inst else None
            ops.append({"op": "create_tag", "name": _safe(path), "type": wincc_type(m.datatype),
                        "address": wincc_address(block.number, m), "connection": connection,
                        "group": group or rules.get("new_tag_group", "Process"), "plc_var": f"{block.name}.{path}"})
    return ops


# ------------------------------------------------------------------ screens

def _obj(name, kind, left, top, width, height, **extra) -> dict:
    return {"name": name, "type": kind, "left": left, "top": top, "width": width, "height": height, **extra}


def _row_objects(prefix: str, label: str, m: Member, tag: str, x: int, y: int, rules: dict) -> list[dict]:
    f, c = rules["frame"], rules["colors"]
    r = _widget_rule(m, rules)
    h = f["row_height"] - 6
    wx, ww = x + f["label_width"], f["width"] - f["label_width"] - 20
    objs = [_obj(f"{prefix}_lbl", "HMIStaticText", x, y, f["label_width"] - 5, h, props={"Text": label, "FontSize": 11})]
    kind = r["widget"]
    if kind == "lamp":
        on = c[r.get("on_color", "on")]
        objs.append(_obj(f"{prefix}_lamp", "HMICircle", wx, y, h, h, props={"Radius": h // 2},
                         bool_color={"prop": "BackColor", "tag": tag, "on": on, "off": c["off"]}))
    elif kind == "push_button":
        objs.append(_obj(f"{prefix}_btn", "HMIButton", wx, y, ww, h, props={"Text": label},
                         events={"OnLButtonDown": f'HMIRuntime.Tags("{tag}").Write 1',
                                 "OnLButtonUp": f'HMIRuntime.Tags("{tag}").Write 0'}))
    elif kind == "toggle_button":
        objs.append(_obj(f"{prefix}_btn", "HMIButton", wx, y, ww - h - 6, h, props={"Text": label},
                         events={"OnClick": f'Dim t : Set t = HMIRuntime.Tags("{tag}") : t.Read : '
                                            f't.Write Abs(Not CBool(t.Value))'}))
        objs.append(_obj(f"{prefix}_lamp", "HMICircle", wx + ww - h, y, h, h, props={"Radius": h // 2},
                         bool_color={"prop": "BackColor", "tag": tag, "on": c["on"], "off": c["off"]}))
    elif kind == "value_bar":
        half = ww // 2
        objs.append(_obj(f"{prefix}_io", "HMIIOField", wx, y, half - 4, h, props={"BoxType": 0, "OutputFormat": r.get("format", "0.00")},
                         link={"prop": "OutputValue", "tag": tag}))
        objs.append(_obj(f"{prefix}_bar", "HMIBarGraph", wx + half, y, ww - half, h,
                         props={"Direction": 2, "Min": r.get("min", 0), "Max": r.get("max", 100)},
                         link={"prop": "Process", "tag": tag}))
    else:
        objs.append(_obj(f"{prefix}_io", "HMIIOField", wx, y, ww, h, props={"BoxType": 0},
                         link={"prop": "OutputValue", "tag": tag}))
    return objs


def plan_screen(block: Block, tags: WinccTagDb, rules: dict | None = None) -> dict:
    rules = rules or load_rules()
    s, f = rules["screen"], rules["frame"]
    pfx = rules["screen_prefix"]
    names = tag_map(block, tags)
    groups: list[tuple[str, list[tuple[str, Member]]]] = []
    scalars = []
    for m in block.members:
        if m.is_struct:
            groups.append((m.name, [(f"{m.name}.{p}", leaf) for p, leaf in leaves(m.members)]))
        else:
            scalars.append((m.name, m))
    if scalars:
        groups.append(("Process", scalars))

    objs = [_obj(f"{pfx}title", "HMIStaticText", s["margin"], 5, s["width"] - 2 * s["margin"], s["title_height"] - 10,
                 props={"Text": f"{block.name} (DB{block.number}) - generated from TIA", "FontSize": 16, "FontBold": True})]
    col_h = [s["title_height"] + 10] * f["columns"]
    for title, members in groups:
        col = col_h.index(min(col_h))
        x = s["margin"] + col * (f["width"] + f["gap"])
        y = col_h[col]
        height = f["header_height"] + len(members) * f["row_height"] + 10
        gid = _safe(title)
        objs.append(_obj(f"{pfx}{gid}_frame", "HMIRectangle", x, y, f["width"], height, props={"BackColor": rules["colors"]["frame"]}))
        objs.append(_obj(f"{pfx}{gid}_hdr", "HMIStaticText", x + 8, y + 4, f["width"] - 16, f["header_height"] - 6,
                         props={"Text": title, "FontSize": 13, "FontBold": True}))
        for i, (path, m) in enumerate(members):
            ry = y + f["header_height"] + i * f["row_height"]
            objs += _row_objects(f"{pfx}{_safe(path)}", m.name, m, names.get(path, _safe(path)), x + 10, ry, rules)
        col_h[col] = y + height + f["gap"]
    return {"op": "write_screen", "screen": f"{pfx}{_safe(block.name)}.pdl", "width": s["width"],
            "height": max(s["height"], max(col_h)), "objects": objs}


def summarize(plan: dict) -> str:
    lines = []
    for op in plan["ops"]:
        if op["op"] == "create_tag":
            lines.append(f"create tag {op['name']} ({op['type']}) {op['address']} in {op['connection']}/{op['group']}")
        elif op["op"] == "write_screen":
            kinds: dict[str, int] = {}
            for o in op["objects"]:
                kinds[o["type"]] = kinds.get(o["type"], 0) + 1
            linked = {x["tag"] for o in op["objects"] for x in [o.get("link"), o.get("bool_color"), o.get("bit_color")] if x}
            linked |= {t for o in op["objects"] if o.get("analog_color") for t in re.findall(r"'([^']+)'", o["analog_color"]["expr"])}
            linked |= {t for o in op["objects"] for code in (o.get("events") or {}).values()
                       for t in re.findall(r'Tags\("([^"]+)"\)', code)}
            linked = sorted(linked)
            lines.append(f"write screen {op['screen']} ({op['width']}x{op['height']}): {len(op['objects'])} objects "
                         f"{dict(sorted(kinds.items()))}; linked tags ({len(linked)}): {', '.join(linked)}")
    return "\n".join(lines) or "nothing to do"


# ------------------------------------------------------------------ apply (Graphics Designer COM)

def backup(project_dir: Path) -> Path:
    """Zip the project's GraCS folder (screens) before writing."""
    BACKUP_DIR.mkdir(exist_ok=True)
    target = BACKUP_DIR / f"{project_dir.name}_GraCS_{datetime.now():%Y%m%d-%H%M%S}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in (project_dir / "GraCS").rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(project_dir))
    return target


def _grafexe():
    import win32com.client as wc
    app = wc.Dispatch("Grafexe.Application")
    if not app.Visible:
        app.Visible = True       # AddHMIObject fails (E_FAIL) while Graphics Designer is hidden
        time.sleep(3)
    return app


def _paste_symbol(app, doc, lib_path: str):
    item = app.SymbolLibraries.Item(1).GetItemByPath(lib_path)     # Global Library
    n0 = doc.HMIObjects.Count
    item.CopyToClipboard()
    doc.PasteClipboard()
    for _ in range(20):
        if doc.HMIObjects.Count > n0:
            return doc.HMIObjects.Item(doc.HMIObjects.Count)
        time.sleep(0.1)
    raise RuntimeError(f"pasting library symbol {lib_path} failed")


def apply_screen(op: dict, project_dir: Path, prefix: str = "GEN_") -> str:
    if not op["screen"].startswith(prefix):
        raise ValueError(f"refusing to write {op['screen']!r}: not a generated ({prefix}) screen")
    app = _grafexe()
    path = project_dir / "GraCS" / op["screen"]
    docs = app.Documents
    for i in range(docs.Count, 0, -1):          # close an open copy of our own generated screen
        d = docs.Item(i)
        if d.Name.lower() == op["screen"].lower():
            d.Close()
    if path.exists():
        path.unlink()                            # generated screen: replace wholesale
    doc = docs.Add(1)
    doc.Width, doc.Height = op["width"], op["height"]
    problems = []
    for o in op["objects"]:
        if o["type"] == "LIB":                   # symbol from the Global Library (via the clipboard)
            obj = _paste_symbol(app, doc, o["lib_path"])
            obj.ObjectName = o["name"]
        else:
            obj = doc.HMIObjects.AddHMIObject(o["name"], o["type"])
        for k in ("left", "top", "width", "height"):
            obj.Properties.Item(k.capitalize()).value = o[k]
        if o.get("flat"):                         # no global colour scheme / gradient: plain flat fill
            for k, v in (("GlobalColorScheme", False), ("GlobalShadow", False)):
                try:
                    obj.Properties.Item(k).value = v
                except Exception:
                    pass
        for k, v in (o.get("props") or {}).items():
            try:
                obj.Properties.Item(k).value = v
            except Exception as e:
                problems.append(f"{o['name']}.{k}: {e.__class__.__name__}")
        try:
            _apply_dynamics(obj, o)
        except Exception as e:
            problems.append(f"{o['name']} dynamics: {e.__class__.__name__}: {e}")
        for event, code in (o.get("events") or {}).items():
            evs = obj.Events
            ev = next(evs.Item(i) for i in range(1, evs.Count + 1) if evs.Item(i).EventName == event)
            action = ev.Actions.AddAction(1)      # VBScript
            action.SourceCode = code
    doc.SaveAs(str(path))
    doc.Close()
    return f"wrote {path} ({len(op['objects'])} objects)" + (f"; property warnings: {problems}" if problems else "")


def _apply_dynamics(obj, o: dict) -> None:
    if o.get("link"):
        obj.Properties.Item(o["link"]["prop"]).CreateDynamic(0, o["link"]["tag"])
    if o.get("points"):                       # polyline / tube: ABSOLUTE screen points (verified)
        pts = o["points"]
        obj.Properties.Item("PointCount").value = len(pts)
        for i, (px, py) in enumerate(pts, 1):
            obj.Properties.Item("Index").value = i
            obj.Properties.Item("ActualPointLeft").value = px
            obj.Properties.Item("ActualPointTop").value = py
    if o.get("bool_color"):
        bc = o["bool_color"]
        prop = obj.Properties.Item(bc["prop"])
        prop.CreateDynamic(4, f"'{bc['tag']}'")
        dyn = prop.Dynamic
        dyn.ResultType = 2                    # hmiResultTypeBool
        dyn.BinaryResultInfo.PositiveValue = bc["on"]
        dyn.BinaryResultInfo.NegativeValue = bc["off"]
    if o.get("analog_color"):                 # expression -> value ranges, e.g. pump off/running/fault
        ac = o["analog_color"]
        prop = obj.Properties.Item(ac["prop"])
        prop.CreateDynamic(4, ac["expr"])
        dyn = prop.Dynamic
        dyn.ResultType = 1                    # hmiResultTypeAnalog
        # (a new dynamic already holds one entry: the Else case. It cannot be deleted.)
        for range_to, value in ac["ranges"]:
            dyn.AnalogResultInfos.Add(range_to, value)
        dyn.AnalogResultInfos.ElseCase = ac["else"]
    if o.get("bit_color"):                    # one bit of a word, e.g. Alarm_Word.%X2
        bc = o["bit_color"]
        prop = obj.Properties.Item(bc["prop"])
        prop.CreateDynamic(4, f"'{bc['tag']}'")
        dyn = prop.Dynamic
        dyn.ResultType = 3                    # hmiResultTypeBit
        dyn.BitResultInfo.BitNumber = bc["bit"]
        dyn.BitResultInfo.BitSetValue = bc["on"]
        dyn.BitResultInfo.BitNotSetValue = bc["off"]


# ------------------------------------------------------------------ process picture (mimic)
#
# Style "grey industrial" (high-performance HMI): grey background and equipment from WinCC's
# Global Library, colour only for state (green running, red fault, blue liquid, amber active
# step). Operator commands live in small reusable popups opened by clicking the equipment, so
# the overview stays clean. Popups get their tags through the picture window's tag prefix.

MIMIC_DIR = ROOT / "mimics"


def _rgb(r: int, g: int, b: int) -> int:          # WinCC colours: r + 256*g + 65536*b
    return r + 256 * g + 65536 * b


C = {"bg": _rgb(200, 200, 200), "card": _rgb(214, 214, 214), "edge": _rgb(165, 165, 165),
     "header": _rgb(70, 70, 70), "text": _rgb(30, 30, 30), "dim": _rgb(110, 110, 110), "white": _rgb(255, 255, 255),
     "equip": _rgb(150, 150, 150), "pipe": _rgb(125, 125, 125), "water": _rgb(70, 130, 190),
     "green": _rgb(40, 170, 60), "red": _rgb(210, 30, 30), "amber": _rgb(240, 170, 0)}
TRANSPARENT = 65536           # FillStyle "no fill" (text, rectangles); needs GlobalColorScheme off.
                              # Verified in 7.4: 131072 draws a hatch, the global scheme a white box.
TINT = 2                      # FillColorMode of Siemens HMI symbols: shaded recolour (verified)
LIB = {                       # Global Library paths (internal names), Siemens HMI Symbol Library 1.4.1
    "tank": r"\Folder1\Folder49\Object2",       # Tank 2, steel
    "pump": r"\Folder1\Folder44\Object5",       # Centrifugal pump 1
    "valve": r"\Folder1\Folder51\Object19",     # Hand valve - horizontal
    "mixer": r"\Folder1\Folder34\Object8",      # Simple mixer
}


def load_mimic(name_or_path: str) -> dict:
    p = Path(name_or_path)
    if not p.is_absolute():
        p = MIMIC_DIR / (name_or_path if name_or_path.endswith(".json") else name_or_path + ".json")
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _text(name, x, y, w, h, text, size=11, bold=False, color=None, center=False, **extra):
    props = {"Text": text, "FontSize": size, "FontBold": bold, "FillStyle": TRANSPARENT, "BorderWidth": 0,
             "ForeColor": color if color is not None else C["text"], "FontName": "Arial"}
    if center:
        props.update({"AlignmentLeft": 1, "AlignmentTop": 1})
    return _obj(name, "HMIStaticText", x, y, w, h, flat=True, props=props, **extra)


def _rect(name, x, y, w, h, back, edge=None, **extra):
    return _obj(name, "HMIRectangle", x, y, w, h, flat=True,
                props={"BackColor": back, "BorderColor": edge if edge is not None else back,
                       "BorderWidth": 1 if edge is not None else 0}, **extra)


def _card(name, x, y, w, h, title):
    return [_rect(name + "_card", x, y, w, h, C["card"], C["edge"]),
            _text(name + "_hdr", x + 12, y + 8, w - 24, 22, title, 12, True)]


def _pipe(name, pts, flow_tag_expr: str | None = None):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    o = _obj(name, "HMITubePolyline", min(xs), min(ys), max(xs) - min(xs) or 1, max(ys) - min(ys) or 1,
             props={"BorderWidth": 10, "BorderColor": C["pipe"]}, points=[list(p) for p in pts])
    if flow_tag_expr:
        o["analog_color"] = {"prop": "BorderColor", "expr": flow_tag_expr, "ranges": [[0, C["pipe"]]], "else": C["water"]}
    return o


def _symbol(name, key, x, y, w, h, **extra):
    return _obj(name, "LIB", x, y, w, h, lib_path=LIB[key],
                props={"FillColorMode": TINT, "ForeColor": C["equip"], "BackColor": C["equip"]}, **extra)


def _lamp(name, x, y, d, tag, on):
    return _obj(name, "HMICircle", x, y, d, d, flat=True, props={"Radius": d // 2, "BorderColor": C["edge"]},
                bool_color={"prop": "BackColor", "tag": tag, "on": on, "off": C["card"]})


def _hotspot(name, x, y, w, h, caption, picture, prefix, tip, at=(0, 0)):
    """Invisible click area over a piece of equipment: opens the popup picture window."""
    code = (f'Dim pw : Set pw = ScreenItems("GEN_TF_popup")\r\n'
            f'pw.Visible = False\r\npw.Left = {at[0]} : pw.Top = {at[1]}\r\n'
            f'pw.TagPrefix = "{prefix}"\r\npw.CaptionText = "{caption}"\r\n'
            f'pw.PictureName = "{picture}"\r\npw.Visible = True')
    return _obj(name, "HMIRectangle", x, y, w, h, flat=True,
                props={"FillStyle": TRANSPARENT, "BorderWidth": 0, "ToolTipText": tip}, events={"OnClick": code})


def _write_code(rel_tag: str, value_code: str) -> str:
    """VBS writing a tag of the popup, honouring the picture window's tag prefix.
    Item.Parent = popup screen, its Parent = the picture window (TagPrefix). If the prefixed name
    is not a tag (e.g. WinCC already applied the prefix) it falls back to the plain name."""
    return ('Dim p, t : p = ""\r\nOn Error Resume Next\r\np = Item.Parent.Parent.TagPrefix\r\nOn Error GoTo 0\r\n'
            f'Set t = HMIRuntime.Tags(p & "{rel_tag}") : t.Read\r\n'
            f'If t.LastError <> 0 Then Set t = HMIRuntime.Tags("{rel_tag}") : t.Read\r\n'
            f't.Write {value_code}')


def _button(name, x, y, w, h, label, events):
    return _obj(name, "HMIButton", x, y, w, h, props={"Text": label, "FontSize": 11}, events=events)


def _common_prefix(names: list[str]) -> str:
    p = names[0]
    for n in names[1:]:
        while not n.startswith(p):
            p = p[:-1]
    return p


def plan_mimic(block: Block, tags: WinccTagDb, spec: dict) -> list[dict]:
    """Overview screen + pump popup + valve popup (three write_screen ops)."""
    names = tag_map(block, tags)

    def T(path: str) -> str:
        if path.startswith("wincc:"):
            return path[6:]
        if path not in names:
            raise ValueError(f"mimic binds {path!r}, which is not a member of {block.name}")
        return names[path]

    # pump tags: prefix per pump (P1_) + relative names shared by all pumps (Start, SimFault, ...)
    members = ["Start", "Stop", "Reset", "Sim_Fault", "Running", "Fault"]
    pumps = []
    for pump in spec["pumps"]:
        full = {m: T(f"{pump['struct']}.{m}") for m in members}
        pfx = _common_prefix(list(full.values()))
        pumps.append((pump, pfx, {m: t[len(pfx):] for m, t in full.items()}))
    rel = pumps[0][2]
    for pump, pfx, r in pumps:
        if r != rel:
            raise ValueError(f"pump {pump['name']} tags {r} do not follow the same pattern as {rel}: one popup cannot serve all pumps")

    W, H = 1280, 800
    P = "GEN_TF_"
    o = [_rect(P + "bg", 0, 0, W, H, C["bg"]),
         _rect(P + "topbar", 0, 0, W, 44, C["header"]),
         _text(P + "title", 16, 8, 700, 28, spec["title"], 15, True, C["white"])]

    # ---- pumps (left column) and their discharge pipes
    pump_ys, px, pw_, ph = [130, 290, 450], 90, 120, 90
    run_expr = []
    for (pump, pfx, r), y in zip(pumps, pump_ys):
        n = P + _safe(pump["name"])
        run, fault = pfx + r["Running"], pfx + r["Fault"]
        run_expr.append(f"'{run}'")
        o.append(_pipe(n + "_pipe", [(px + pw_ - 4, y + 34), (420, y + 34)], f"'{run}'"))
        o.append(_symbol(n + "_sym", "pump", px, y, pw_, ph,
                         analog_color={"prop": "ForeColor", "expr": f"'{fault}'*2+'{run}'",
                                       "ranges": [[0, C["equip"]], [1, C["green"]]], "else": C["red"]}))
        o.append(_text(n + "_name", px, y + ph + 2, pw_, 20, pump["name"], 12, True, center=True))
        o.append(_hotspot(n + "_hot", px, y, pw_, ph + 22, f"Pump {pump['name']}", "GEN_Pump_Popup.pdl", pfx,
                          f"Pump {pump['name']}: click to operate", at=(px + pw_ + 20, max(60, y - 40))))

    # ---- header + inlet
    tx, ty, tw, th = 520, 190, 220, 330
    o.append(_pipe(P + "header", [(420, pump_ys[-1] + 34), (420, 120), (tx + 60, 120), (tx + 60, ty + 12)], "+".join(run_expr)))

    # ---- tank with level, setpoint ticks, agitator
    tank, lvl = spec["tank"], T(spec["tank"]["level"])
    o.append(_symbol(P + "tank", "tank", tx, ty, tw, th))
    o.append(_obj(P + "tank_level", "HMIRectangle", tx + 16, ty + 22, tw - 32, th - 44, flat=True,
                  props={"BackColor": C["water"], "BorderWidth": 0, "Filling": True, "FillingDirection": 0,
                         "FillStyle": 0, "Transparency": 25},
                  link={"prop": "FillingIndex", "tag": lvl}))
    inner_top, inner_h = ty + 22, th - 44
    for pct, label in tank["marks"]:
        my = inner_top + round(inner_h * (1 - pct / 100))
        o.append(_rect(P + f"mark_{pct}", tx + tw - 4, my, 14, 2, C["dim"]))
        o.append(_text(P + f"mark_{pct}_t", tx + tw + 14, my - 9, 150, 18, label, 9, color=C["dim"]))
    st, on_step = T(tank["agitator_step_tag"]), tank["agitator_on_step"]
    o.append(_symbol(P + "mixer", "mixer", tx + tw // 2 - 45, ty - 90, 90, 230,
                     analog_color={"prop": "ForeColor", "expr": f"'{st}'",
                                   "ranges": [[on_step - 0.5, C["equip"]], [on_step + 0.5, C["green"]]], "else": C["equip"]}))
    o.append(_text(P + "tank_name", tx, ty + th + 6, tw - 70, 22, tank["name"], 12, True, center=True))
    o.append(_rect(P + "level_box", tx + tw // 2 - 70, ty + th // 2 - 4, 140, 40, C["card"], C["edge"]))
    o.append(_obj(P + "level_io", "HMIIOField", tx + tw // 2 - 64, ty + th // 2, 92, 32, flat=True,
                  props={"BoxType": 0, "OutputFormat": "0.0", "FontSize": 18, "FontBold": True,
                         "FillStyle": TRANSPARENT, "BorderWidth": 0, "AlignmentLeft": 2},
                  link={"prop": "OutputValue", "tag": lvl}))
    o.append(_text(P + "level_unit", tx + tw // 2 + 30, ty + th // 2 + 4, 36, 28, tank["unit"], 16, True))

    # ---- drain line with valve
    v = spec["valve"]
    vstate = T(v["state"])
    dy = 640
    o.append(_pipe(P + "drain_in", [(tx + tw - 40, ty + th - 6), (tx + tw - 40, dy), (800, dy)], f"'{vstate}'"))
    o.append(_pipe(P + "drain_out", [(870, dy), (930, dy)], f"'{vstate}'"))
    o.append(_symbol(P + "valve", "valve", 796, dy - 28, 78, 50,
                     bool_color={"prop": "ForeColor", "tag": vstate, "on": C["green"], "off": C["equip"]}))
    o.append(_text(P + "valve_name", 780, dy + 26, 110, 20, v["name"], 12, True, center=True))
    o.append(_text(P + "drain_to", 860, dy + 10, 90, 18, "to process", 9, color=C["dim"], center=True))
    o.append(_hotspot(P + "valve_hot", 790, dy - 32, 92, 80, f"Valve {v['name']}", "GEN_Valve_Popup.pdl", "",
                      f"Valve {v['name']}: click to operate", at=(690, dy - 250)))

    # ---- right column: mode, sequence, alarms
    x0, cw = 990, 270
    m = spec["mode"]
    auto = T(m["auto"])
    o += _card(P + "mode", x0, 64, cw, 130, "Mode")
    o.append(_button(P + "auto_btn", x0 + 12, 98, 150, 32, "Auto ON / OFF",
                     {"OnClick": f'Dim t : Set t = HMIRuntime.Tags("{auto}") : t.Read : t.Write Abs(Not CBool(t.Value))'}))
    o.append(_lamp(P + "auto_lamp", x0 + 172, 104, 20, auto, C["green"]))
    o.append(_text(P + "auto_t", x0 + 198, 104, 70, 20, "AUTO", 11, True))
    o += [_lamp(P + "auto_p", x0 + 14, 142, 14, T(m["auto_pumps"]), C["green"]),
          _text(P + "auto_p_t", x0 + 34, 139, 220, 20, "Sequence runs pumps", 10, color=C["dim"]),
          _lamp(P + "auto_v", x0 + 14, 166, 14, T(m["auto_valve"]), C["green"]),
          _text(P + "auto_v_t", x0 + 34, 163, 220, 20, "Sequence opens valve", 10, color=C["dim"])]

    seq = spec["sequence"]
    stag = T(seq["tag"])
    o += _card(P + "seq", x0, 210, cw, 74 + 30 * len(seq["states"]), "Sequence")
    for i, state in enumerate(seq["states"]):
        sy = 244 + i * 30
        o.append(_rect(P + f"seq_{i}", x0 + 12, sy, cw - 24, 26, C["card"], C["edge"],
                       analog_color={"prop": "BackColor", "expr": f"'{stag}'",
                                     "ranges": [[i - 0.5, C["card"]], [i + 0.5, C["amber"]]], "else": C["card"]}))
        o.append(_text(P + f"seq_{i}_t", x0 + 22, sy + 3, cw - 44, 20, f"{i}  {state}", 11, True))
    o.append(_text(P + "step_t", x0 + 12, 248 + 30 * len(seq["states"]), 120, 20, "Step number", 10, color=C["dim"]))
    o.append(_obj(P + "step_io", "HMIIOField", x0 + 130, 246 + 30 * len(seq["states"]), 60, 24,
                  props={"BoxType": 0, "OutputFormat": "0"}, link={"prop": "OutputValue", "tag": stag}))

    al = spec["alarms"]
    atag = T(al["tag"])
    ay0 = 300 + 30 * len(seq["states"])
    o += _card(P + "alarms", x0, ay0, cw, 44 + 26 * len(al["bits"]), "Alarms")
    for bit, text in enumerate(al["bits"]):
        ay = ay0 + 36 + bit * 26
        o.append(_rect(P + f"alarm_{bit}", x0 + 12, ay + 3, 14, 14, C["card"], C["edge"],
                       bit_color={"prop": "BackColor", "tag": atag, "bit": bit, "on": C["red"], "off": C["card"]}))
        o.append(_text(P + f"alarm_{bit}_t", x0 + 34, ay, cw - 46, 20, text, 10, color=C["dim"],
                       bit_color={"prop": "ForeColor", "tag": atag, "bit": bit, "on": C["red"], "off": C["dim"]}))

    o.append(_text(P + "hint", 16, H - 28, 600, 20, "Click a pump or the valve to operate it.", 10, color=C["dim"]))
    # popup window last, so it is on top
    o.append(_obj(P + "popup", "HMIPictureWindow", 240, 520, 280, 260,      # editor spot: empty corner
                  props={"Visible": False, "Caption": True, "CloseButton": True, "Moveable": True,
                         "OnTop": True, "PictureName": "GEN_Pump_Popup.pdl", "TagPrefix": pumps[0][1],
                         "CaptionText": "Pump"}))
    overview = {"op": "write_screen", "screen": spec["screen"], "width": W, "height": H, "objects": o}

    # ---- pump popup: relative tag names, the picture window supplies the prefix (P1_, P2_, P3_)
    q = "GEN_PP_"
    pp = [_rect(q + "bg", 0, 0, 280, 230, C["card"]),
          _lamp(q + "run", 16, 14, 18, rel["Running"], C["green"]), _text(q + "run_t", 42, 13, 90, 20, "Running", 11, True),
          _lamp(q + "flt", 140, 14, 18, rel["Fault"], C["red"]), _text(q + "flt_t", 166, 13, 90, 20, "Fault", 11, True),
          _button(q + "start", 16, 50, 120, 36, "Start", {"OnLButtonDown": _write_code(rel["Start"], "1"),
                                                         "OnLButtonUp": _write_code(rel["Start"], "0")}),
          _button(q + "stop", 144, 50, 120, 36, "Stop", {"OnLButtonDown": _write_code(rel["Stop"], "1"),
                                                        "OnLButtonUp": _write_code(rel["Stop"], "0")}),
          _button(q + "reset", 16, 96, 248, 32, "Reset fault", {"OnLButtonDown": _write_code(rel["Reset"], "1"),
                                                               "OnLButtonUp": _write_code(rel["Reset"], "0")}),
          _rect(q + "sep", 16, 142, 248, 1, C["edge"]),
          _text(q + "sim_t", 16, 152, 200, 18, "Commissioning / test", 9, color=C["dim"]),
          _button(q + "sim", 16, 174, 210, 32, "Simulate fault ON/OFF",
                  {"OnClick": _write_code(rel["Sim_Fault"], "Abs(Not CBool(t.Value))")}),
          _lamp(q + "sim_lamp", 238, 181, 18, rel["Sim_Fault"], C["amber"])]
    pump_popup = {"op": "write_screen", "screen": "GEN_Pump_Popup.pdl", "width": 280, "height": 230, "objects": pp,
                  "relative_tags": sorted(set(rel.values())), "prefixes": [p for _, p, _ in pumps]}

    # ---- valve popup: absolute tags (opened with an empty prefix)
    man = T(v["manual_cmd"])
    vp = [_rect("GEN_VP_bg", 0, 0, 280, 170, C["card"]),
          _lamp("GEN_VP_open", 16, 14, 18, vstate, C["green"]), _text("GEN_VP_open_t", 42, 13, 200, 20, "Valve open (output)", 11, True),
          _text("GEN_VP_note", 16, 44, 250, 36, "In AUTO the sequence drives the valve;\nthe manual command applies in MANUAL.", 9, color=C["dim"]),
          _button("GEN_VP_man", 16, 90, 210, 34, "Manual open / close",
                  {"OnClick": f'Dim t : Set t = HMIRuntime.Tags("{man}") : t.Read : t.Write Abs(Not CBool(t.Value))'}),
          _lamp("GEN_VP_man_lamp", 238, 98, 18, man, C["green"]),
          _lamp("GEN_VP_auto", 16, 138, 14, T(m["auto_valve"]), C["green"]),
          _text("GEN_VP_auto_t", 38, 135, 220, 20, "Sequence opens valve", 10, color=C["dim"])]
    valve_popup = {"op": "write_screen", "screen": "GEN_Valve_Popup.pdl", "width": 280, "height": 170, "objects": vp}
    return [overview, pump_popup, valve_popup]
