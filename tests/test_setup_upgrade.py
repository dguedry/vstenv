"""The first launch after an app update runs prepare() once, so existing users
pick up new fixes (patched DLLs, launcher blocks, registry keys) without knowing
to press repair."""
import tempfile, unittest
from pathlib import Path
from unittest import mock
from vstenv import setup


class UpgradePassTest(unittest.TestCase):
    def test_needs_pass_when_stamp_missing_or_stale_and_not_after_marking(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(setup, "STAMP", Path(tmp) / "last-run-version"):
                self.assertTrue(setup.needs_upgrade_pass())          # never ran
                setup.STAMP.write_text("0.0.1")
                self.assertTrue(setup.needs_upgrade_pass())          # older version ran
                setup.mark_version_ran()
                self.assertFalse(setup.needs_upgrade_pass())         # current version ran

    def test_upgrade_pass_runs_prepare_then_stamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(setup, "STAMP", Path(tmp) / "last-run-version"), \
                 mock.patch.object(setup, "prepare") as prep:
                setup.upgrade_pass(object())
                prep.assert_called_once()
                self.assertFalse(setup.needs_upgrade_pass())


class YabridgeIsNotLeftBehindTest(unittest.TestCase):
    """#59: the app was 0.1.335, its yabridge still the one of 0.1.333, and nothing said so."""
    def test_comes_before_the_slow_steps(self):
        class Stop(Exception): pass
        p = mock.Mock(); p.create.side_effect = Stop
        with mock.patch.object(setup.yabridge, "outdated", return_value=True), mock.patch.object(setup.tools, "ensure"), \
             mock.patch.object(setup.yabridge, "install") as inst:
            with self.assertRaises(Stop): setup.prepare(p)
            inst.assert_called_once()

    def test_a_closed_daw_brings_it_even_after_the_pass_ran(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(setup, "STAMP", Path(tmp) / "stamp"):
            setup.mark_version_ran()
            with mock.patch.object(setup.yabridge, "outdated", side_effect=[True, False]), \
                 mock.patch.object(setup.yabridge, "install") as inst:
                self.assertEqual(setup.catch_up_fixes(mock.Mock()), "yabridge updated; up to date")
                inst.assert_called_once()
            with mock.patch.object(setup.yabridge, "outdated", return_value=True), \
                 mock.patch.object(setup.yabridge, "install", side_effect=OSError("offline")):
                self.assertEqual(setup.catch_up_fixes(mock.Mock()), "yabridge not updated (offline); up to date")


class CatchUpFixesTest(unittest.TestCase):
    """Updated, window never opened since: the Wine fixes still land once Wine has stopped
    (two 0.1.307 reports on 2026-12-23 ran the 0.1.292 and 0.1.294 fixes)."""
    def _prefix(self, tmp, server):
        from vstenv.wine import WineBuild
        p = mock.Mock(); p.build = WineBuild(Path(tmp) / "wine"); p.build.root.mkdir()
        p.wineserver_running.side_effect = server
        return p

    def test_waits_for_wine_to_stop_then_installs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._prefix(tmp, [True, True, False])
            with mock.patch.object(setup, "STAMP", Path(tmp) / "stamp"), \
                 mock.patch.object(setup.winefixes, "_install", return_value={}) as inst, \
                 mock.patch.object(setup.winefixes, "marker", return_value={"release": "v9"}):
                self.assertEqual(setup.catch_up_fixes(p, sleep=lambda s: None), "in place: v9")
                inst.assert_called_once()
                self.assertTrue(setup.needs_upgrade_pass())    # the window's full pass still runs

    def test_nothing_while_wine_runs_or_when_up_to_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = iter(range(0, 1000, 10))
            p = self._prefix(tmp, lambda: True)
            with mock.patch.object(setup, "STAMP", Path(tmp) / "stamp"), \
                 mock.patch.object(setup.winefixes, "_install") as inst:
                self.assertEqual(setup.catch_up_fixes(p, sleep=lambda s: None, now=lambda: next(t)), "Wine still running")
                setup.mark_version_ran()
                self.assertEqual(setup.catch_up_fixes(p), "up to date")
                inst.assert_not_called()

    def test_second_install_does_not_wait_for_the_first(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            p = self._prefix(tmp, lambda: False)
            with open(p.build.root / setup.winefixes.LOCK_NAME, "a") as held, \
                 mock.patch.object(setup, "STAMP", Path(tmp) / "stamp"), \
                 mock.patch.object(setup.winefixes, "_install") as inst:
                fcntl.flock(held, fcntl.LOCK_EX)
                self.assertEqual(setup.catch_up_fixes(p), "another install is running")
                inst.assert_not_called()


if __name__ == "__main__": unittest.main()


class AfterChangeSkipTest(unittest.TestCase):
    """The after-install epilogue is skipped when nothing it reacts to changed:
    a manager opened and closed without installing used to pay the full pass."""
    def test_second_pass_skipped_until_something_changes(self):
        import os, tempfile, time
        from unittest import mock
        from pathlib import Path
        from vstenv import setup
        from vstenv.wine import Prefix, WineBuild
        with tempfile.TemporaryDirectory() as tmp:
            p = Prefix(Path(tmp) / "prefix", WineBuild(Path(tmp) / "wine"))
            d = p.drive_c / "Program Files/Some Vendor"; d.mkdir(parents=True)
            (p.drive_c / "users/me").mkdir(parents=True)
            sig = Path(tmp) / "after-change.sig"
            with mock.patch.object(setup, "CHANGE_SIG", sig), \
                 mock.patch.object(setup.vendors, "all", return_value=[]), \
                 mock.patch.object(setup.dcomp, "apply_program_overrides"), \
                 mock.patch.object(setup.dcomp, "program_exes", return_value=[]), \
                 mock.patch.object(setup.dcomp, "all_plugin_overrides", return_value=[]), \
                 mock.patch.object(setup.webview2, "needed", return_value=False), \
                 mock.patch.object(setup.webview2, "apply_presentation_flags"), \
                 mock.patch.object(setup.yabridge, "write_plugin_overrides"), \
                 mock.patch.object(setup.dcomp, "all_plugin_host_env", return_value=[]), \
                 mock.patch.object(setup.yabridge, "write_plugin_env"), \
                 mock.patch.object(setup.yabridge, "sync", return_value={"ok": True}) as ysync, \
                 mock.patch.object(setup.menu, "sync"):
                self.assertEqual(setup.after_change(p), {"ok": True})     # first pass runs
                self.assertEqual(setup.after_change(p), {"skipped": True})  # nothing changed
                exe = d / "new.exe"; exe.write_bytes(b"MZ")
                os.utime(d, (time.time() + 5, time.time() + 5))
                self.assertEqual(setup.after_change(p), {"ok": True})     # a change runs it again
                self.assertEqual(setup.after_change(p, force=True), {"ok": True})  # force always runs
                self.assertEqual(ysync.call_count, 3)
