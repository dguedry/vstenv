"""A "does not work" is taken from the newest version only: the app says what to update first
(VST Environment itself, a restart into the installed update, or the Wine fixes)."""
import tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from vstenv import __version__, checkin, compat


class UpdateFirstTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = Path(t.name)
        compat._behind_cache = None; self.addCleanup(setattr, compat, "_behind_cache", None)
        for k, v in (("check_in", lambda *a, **k: True), ("refresh_latest", lambda *a, **k: False), ("enabled", lambda: True)):
            m = mock.patch.object(checkin, k, v); m.start(); self.addCleanup(m.stop)
        self.latest = __version__
        m = mock.patch.object(checkin, "latest", lambda: (self.latest, "")); m.start(); self.addCleanup(m.stop)
        self.p = SimpleNamespace(build=SimpleNamespace(root=self.tmp))
        self.fixes = {"release": "v" + __version__}; self.published = "v" + __version__
        for target, k, v in (("vstenv.winefixes", "marker", lambda b: self.fixes), ("vstenv.winefixes", "asset_name", lambda b: "wine-fixes-11.17.tar.gz"),
                             ("vstenv.published", "find", lambda name=None, **k: {"tag": self.published}),
                             ("vstenv.selfupdate", "can_install", lambda: True), ("vstenv.selfupdate", "installed_version", lambda *a: __version__)):
            m = mock.patch(f"{target}.{k}", v); m.start(); self.addCleanup(m.stop)

    def ask(self): return compat.update_first(self.p, "Some Synth", fresh=True)

    def test_newest_version_and_fixes_go_through(self):
        self.assertIsNone(self.ask())

    def test_an_older_app_is_updated_first(self):
        self.latest = "99.0.0"
        got = self.ask()
        self.assertEqual((got["what"], got["version"]), ("app", "99.0.0"))
        self.assertIn("update first, then try Some Synth again", got["text"])

    def test_installed_but_not_restarted(self):
        self.latest = "99.0.0"
        with mock.patch("vstenv.selfupdate.installed_version", lambda *a: "99.0.0"):
            self.assertEqual(self.ask()["what"], "restart")

    def test_older_wine_fixes_are_put_in_first(self):
        self.fixes = {"release": "v0.0.1"}
        got = self.ask()
        self.assertEqual((got["what"], got["version"]), ("fixes", self.published))

    def test_offline_lets_it_through(self):
        with mock.patch.object(checkin, "latest", lambda: ("", "")), mock.patch("vstenv.published.find", lambda **k: None):
            self.assertIsNone(self.ask())

    def test_vote_refuses_does_not_work_but_takes_works(self):
        self.latest = "99.0.0"
        sent = []
        with mock.patch.object(compat, "can_vote", lambda: True), mock.patch.object(checkin, "_state", lambda: {"id": "c" * 32}), \
             mock.patch("vstenv.library.request", lambda *a, **k: sent.append(a) or {}), \
             mock.patch.object(compat, "VOTES", self.tmp / "votes"):
            with self.assertRaises(RuntimeError) as e: compat.vote(None, "VST3", "Some Synth", "broken", "crash", vendor="m", version="1")
            self.assertIn("99.0.0 is out", str(e.exception)); self.assertEqual(sent, [])
            compat.vote(None, "VST3", "Some Synth", "works", vendor="m", version="1")
            self.assertEqual(len(sent), 1)


class VersionSinceTest(unittest.TestCase):
    def test_a_failure_from_before_the_update_is_not_this_versions(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(compat, "VERSION_SINCE", Path(tmp) / "v.json"):
            (Path(tmp) / "v.json").write_text('{"v": "0.0.1", "at": 5}')
            first = compat.version_since(now=1000.0)
            self.assertEqual(first, 1000.0, "a new version starts its own clock")
            self.assertEqual(compat.version_since(now=2000.0), 1000.0, "and keeps it")


if __name__ == "__main__": unittest.main()
