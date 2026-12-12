import unittest

from vstenv import launchwait

from isolate_data import setUpModule, tearDownModule   # launches are recorded (compat.py): not into the real data folder


class WaitForWindowTest(unittest.TestCase):
    def _run(self, pids_seq, windowed_seq, timeout=30.0):
        t = [0.0]
        pids = list(pids_seq); win = list(windowed_seq)
        def pids_of(): return pids.pop(0) if len(pids) > 1 else pids[0]
        def windowed(): return win.pop(0) if len(win) > 1 else win[0]
        def sleep(s): t[0] += s
        return launchwait.wait_for_window(pids_of, windowed, timeout=timeout, sleep=sleep, now=lambda: t[0])

    def test_returns_when_the_program_owns_a_window(self):
        self.assertEqual(self._run([{10, 11}], [set(), set(), {11, 99}]), "window")

    def test_returns_exited_once_the_processes_are_gone_after_the_grace(self):
        # pids present at first (spawned), then gone: it quit before drawing
        self.assertEqual(self._run([{10}, {10}, {10}, {10}, {10}, {10}, set()], [set()]), "exited")

    def test_no_pids_at_the_very_start_is_not_exited_yet(self):
        """The spawn takes a moment; an empty scan at t=0 means nothing."""
        self.assertEqual(self._run([set(), {10}, {10}], [set(), set(), {10}]), "window")

    def test_times_out(self):
        self.assertEqual(self._run([{10}], [set()], timeout=5.0), "timeout")

    def test_unreadable_window_list_gives_up_at_once(self):
        """No wmctrl / no display: nothing to wait on, do not hold the cursor."""
        self.assertEqual(self._run([{10}], [None]), "unknown")

    def test_gui_waits_on_both_launch_paths(self):
        from pathlib import Path
        src = Path("vstenv/gui.py").read_text()
        self.assertEqual(src.count("self.wait_cursor_until_window("), 2)
        self.assertIn('Gdk.Cursor.new_from_name("wait")', src)


class ResyncTest(unittest.TestCase):
    """Gig Performer 5, 2026-10-18: Cinnamon maximized the window as it appeared,
    Wine kept its own placement, pointer events landed 258 px off until the
    maximized state was toggled."""

    def test_maximized_window_is_toggled(self):
        calls = []
        def sh(cmd):
            calls.append(cmd)
            return "_NET_WM_STATE(ATOM) = _NET_WM_STATE_MAXIMIZED_HORZ, _NET_WM_STATE_MAXIMIZED_VERT" if cmd.startswith("xprop") else ""
        self.assertTrue(launchwait.resync_if_maximized("0x0b200010", sh))
        self.assertEqual(len(calls), 2)
        self.assertIn("remove,maximized_vert,maximized_horz", calls[1]); self.assertIn("add,maximized_vert,maximized_horz", calls[1])

    def test_ordinary_window_is_left_alone(self):
        calls = []
        def sh(cmd): calls.append(cmd); return "_NET_WM_STATE(ATOM) = " if cmd.startswith("xprop") else ""
        self.assertFalse(launchwait.resync_if_maximized("0x1", sh))
        self.assertEqual(len(calls), 1, "no wmctrl call for a window that is not maximized")

    def test_every_launch_path_gets_the_watcher(self):
        """programs.run covers the GUI's program launches, `vstenv run` and the
        desktop-menu entries; manager launches in the GUI and CLI attach it too."""
        from pathlib import Path
        self.assertEqual(Path("vstenv/programs.py").read_text().count("launchwait.watch_and_resync("), 2)
        self.assertIn("launchwait.watch_and_resync(self.prefix, v.manager_exe_names(), before=before, on_outcome=", Path("vstenv/gui.py").read_text())
        cli = Path("vstenv/cli.py").read_text()
        self.assertIn("launchwait.watch_and_resync(p, v.manager_exe_names(), before=before)", cli)
        self.assertEqual(cli.count("_join_window_watch(proc)"), 2, "run and manager launch both stay for the window")

    def test_watch_and_resync_toggles_once_the_window_is_up(self):
        import types
        from unittest import mock
        calls = []
        p = types.SimpleNamespace(processes=lambda exe: [(42, exe)])
        with mock.patch.object(launchwait, "resync_if_maximized", side_effect=lambda w: calls.append(w) or True), \
             mock.patch.object(launchwait.time, "sleep", lambda s: None):
            t = launchwait.watch_and_resync(p, ("GigPerformer5.exe",), windowed=lambda: {42}, windows_of=lambda pids: ["0x0b200010"])
            t.join(5)
        self.assertEqual(calls, ["0x0b200010"])

    def test_watch_and_resync_does_nothing_without_a_window(self):
        import types
        from unittest import mock
        calls = []
        p = types.SimpleNamespace(processes=lambda exe: [])     # exited at once
        with mock.patch.object(launchwait, "resync_if_maximized", side_effect=lambda w: calls.append(w)), \
             mock.patch.object(launchwait, "GRACE", 0.0), mock.patch.object(launchwait.time, "sleep", lambda s: None):
            launchwait.watch_and_resync(p, ("x.exe",), windowed=lambda: set(), windows_of=lambda pids: ["0x1"]).join(5)
        self.assertEqual(calls, [])


