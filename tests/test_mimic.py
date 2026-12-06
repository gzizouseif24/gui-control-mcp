r"""Process-picture planning (no WinCC needed).

    .venv\Scripts\python.exe -m unittest tests.test_mimic -v   (PYTHONPATH=C:\GUI-Control-MCP)
"""
import re
import unittest

from gui_mcp.generate import load_mimic, plan_mimic, summarize
from gui_mcp.wincc_tags import WinccTag
from tests.test_generate import DB, complete_tags


def tags():
    db = complete_tags()
    db.tags.append(WinccTag("Valve_Out", "Binary Tag", "plc1", "Process", "Q0.3"))
    return db


class Mimic(unittest.TestCase):
    def setUp(self):
        self.op = plan_mimic(DB, tags(), load_mimic("tank_filler"))
        self.objs = self.op["objects"]

    def test_screen_is_generated_and_unique_names(self):
        self.assertTrue(self.op["screen"].startswith("GEN_"))
        names = [o["name"] for o in self.objs]
        self.assertEqual(len(names), len(set(names)))

    def test_every_binding_is_an_existing_wincc_tag(self):
        known = {t.name for t in tags().tags}
        used = set()
        for o in self.objs:
            for k in ("link", "bool_color", "bit_color"):
                if o.get(k):
                    used.add(o[k]["tag"])
            if o.get("analog_color"):
                used |= set(re.findall(r"'([^']+)'", o["analog_color"]["expr"]))
            for code in (o.get("events") or {}).values():
                used |= set(re.findall(r'Tags\("([^"]+)"\)', code))
        self.assertLessEqual(used, known, used - known)
        # every DB_HMI tag plus Valve_Out is shown somewhere
        self.assertEqual(used, known)

    def test_process_elements(self):
        by = {o["name"]: o for o in self.objs}
        self.assertEqual(by["GEN_TF_tank_fill"]["link"], {"prop": "FillingIndex", "tag": "Level"})
        self.assertIn("'P2_Fault'*2+'P2_Running'", by["GEN_TF_P2_body"]["analog_color"]["expr"])
        self.assertEqual(by["GEN_TF_alarm_3"]["bit_color"]["bit"], 3)
        self.assertEqual(by["GEN_TF_valve_body"]["bool_color"]["tag"], "Valve_Out")
        self.assertTrue(by["GEN_TF_P1_sim_btn"]["events"]["OnClick"].count("P1_SimFault"))

    def test_inside_screen(self):
        for o in self.objs:
            self.assertGreaterEqual(o["left"], 0, o["name"])
            self.assertLessEqual(o["left"] + o["width"], self.op["width"], o["name"])
            self.assertLessEqual(o["top"] + o["height"], self.op["height"], o["name"])

    def test_summary(self):
        self.assertIn("GEN_TankFiller.pdl", summarize({"ops": [self.op]}))


if __name__ == "__main__":
    unittest.main()
