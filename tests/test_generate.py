"""Generator planning (no WinCC needed).

    .venv\\Scripts\\python.exe -m unittest tests.test_generate -v   (PYTHONPATH=C:\\GUI-Control-MCP)
"""
import unittest
from pathlib import Path

from gui_mcp.generate import plan_screen, plan_tags, summarize
from gui_mcp.model import plc_from_json
from gui_mcp.tia_model import model_from_export
from gui_mcp.wincc_tags import WinccTag, WinccTagDb, load_export

FIX = Path(__file__).parent / "fixtures"
DB = plc_from_json(model_from_export(FIX / "tia_export_2026-12-06")[0]).block("DB_HMI")
OLD = load_export(FIX / "wincc_export_2026-12-05.txt")   # only P1 tags exist


def complete_tags() -> WinccTagDb:
    """The live project as read on 2026-12-06: every DB_HMI variable has a correct tag."""
    db = WinccTagDb(groups={"Pumps": "plc1", "Process": "plc1"})
    for p in ("P1", "P2", "P3"):
        for i, (n, w) in enumerate([("Start", 0), ("Stop", 1), ("Reset", 2), ("SimFault", 3), ("Running", 4), ("Fault", 5)]):
            db.tags.append(WinccTag(f"{p}_{n}", "Binary Tag", "plc1", "Pumps", f"DB1,D{2 * int(p[1]) - 2}.{w}"))
    db.tags += [WinccTag("Level", "Floating-point number 32-bit IEEE 754", "plc1", "Process", "DB1,DD6"),
                WinccTag("Valve_Cmd", "Binary Tag", "plc1", "Process", "DB1,D10.0"),
                WinccTag("Auto_Mode", "Binary Tag", "plc1", "Process", "DB1,D10.1"),
                WinccTag("Auto_Pumps", "Binary Tag", "plc1", "Process", "DB1,D10.2"),
                WinccTag("Auto_Valve", "Binary Tag", "plc1", "Process", "DB1,D10.3"),
                WinccTag("Step", "Signed 16-bit value", "plc1", "Process", "DB1,DBW12"),
                WinccTag("Alarm_Word", "Unsigned 16-bit value", "plc1", "Process", "DB1,DBW14")]
    return db


class Tags(unittest.TestCase):
    def test_nothing_to_create_when_complete(self):
        self.assertEqual(plan_tags(DB, complete_tags(), "plc1"), [])

    def test_missing_tags_follow_group_convention(self):
        ops = {o["name"]: o for o in plan_tags(DB, OLD, "plc1")}
        self.assertEqual(len(ops), 19)                       # 25 variables, 6 (P1) exist
        self.assertEqual((ops["P2_Start"]["group"], ops["P2_Start"]["address"]), ("Pumps", "DB1,D2.0"))
        self.assertEqual((ops["Level"]["group"], ops["Level"]["address"]), ("Process", "DB1,DD6"))
        self.assertEqual(ops["Step"]["type"], "Signed 16-bit value")


class Screen(unittest.TestCase):
    def setUp(self):
        self.plan = plan_screen(DB, complete_tags())
        self.by_name = {o["name"]: o for o in self.plan["objects"]}

    def test_blocks_and_counts(self):
        self.assertEqual(self.plan["screen"], "GEN_DB_HMI.pdl")
        frames = [o["name"] for o in self.plan["objects"] if o["name"].endswith("_frame")]
        self.assertEqual(frames, ["GEN_P1_frame", "GEN_P2_frame", "GEN_P3_frame", "GEN_Process_frame"])
        self.assertTrue(all(o["name"].startswith("GEN_") for o in self.plan["objects"]))

    def test_widgets_use_existing_tag_names(self):
        self.assertEqual(self.by_name["GEN_P2_Sim_Fault_lamp"]["bool_color"]["tag"], "P2_SimFault")
        self.assertEqual(self.by_name["GEN_valve_cmd_lamp"]["bool_color"]["tag"], "Valve_Cmd")
        self.assertIn('Tags("P3_Start").Write 1', self.by_name["GEN_P3_Start_btn"]["events"]["OnLButtonDown"])
        self.assertEqual(self.by_name["GEN_Level_bar"]["link"], {"prop": "Process", "tag": "Level"})
        self.assertEqual(self.by_name["GEN_P1_Fault_lamp"]["bool_color"]["on"], 220)   # red

    def test_no_overlap_between_frames(self):
        f = [o for o in self.plan["objects"] if o["name"].endswith("_frame")]
        for i, a in enumerate(f):
            for b in f[i + 1:]:
                overlap = a["left"] < b["left"] + b["width"] and b["left"] < a["left"] + a["width"] and \
                          a["top"] < b["top"] + b["height"] and b["top"] < a["top"] + a["height"]
                self.assertFalse(overlap, f"{a['name']} overlaps {b['name']}")

    def test_summary_lists_all_25_tags(self):
        line = summarize({"ops": [self.plan]})
        self.assertIn("linked tags (25)", line)


if __name__ == "__main__":
    unittest.main()
