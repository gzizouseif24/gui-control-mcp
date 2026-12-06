"""Compare the PLC (TIA model) with the HMI (WinCC tags): the commissioning audit table.

Each PLC variable (leaf member of a standard-access DB) is matched to a WinCC tag
first by absolute address, then by normalized name (P1.Start <-> P1_Start):
  yes      same address, compatible type
  no       found, but address or type differs (detail says which)
  missing  no WinCC tag for this PLC variable
WinCC tags on a DB address that is no PLC variable are reported as 'pointing to nothing'.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .model import Plc, leaves, parse_wincc_address, wincc_address, wincc_type
from .wincc_tags import WinccTagDb


@dataclass
class AuditRow:
    plc_var: str
    plc_offset: str
    wincc_tag: str = ""
    wincc_address: str = ""
    match: str = "missing"   # yes / no / missing / orphan
    detail: str = ""


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def compare(plc: Plc, tags: WinccTagDb, db_names: list[str] | None = None) -> list[AuditRow]:
    rows: list[AuditRow] = []
    by_addr: dict[tuple, list] = {}
    for t in tags.tags:
        a = parse_wincc_address(t.address)
        if a:
            by_addr.setdefault(a[:3], []).append((t, a))
    by_name = {_norm(t.name): t for t in tags.tags}
    used: set[str] = set()
    plc_addrs: set[tuple] = set()

    for block in plc.blocks:
        if block.kind != "DB" or (db_names and block.name not in db_names):
            continue
        if block.optimized:
            rows.append(AuditRow(block.name, "", match="no",
                                 detail="optimized access: no absolute addresses, WinCC S7 Protocol Suite cannot reach it"))
            continue
        for path, m in leaves(block.members):
            var = f"{block.name}.{path}"
            byte, bit = m.offset or (None, None)
            key = (block.number, byte, bit if m.is_bool else None)
            plc_addrs.add(key)
            expect_addr = wincc_address(block.number, m) or ""
            expect_type = wincc_type(m.datatype)
            row = AuditRow(var, m.offset_text())
            hit = next(iter(by_addr.get(key, [])), None)
            named = by_name.get(_norm(path)) or by_name.get(_norm(f"{block.name}_{path}"))
            if hit:
                t, a = hit
                row.wincc_tag, row.wincc_address = t.name, t.address
                problems = []
                if a[3] != m.size_bits:
                    problems.append(f"size {a[3]} bits in WinCC vs {m.size_bits} in PLC")
                if expect_type and t.type and t.type != expect_type:
                    problems.append(f"type {t.type!r}, expected {expect_type!r}")
                row.match, row.detail = ("no", "; ".join(problems)) if problems else ("yes", "")
                used.add(t.name)
            elif named:
                row.wincc_tag, row.wincc_address = named.name, named.address
                row.match = "no"
                row.detail = f"name matches but address differs: PLC {expect_addr or m.offset_text()}"
                used.add(named.name)
            else:
                row.detail = f"no WinCC tag; would be {expect_addr} ({expect_type})" if expect_addr else "no WinCC tag"
            rows.append(row)

    for t in tags.tags:
        if t.name in used:
            continue
        a = parse_wincc_address(t.address)
        if a and a[:3] not in plc_addrs:
            rows.append(AuditRow("", "", t.name, t.address, "orphan", "WinCC tag points to no PLC variable"))
        elif not a and t.address:
            rows.append(AuditRow("", "", t.name, t.address, "unchecked",
                                 "address outside the audited DBs (I/O, marker or other DB): not compared"))
    return rows


def to_markdown(rows: list[AuditRow]) -> str:
    out = ["| PLC variable | PLC offset | WinCC tag | WinCC address | match? | detail |",
           "|---|---|---|---|---|---|"]
    out += [f"| {r.plc_var} | {r.plc_offset} | {r.wincc_tag} | {r.wincc_address} | {r.match} | {r.detail} |"
            for r in rows]
    return "\n".join(out)
