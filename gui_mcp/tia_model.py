"""Run tia_reader/TiaReader.exe and turn its output (index.json + SimaticML XML) into model.Plc.

SimaticML is parsed by local element names, ignoring namespaces (their version changes
between TIA releases). Interface layout in an export:
    Interface/Sections/Section[@Name]/Member[@Name,@Datatype]
        Member/Member ...                 (Struct)
        Member/Sections/Section/Member    (UDT-typed member, expanded inline by TIA)
        Member/StartValue, Member/Comment/MultiLanguageText
"""
from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from .actionlog import ROOT
from .model import Plc, plc_from_json

READER = ROOT / "tia_reader" / "bin" / "TiaReader.exe"
# Sections stored in a DB, in memory order (instance DBs carry their FB's parameters).
DB_SECTIONS = ("Input", "Output", "InOut", "Static", "None")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el, name: str):
    return [c for c in el if _local(c.tag) == name]


def _member(el) -> dict:
    d = {"name": el.get("Name"), "datatype": (el.get("Datatype") or "").strip('"')}
    for c in el:
        n = _local(c.tag)
        if n == "StartValue" and c.text:
            d["start_value"] = c.text
        elif n == "Comment":
            texts = [t.text for t in c.iter() if _local(t.tag) == "MultiLanguageText" and t.text]
            if texts:
                d["comment"] = texts[0]
    kids = [_member(c) for c in _children(el, "Member")]
    for secs in _children(el, "Sections"):            # UDT-typed member expanded inline
        for sec in _children(secs, "Section"):
            kids += [_member(c) for c in _children(sec, "Member")]
    if kids:
        d["members"] = kids
    return d


def parse_interface(xml_path: str | Path) -> list[dict]:
    root = ET.parse(xml_path).getroot()
    by_section: dict[str, list[dict]] = {}
    for iface in (e for e in root.iter() if _local(e.tag) == "Interface"):
        for secs in _children(iface, "Sections"):
            for sec in _children(secs, "Section"):
                by_section.setdefault(sec.get("Name"), []).extend(_member(m) for m in _children(sec, "Member"))
        break  # the block's own interface only
    return [m for s in DB_SECTIONS for m in by_section.get(s, [])]


def model_from_export(out_dir: str | Path) -> list[dict]:
    """index.json + XML -> list of PLC dicts in the shape model.plc_from_json expects."""
    out_dir = Path(out_dir)
    index = json.loads((out_dir / "index.json").read_text(encoding="utf-8-sig"))

    def xml_of(entry: dict) -> Path | None:
        # Paths in index.json are absolute; fall back to xml/<file> so a copied export still loads.
        if not entry.get("xml"):
            return None
        p = Path(entry["xml"])
        return p if p.exists() else out_dir / "xml" / p.name

    plcs = []
    for p in index["plcs"]:
        udts = [{"name": u["name"], "members": parse_interface(xml_of(u)) if xml_of(u) else [],
                 "export_error": u.get("export_error")} for u in p.get("udts", [])]
        blocks = []
        for b in p.get("blocks", []):
            b = dict(b)
            if xml_of(b):
                b["members"] = parse_interface(xml_of(b))
            blocks.append(b)
        plcs.append({"name": p["name"], "device": p.get("device"), "addresses": p.get("addresses", []),
                     "blocks": blocks, "udts": udts})
    return plcs


def read_project(project: str | Path, out_dir: str | Path, timeout: int = 600) -> tuple[list[Plc], list[dict]]:
    """Run TiaReader on a project (read-only) and return (Plc models, raw dicts)."""
    if not READER.exists():
        raise FileNotFoundError(f"{READER} missing: run tia_reader\\build.ps1")
    proc = subprocess.run([str(READER), str(project), str(out_dir)], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"TiaReader failed ({proc.returncode}): {proc.stderr.strip()[-2000:]}")
    raw = model_from_export(out_dir)
    return [plc_from_json(p) for p in raw], raw
