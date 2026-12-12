import tempfile
import unittest
from pathlib import Path

from vstenv import __version__, changelog

SAMPLE = """<?xml version="1.0"?>
<component><releases>
  <release version="1.2" date="2026-12-12"><description><p>Two   spaces  <em>and</em> markup</p>
    <ul><li>One item</li><li>Another</li></ul></description></release>
  <release version="1.1" date="2026-12-11"/>
  <release date="2026-12-10"><description><p>no version: skipped</p></description></release>
</releases></component>"""


class ChangelogTest(unittest.TestCase):
    def test_paragraphs_and_items_newest_first(self):
        p = Path(tempfile.mkdtemp()) / changelog.NAME
        p.write_text(SAMPLE)
        rels = changelog.releases(p)
        self.assertEqual([r.version for r in rels], ["1.2", "1.1"])
        self.assertEqual(rels[0].notes, ["Two spaces and markup", "One item", "Another"])
        self.assertEqual(rels[1].notes, [])
        self.assertIn("1.2  (2026-12-12)\n  - Two spaces and markup", changelog.as_text(rels))

    def test_a_broken_or_missing_file_gives_nothing(self):
        p = Path(tempfile.mkdtemp()) / changelog.NAME
        p.write_text("<component><releases>")
        self.assertEqual(changelog.releases(p), [])
        self.assertEqual(changelog.releases(p.with_name("missing.xml")), [])

    def test_the_shipped_file_leads_with_this_version(self):
        rels = changelog.releases(Path(__file__).resolve().parent.parent / "data" / changelog.NAME)
        self.assertGreater(len(rels), 100)
        self.assertEqual(rels[0].version, __version__)
        self.assertTrue(all(r.notes for r in rels[:20]))


if __name__ == "__main__":
    unittest.main()
