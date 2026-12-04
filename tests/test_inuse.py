"""A vendor's update blocked by files in use (inuse.py): which processes count,
what the person is told, and that only helpers are ever stopped."""
import unittest
from unittest import mock

from vstenv import inuse, vendors
from vstenv.vendors import Product

HOST_ALAB = ("/home/u/.local/share/yabridge/yabridge-host.exe.so VST3 /home/u/.local/share/vstenv/prefix/drive_c/"
             "Program Files/Common Files/VST3/Analog Lab V.vst3 /run/user/1000/yabridge-Analog Lab V-2OVXZeij 3777787")
HOST_HALION = ("/home/u/.local/share/yabridge/yabridge-host.exe.so VST3 /home/u/.local/share/vstenv/prefix/drive_c/"
               "Program Files/Common Files/VST3/Steinberg/HALion Sonic.vst3/Contents/x86_64-win/HALion Sonic.vst3 "
               "/run/user/1000/yabridge-HALion Sonic-7IQijmqv 3686182")
AGENT = r"C:\Program Files (x86)\Arturia\Arturia Software Center\ArturiaSoftwareCenterAgent.exe"
INNO = (r"C:\users\u\AppData\Local\Temp\is-K3J9D.tmp\Arturia_Software_Center__2_13_0_3440.tmp "
        r'/SL5="$2008A,123456,832512,C:\ProgramData\Arturia\Arturia_Software_Center__2_13_0_3440.exe"')
SOFTUBE_DAEMON = r"C:\Program Files\Softube\InstallerDaemon\Installer Helper (x64).exe"
UPDATER = r"C:\Program Files (x86)\Arturia\Arturia Software Center\updater.exe"


class FakePrefix:
    def __init__(self, procs): self.procs = list(procs); self.killed = []
    def processes(self, exe=None):
        return [(pid, c) for pid, c in self.procs if exe is None or exe.lower() in c.lower()]
    def kill_pids(self, pids, sig="TERM", wait=2.0):
        self.killed.append((sig, sorted(pids)))
        self.procs = [(pid, c) for pid, c in self.procs if pid not in pids]


class InUseTest(unittest.TestCase):
    def setUp(self):
        self.v = vendors.get("arturia")
        prods = [Product(name="Analog Lab V", vendor="arturia", kind="Instrument"),
                 Product(name="SQ80 V", vendor="arturia", kind="Instrument")]
        patcher = mock.patch.object(type(self.v), "products", lambda _self, _p: prods)
        patcher.start(); self.addCleanup(patcher.stop)

    def test_arturia_names_its_agent_as_a_helper(self):
        self.assertEqual(self.v.helper_exe_names(), ("ArturiaSoftwareCenterAgent.exe",))
        self.assertEqual(vendors.Vendor().helper_exe_names(), ())

    def test_holders_are_the_vendors_loaded_plugins_and_its_helpers(self):
        p = FakePrefix([(1, HOST_ALAB), (2, HOST_HALION), (10, AGENT), (11, AGENT)])
        h = inuse.holders(p, self.v)
        self.assertEqual(h.plugins, ["Analog Lab V.vst3"], "HALion is Steinberg's, not Arturia's")
        self.assertEqual(h.helpers, [(10, "ArturiaSoftwareCenterAgent.exe"), (11, "ArturiaSoftwareCenterAgent.exe")])
        self.assertEqual(h.helper_names(), ["ArturiaSoftwareCenterAgent.exe"])
        self.assertTrue(h)
        self.assertFalse(inuse.holders(FakePrefix([(2, HOST_HALION)]), self.v))

    def test_an_installer_is_the_vendors_and_in_progress(self):
        p = FakePrefix([(5, INNO), (6, SOFTUBE_DAEMON), (7, AGENT), (1, HOST_ALAB)])
        self.assertEqual(inuse.installers(p, self.v), [(5, "Arturia_Software_Center__2_13_0_3440.exe")])
        # Softube's resident daemon is installer-shaped, but it is neither Arturia's nor an install in progress
        self.assertEqual(inuse.installers(p, vendors.Vendor()), [])

    def test_blocked_only_while_an_installer_runs_and_files_are_held(self):
        self.assertEqual(inuse.blocked(FakePrefix([(10, AGENT), (1, HOST_ALAB)]), [self.v]), [], "no installer: nothing to say")
        self.assertEqual(inuse.blocked(FakePrefix([(5, INNO)]), [self.v]), [], "nothing held: the update goes through")
        (h, inst), = inuse.blocked(FakePrefix([(5, INNO), (10, AGENT), (1, HOST_ALAB)]), [self.v])
        self.assertEqual(inst, [(5, "Arturia_Software_Center__2_13_0_3440.exe")])
        self.assertEqual(h.plugins, ["Analog Lab V.vst3"])

    def test_message_names_plugins_to_close_and_offers_the_helpers(self):
        h = inuse.Holders(self.v, plugins=["Analog Lab V.vst3"], helpers=[(10, "ArturiaSoftwareCenterAgent.exe")])
        m = inuse.message(h)
        self.assertIn("Analog Lab V.", m); self.assertIn("Remove it from the project", m)
        self.assertIn("ArturiaSoftwareCenterAgent.exe", m); self.assertIn("Close helpers", m)
        self.assertIn("Retry", m)
        self.assertNotIn("Retry", inuse.message(h, updating=False), "before an install there is nothing to retry")

    def test_close_stops_helpers_and_never_a_plugin_host(self):
        p = FakePrefix([(1, HOST_ALAB), (10, AGENT), (11, AGENT)])
        gone = inuse.close_helpers(p, inuse.holders(p, self.v))
        self.assertEqual(gone, ["ArturiaSoftwareCenterAgent.exe"])
        self.assertEqual(p.killed, [("TERM", [10, 11])])
        self.assertEqual([pid for pid, _ in p.procs], [1], "the plugin host stays")

    def test_close_kills_what_ignores_term(self):
        p = FakePrefix([(10, AGENT)])
        p.kill_pids = lambda pids, sig="TERM", wait=2.0: (p.killed.append((sig, sorted(pids))),
                                                          sig == "KILL" and setattr(p, "procs", []))
        self.assertEqual(inuse.close_helpers(p, inuse.holders(p, self.v, loaded=[])), ["ArturiaSoftwareCenterAgent.exe"])
        self.assertEqual(p.killed, [("TERM", [10]), ("KILL", [10])])

    def test_watch_tells_once_per_installer_and_outlives_a_self_updating_manager(self):
        # The manager closes; its updater, then its installer, run on without it.
        steps = [[(20, UPDATER), (10, AGENT)],
                 [(5, INNO), (10, AGENT)],
                 [(5, INNO), (10, AGENT)],
                 [(10, AGENT)]]
        p = FakePrefix([])
        seen = []
        def processes(exe=None):
            cur = steps[min(len(seen_calls), len(steps) - 1)]; seen_calls.append(1)
            return [(pid, c) for pid, c in cur if exe is None or exe.lower() in c.lower()]
        seen_calls = []
        p.processes = processes
        with mock.patch.object(inuse.time, "sleep"), mock.patch("vstenv.yabridge.plugins_in_use", return_value=[]):
            clock = iter(range(0, 10000, 30))
            with mock.patch.object(inuse.time, "time", lambda: next(clock)):
                inuse.watch(p, self.v, alive=lambda: False, on_blocked=lambda h, inst: seen.append(inst), interval=0, grace=60)
        self.assertEqual(seen, [[(5, "Arturia_Software_Center__2_13_0_3440.exe")]])


if __name__ == "__main__":
    unittest.main()
