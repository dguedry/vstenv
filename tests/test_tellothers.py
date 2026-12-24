"""Tell others…: the prepared text and the sites' "new post" links (vstenv/tellothers.py)."""
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from vstenv import checkin, compat, tellothers


class TellOthers(unittest.TestCase):
    def setUp(self):
        m = mock.patch.object(checkin, "distro_name", lambda: "Fedora Linux 43"); m.start(); self.addCleanup(m.stop)

    def test_text(self):
        t = tellothers.text("Kontakt 8")
        self.assertTrue(t.startswith("Kontakt 8 works on my Linux computer (Fedora Linux 43)")); self.assertIn(tellothers.HOME, t); self.assertIn(tellothers.WORKS, t)
        self.assertNotIn("None", tellothers.text())
        with mock.patch.object(checkin, "distro_name", lambda: "Linux"): self.assertNotIn("(", tellothers.text("A"))

    def test_the_text_survives_the_link(self):
        msg = "Bass & Drums #1 + 100% \u201cgood\u201d\n\nsecond line"
        for site in ("bluesky", "x"):
            self.assertEqual(parse_qs(urlsplit(tellothers.url(site, msg)).query)["text"], [msg])
        self.assertEqual(parse_qs(urlsplit(tellothers.url("mastodon", msg)).fragment)["text"], [msg])
        q = parse_qs(urlsplit(tellothers.url("reddit", msg)).query)
        self.assertEqual((q["title"], q["text"]), ([msg.split("\n")[0]], ["second line"]))

    def test_every_site_has_a_link(self):
        for site, _label in tellothers.SITES: self.assertTrue(tellothers.url(site, "a").startswith("https://"))

    def test_too_long(self):
        self.assertEqual(tellothers.too_long(tellothers.text("Kontakt 8")), "")
        self.assertIn("X", tellothers.too_long("a" * 290)); self.assertNotIn("Bluesky", tellothers.too_long("a" * 290))
        self.assertIn("Bluesky", tellothers.too_long("a" * 301))

    def test_offered_only_after_a_good_answer(self):
        for verdict, stars, want in ((None, 0, False), ("works", 0, True), ("broken", 5, False), (None, 4, True), (None, 3, False)):
            with mock.patch.object(compat, "my_vote", lambda *_: {"verdict": verdict} if verdict else None), \
                 mock.patch.object(compat, "my_rating", lambda *_: stars):
                self.assertEqual(tellothers.worth_telling("VST3", "A"), want, (verdict, stars))


if __name__ == "__main__":
    unittest.main()
