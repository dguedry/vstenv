import unittest
from pathlib import Path
from unittest import mock

from vstenv import programs
from vstenv.programs import InstallCancelled, InstallFailed


class InstallFailureTest(unittest.TestCase):
    """A failed installer must stop the pass. Reported by the user: a Softube
    install failed and the app carried on adjusting the environment -- quirks,
    bridging, menu entries -- which reads as if the install had worked."""

    def _prefix(self, returncode):
        p = mock.Mock()
        p.run.return_value = mock.Mock(returncode=returncode)
        p.processes.return_value = []
        return p

    def _install(self, returncode, tmpfile):
        p = self._prefix(returncode)
        with mock.patch.object(programs, "installed", return_value=[]):
            return p, programs.install(p, tmpfile)

    def setUp(self):
        import tempfile
        self.tmp = tempfile.NamedTemporaryFile(suffix=".exe", delete=False)
        self.tmp.write(b"MZ"); self.tmp.close()
        self.path = Path(self.tmp.name)

    def tearDown(self):
        self.path.unlink(missing_ok=True)

    def test_a_failed_install_raises_rather_than_continuing(self):
        with self.assertRaises(InstallFailed):
            self._install(1, self.path)

    def test_the_error_says_nothing_was_changed(self):
        with self.assertRaises(InstallFailed) as e:
            self._install(1, self.path)
        self.assertIn("nothing was changed", str(e.exception))

    def test_a_cancelled_install_is_distinguished_from_a_failure(self):
        """1602 is the user closing the installer; not a red error."""
        with self.assertRaises(InstallCancelled):
            self._install(1602, self.path)

    def test_cancelled_is_a_kind_of_failed_so_callers_can_catch_one(self):
        self.assertTrue(issubclass(InstallCancelled, InstallFailed))

    def test_reboot_required_is_a_success(self):
        """3010 means it installed and wants a reboot, which a prefix does not."""
        p, rc = self._install(3010, self.path)
        self.assertEqual(rc, 3010)

    def test_a_successful_install_still_returns_zero(self):
        p, rc = self._install(0, self.path)
        self.assertEqual(rc, 0)

    def test_the_steps_after_the_run_are_skipped_on_failure(self):
        """The proof: nothing is scanned or adjusted after a failure."""
        p = self._prefix(1)
        with mock.patch.object(programs, "installed", return_value=[]) as inst, \
             mock.patch.object(programs, "wait_for_installer") as waited:
            with self.assertRaises(InstallFailed):
                programs.install(p, self.path)
            waited.assert_not_called()
        # installed() is read up front for the "before" set, and once more to
        # see whether the installer registered a program despite its exit code
        self.assertEqual(inst.call_count, 2)

    def _program(self, name, version="1.0"):
        return mock.Mock(name=name, install_dir="C:\\Program Files\\" + name, version=version, exe="")

    def test_an_odd_exit_code_after_a_real_install_is_a_success(self):
        """FL Studio 2026's installer exits 199 after a complete install; what
        it registered decides, not the code."""
        fl = self._program("FL Studio 2026"); fl.name = "FL Studio 2026"
        p = self._prefix(199)
        with mock.patch.object(programs, "installed", side_effect=[[], [fl]] + [[fl]] * 20), \
             mock.patch.object(programs, "wait_for_installer"):
            try: rc = programs.install(p, self.path)
            except InstallFailed: self.fail("a registered program means it installed")
        self.assertEqual(rc, 199)

    def test_an_odd_exit_code_with_nothing_new_is_still_a_failure(self):
        old = self._program("Old"); old.name = "Old"
        p = self._prefix(199)
        with mock.patch.object(programs, "installed", side_effect=[[old], [old]]):
            with self.assertRaises(InstallFailed):
                programs.install(p, self.path)

    def test_a_new_version_of_a_program_counts_as_installed(self):
        a = self._program("App", "1.0"); a.name = "App"
        b = self._program("App", "2.0"); b.name = "App"
        p = self._prefix(5)
        with mock.patch.object(programs, "installed", side_effect=[[a], [b]] + [[b]] * 20), \
             mock.patch.object(programs, "wait_for_installer"):
            programs.install(p, self.path)

    def test_a_reinstall_that_rewrote_the_program_counts_as_installed(self):
        """Same name and version before and after, but its program file was
        written during the run: a repair or reinstall that worked."""
        import tempfile, time
        with tempfile.TemporaryDirectory() as d:
            drive_c = Path(d)
            exe = drive_c / "Program Files/App/app.exe"
            exe.parent.mkdir(parents=True)
            a = self._program("App"); a.name = "App"; a.exe = "C:\\Program Files\\App\\app.exe"
            p = self._prefix(199); p.drive_c = drive_c
            def run(*args, **kw):
                time.sleep(0.02)         # file times come from a coarser clock, up to some ms behind time.time()
                exe.write_bytes(b"MZ"); return mock.Mock(returncode=199)
            p.run.side_effect = run
            with mock.patch.object(programs, "installed", side_effect=[[a], [a]] + [[a]] * 20), \
                 mock.patch.object(programs, "wait_for_installer"):
                programs.install(p, self.path)
            # and one that wrote nothing is still a failure
            p.run.side_effect = None; p.run.return_value = mock.Mock(returncode=199)
            time.sleep(0.05)
            with mock.patch.object(programs, "installed", side_effect=[[a], [a]]):
                with self.assertRaises(InstallFailed):
                    programs.install(p, self.path)


if __name__ == "__main__":
    unittest.main()
