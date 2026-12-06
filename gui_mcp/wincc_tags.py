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
