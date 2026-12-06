r"""Process-picture planning (no WinCC needed).

    .venv\Scripts\python.exe -m unittest tests.test_mimic -v   (PYTHONPATH=C:\GUI-Control-MCP)
"""
import re
import unittest

from gui_mcp.generate import LIB, load_mimic, plan_mimic, summarize
from gui_mcp.wincc_tags import WinccTag
from tests.test_generate import DB, complete_tags


def tags():
    db = complete_tags()
    db.tags.append(WinccTag("Valve_Out", "Binary Tag", "plc1", "Process", "Q0.3"))
    return db


def used_tags(objs):
    used = set()
    for o in objs:
        for k in ("link", "bool_color", "bit_color"):
            if o.get(k):
                used.add(o[k]["tag"])
        if o.get("analog_color"):
            used |= set(re.findall(r"'([^']+)'", o["analog_color"]["expr"]))
        for code in (o.get("events") or {}).values():
            used |= set(re.findall(r'Tags\((?:p & )?"([^"]+)"\)', code))
    return used


class Mimic(unittest.TestCase):
    def setUp(self):
        self.main, self.pump, self.valve = plan_mimic(DB, tags(), load_mimic("tank_filler"))
        self.by = {o["name"]: o for o in self.main["objects"]}

    def test_three_generated_screens_unique_names(self):
        self.assertEqual([s["screen"] for s in (self.main, self.pump, self.valve)],
                         ["GEN_TankFiller.pdl", "GEN_Pump_Popup.pdl", "GEN_Valve_Popup.pdl"])
        for s in (self.main, self.pump, self.valve):
            names = [o["name"] for o in s["objects"]]
            self.assertEqual(len(names), len(set(names)), s["screen"])

    def test_library_symbols_for_equipment(self):
        libs = [o for o in self.main["objects"] if o["type"] == "LIB"]
        self.assertEqual(sorted(o["lib_path"] for o in libs),
                         sorted([LIB["pump"]] * 3 + [LIB["tank"], LIB["mixer"], LIB["valve"]]))

    def test_popup_tags_are_relative_and_resolve_for_every_pump(self):
        known = {t.name for t in tags().tags}
        rel = used_tags(self.pump["objects"])
        self.assertEqual(rel, {"Start", "Stop", "Reset", "SimFault", "Running", "Fault"})
        self.assertEqual(self.pump["prefixes"], ["P1_", "P2_", "P3_"])
        for pfx in self.pump["prefixes"]:
            self.assertLessEqual({pfx + r for r in rel}, known)

    def test_all_tags_shown_somewhere(self):
        known = {t.name for t in tags().tags}
        used = used_tags(self.main["objects"]) | used_tags(self.valve["objects"])
        used |= {p + r for p in self.pump["prefixes"] for r in used_tags(self.pump["objects"])}
        self.assertLessEqual(used, known, used - known)
        self.assertEqual(used, known)

    def test_hotspots_open_the_popup_with_prefix(self):
        code = self.by["GEN_TF_P2_hot"]["events"]["OnClick"]
        self.assertIn('pw.TagPrefix = "P2_"', code)
        self.assertIn('GEN_Pump_Popup.pdl', code)
        self.assertIn('pw.TagPrefix = ""', self.by["GEN_TF_valve_hot"]["events"]["OnClick"])
        self.assertEqual(self.main["objects"][-1]["name"], "GEN_TF_popup")      # on top

    def test_state_colours(self):
        self.assertEqual(self.by["GEN_TF_tank_level"]["link"], {"prop": "FillingIndex", "tag": "Level"})
        self.assertIn("'P2_Fault'*2+'P2_Running'", self.by["GEN_TF_P2_sym"]["analog_color"]["expr"])
        self.assertEqual(self.by["GEN_TF_alarm_3_t"]["bit_color"]["bit"], 3)

    def test_inside_screen(self):
        for s in (self.main, self.pump, self.valve):
            for o in s["objects"]:
                if o["name"] == "GEN_TF_mixer":
                    continue
                self.assertGreaterEqual(o["left"], 0, o["name"])
                self.assertGreaterEqual(o["top"], 0, o["name"])
                self.assertLessEqual(o["left"] + o["width"], s["width"], o["name"])
                self.assertLessEqual(o["top"] + o["height"], s["height"], o["name"])

    def test_summary(self):
        self.assertIn("GEN_Pump_Popup.pdl", summarize({"ops": [self.main, self.pump, self.valve]}))


if __name__ == "__main__":
    unittest.main()
