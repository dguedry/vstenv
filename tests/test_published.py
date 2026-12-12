"""Release files are taken with their published fingerprint, newest listed release first."""
import json, re, unittest
from unittest import mock

from vstenv import published

H = "a" * 64


class PublishedTest(unittest.TestCase):
    def setUp(self): published._cache = None
    def tearDown(self): published._cache = None

    def listing(self, raw):
        with mock.patch("vstenv.download.text", return_value=json.dumps(raw)):
            return published.listing()

    def test_newest_release_with_the_file_wins(self):
        rel = self.listing({"releases": [{"tag": "v0.1.9", "files": {"wine-fixes-11.17.tar.gz": H}},
                                         {"tag": "v0.1.10", "files": {"yabridge-abc123-wine-11.17.tar.gz": "b" * 64}},
                                         {"tag": "v0.1.2", "files": {"wine-fixes-11.17.tar.gz": "c" * 64}}]})
        self.assertEqual([r["tag"] for r in rel], ["v0.1.10", "v0.1.9", "v0.1.2"])
        a = published.find(name="wine-fixes-11.17.tar.gz", releases=rel)
        self.assertEqual((a["tag"], a["sha256"]), ("v0.1.9", H))
        self.assertEqual(a["browser_download_url"], "https://github.com/dguedry/vstenv/releases/download/v0.1.9/wine-fixes-11.17.tar.gz")
        y = published.find(pattern=re.compile(r"^yabridge-[0-9a-f]+-wine-11\.17\.tar\.gz$"), releases=rel)
        self.assertEqual(y["tag"], "v0.1.10")
        self.assertIsNone(published.find(name="wine-fixes-12.0.tar.gz", releases=rel))

    def test_bad_entries_are_dropped(self):
        rel = self.listing({"releases": [{"tag": "v1", "files": {"../../x.tar.gz": H, "ok.tar.gz": "short", "good.tar.gz": H}},
                                         {"tag": "../v2", "files": {"a.tar.gz": H}}, "junk", {"tag": "v3", "files": []}]})
        self.assertEqual(rel, [{"tag": "v1", "files": {"good.tar.gz": H}}])

    def test_unreadable_list_is_empty_and_not_remembered(self):
        with mock.patch("vstenv.download.text", side_effect=OSError("offline")):
            self.assertEqual(published.listing(), [])
        self.assertEqual(len(self.listing({"releases": [{"tag": "v1", "files": {"a.tar.gz": H}}]})), 1)


if __name__ == "__main__": unittest.main()
