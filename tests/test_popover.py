"""GTK 4.22 closes a drop-down that fits neither above nor below its button: all of them must scroll."""
import re
import unittest
from pathlib import Path

GUI = (Path(__file__).resolve().parent.parent / "vstenv" / "gui.py").read_text()


class Popovers(unittest.TestCase):
    def test_every_drop_down_is_made_by_the_helper(self):
        self.assertEqual(len(re.findall(r"Gtk\.Popover\(", GUI)), 1)

    def test_the_helper_scrolls(self):
        body = GUI.split("def _popover(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("Gtk.ScrolledWindow(child=content", body)
        self.assertIn("propagate_natural_height=True", body)


if __name__ == "__main__":
    unittest.main()
