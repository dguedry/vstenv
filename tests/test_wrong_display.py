import unittest
from unittest import mock
from vstenv import wedge, cli


class SessionPrefix:
    def __init__(self, explorers=(), holders=(), running=True):
        self._explorers = list(explorers); self._holders = list(holders); self._running = running
    def processes(self, exe=None): return list(self._explorers)
    def lock_holders(self): return list(self._holders)
    def wineserver_running(self): return self._running


class WrongDisplayTest(unittest.TestCase):
    """2026-12-22: a test started the user's Wine session under xvfb-run (:99), and for
    three days every Windows program drew on a 1280x1024 screen that was not there."""

    def test_session_on_another_screen_is_reported(self):
        self.assertEqual(wedge.wrong_display(None, session=(":99", False), desktop=":0"), ":99")
        self.assertEqual(wedge.wrong_display(None, session=(":99", True), desktop=":0"), ":99")

    def test_same_screen_is_fine_whatever_the_spelling(self):
        self.assertIsNone(wedge.wrong_display(None, session=(":0", True), desktop=":0"))
        self.assertIsNone(wedge.wrong_display(None, session=(":0.0", True), desktop=":0"))
        self.assertIsNone(wedge.wrong_display(None, session=(":1", True), desktop=":1.0"))

    def test_session_started_without_a_screen(self):
        # a plugin host with no display started it; no desktop yet, so the next program brings one up on ours
        self.assertIsNone(wedge.wrong_display(None, session=("", False), desktop=":0"))
        # but a desktop process with no screen is in the way
        self.assertEqual(wedge.wrong_display(None, session=("", True), desktop=":0"), "no screen")

    def test_nothing_to_compare(self):
        with mock.patch.object(wedge, "session_display", lambda p: None):
            self.assertIsNone(wedge.wrong_display(SessionPrefix(), desktop=":0"))
        self.assertIsNone(wedge.wrong_display(None, session=(":99", False), desktop=""))

    def test_desktop_process_is_asked_first(self):
        envs = {10: {"DISPLAY": ":0"}, 20: {"DISPLAY": ":99"}}
        p = SessionPrefix(explorers=[(10, "C:\\windows\\system32\\explorer.exe /desktop")], holders=[20])
        with mock.patch.object(wedge, "_environ", lambda pid: envs.get(pid)):
            self.assertEqual(wedge.session_display(p), (":0", True))
        p = SessionPrefix(explorers=[(11, "C:\\windows\\explorer.exe")], holders=[20])   # not the desktop
        with mock.patch.object(wedge, "_environ", lambda pid: envs.get(pid)):
            self.assertEqual(wedge.session_display(p), (":99", False))
        with mock.patch.object(wedge, "_environ", lambda pid: None):
            self.assertIsNone(wedge.session_display(SessionPrefix(holders=[20])))

    def test_environ_parsing(self):
        out = "DISPLAY=:99\nXAUTHORITY=/tmp/x\nPWD=/a=b\n" + wedge._ENV_END + "\n"
        with mock.patch.object(wedge.host, "sh", lambda script, **kw: out):
            self.assertEqual(wedge._environ(5), {"DISPLAY": ":99", "XAUTHORITY": "/tmp/x", "PWD": "/a=b"})
        with mock.patch.object(wedge.host, "sh", lambda script, **kw: wedge._ENV_END + "\n"):
            self.assertIsNone(wedge._environ(5))
        with mock.patch.object(wedge.host, "sh", lambda script, **kw: ""):
            self.assertIsNone(wedge._environ(5))


class TroubleTest(unittest.TestCase):
    def test_wrong_screen_wins(self):
        with mock.patch.object(wedge, "wrong_display", lambda p: ":99"):
            self.assertEqual(wedge.trouble(SessionPrefix(), probe=lambda p: True), wedge.SCREEN_TROUBLE)

    def test_hung_session(self):
        with mock.patch.object(wedge, "wrong_display", lambda p: None):
            self.assertEqual(wedge.trouble(SessionPrefix(), probe=lambda p: False), wedge.HUNG_TROUBLE)
            self.assertEqual(wedge.trouble(SessionPrefix(), probe=lambda p: True), "")
            self.assertEqual(wedge.trouble(SessionPrefix(), probe=lambda p: None), "")

    def test_no_session_is_not_probed(self):
        probed = []
        with mock.patch.object(wedge, "wrong_display", lambda p: None):
            self.assertEqual(wedge.trouble(SessionPrefix(running=False), probe=lambda p: probed.append(1)), "")
        self.assertEqual(probed, [])

    def test_a_failing_check_says_nothing(self):
        def boom(p): raise OSError("no host")
        with mock.patch.object(wedge, "wrong_display", boom):
            self.assertEqual(wedge.trouble(SessionPrefix()), "")


class MenuLaunchTest(unittest.TestCase):
    def test_launch_stops_and_says_why(self):
        said, opened = [], []
        stop = cli._wine_needs_restart(None, "FL Studio 2026", trouble=lambda p: wedge.SCREEN_TROUBLE,
                                       notify=lambda t, b: said.append((t, b)), open_app=lambda: opened.append(1))
        self.assertTrue(stop); self.assertEqual(opened, [1])
        self.assertIn("FL Studio 2026", said[0][0]); self.assertIn("Restart Wine", said[0][1])

    def test_healthy_session_launches(self):
        said = []
        self.assertFalse(cli._wine_needs_restart(None, "X", trouble=lambda p: "", notify=lambda t, b: said.append(t),
                                                 open_app=lambda: said.append("open")))
        self.assertEqual(said, [])


if __name__ == "__main__":
    unittest.main()
