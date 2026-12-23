"""Wine runs on the host: inside Flatpak every Wine command is wrapped in
flatpak-spawn --host with only Wine's own variables; outside it runs directly."""
import unittest
from pathlib import Path
from vstenv import host
from vstenv.wine import Prefix, WineBuild

class HostRunnerTest(unittest.TestCase):
    def setUp(self):
        self._old = host.FLATPAK_INFO
        host._display_env = {}                              # never ask a real host here
    def tearDown(self):
        host.FLATPAK_INFO = self._old
        host._display_env = None

    def _display(self, probe, manager=""):
        from unittest import mock
        host._display_env = None
        answers = {"sh": probe, "systemctl": manager}
        with mock.patch.object(host, "_host_out", side_effect=lambda cmd: answers[cmd[0]]) as out:
            got = host.display_env(); host.display_env()
        self.assertLessEqual(out.call_count, 2, "asked once per run")
        return got

    def test_display_env_only_when_the_session_helper_lacks_one(self):
        manager = "HOME=/h\nDISPLAY=:0\nXAUTHORITY=/run/user/1000/xauth_abc\nWAYLAND_DISPLAY=wayland-0\n"
        self.assertEqual(self._display(":0\nok\n", manager), {}, "a working display is left alone")
        self.assertEqual(self._display("", manager), {}, "the host could not be asked")
        want = {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/xauth_abc", "WAYLAND_DISPLAY": "wayland-0"}
        self.assertEqual(self._display("\nok\n", manager), want, "no DISPLAY (helper started from SSH)")
        self.assertEqual(self._display(":1\n", manager), want, "XAUTHORITY of an earlier login is gone")
        self.assertEqual(self._display("\nok\n", "WAYLAND_DISPLAY=wayland-0\n"), {}, "the desktop has no X display either")

    def test_wrap_adds_the_desktops_display_but_the_caller_wins(self):
        host.FLATPAK_INFO = Path("/etc/hostname")
        host._display_env = {"DISPLAY": ":0", "XAUTHORITY": "/x"}
        argv = host.wrap(["/w/bin/wine"], {"DISPLAY": ":5"})
        self.assertIn("--env=DISPLAY=:5", argv); self.assertIn("--env=XAUTHORITY=/x", argv)
        self.assertNotIn("--env=DISPLAY=:0", argv)

    def test_wrap_outside_flatpak_is_identity(self):
        host.FLATPAK_INFO = Path("/nonexistent/.flatpak-info")
        self.assertEqual(host.wrap(["/w/bin/wine", "cmd"], {"WINEPREFIX": "/p"}), ["/w/bin/wine", "cmd"])

    def test_wrap_inside_flatpak(self):
        host.FLATPAK_INFO = Path("/etc/hostname")          # any existing file stands in for /.flatpak-info
        argv = host.wrap(["/w/bin/wine", "cmd", "/c", "echo"], {"WINEPREFIX": "/p", "WINEFSYNC": "1"}, cwd="/tmp")
        self.assertEqual(argv[:2], ["flatpak-spawn", "--host"])
        self.assertIn("--directory=/tmp", argv)
        self.assertIn("--env=WINEPREFIX=/p", argv); self.assertIn("--env=WINEFSYNC=1", argv)
        self.assertEqual(argv[argv.index("--") + 1:], ["/w/bin/wine", "cmd", "/c", "echo"])

    def test_electron_run_as_node_never_reaches_wine(self):
        host.FLATPAK_INFO = Path("/etc/hostname")
        self.assertIn("--unset-env=ELECTRON_RUN_AS_NODE", host.wrap(["/w/bin/wine"], {}))
        host.FLATPAK_INFO = Path("/nonexistent/.flatpak-info")
        import os
        old = os.environ.get("ELECTRON_RUN_AS_NODE"); os.environ["ELECTRON_RUN_AS_NODE"] = "1"
        try: self.assertNotIn("ELECTRON_RUN_AS_NODE", host._kw({"WINEPREFIX": "/p"}, None, {})["env"])
        finally:
            if old is None: os.environ.pop("ELECTRON_RUN_AS_NODE", None)
            else: os.environ["ELECTRON_RUN_AS_NODE"] = old

    def test_wine_env_is_only_wines_variables(self):
        p = Prefix(Path("/p"), WineBuild(Path("/w")))
        e = p.wine_env({"WINEDEBUG": "+seh"})
        # DXVK_CONFIG is included (with a default) unless the user set their own
        self.assertEqual(set(e) - {"DXVK_CONFIG", "WINE_HIDE_TIMER_RESOLUTION"}, {"WINEPREFIX", "WINEFSYNC", "WINEDEBUG", "WINEDLLOVERRIDES", "WINEARCH"})
        self.assertEqual(e["WINEDEBUG"], "+seh"); self.assertEqual(e["WINEPREFIX"], "/p")
        self.assertNotIn("PATH", e)                        # the host session keeps its own PATH

    def test_processes_parses_host_scan(self):
        p = Prefix(Path("/p"), WineBuild(Path("/w")))
        old = host.sh
        host.sh = lambda script, env=None, timeout=60: "123\tC:\\Program Files\\x\\NTKDaemon.exe\n124\t/w/bin/wineserver\nbad line\n"
        try:
            self.assertEqual(p.processes(), [(123, "C:\\Program Files\\x\\NTKDaemon.exe"), (124, "/w/bin/wineserver")])
            self.assertEqual(p.processes("ntkdaemon.exe"), [(123, "C:\\Program Files\\x\\NTKDaemon.exe")])
            self.assertTrue(p.is_running("NTKDaemon.exe"))
        finally:
            host.sh = old

    def test_proc_scan_script_runs_locally(self):
        # the same sh script that runs on the host works locally (source installs)
        import os, subprocess
        p = Prefix(Path("/definitely/not/a/prefix"), WineBuild(Path("/w")))
        out = subprocess.run(["sh", "-c", p.PROC_SCAN], env={**os.environ, "VSTENV_PREFIX": str(p.path)},
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0); self.assertEqual(out.stdout.strip(), "")

if __name__ == "__main__":
    unittest.main()


class WaitIdleSkipsBusyServerTest(unittest.TestCase):
    """wineserver -w never returns while a DAW's plugin hosts or a vendor daemon
    hold the server; the wait is skipped then (it cost every setup pass two
    minutes), except on fresh-prefix creation, which forces it."""
    def test_skipped_when_busy_unless_forced(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from vstenv import wine
        with tempfile.TemporaryDirectory() as tmp:
            p = wine.Prefix(Path(tmp) / "prefix", wine.WineBuild(Path(tmp) / "wine"))
            with mock.patch.object(p, "processes", return_value=[(1, "yabridge-host.exe.so")]), \
                 mock.patch.object(wine.host, "run") as run:
                p.wait_idle()
            run.assert_not_called()
            with mock.patch.object(p, "processes", return_value=[(1, "yabridge-host.exe.so")]), \
                 mock.patch.object(wine.host, "run") as run:
                p.wait_idle(force=True)
            run.assert_called_once()
            with mock.patch.object(p, "processes", return_value=[]), \
                 mock.patch.object(wine.host, "run") as run:
                p.wait_idle()
            run.assert_called_once()


class SandboxTimeoutTest(unittest.TestCase):
    """In the sandbox a command that overruns is ended with TERM (which flatpak-spawn passes
    on to the host); the old SIGKILL ended only flatpak-spawn."""
    def test_an_overrun_command_gets_term_and_the_caller_gets_the_timeout(self):
        import signal, subprocess, sys, tempfile, time
        from unittest import mock
        from vstenv import host
        with tempfile.TemporaryDirectory() as tmp:
            flag = Path(tmp) / "got-term"
            code = ("import signal, sys, time, pathlib\n"
                    f"signal.signal(signal.SIGTERM, lambda *a: (pathlib.Path({str(flag)!r}).write_text('x'), sys.exit(0)))\n"
                    "time.sleep(30)\n")
            with mock.patch.object(host, "in_flatpak", return_value=True), mock.patch.object(host, "wrap", lambda cmd, env=None, cwd=None: list(cmd)):
                t = time.time()
                with self.assertRaises(subprocess.TimeoutExpired):
                    host.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=1)
                self.assertLess(time.time() - t, 10)
                self.assertTrue(flag.exists(), "the command was told to stop, not just abandoned")
                cp = host.run([sys.executable, "-c", "print('hi')"], capture_output=True, text=True, timeout=20)
                self.assertEqual((cp.returncode, cp.stdout.strip()), (0, "hi"))
