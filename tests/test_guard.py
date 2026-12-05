"""Guard rules: python -m unittest tests.test_guard  (no GUI needed)."""
import unittest

from gui_mcp.guard import check_combo, check_texts, normalize_combo


class GuardTexts(unittest.TestCase):
    def blocked(self, text, category):
        v = check_texts([text])
        self.assertFalse(v.allowed, f"{text!r} should be blocked")
        self.assertEqual(v.category, category, text)

    def allowed(self, text):
        v = check_texts([text])
        self.assertTrue(v.allowed, f"{text!r} wrongly blocked by {v.matched!r}")

    def test_plc_write(self):
        for t in ["Download to device", "Load to device", "Extended download to device", "Load preview",
                  "Charger dans l'appareil", "Aperçu du chargement", "Laden in Gerät", "Upload from device",
                  "Go online", "Connecter en ligne", "Start CPU", "Stop CPU", "Memory reset",
                  "Activate", "Activer", "Aktivieren", "Firmware update"]:
            self.blocked(t, "plc_write")

    def test_destructive(self):
        for t in ["Delete", "Supprimer", "Löschen", "Cut", "Overwrite"]:
            self.blocked(t, "destructive")

    def test_close(self):
        for t in ["Close", "Fermer", "Schließen", "Exit", "Quitter"]:
            self.blocked(t, "close")

    def test_harmless(self):
        for t in ["Tag Management", "Graphics Designer", "Gestion des variables", "Project tree",
                  "Program blocks", "Save project", "Enregistrer", "Compile", "Properties", "OK", "Cancel",
                  "Go offline", "WinCC Explorer - C:\\Copies\\first\\first.MCP"]:
            self.allowed(t)

    def test_parent_or_window_title_blocks(self):
        v = check_texts(["OK", "Load preview"])  # OK button inside the download dialog
        self.assertFalse(v.allowed)


class GuardKeys(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_combo("Shift+Ctrl+S"), "ctrl+shift+s")
        self.assertEqual(normalize_combo("DEL"), "delete")

    def test_blocked(self):
        for k, cat in [("ctrl+l", "plc_write"), ("Ctrl+K", "plc_write"), ("del", "destructive"),
                       ("shift+delete", "destructive"), ("alt+F4", "close")]:
            v = check_combo(k)
            self.assertFalse(v.allowed, k)
            self.assertEqual(v.category, cat, k)

    def test_allowed(self):
        for k in ["ctrl+s", "f2", "enter", "tab", "alt+down", "ctrl+shift+s"]:
            self.assertTrue(check_combo(k).allowed, k)


if __name__ == "__main__":
    unittest.main()
