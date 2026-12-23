"""What a failure leaves in the logs, and that it reaches us whole (crashlog.py, compat.problem_log)."""
import os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vstenv import checkin, compat, crashlog, yabridge


def dump(module="knob test.vst3", frames=3):
    return ("wine: Unhandled page fault on write access to 0000000000000000 at address 00006FFFFF091399 (thread 0024), starting debugger...\n"
            "Unhandled exception: page fault on write access to 0x0000000000000000 in 64-bit code (0x006fffff091399).\n"
            "Register dump:\n rip:00006fffff091399 rsp:000000000031fea0\n"
            "Stack dump:\n0x0000000031feb0:  000000000031fee0 00000001400014c7\n"
            "Backtrace:\n" + "".join(f"  {i} 0x006fffff091399 in {module} (+0x1399) (0x0000000031fea0)\n" for i in range(frames)) +
            "Modules:\nModule  Address                                 Debug info      Name (3 modules)\n"
            f"PE          6fffff090000-    6fffff0b0000       Dwarf-5         {module}\n"
            "PE-Wine     6ffffff30000-    6ffffffea000       COFF            ntdll\n"
            "ELF         77ca49c00000-    77ca49e12000       Deferred        libc.so.6\n"
            "Threads:\nprocess  tid      prio    name (all IDs are in hex)\n00000030 My Private Program.exe\n\t00000034    0     \n"
            "System information:\n    Wine build: wine-11.17 (Staging)\n    Host version: 7.0.0\n")


class CondenseTest(unittest.TestCase):
    def test_the_cause_stays_and_the_rest_goes(self):
        out = crashlog.condense("before\n" + dump(frames=500) + "after\n")
        for keep in ("before", "Unhandled exception", "knob test.vst3 (+0x1399)", "Dwarf-5         knob test.vst3", "Wine build", "after"): self.assertIn(keep, out)
        for gone in ("ntdll", "libc.so.6", "My Private Program", "0x0000000031feb0:"): self.assertNotIn(gone, out)
        self.assertLess(len(out), 7000)

    def test_a_repeated_error_does_not_bury_the_others(self):
        out = crashlog.condense("".join(f"0{i:03x}:err:d3d:lost 0x{i:08x}\n" for i in range(5000)) + "0100:err:module:import_dll Library x.dll not found\n")
        self.assertLess(len(out.splitlines()), 20); self.assertIn("x.dll", out); self.assertIn("repeating", out)

    def test_modules_of_each_crash(self):
        d = crashlog.dumps(dump("a.vst3") + "x\n" + dump("b.vst3"))
        self.assertEqual([m for _, m in d], [{"a.vst3"}, {"b.vst3"}])
        self.assertTrue(crashlog.names_module(d[0][1], "A")); self.assertFalse(crashlog.names_module(d[0][1], "B"))


class SettingTest(unittest.TestCase):
    def test_written_once(self):
        reg = {"ShowCrashDialog": "dword:00000001"}
        p = SimpleNamespace(reg_query=lambda k: dict(reg), reg_add=lambda k, n, v, kind: reg.update({n: "dword:0000000" + v}))
        self.assertTrue(crashlog.apply(p)); self.assertFalse(crashlog.apply(p))
        for v in ("0", "0x0", "dword:00000000"): reg["ShowCrashDialog"] = v; self.assertFalse(crashlog.apply(p), v)


class WindowedCrashTest(unittest.TestCase):
    """winedbg writes a windowed program's report where nobody sees it, unless the helper starts it."""
    def test_the_helper_is_put_in_place_once_and_a_chosen_debugger_stays(self):
        with tempfile.TemporaryDirectory() as t, mock.patch("vstenv.winefixes.has", return_value=True), \
             mock.patch("vstenv.winefixes.dest", return_value=Path(t) / "src.exe"):
            (Path(t) / "src.exe").write_bytes(b"v1"); (Path(t) / "c/windows").mkdir(parents=True)
            reg = {crashlog.KEY: {"ShowCrashDialog": "0"}, **{k: {"Debugger": crashlog.WINES_OWN} for k in crashlog.DEBUG_KEYS}}
            p = SimpleNamespace(build=object(), drive_c=Path(t) / "c", reg_query=lambda k: dict(reg.get(k, {})),
                                reg_add=lambda k, n, v, kind="REG_SZ": reg.setdefault(k, {}).update({n: v}))
            self.assertTrue(crashlog.apply(p)); self.assertFalse(crashlog.apply(p))
            for k in crashlog.DEBUG_KEYS: self.assertEqual(reg[k]["Debugger"], r"C:\windows\vstenv-crashout.exe %ld %ld")
            self.assertEqual(crashlog.DEBUG_KEYS[1], r"HKLM\Software\Wow6432Node\Microsoft\Windows NT\CurrentVersion\AeDebug")
            self.assertEqual((Path(t) / "c/windows/vstenv-crashout.exe").read_bytes(), b"v1")
            (Path(t) / "src.exe").write_bytes(b"v2"); self.assertTrue(crashlog.apply(p))       # a newer helper replaces it
            reg[crashlog.DEBUG_KEYS[0]]["Debugger"] = "mydebugger %ld"; crashlog.apply(p)
            self.assertEqual(reg[crashlog.DEBUG_KEYS[0]]["Debugger"], "mydebugger %ld")


