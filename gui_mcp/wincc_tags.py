"""WinCC Classic tags: read a Configuration Studio export (and, later, the live project via COM).

Export format (Configuration Studio > Tag Management > Export, tab separated, UTF-16):
    <ObjectKind>\t<plural caption>\t<singular caption>      e.g. DmTag  Tags  Tag
    [NAME][100][1]\t[TYPE][101][1]\t...                      column codes
    Name\tData type\t...                                     column captions (UI language)
    row\trow\t...                                            one line per object
    <blank line>                                             ends the section
Columns are read by their [CODE], so the UI language of the export does not matter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_CODE_RE = re.compile(r"^\[([A-Z0-9_]+)\]")


@dataclass
class WinccTag:
    name: str
    type: str
    connection: str = ""
    group: str = ""
    address: str = ""


@dataclass
class WinccConnection:
    name: str
    channel: str = ""
    unit: str = ""
    params: str = ""

    def s7_params(self) -> dict:
        """'IP,192.168.0.1,,0,1,02' -> {'ip': '192.168.0.1', 'rack': 0, 'slot': 1}.
        Layout per S7 Protocol Suite TCP/IP: type, address, (unused), rack, slot, connection resource."""
        p = self.params.split(",")
        try:
            return {"ip": p[1], "rack": int(p[3]), "slot": int(p[4]), "resource": p[5] if len(p) > 5 else ""}
        except (IndexError, ValueError):
            return {"raw": self.params}


@dataclass
class WinccTagDb:
    connections: list[WinccConnection] = field(default_factory=list)
    groups: dict[str, str] = field(default_factory=dict)   # group -> connection
    tags: list[WinccTag] = field(default_factory=list)


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def parse_sections(text: str) -> dict[str, list[dict[str, str]]]:
    """Split an export into {ObjectKind: [ {CODE: value} ]}."""
    sections: dict[str, list[dict[str, str]]] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        kind = lines[i].split("\t")[0].strip()
        codes = [(_CODE_RE.match(c.strip()) or [None, c.strip()])[1] for c in lines[i + 1].split("\t")]
        i += 3  # kind line, code line, caption line
        rows = []
        while i < len(lines) and lines[i].strip():
            cells = lines[i].split("\t")
            rows.append({code: (cells[k].strip() if k < len(cells) else "") for k, code in enumerate(codes)})
            i += 1
        sections[kind] = rows
    return sections


# ------------------------------------------------------------------ live project (Configuration Studio COM)

# Grid column captions (English UI) -> our fields. Configuration Studio must run in English.
_COLS = {"Name": "name", "Data type": "type", "Connection": "connection", "Group": "group", "Address": "address",
         "Communication driver": "channel", "Channel unit": "unit", "Connection Parameters": "params"}


def _cs_app():
    import time
    import win32com.client as wc
    app = wc.Dispatch("ConfigStudio.Application")   # opens on the project open in WinCC Explorer
    if not app.Visible:
        app.Visible = True      # tree and grid objects only exist once the window does
        time.sleep(4)
    app.Editors.Item("Tag Management").Select()
    time.sleep(2)
    return app


def _children(node) -> list:
    try:
        kids = node.Childs
        return [kids.Item(i) for i in range(1, kids.Count + 1)]
    except Exception:
        return []


def _read_tab(app, node, tab_prefix: str) -> list[dict[str, str]]:
    """Select a tree node and one of its grid tabs; return rows keyed by column caption."""
    import time
    node.Select()
    time.sleep(1.5)
    grid = app.DataGrid
    tabs = grid.Tabs
    tab = next((tabs.Item(i) for i in range(1, tabs.Count + 1) if tabs.Item(i).Name.startswith(tab_prefix)), None)
    if tab is None:
        return []
    tab.Select()
    time.sleep(1.5)
    cols = grid.Columns
    names = [cols.Item(i).Name for i in range(1, cols.Count + 1)]
    values = grid.UsedRange.Value or ()
    return [{names[k]: ("" if v is None else str(v)) for k, v in enumerate(row) if k < len(names)}
            for row in values if row and row[0]]


def read_live() -> WinccTagDb:
    """Read connections, groups and tags of every S7 Protocol Suite unit (MPI, TCP/IP, ...) via COM.

    Read-only: only selects tree nodes and grid tabs. Shows the Configuration Studio window.
    """
    app = _cs_app()
    tree = app.NavigationTree
    roots = [tree.RootNodes.Item(i) for i in range(1, tree.RootNodes.Count + 1)]
    suite = next((n for r in roots for n in _children(r) if n.Name == "SIMATIC S7 Protocol Suite"), None)
    db = WinccTagDb()
    if suite is None:
        return db
    for unit in _children(suite):
        if not _children(unit):
            continue   # no connection on this unit
        for r in _read_tab(app, unit, "Connections"):
            db.connections.append(WinccConnection(r.get("Name", ""), r.get("Communication driver", ""),
                                                  r.get("Channel unit", ""), r.get("Connection Parameters", "")))
        for r in _read_tab(app, unit, "Groups"):
            db.groups[r.get("Name", "")] = r.get("Connection", "")
        for r in _read_tab(app, unit, "Tags"):
            db.tags.append(WinccTag(r.get("Name", ""), r.get("Data type", ""), r.get("Connection", ""),
                                    r.get("Group", ""), r.get("Address", "")))
    return db


def load_export(path: str | Path) -> WinccTagDb:
    s = parse_sections(_read_text(Path(path)))
    db = WinccTagDb()
    for r in s.get("DmConnection", []):
        db.connections.append(WinccConnection(r.get("NAME", ""), r.get("CHANNEL", ""),
                                              r.get("CHANNELUNIT", ""), r.get("PARAMS", "")))
    for r in s.get("DmGroup", []):
        db.groups[r.get("NAME", "")] = r.get("CONNECTION", "")
    for r in s.get("DmTag", []):
        db.tags.append(WinccTag(r.get("NAME", ""), r.get("TYPE", ""), r.get("CONNECTION", ""),
                                r.get("GROUP", ""), r.get("ADDRPARAMS", "")))
    return db
