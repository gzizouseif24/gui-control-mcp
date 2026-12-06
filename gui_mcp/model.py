"""Plant data model shared by the TIA reader, the WinCC side and the audit.

- Member trees for DBs and UDTs (as exported by tia_reader/TiaReader.exe).
- S7 *standard access* (non-optimized) layout: absolute offsets per member.
- WinCC Classic S7 Protocol Suite mapping: tag data type and address string.

Standard-access layout rules (S7-300/400 and S7-1200/1500 'standard' blocks):
  * Bool: next free bit; consecutive Bools share bytes.
  * 1-byte types (Byte, Char, SInt, USInt): next whole byte.
  * Everything else (16/32/64-bit, String, Struct, UDT, Array): next EVEN byte.
  * Struct / UDT / Array: size rounded up to an even number of bytes.
  * String[n]: n + 2 bytes (max length + actual length), even-aligned.
Optimized blocks have no fixed offsets: layout is not computed for them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BYTE_SIZES = {
    "byte": 1, "char": 1, "sint": 1, "usint": 1,
    "word": 2, "int": 2, "uint": 2, "wchar": 2, "date": 2, "s5time": 2,
    "dword": 4, "dint": 4, "udint": 4, "real": 4, "time": 4, "time_of_day": 4, "tod": 4,
    "lword": 8, "lint": 8, "ulint": 8, "lreal": 8, "ltime": 8, "date_and_time": 8, "dt": 8,
    "dtl": 12,
}
_ARRAY_RE = re.compile(r"^array\s*\[\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*\]\s*of\s+(.+)$", re.I)
_STRING_RE = re.compile(r"^(w?string)(?:\s*\[\s*(\d+)\s*\])?$", re.I)


@dataclass
class Member:
    name: str
    datatype: str                      # as TIA shows it, quotes stripped: Bool, Real, UDT_pump, Array[0..3] of Int
    members: list["Member"] = field(default_factory=list)   # Struct / UDT contents (already expanded)
    start_value: str | None = None
    comment: str | None = None
    offset: tuple[int, int] | None = None   # (byte, bit) after layout(); bit is 0 unless Bool
    size_bits: int = 0                       # after layout()

    @property
    def is_bool(self) -> bool:
        return self.datatype.lower() == "bool"

    @property
    def is_struct(self) -> bool:
        return bool(self.members)

    def offset_text(self) -> str:
        return "" if self.offset is None else f"{self.offset[0]}.{self.offset[1]}"


@dataclass
class Block:
    name: str
    kind: str          # OB / FB / FC / DB (GlobalDB, InstanceDB -> DB) / UDT
    number: int | None
    optimized: bool | None = None   # None = unknown
    language: str | None = None
    members: list[Member] = field(default_factory=list)


@dataclass
class Plc:
    name: str
    blocks: list[Block] = field(default_factory=list)

    def block(self, name: str) -> Block | None:
        return next((b for b in self.blocks if b.name == name), None)


# ------------------------------------------------------------------ layout

class _Cursor:
    def __init__(self) -> None:
        self.bit = 0   # absolute bit position

    def align_byte(self) -> None:
        self.bit = (self.bit + 7) // 8 * 8

    def align_even(self) -> None:
        self.align_byte()
        if (self.bit // 8) % 2:
            self.bit += 8


def _scalar_bytes(datatype: str) -> int | None:
    t = datatype.lower().strip()
    if t in BYTE_SIZES:
        return BYTE_SIZES[t]
    m = _STRING_RE.match(t)
    if m:
        n = int(m.group(2) or 254)
        return (n + 2) if m.group(1) == "string" else (2 * n + 4)
    return None


def _place(m: Member, cur: _Cursor) -> None:
    t = m.datatype.strip()
    arr = _ARRAY_RE.match(t)
    if m.is_bool:
        m.offset = (cur.bit // 8, cur.bit % 8)
        m.size_bits = 1
        cur.bit += 1
    elif m.is_struct:
        cur.align_even()
        start = cur.bit
        m.offset = (start // 8, 0)
        for child in m.members:
            _place(child, cur)
        cur.align_even()
        m.size_bits = cur.bit - start
    elif arr:
        lo, hi, elem = int(arr.group(1)), int(arr.group(2)), arr.group(3).strip()
        count = hi - lo + 1
        cur.align_even()
        start = cur.bit
        m.offset = (start // 8, 0)
        if elem.lower() == "bool":
            cur.bit += count
        else:
            size = _scalar_bytes(elem)
            if size is None:
                raise ValueError(f"Cannot lay out array of {elem!r} in {m.name!r} (expand UDT arrays first)")
            if size > 1 and size % 2:
                size += 1
            cur.bit += count * size * 8
        cur.align_even()
        m.size_bits = cur.bit - start
    else:
        size = _scalar_bytes(t)
        if size is None:
            raise ValueError(f"Unknown data type {t!r} for {m.name!r} (UDT not expanded?)")
        cur.align_byte() if size == 1 else cur.align_even()
        m.offset = (cur.bit // 8, 0)
        m.size_bits = size * 8
        cur.bit += size * 8


def layout(members: list[Member]) -> int:
    """Assign standard-access offsets in place. Returns the block size in bytes."""
    cur = _Cursor()
    for m in members:
        _place(m, cur)
    cur.align_even()
    return cur.bit // 8


def leaves(members: list[Member], prefix: str = ""):
    """Yield (dotted path, member) for every non-struct member, depth first."""
    for m in members:
        path = f"{prefix}{m.name}"
        if m.is_struct:
            yield from leaves(m.members, path + ".")
        else:
            yield path, m


# ------------------------------------------------------------------ WinCC mapping

WINCC_TYPES = {  # TIA type -> WinCC Classic tag type (as Configuration Studio names it)
    "bool": "Binary Tag",
    "byte": "Unsigned 8-bit value", "usint": "Unsigned 8-bit value", "sint": "Signed 8-bit value",
    "char": "Text tag 8-bit character set",
    "word": "Unsigned 16-bit value", "uint": "Unsigned 16-bit value", "int": "Signed 16-bit value",
    "dword": "Unsigned 32-bit value", "udint": "Unsigned 32-bit value", "dint": "Signed 32-bit value",
    "real": "Floating-point number 32-bit IEEE 754", "lreal": "Floating-point number 64-bit IEEE 754",
}

# Address syntax of the S7 Protocol Suite, as WinCC 7.4 stores it. Verified on the live project
# (spike S2, 2026-12-06): Bool "DB1,D10.1", Int/Word "DB1,DBW12", Real "DB1,DD6".
# Byte form "DBB" is not yet seen in a real project.
ADDRESS_FORMATS = {"bit": "DB{db},D{byte}.{bit}", 1: "DB{db},DBB{byte}", 2: "DB{db},DBW{byte}", 4: "DB{db},DD{byte}"}


def wincc_type(datatype: str) -> str | None:
    return WINCC_TYPES.get(datatype.lower().strip())


def wincc_address(db: int, m: Member) -> str | None:
    if m.offset is None:
        return None
    byte, bit = m.offset
    if m.is_bool:
        return ADDRESS_FORMATS["bit"].format(db=db, byte=byte, bit=bit)
    fmt = ADDRESS_FORMATS.get(m.size_bits // 8)
    return fmt.format(db=db, byte=byte) if fmt else None


_ADDR_RE = re.compile(r"^DB(\d+)\s*,\s*D(BB|BW|BD|B|W|D|BX|X)?\s*(\d+)(?:\.(\d))?$", re.I)
_SIZE_CODES = {"b": 1, "bb": 1, "w": 2, "bw": 2, "d": 4, "bd": 4}


def parse_wincc_address(addr: str) -> tuple[int, int, int | None, int] | None:
    """'DB1,D0.5' -> (1, 0, 5, 1 bit); 'DB1,DW12' -> (1, 12, None, 16 bits). None if not a DB address."""
    m = _ADDR_RE.match((addr or "").strip())
    if not m:
        return None
    db, code, byte, bit = int(m.group(1)), (m.group(2) or "").lower(), int(m.group(3)), m.group(4)
    if bit is not None:
        return db, byte, int(bit), 1
    size = _SIZE_CODES.get(code)
    return (db, byte, None, size * 8) if size else None


# ------------------------------------------------------------------ JSON (TiaReader output)

def member_from_json(d: dict, udts: dict[str, list[dict]] | None = None) -> Member:
    """Build a Member; a member whose type is a known UDT gets the UDT's members expanded."""
    dtype = (d.get("datatype") or "").strip().strip('"')
    kids = [member_from_json(c, udts) for c in d.get("members") or []]
    if not kids and udts and dtype in udts:
        kids = [member_from_json(c, udts) for c in udts[dtype]]
    return Member(name=d["name"], datatype=dtype, members=kids,
                  start_value=d.get("start_value"), comment=d.get("comment"))


def plc_from_json(d: dict) -> Plc:
    udts = {u["name"]: u.get("members") or [] for u in d.get("udts", [])}
    plc = Plc(name=d.get("name", "?"))
    for b in d.get("blocks", []):
        kind = b.get("kind", "?")
        block = Block(name=b["name"], kind="DB" if kind.endswith("DB") else kind, number=b.get("number"),
                      optimized=b.get("optimized"), language=b.get("language"),
                      members=[member_from_json(m, udts) for m in b.get("members") or []])
        if block.kind == "DB" and block.optimized is False and block.members:
            layout(block.members)
        plc.blocks.append(block)
    return plc
