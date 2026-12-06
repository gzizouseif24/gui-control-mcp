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
        obj = doc.HMIObjects.AddHMIObject(o["name"], o["type"])
        obj.Left, obj.Top, obj.Width, obj.Height = o["left"], o["top"], o["width"], o["height"]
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
        infos = dyn.AnalogResultInfos
        for i in range(infos.Count, 0, -1):   # a new dynamic comes with a default range
            infos.Item(i).Delete()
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

MIMIC_DIR = ROOT / "mimics"

# WinCC colours are COM RGB ints: r + 256*g + 65536*b
def _rgb(r: int, g: int, b: int) -> int:
    return r + 256 * g + 65536 * b

C = {"grey": _rgb(128, 128, 128), "green": _rgb(0, 200, 0), "red": _rgb(220, 0, 0), "water": _rgb(30, 120, 220),
     "pipe_off": _rgb(150, 150, 150), "shell": _rgb(235, 235, 235), "panel": _rgb(240, 240, 240),
     "white": _rgb(255, 255, 255), "dark": _rgb(60, 60, 60), "amber": _rgb(255, 170, 0)}
TRANSPARENT = 65536          # FillStyle for "no fill"


def load_mimic(name_or_path: str) -> dict:
    p = Path(name_or_path)
    if not p.is_absolute():
        p = MIMIC_DIR / (name_or_path if name_or_path.endswith(".json") else name_or_path + ".json")
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _text(name, x, y, w, h, text, size=11, bold=False, **extra):
    return _obj(name, "HMIStaticText", x, y, w, h,
                props={"Text": text, "FontSize": size, "FontBold": bold, "FillStyle": TRANSPARENT, "BorderWidth": 0},
                **extra)


def _pipe(name, pts, color_dyn: dict | None = None, width=8):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    o = _obj(name, "HMITubePolyline", min(xs), min(ys), max(xs) - min(xs) or 1, max(ys) - min(ys) or 1,
             props={"BorderWidth": width, "BorderColor": C["pipe_off"]}, points=[list(p) for p in pts])
    if color_dyn:
        o.update(color_dyn)
    return o


def _line(name, pts, color, width=2, **extra):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return _obj(name, "HMIPolyLine", min(xs), min(ys), max(xs) - min(xs) or 1, max(ys) - min(ys) or 1,
                props={"BorderWidth": width, "BorderColor": color}, points=[list(p) for p in pts], **extra)


def _push(name, x, y, w, h, label, tag):
    return _obj(name, "HMIButton", x, y, w, h, props={"Text": label},
                events={"OnLButtonDown": f'HMIRuntime.Tags("{tag}").Write 1',
                        "OnLButtonUp": f'HMIRuntime.Tags("{tag}").Write 0'})


def _toggle(name, x, y, w, h, label, tag):
    return [_obj(name + "_btn", "HMIButton", x, y, w - h - 6, h, props={"Text": label},
                 events={"OnClick": f'Dim t : Set t = HMIRuntime.Tags("{tag}") : t.Read : t.Write Abs(Not CBool(t.Value))'}),
            _lamp(name + "_lamp", x + w - h, y, h, tag)]


