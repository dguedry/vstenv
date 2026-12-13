"""Every tab has a search box: Plugins and Programs filter their lists; Install,
Health and Progress filter their rows through GroupSearch (user, 2026-12-13)."""
import unittest
from pathlib import Path


class GuiSearchTest(unittest.TestCase):
    SRC = Path("vstenv/gui.py").read_text()

    def test_every_tab_has_a_search(self):
        for needle in ("self.plugins_search", "self.programs_search", "self.install_search = search = GroupSearch(",
                       "self.health_search = search = GroupSearch(", 'self.search = GroupSearch("Search the steps")'):
            self.assertIn(needle, self.SRC)

    def test_every_health_group_is_searched(self):
        a = self.SRC.index("    def build_health(self):"); b = self.SRC.index("\n    def ", a + 10)
        body = self.SRC[a:b]
        self.assertNotIn("page.add(g)", body, "a Health group added without search.watch")

    def test_menu_actions_are_found_too(self):
        self.assertIn("r.vstenv_keywords = ", self.SRC)
        self.assertIn('getattr(row, "vstenv_keywords", "")', self.SRC)


if __name__ == "__main__":
    unittest.main()
