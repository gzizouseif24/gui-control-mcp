"""Offsets, WinCC mapping, export parsing and audit, without TIA or WinCC running.

    .venv\\Scripts\\python.exe -m unittest tests.test_model -v   (from C:\\GUI-Control-MCP)

DB_HMI below is the block as the TIA V18 editor showed it on 2026-12-05 (standard access).
UDT_pump's members are the real ones from the Openness export (tests/fixtures/tia_export_2026-12-06),
which RealExport also loads end to end.
"""
import unittest
from pathlib import Path

from gui_mcp.audit import compare, to_markdown
from gui_mcp.tia_model import model_from_export
from gui_mcp.model import Member, layout, leaves, parse_wincc_address, plc_from_json, wincc_address
from gui_mcp.wincc_tags import load_export

FIXTURE = Path(__file__).parent / "fixtures" / "wincc_export_2026-12-05.txt"
TIA_FIXTURE = Path(__file__).parent / "fixtures" / "tia_export_2026-12-06"
UDT_PUMP = [{"name": n, "datatype": "Bool"} for n in ("Start", "Stop", "Reset", "Sim_Fault", "Running", "Fault")]
DB_HMI = {"name": "DB_HMI", "kind": "GlobalDB", "number": 1, "optimized": False, "members": [
    {"name": "P1", "datatype": '"UDT_pump"'}, {"name": "P2", "datatype": '"UDT_pump"'},
    {"name": "P3", "datatype": '"UDT_pump"'}, {"name": "Level", "datatype": "Real"},
    {"name": "valve_cmd", "datatype": "Bool"}, {"name": "Auto_Mode", "datatype": "Bool"},
    {"name": "Auto_Pumps", "datatype": "Bool"}, {"name": "Auto_Valve", "datatype": "Bool"},
    {"name": "Step", "datatype": "Int"}, {"name": "Alarm_Word", "datatype": "Word"}]}
MODEL = {"name": "EDS-S7-1200", "udts": [{"name": "UDT_pump", "members": UDT_PUMP}], "blocks": [DB_HMI]}


class Offsets(unittest.TestCase):
    def test_db_hmi_matches_tia_editor(self):
        db = plc_from_json(MODEL).block("DB_HMI")
        got = {m.name: m.offset_text() for m in db.members}
        self.assertEqual(got, {"P1": "0.0", "P2": "2.0", "P3": "4.0", "Level": "6.0", "valve_cmd": "10.0",
                               "Auto_Mode": "10.1", "Auto_Pumps": "10.2", "Auto_Valve": "10.3",
                               "Step": "12.0", "Alarm_Word": "14.0"})
        self.assertEqual(dict((p, m.offset_text()) for p, m in leaves(db.members))["P2.Running"], "2.4")

    def test_alignment_rules(self):
        ms = [Member("a", "Bool"), Member("b", "Byte"), Member("c", "Bool"), Member("d", "Int"),
              Member("e", "Byte"), Member("f", "Array[0..2] of Bool"), Member("g", "String[10]"),
              Member("h", "Struct", [Member("x", "Bool")]), Member("i", "Real")]
        size = layout(ms)
        self.assertEqual([m.offset_text() for m in ms],
                         ["0.0", "1.0", "2.0", "4.0", "6.0", "8.0", "10.0", "22.0", "24.0"])
        self.assertEqual(size, 28)


class WinccMapping(unittest.TestCase):
    def test_addresses(self):
        db = plc_from_json(MODEL).block("DB_HMI")
        a = {p: wincc_address(1, m) for p, m in leaves(db.members)}
        self.assertEqual(a["P1.Fault"], "DB1,D0.5")      # same form as the WinCC export
        self.assertEqual(a["Level"], "DB1,DD6")
        self.assertEqual(a["Step"], "DB1,DBW12")

    def test_parse_address(self):
        self.assertEqual(parse_wincc_address("DB1,D0.5"), (1, 0, 5, 1))
        self.assertEqual(parse_wincc_address("DB1,DD6"), (1, 6, None, 32))
        self.assertEqual(parse_wincc_address("DB2,DBW4"), (2, 4, None, 16))
        self.assertIsNone(parse_wincc_address("MW10"))


class ExportParser(unittest.TestCase):
    def test_fixture(self):
        db = load_export(FIXTURE)
        self.assertEqual([c.name for c in db.connections], ["plc1"])
        self.assertEqual(db.connections[0].s7_params(), {"ip": "192.168.0.1", "rack": 0, "slot": 1, "resource": "02"})
        self.assertEqual(db.groups, {"Pumps": "plc1"})
        self.assertEqual(len(db.tags), 6)
        self.assertEqual({t.name: t.address for t in db.tags}["P1_Fault"], "DB1,D0.5")


class Audit(unittest.TestCase):
    def test_against_export(self):
        rows = compare(plc_from_json(MODEL), load_export(FIXTURE))
        by_var = {r.plc_var: r for r in rows}
        self.assertEqual(by_var["DB_HMI.P1.Start"].match, "yes")
        self.assertEqual(by_var["DB_HMI.P1.Fault"].wincc_tag, "P1_Fault")
        self.assertEqual(by_var["DB_HMI.P2.Start"].match, "missing")
        self.assertEqual(by_var["DB_HMI.Level"].match, "missing")
        self.assertIn("| DB_HMI.P1.Start | 0.0 | P1_Start | DB1,D0.0 | yes |", to_markdown(rows))


class RealExport(unittest.TestCase):
    def test_openness_export(self):
        raw = model_from_export(TIA_FIXTURE)
        self.assertEqual(raw[0]["addresses"], ["192.168.0.1"])
        plc = plc_from_json(raw[0])
        kinds = sorted(f"{b.kind}{b.number}" for b in plc.blocks)
        self.assertEqual(kinds, ["DB1", "DB2", "DB3", "DB4", "DB5", "FB1", "FB2", "FC1", "FC2", "FC3", "OB1", "OB30"])
        db = plc.block("DB_HMI")
        self.assertFalse(db.optimized)
        self.assertTrue(all(b.optimized for b in plc.blocks if b.name != "DB_HMI"))
        got = {p: m.offset_text() for p, m in leaves(db.members)}
        self.assertEqual(len(got), 25)
        self.assertEqual((got["P3.Sim_Fault"], got["Level"], got["Alarm_Word"]), ("4.3", "6.0", "14.0"))


if __name__ == "__main__":
    unittest.main()
