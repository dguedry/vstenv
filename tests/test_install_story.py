import getpass
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vstenv import compat, vendors
from vstenv.installers import installaware
from vstenv.vendors.ni import NativeInstruments


class FakePrefix:
    def __init__(self, root: Path):
        self.path = root / "prefix"
        self.drive_c = self.path / "drive_c"
        self.public_docs = self.path / "drive_c/users/Public/Documents"
        self.user_dir = self.path / f"drive_c/users/{getpass.getuser()}"
    def processes(self): return [(10, "C:\\Temp\\Kontakt 8 Setup PC.exe /s"), (11, "C:\\windows\\syswow64\\msiexec.exe -Embedding 12")]


class InstallStoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.p = FakePrefix(self.tmp)
        self.logs = self.tmp / "logs"; self.logs.mkdir()
        d = self.p.public_docs / "Native Instruments/Logs"
        (d / "NTK").mkdir(parents=True); (d / "Native Access").mkdir(parents=True)
        noise = "[2026-12-14T17:49:31.888-06:00] [daemon] [error] [NetworkMonitorImpl_WIN.cpp:50] NotifyAddrChange error...5"
        (d / "NTK/daemon.log").write_text("\n".join([noise] * 500 + [
            "[2026-12-14T19:16:50.770-06:00] [native-installer] [info] [InstallAwareExeInstaller.cpp:118] starting installation for C:\\users\\" + getpass.getuser() + "\\Kontakt 8 8.15.2 Setup PC.exe",
            "[2026-12-14T19:20:00.000-06:00] [daemon] [info] [Other.cpp:1] nothing to see",
            "[2026-12-14T19:23:58.703-06:00] [native-installer] [info] [InstallAwareExeInstaller.cpp:197] installation for Kontakt 8 8.15.2 Setup PC.exe completed with exit code: '1'",
            "[2026-12-14T19:23:58.767-06:00] [daemon] [info] [EventPublisher.cpp:270] PUBLISH: EVENT: InstallationFailed (Error: ERROR_CODE_GENERIC_INSTALLER_ERROR)"]) + "\n")
        (d / "Native Access/native-access.log").write_text("\n".join(
            ["[2026-12-15T01:23:48.000Z] [main] [info]   (daemon events) got message daemonStatusEvent"] * 50 + [
             "[2026-12-15T01:23:58.781Z] [renderer] [error]  (getInstallationFailedNotification) Installation failed: {}"]) + "\n")
        il = self.p.path / "drive_c/ProgramData/Native Instruments/Installer Log"; il.mkdir(parents=True)
        (il / "Kontakt 8 8.15.2.0 Setup PC Log.ini").write_text("[INSTALLATION PATHS]\nVST364_PATH=C:\\Program Files\\Common Files\\VST3\n")
        (self.logs / "task-an-installer-stopped-responding-finishing-it.log").write_text(
            "== 2026-12-14 19:23:58\n    2.1s  ... Re-running staged installer: Kontakt 8 Setup PC.exe\n" + "  x\n" * 2000 + "  327.7s  done\n")
        trace = self.logs / "Kontakt 8-finish.trace"
        trace.write_text("\n".join(f"line {i}" for i in range(5000)) + "\n0584:trace:seh:dispatch_exception code=c0000005\n")
        self.assertEqual(installaware.keep_trace_tail(trace).name, "Kontakt 8-failed-trace.log")

    def test_the_managers_answer_tells_how_its_installs_went(self):
        with mock.patch.object(vendors, "all", return_value=[NativeInstruments()]):
            text = compat.install_story(self.p, "App", "Native Access", exe="C:\\Program Files\\Native Instruments\\Native Access\\Native Access.exe", log_dir=self.logs)
            prod = compat.install_story(self.p, "VST3", "Somebody Else's Synth", log_dir=self.logs)
        self.assertIn("completed with exit code: '1'", text); self.assertIn("InstallationFailed", text)
        self.assertNotIn("NotifyAddrChange", text); self.assertNotIn("nothing to see", text)
        self.assertIn("Installation failed", text); self.assertNotIn("daemonStatusEvent", text)
        self.assertIn("Kontakt 8 8.15.2.0 Setup PC Log.ini", text); self.assertIn("VST364_PATH", text)
        self.assertIn("setups running now", text); self.assertIn("msiexec", text)
        self.assertIn("Re-running staged installer", text); self.assertIn("327.7s  done", text)    # start and end of a long task log
        self.assertIn("dispatch_exception code=c0000005", text); self.assertNotIn("line 100\n", text)
        self.assertNotIn("\\" + getpass.getuser() + "\\", text)                                                         # scrubbed
        self.assertEqual(prod, "")                                                                # not the vendor's: nothing
        self.assertLessEqual(len(text), compat.STORY_LIMIT + 10)

    def test_what_a_person_tried_is_in_the_report(self):
        """The list is kept per kind (plugins, programs); the names were looked for one level too high."""
        from vstenv import recipes
        recipes.set_choice(self.p, "plugins", "BA-1 FX Strip", rendering="dxvk")
        with mock.patch.object(vendors, "all", return_value=[]):
            full = compat.problem_log(self.p, "VST3", "BA-1 FX Strip", log_dir=self.logs)
            other = compat.problem_log(self.p, "VST3", "Somebody Else's Synth", log_dir=self.logs)
        self.assertRegex(full, r'(?m)^tried +.*"rendering": \["auto", "dxvk"\]'); self.assertNotRegex(other, r"(?m)^tried ")

    def test_the_story_goes_between_the_facts_and_the_own_log(self):
        with mock.patch.object(vendors, "all", return_value=[NativeInstruments()]):
            full = compat.problem_log(self.p, "App", "Native Access", exe="Native Access.exe", log_dir=self.logs)
        self.assertLess(full.index("== App Native Access"), full.index("Native Instruments: installs"))
        self.assertLess(full.index("Native Instruments: installs"), full.index("== its own log"))
        self.assertLessEqual(len(full), compat.LOG_LIMIT)

    def test_any_program_sends_the_log_files_it_writes_itself(self):
        import os, time
        asc = self.p.path / "drive_c/ProgramData/ArturiaSC/Arturia Software Center"; asc.mkdir(parents=True)
        (asc / "ASC_Agent_1.log").write_text("old line\n" * 2000 + "install of Pigments failed: 0x80070005\n")
        cookies = self.p.user_dir / "AppData/Roaming/Arturia/Session Storage"; cookies.mkdir(parents=True)
        (cookies / "000003.log").write_text("browser database")
        other = self.p.path / "drive_c/ProgramData/SomeoneElse"; other.mkdir(parents=True); (other / "x.log").write_text("not theirs")
        exe = "C:\\Program Files (x86)\\Arturia\\Arturia Software Center\\Arturia Software Center.exe"
        text = compat.own_log_files(self.p, "App", "Arturia Software Center", exe, self.logs)
        self.assertIn("ASC_Agent_1.log", text); self.assertIn("0x80070005", text)
        self.assertNotIn("browser database", text); self.assertNotIn("not theirs", text)
        self.assertLessEqual(len(text), compat.OWN_FILES_LIMIT + 10)
        # nothing written this month: still its newest, whose date tells when it last wrote
        old = time.time() - 90 * 86400; os.utime(asc / "ASC_Agent_1.log", (old, old))
        self.assertIn("ASC_Agent_1.log", compat.own_log_files(self.p, "App", "Arturia Software Center", exe, self.logs))
        # NI's rescue logs do not go with another vendor's answer
        with mock.patch.object(vendors, "all", return_value=[NativeInstruments()]):
            self.assertEqual(compat.install_story(self.p, "App", "Arturia Software Center", exe, self.logs), "")

    def test_a_plugin_in_common_files_gets_only_its_makers_logs(self):
        # UJAM Virtual Pianist's report carried a Massive X tuning table: "Common Files" matched
        # every maker's folder there, and "Pelog2 MT.txt" looked like a log
        tables = self.p.path / "drive_c/Program Files/Common Files/Native Instruments/Massive X/Harmonizations"
        tables.mkdir(parents=True); (tables / "(7) Pelog2 MT CZ-1b2b.txt").write_text("-5.115\n0\n")
        nilog = tables.parent / "NI.log"; nilog.write_text("not theirs")
        ujam = self.p.path / "drive_c/ProgramData/UJAM/Virtual Pianist"; ujam.mkdir(parents=True)
        (ujam / "PluginLog.txt").write_text("asset provider gone\n")
        exe = "C:\\Program Files\\Common Files\\VST2\\UJAM\\VirtualPianist.dll"
        text = compat.own_log_files(self.p, "VST2", "UJAM Virtual Pianist", exe, self.logs)
        self.assertIn("asset provider gone", text)
        self.assertNotIn("5.115", text); self.assertNotIn("not theirs", text)


if __name__ == "__main__":
    unittest.main()