class WatchTest(unittest.TestCase):
    def run_program(self, code):
        with tempfile.TemporaryDirectory() as t:
            log = Path(t) / "program-x.log"; out = open(log, "ab+")
            proc = subprocess.Popen([sys.executable, "-c", code], stdout=out, stderr=out)
            log.rename(Path(t) / "program-x.log.1")                 # a second launch: the line must follow the file
            crashlog.watch(proc, out, sleep=lambda s: time.sleep(0.05)).join(20)
            return (Path(t) / "program-x.log.1").read_text()

    def test_how_it_ended_is_written(self):
        self.assertRegex(self.run_program("print('hi'); raise SystemExit(53)"), r"hi\n== ended after \d+ s, exit code 53 \(a DLL it needs is missing\)\n$")

    def test_a_log_cannot_fill_the_disk(self):
        with mock.patch.object(crashlog, "MAX_LOG", 5000), mock.patch.object(crashlog, "KEEP", 100):
            text = self.run_program("import time\nprint('x' * 9000 + 'END', flush=True); time.sleep(0.6); print('later')")
        self.assertLess(len(text), 400); self.assertIn("END", text); self.assertIn("later", text)


class SufficientTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = Path(t.name)
        self.logs = self.tmp / "logs"; self.logs.mkdir()
        self.p = SimpleNamespace(drive_c=self.tmp / "prefix/drive_c", path=self.tmp / "prefix"); self.p.drive_c.mkdir(parents=True)
        for k in ("OFFERED", "VOTES", "LAUNCHES"):
            m = mock.patch.object(compat, k, self.tmp / k.lower()); m.start(); self.addCleanup(m.stop)
        m = mock.patch.object(checkin, "enabled", lambda: True); m.start(); self.addCleanup(m.stop)
        for k, v in (("update_first", lambda *a, **k: None), ("VERSION_SINCE", self.tmp / "version-since"), ("version_since", lambda now=None: 0.0)):
            m = mock.patch.object(compat, k, v); m.start(); self.addCleanup(m.stop)      # the newest version, and no network

    def load(self, name):
        f = self.p.drive_c / f"{name}.vst3"; f.write_bytes(b"MZ")
        return f"== {time.strftime('%Y-%m-%d %H:%M:%S')} pid 1: VST3 {f} /run/x 2\nPreparing to load VST3 plugin at '{f}'\nFinished initializing '{f}'\n"

    def test_a_crash_after_loading_is_offered_and_found_under_another_plugins_header(self):
        (self.logs / "plugin-host.log").write_text(self.load("Knob Test") + self.load("Other") + dump())
        self.assertEqual([x["what"] for x in compat.failures(self.p, {}, self.logs)], ["Knob Test (VST3) crashed"])
        self.assertIn("in knob test.vst3", compat.crash_log("VST3", "Knob Test", self.logs))

    def test_a_program_that_crashed_after_its_window_is_offered_but_not_its_helpers(self):
        compat.record_launch(("app.exe",), "window"); log = self.logs / "program-app.log"; exes = {"App": ("app.exe",)}
        for text, offered in ((dump("app") + "== ended after 9 s, exit code 5\n", True), (dump("app"), False),
                              (dump("app") + "== ended after 9 s, exit code 0\n", False), (dump("helper") + "== ended after 9 s, exit code 1\n", False),
                              ("start\nX Error of failed request:  BadMatch\n== ended after 9 s, exit code 1\n", True)):
            log.write_text(text); self.assertEqual(bool(compat.failures(self.p, exes, self.logs)), offered, text[-60:])

    def test_a_long_install_story_does_not_push_the_log_out(self):
        (self.logs / "program-app.log").write_text("".join(f"line {chr(97 + i % 26) * (i % 40 + 1)}\n" for i in range(500)) + "THE CAUSE\n")
        with mock.patch.object(compat, "install_story", lambda *a: "story\n" * 20000):
            t = compat.problem_log(None, "App", "App", exe="app.exe", log_dir=self.logs)
        self.assertLessEqual(len(t), compat.LOG_LIMIT); self.assertIn("THE CAUSE", t); self.assertIn("line a\n", t); self.assertTrue(t.startswith("== App App"))

    def test_the_daw_is_named(self):
        body = yabridge._OUR_LOG.split('exec "$WINELOADER"')[0] + 'echo done\n'
        env = {"HOME": str(self.tmp), "PATH": os.environ["PATH"]}
        for args, named in (([str(os.getpid())], True), (["--version"], False), ([], False)):
            log = self.tmp / ".local/share/vstenv/logs/plugin-host.log"; log.unlink(missing_ok=True)
            subprocess.run(["sh", "-c", body, "host", *args], env=env, check=True)
            self.assertEqual("opened by: " in log.read_text(), named, args); self.assertIn("done", log.read_text())