def _lamp(name, x, y, d, tag, on=None):
    return _obj(name, "HMICircle", x, y, d, d, props={"Radius": d // 2},
                bool_color={"prop": "BackColor", "tag": tag, "on": on or C["green"], "off": C["grey"]})


def _panel(name, x, y, w, h, title):
    return [_obj(name + "_frame", "HMIRectangle", x, y, w, h, props={"BackColor": C["panel"]}),
            _text(name + "_hdr", x + 10, y + 6, w - 20, 24, title, 13, True)]


def plan_mimic(block: Block, tags: WinccTagDb, spec: dict) -> dict:
    """Process picture: pumps -> header -> tank (live level, agitator) -> drain valve, plus mode,
    sequence and alarm panels. Layout is fixed for this machine type; bindings come from `spec`
    (PLC member paths, resolved to the WinCC tags the audit matched)."""
    names = tag_map(block, tags)

    def T(path: str) -> str:
        if path.startswith("wincc:"):
            return path[6:]
        if path not in names:
            raise ValueError(f"mimic binds {path!r}, which is not a member of {block.name}")
        return names[path]

    P = "GEN_TF_"
    objs = [_text(P + "title", 20, 8, 1240, 34, spec["title"], 16, True)]

    # ---- pumps (left), each: symbol + controls; discharge pipe to the header at x=380
    pump_ys = [100, 280, 460]
    run_tags = []
    for (pump, y) in zip(spec["pumps"], pump_ys):
        s, n = pump["struct"], P + _safe(pump["name"])
        run, fault = T(f"{s}.Running"), T(f"{s}.Fault")
        run_tags.append(run)
        objs += _panel(n, 20, y - 10, 230, 150, pump["name"])
        objs.append(_obj(n + "_body", "HMICircle", 110, y + 10, 56, 56, props={"Radius": 28, "BorderWidth": 2},
                         analog_color={"prop": "BackColor", "expr": f"'{fault}'*2+'{run}'",
                                       "ranges": [[0, C["grey"]], [1, C["green"]]], "else": C["red"]}))
        objs.append(_line(n + "_sym", [(126, y + 24), (156, y + 38), (126, y + 52), (126, y + 24)], C["white"], 3))
        objs.append(_pipe(n + "_pipe", [(166, y + 38), (380, y + 38)],
                          {"bool_color": {"prop": "BorderColor", "tag": run, "on": C["water"], "off": C["pipe_off"]}}))
        objs += [_push(n + "_start", 30, y + 76, 66, 24, "Start", T(f"{s}.Start")),
                 _push(n + "_stop", 100, y + 76, 66, 24, "Stop", T(f"{s}.Stop")),
                 _push(n + "_reset", 170, y + 76, 66, 24, "Reset", T(f"{s}.Reset"))]
        objs += _toggle(n + "_sim", 30, y + 106, 206, 24, "Simulate fault", T(f"{s}.Sim_Fault"))
    objs.append(_text(P + "pump_legend", 20, 620, 260, 40, "Pump colour: grey = stopped,\ngreen = running, red = fault", 10))

    # ---- header + inlet into the tank top; blue when any pump runs
    any_run = "+".join(f"'{t}'" for t in run_tags)
    objs.append(_pipe(P + "header", [(380, pump_ys[-1] + 38), (380, 100), (480, 100), (480, 140)],
                      {"analog_color": {"prop": "BorderColor", "expr": any_run, "ranges": [[0, C["pipe_off"]]], "else": C["water"]}}))

    # ---- tank with live level
    tx, ty, tw, th = 440, 140, 200, 460
    tank, lvl = spec["tank"], T(spec["tank"]["level"])
    objs.append(_obj(P + "tank_shell", "HMIRectangle", tx, ty, tw, th, props={"BackColor": C["shell"], "BorderWidth": 3}))
    objs.append(_obj(P + "tank_fill", "HMIRectangle", tx + 3, ty + 3, tw - 6, th - 6,
                     props={"BackColor": C["water"], "BorderWidth": 0, "Filling": True, "FillingDirection": 0},
                     link={"prop": "FillingIndex", "tag": lvl}))
    for pct, label in tank["marks"]:
        my = ty + round(th * (1 - pct / 100))
        objs.append(_line(P + f"mark_{pct}", [(tx + tw, my), (tx + tw + 18, my)], C["dark"], 2))
        objs.append(_text(P + f"mark_{pct}_t", tx + tw + 22, my - 10, 150, 20, label, 10))
    objs.append(_text(P + "tank_name", tx, ty + th + 6, tw, 22, tank["name"], 12, True))
    objs.append(_text(P + "level_lbl", tx, ty + th + 32, 60, 24, "Level"))
    objs.append(_obj(P + "level_io", "HMIIOField", tx + 60, ty + th + 30, 90, 26,
                     props={"BoxType": 0, "OutputFormat": "0.0", "FontSize": 12, "FontBold": True},
                     link={"prop": "OutputValue", "tag": lvl}))
    objs.append(_text(P + "level_unit", tx + 155, ty + th + 32, 40, 24, tank["unit"]))

    # ---- agitator: motor + shaft + blades, green while the sequence is in the mixing step
    st, on_step = T(tank["agitator_step_tag"]), tank["agitator_on_step"]
    mix = {"prop": "BackColor", "expr": f"'{st}'",
           "ranges": [[on_step - 0.5, C["grey"]], [on_step + 0.5, C["green"]]], "else": C["grey"]}
    objs.append(_line(P + "agit_shaft", [(560, 130), (560, 500)], C["dark"], 4))
    objs.append(_obj(P + "agit_motor", "HMIRectangle", 540, 96, 40, 36, props={"BorderWidth": 2}, analog_color=dict(mix)))
    objs.append(_text(P + "agit_m", 540, 102, 40, 24, "M", 13, True))
    objs.append(_obj(P + "agit_blade", "HMIEllipse", 515, 494, 90, 18, props={"BorderWidth": 2}, analog_color=dict(mix)))

    # ---- drain: tank bottom -> valve V1 -> out
    v = spec["valve"]
    vstate = T(v["state"])
    flow = {"bool_color": {"prop": "BorderColor", "tag": vstate, "on": C["water"], "off": C["pipe_off"]}}
    objs.append(_pipe(P + "drain_in", [(540, ty + th), (540, 690), (600, 690)], dict(flow)))
    objs.append(_line(P + "valve_body", [(600, 675), (640, 705), (640, 675), (600, 705), (600, 675)], C["dark"], 3,
                      bool_color={"prop": "BorderColor", "tag": vstate, "on": C["green"], "off": C["dark"]}))
    objs.append(_line(P + "valve_stem", [(620, 690), (620, 662)], C["dark"], 2))
    objs.append(_obj(P + "valve_act", "HMIRectangle", 608, 648, 24, 14, props={"BorderWidth": 2},
                     bool_color={"prop": "BackColor", "tag": vstate, "on": C["green"], "off": C["grey"]}))
    objs.append(_pipe(P + "drain_out", [(640, 690), (780, 690)], dict(flow)))
    objs.append(_text(P + "drain_txt", 700, 700, 120, 20, "to process", 10))
    objs.append(_text(P + "valve_name", 650, 640, 200, 20, v["name"], 10, True))
    objs += _toggle(P + "valve_man", 650, 730, 190, 26, "Valve manual", T(v["manual_cmd"]))

    # ---- right side: mode, sequence, alarms
    x0, w0 = 850, 400
    m = spec["mode"]
    objs += _panel(P + "mode", x0, 60, w0, 140, "Mode")
    objs += _toggle(P + "auto", x0 + 15, 96, 220, 28, "Auto mode", T(m["auto"]))
    objs += [_text(P + "auto_p_t", x0 + 15, 134, 230, 24, "Auto: pumps command"), _lamp(P + "auto_p", x0 + 250, 134, 22, T(m["auto_pumps"])),
             _text(P + "auto_v_t", x0 + 15, 164, 230, 24, "Auto: valve command"), _lamp(P + "auto_v", x0 + 250, 164, 22, T(m["auto_valve"]))]

    seq = spec["sequence"]
    stag = T(seq["tag"])
    objs += _panel(P + "seq", x0, 215, w0, 130, f"Sequence (step {', '.join(f'{i}={s}' for i, s in enumerate(seq['states']))})")
    bw = (w0 - 30 - 6 * (len(seq["states"]) - 1)) // len(seq["states"])
    for i, state in enumerate(seq["states"]):
        bx = x0 + 15 + i * (bw + 6)
        objs.append(_obj(P + f"seq_{i}", "HMIRectangle", bx, 255, bw, 40, props={"BorderWidth": 1},
                         analog_color={"prop": "BackColor", "expr": f"'{stag}'",
                                       "ranges": [[i - 0.5, C["shell"]], [i + 0.5, C["amber"]]], "else": C["shell"]}))
        objs.append(_text(P + f"seq_{i}_t", bx, 263, bw, 24, state, 11, True, props_align=True))
    objs += [_text(P + "step_lbl", x0 + 15, 308, 80, 24, "Step"),
             _obj(P + "step_io", "HMIIOField", x0 + 95, 306, 80, 26, props={"BoxType": 0, "OutputFormat": "0"},
                  link={"prop": "OutputValue", "tag": stag})]

    al = spec["alarms"]
    atag = T(al["tag"])
    objs += _panel(P + "alarms", x0, 360, w0, 50 + 32 * len(al["bits"]), f"Alarms ({al['tag']})")
    for bit, text in enumerate(al["bits"]):
        ay = 398 + bit * 32
        objs.append(_obj(P + f"alarm_{bit}", "HMICircle", x0 + 15, ay, 22, 22, props={"Radius": 11},
                         bit_color={"prop": "BackColor", "tag": atag, "bit": bit, "on": C["red"], "off": C["grey"]}))
        objs.append(_text(P + f"alarm_{bit}_t", x0 + 48, ay, w0 - 60, 24, f"bit {bit}: {text}"))

    for o in objs:                      # centred labels inside the sequence boxes
        if o.pop("props_align", False):
            o["props"].update({"AlignmentLeft": 1, "AlignmentTop": 1})
    return {"op": "write_screen", "screen": spec["screen"], "width": 1280, "height": 800, "objects": objs}
