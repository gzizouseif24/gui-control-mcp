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
            linked = {x["tag"] for o in op["objects"] for x in [o.get("link"), o.get("bool_color")] if x}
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
        if o.get("link"):
            obj.Properties.Item(o["link"]["prop"]).CreateDynamic(0, o["link"]["tag"])
        if o.get("bool_color"):
            bc = o["bool_color"]
            prop = obj.Properties.Item(bc["prop"])
            prop.CreateDynamic(4, f"'{bc['tag']}'")
            dyn = prop.Dynamic
            dyn.ResultType = 2                    # hmiResultTypeBool
            dyn.BinaryResultInfo.PositiveValue = bc["on"]
            dyn.BinaryResultInfo.NegativeValue = bc["off"]
        for event, code in (o.get("events") or {}).items():
            evs = obj.Events
            ev = next(evs.Item(i) for i in range(1, evs.Count + 1) if evs.Item(i).EventName == event)
            action = ev.Actions.AddAction(1)      # VBScript
            action.SourceCode = code
    doc.SaveAs(str(path))
    doc.Close()
    return f"wrote {path} ({len(op['objects'])} objects)" + (f"; property warnings: {problems}" if problems else "")