if __name__ == "__main__": unittest.main()


class HelperCrashTest(unittest.TestCase):
    """A helper a program starts (a plugin scanner) crashed with its output going nowhere: tools/crashout
    keeps the report in drive_c/windows/vstenv-crashes, and the program's log carries it (found 2026-12-19)."""
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); root = Path(self.t.name)
        self.p = SimpleNamespace(drive_c=root / "c"); self.logs = root / "logs"; self.logs.mkdir()
        self.crashes = root / "c" / crashlog.CRASH_DIR; self.crashes.mkdir(parents=True)

    def tearDown(self): self.t.cleanup()

    def keep(self, name, chain, module="scanned.vst3", age=0):
        f = self.crashes / name; f.write_text(f"crashed: {chain}\nWineDbg attached to pid 0160\n" + dump(module).split("\n", 1)[1])
        if age: os.utime(f, (time.time() - age, time.time() - age))
        return f

    def test_the_chain_names_the_crashed_program_first(self):
        self.assertEqual(crashlog.chain("crashed: GPScanner.exe pid 352 < Gig Performer 5.exe pid 344 < start.exe pid 30\n"),
                         ["gpscanner.exe", "gig performer 5.exe", "start.exe"])
        self.assertEqual(crashlog.chain("crashed: (process gone)\n"), [])

    def test_only_the_programs_own_line_of_descent(self):
        self.keep("1-GPScanner.exe-352.txt", "GPScanner.exe pid 352 < GigPerformer5.exe pid 344 < start.exe pid 30")
        self.keep("2-other.exe-9.txt", "other.exe pid 9 < explorer.exe pid 8")
        got = crashlog.reports_for(self.p, r"C:\Program Files\Gig Performer 5\GigPerformer5.exe")
        self.assertEqual([w for _, w, _ in got], ["gpscanner.exe"])
        self.assertEqual(crashlog.reports_for(self.p, "GigPerformer5.exe", since=time.time() + 60), [])

    def test_the_program_log_carries_the_helpers_report(self):
        (self.logs / "program-GigPerformer5.log").write_text("wine: Unhandled page fault ... starting debugger...\n== ended after 400 s, exit code 0\n")
        self.keep("1-GPScanner.exe-352.txt", "GPScanner.exe pid 352 < GigPerformer5.exe pid 344")
        self.keep("0-GPScanner.exe-12.txt", "GPScanner.exe pid 12 < GigPerformer5.exe pid 10", module="before.vst3", age=3 * 3600)
        log = compat.crash_log("App", "Gig Performer 5", self.logs, exe=r"C:\x\GigPerformer5.exe", p=self.p)
        self.assertIn("crash report of gpscanner.exe, which it started", log)
        self.assertIn("scanned.vst3 (+0x1399)", log)
        self.assertNotIn("before.vst3", log)                   # a crash from before this run is not its
        self.assertNotIn("ntdll", log)                          # condensed like the rest
        self.assertNotIn("(+0x1399)", compat.crash_log("App", "Gig Performer 5", self.logs, exe=r"C:\x\GigPerformer5.exe"))

    def test_its_own_crash_is_not_told_twice(self):
        (self.logs / "program-Prog.log").write_text(dump("prog.exe") + "== ended after 3 s, exit code 5\n")
        self.keep("1-Prog.exe-5.txt", "Prog.exe pid 5 < start.exe pid 4", module="prog.exe")
        log = compat.crash_log("App", "Prog", self.logs, exe="Prog.exe", p=self.p)
        self.assertEqual(log.count("Backtrace:"), 1); self.assertNotIn("kept apart", log)

    def test_old_and_surplus_reports_go(self):
        for i in range(crashlog.KEEP_FILES + 5): self.keep(f"{i:03}-x.exe-1.txt", "x.exe pid 1", age=1000 - i)
        self.keep("old-x.exe-1.txt", "x.exe pid 1", age=(crashlog.KEEP_DAYS + 1) * 86400)
        crashlog.prune(self.p)
        left = sorted(f.name for f in self.crashes.glob("*.txt"))
        self.assertEqual(len(left), crashlog.KEEP_FILES); self.assertEqual(left[0], "005-x.exe-1.txt")