class WindowsOfTest(unittest.TestCase):
    def test_ids_for_pids(self):
        from unittest import mock
        from vstenv import wedge
        out = "0x0b200010  0 1824038 host Gig Performer\n0x03c00039  0 20531 host Code\n"
        with mock.patch("vstenv.xwin.windows", return_value=None), mock.patch.object(wedge.host, "sh", return_value=out):
            self.assertEqual(wedge.windows_of({1824038}), ["0x0b200010"], "wmctrl when the display cannot be read here")
            self.assertEqual(wedge.windows_of({1}), [])

    def test_from_the_x_server_without_wmctrl(self):
        """A host with no wmctrl (#Native Access never counted on a fresh Ubuntu, 2026-12-12)."""
        from unittest import mock
        from vstenv import wedge
        with mock.patch("vstenv.xwin.windows", return_value=[(0xb200010, 1824038), (0x3c00039, 20531), (0x500001, 0)]), \
             mock.patch.object(wedge.host, "sh", side_effect=AssertionError("no host command")):
            self.assertEqual(wedge.windows_of({1824038}), ["0x0b200010"])
            self.assertEqual(wedge.windowed_pids(), {1824038, 20531}, "a window with no pid is left out")


class SchemeHandOverTest(unittest.TestCase):
    def test_checks_while_the_program_runs_and_stops_when_it_closes(self):
        from unittest import mock
        alive = iter([{1}, {1}, set()])
        with mock.patch("vstenv.urlschemes.register_new", side_effect=[[], ["ujam"]]) as rn:
            got = launchwait.hand_over_new_schemes(object(), lambda: next(alive), checks=(5, 40, 90, 180), sleep=lambda s: None)
        self.assertEqual(got, ["ujam"]); self.assertEqual(rn.call_count, 2)

    def test_the_cli_waits_long_enough_for_the_registry_to_reach_disk(self):
        import ast, inspect, re
        from pathlib import Path
        from vstenv import cli
        checks = ast.literal_eval(re.search(r"^SCHEME_CHECKS = (\(.*\))", Path("vstenv/launchwait.py").read_text(), re.M).group(1))
        self.assertGreater(inspect.signature(cli._join_window_watch).parameters["seconds"].default,
                           max(checks) + launchwait.TIMEOUT)   # the module value is emptied for tests (isolate_data)


class XwinLiveTest(unittest.TestCase):
    """Against a real X server when one is reachable: the list matches wmctrl's exactly."""
    def test_matches_wmctrl(self):
        import os, shutil, subprocess
        from vstenv import xwin
        if not os.environ.get("DISPLAY") or not shutil.which("wmctrl"): self.skipTest("no display or no wmctrl to compare with")
        ws = xwin.windows()
        if ws is None: self.skipTest("display not readable")
        out = subprocess.run(["wmctrl", "-l", "-p"], capture_output=True, text=True).stdout
        wm = sorted((int(f[0], 16), int(f[2]) if f[2].isdigit() else 0) for f in (l.split() for l in out.splitlines()) if len(f) >= 3)
        self.assertEqual(sorted(ws), wm)
