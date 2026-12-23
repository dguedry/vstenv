"""What a failure report carries beyond the logs (diag.py): the next start traced once, the
plugin load watcher, the snapshot of a stuck process, the import check and the file's facts."""
import os, shutil, stat, subprocess, tempfile, time, unittest
from pathlib import Path
from unittest import mock

from vstenv import crashlog, diag, wine, yabridge
from vstenv.wine import Prefix, WineBuild
from test_plugin_wine import UPSTREAM_LAUNCHER, _exe


class TempData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self.patches = [mock.patch.object(diag, "TRACE_FILE", self.root / "trace-next"),
                        mock.patch.object(diag, "TRACE_ARMED", self.root / "trace-armed.json"),
                        mock.patch.object(diag, "SNAP_DIR", self.root / "snapshots")]
        for p in self.patches: p.start()
    def tearDown(self):
        for p in self.patches: p.stop()
        self.tmp.cleanup()


class TraceTest(TempData):
    def test_armed_once_then_used_up(self):
        self.assertTrue(diag.arm_trace("Foo.exe", now=1000))
        self.assertFalse(diag.arm_trace("foo.exe", now=1001), "already waiting")
        self.assertTrue(diag.take_trace("FOO.EXE", now=1002))
        self.assertFalse(diag.take_trace("Foo.exe", now=1003))

    def test_at_most_twice_a_month(self):
        for t in (1000, 2000):
            self.assertTrue(diag.arm_trace("Launcher.exe", now=t)); diag.take_trace("Launcher.exe", now=t + 1)
        self.assertFalse(diag.arm_trace("Launcher.exe", now=3000), "a program that always exits must not run traced for good")
        self.assertTrue(diag.arm_trace("Launcher.exe", now=1000 + diag.TRACE_WINDOW + 1))

    def test_an_unused_entry_expires(self):
        diag.arm_trace("Old.exe", now=0)
        self.assertFalse(diag.take_trace("Old.exe", now=diag.TRACE_DAYS * 86400 + 1))
        self.assertEqual(diag.pending_traces(), [])

    def test_refuses_what_the_launcher_could_not_read(self):
        self.assertFalse(diag.arm_trace("a|b")); self.assertFalse(diag.arm_trace(""))


def _fake_host(path: Path, finish: bool, stay: float):
    """A stand-in for wine running yabridge's host: prints what yabridge prints, then stays a while."""
    _exe(path, f'''#!/bin/sh
echo "debug=${{WINEDEBUG-unset}}"
shift
echo "Preparing to load VST3 plugin at '$2'"
{"echo \"Finished initializing '$2'\"" if finish else ":"}
sleep {stay}
''')


class LauncherTest(unittest.TestCase):
    """The patched launcher with a fake wine: the trace block and the load watcher, for real."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name)
        self.home = root / "home"; (self.home / ".wine").mkdir(parents=True)
        self.data = self.home / ".local/share/vstenv"; self.data.mkdir(parents=True)
        self.prefix = root / "prefix"; (self.prefix / "drive_c").mkdir(parents=True)
        self.wine = root / "wine-build/bin/wine"
        (self.prefix / "wineloader").write_text(str(self.wine) + "\n")
        self.launcher = root / "yabridge/yabridge-host.exe"; _exe(self.launcher, UPSTREAM_LAUNCHER)
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "patched")
        self.plugin = str(self.prefix / "drive_c/Program Files/Common Files/VST3/Some Synth.vst3")
        self.calls = root / "calls.txt"
        _exe(root / "fake-vstenv", f'#!/bin/sh\necho "$*" >> "{self.calls}"\n')
        self.fake_vstenv = str(root / "fake-vstenv")
        self.log = self.data / "logs/plugin-host.log"

    def tearDown(self): self.tmp.cleanup()

    def start(self, **env):
        e = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "WINEPREFIX": str(self.prefix), **env}
        return subprocess.Popen([str(self.launcher), "VST3", self.plugin, "/run/socket", "4242"], env=e,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_the_next_start_is_traced_once(self):
        _fake_host(self.wine, finish=True, stay=0)
        (self.data / "trace-next").write_text(f"/elsewhere/Other.vst3|1\n{self.plugin}|2\n")
        self.start().wait(20)
        self.assertIn(f"debug={diag.TRACE_DEBUG}", self.log.read_text()); self.assertIn(diag.TRACE_NOTE, self.log.read_text())
        self.assertEqual((self.data / "trace-next").read_text(), "/elsewhere/Other.vst3|1\n", "used up; the other plugin's stays")
        size = self.log.stat().st_size
        self.start().wait(20)
        self.assertIn("debug=fixme-all", self.log.read_text()[size:])

    def test_a_daws_own_winedebug_is_left_alone(self):
        _fake_host(self.wine, finish=True, stay=0)
        (self.data / "trace-next").write_text(f"{self.plugin}|2\n")
        self.start(WINEDEBUG="+relay").wait(20)
        self.assertIn("debug=+relay", self.log.read_text())
        self.assertEqual((self.data / "trace-next").read_text(), f"{self.plugin}|2\n")

    def test_a_host_with_no_display_gets_the_desktops(self):
        """A DAW's scanner that hands the host no display: Wine had no window driver (Kontakt, 2026-12-23)."""
        bin_ = Path(self.tmp.name) / "bin"
        _exe(bin_ / "systemctl", '#!/bin/sh\nprintf "HOME=/h\\nDISPLAY=:7\\nXAUTHORITY=/x/auth\\nWAYLAND_DISPLAY=wayland-3\\n"\n')
        _exe(self.wine, '#!/bin/sh\necho "seen DISPLAY=${DISPLAY-unset} WAYLAND=${WAYLAND_DISPLAY-unset} XAUTH=${XAUTHORITY-unset}"\n')
        path = f"{bin_}:/usr/bin:/bin"
        self.start(PATH=path).wait(20)
        self.assertIn("seen DISPLAY=:7 WAYLAND=wayland-3 XAUTH=/x/auth", self.log.read_text())
        size = self.log.stat().st_size
        self.start(PATH=path, DISPLAY=":1").wait(20)
        self.assertIn("seen DISPLAY=:1 WAYLAND=unset XAUTH=unset", self.log.read_text()[size:], "a display of its own is kept")

    def watch(self, finish: bool, stay: float, wait: float) -> str:
        (self.data / "load-watch.sh").write_text(diag.watch_script_text([self.fake_vstenv], after=3))
        _fake_host(self.wine, finish=finish, stay=stay)
        proc = self.start(); proc.wait(stay + 20)
        deadline = time.time() + wait
        while time.time() < deadline and not self.calls.exists(): time.sleep(0.3)
        return self.calls.read_text() if self.calls.exists() else ""

    def test_a_stuck_load_is_looked_at(self):
        got = self.watch(finish=False, stay=8, wait=10)
        self.assertIn(f"snapshot --pid ", got); self.assertIn(f"--format VST3 --plugin {self.plugin}", got)
        self.assertNotIn("--gone", got)

    def test_a_finished_load_is_left_alone(self):
        self.assertEqual(self.watch(finish=True, stay=5, wait=8), "")

    def test_a_host_that_ended_without_finishing_still_gets_its_trace(self):
        got = self.watch(finish=False, stay=0, wait=8)
        self.assertIn("--gone", got)


PROBE = """clock\t1000.0\t100
proc\t500\tS 400 500 500 0 -1 0 0 0 0 0 0 0 0 20 0 30 0 0 80000 0\tC:\\Program Files\\Vendor\\Host.exe --flag
proc\t501\tS 500 500 500 0 -1 0 0 0 0 0 0 0 0 20 0 3 0 0 80000 0\tC:\\Program Files\\Vendor\\Licence Helper.exe
proc\t502\tS 1 500 500 0 -1 0 0 0 0 0 0 0 0 20 0 3 0 0 10000 0\tC:\\windows\\system32\\services.exe
thread1\t500\t500\tHost.exe\tfutex_wait_queue\tS 400 0 0 0 0 0 0 0 0 0 10 10 0
thread1\t500\t510\tAuthThread\tdo_sys_poll\tS 400 0 0 0 0 0 0 0 0 0 0 0 0
thread1\t500\t511\tSpinner\t0\tR 400 0 0 0 0 0 0 0 0 0 100 0 0
thread2\t500\t500\tHost.exe\tfutex_wait_queue\tS 400 0 0 0 0 0 0 0 0 0 10 10 0
thread2\t500\t510\tAuthThread\tdo_sys_poll\tS 400 0 0 0 0 0 0 0 0 0 0 0 0
thread2\t500\t511\tSpinner\t0\tR 400 0 0 0 0 0 0 0 0 0 195 0 0
module\t500\t/home/u/.local/share/vstenv/prefix/drive_c/Program Files/Vendor/Host.exe
module\t500\t/home/u/.local/share/vstenv/prefix/drive_c/windows/system32/msvcp140.dll
module\t500\t/opt/wine/lib/wine/x86_64-windows/kernel32.dll
sock\t500\tsocket:[777]
sock\t500\tsocket:[778]
net\ttcp\t0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000 1000 0 778 1
net\ttcp\t1: 0A00020F:C350 22D8B85D:01BB 02 00000000:00000000 00:00000000 00000000 1000 0 777 1
net\ttcp\t2: 0A00020F:C351 22D8B85D:01BB 01 00000000:00000000 00:00000000 00000000 1000 0 999 1
"""

class SnapshotTest(unittest.TestCase):
    def describe(self, wins):
        return diag.describe(diag.parse_probe(PROBE), {500}, wins, screens=[(0, 0, 1920, 1080)], wine_own={"services.exe"})

    def test_what_it_waits_on_in_words(self):
        text = self.describe([{"title": "Activate Some Synth", "class": "host.exe", "x": 5000, "y": 40, "width": 400, "height": 300,
                               "mapped": True, "override_redirect": False, "state": [], "type": ["dialog"]}])
        self.assertIn("Host.exe (pid 500), running 200 s", text)
        self.assertIn('"Activate Some Synth" [host.exe] 400x300 at 5000,40, shown, dialog, OFF every screen', text)
        self.assertIn("Licence Helper.exe (its child)", text); self.assertIn("Wine's own: services.exe", text)
        self.assertIn("1 BUSY", text); self.assertIn("busy: Spinner (95% of a core)", text)
        self.assertIn("waiting for input or the network (AuthThread)", text)
        self.assertIn("its own DLLs  Program Files/Vendor/Host.exe", text)
        self.assertIn("Windows DLLs from the prefix: msvcp140.dll", text); self.assertNotIn("kernel32", text)
        self.assertIn("93.184.216.34:443 connecting", text, "a server that does not answer")
        self.assertIn("listening on 127.0.0.1:8080", text)
        self.assertNotIn("C351", text, "a connection of another process is not its")

    def test_a_title_naming_a_file_does_not_travel(self):
        text = self.describe([{"title": "My Song.rpp - REAPER", "class": "", "x": 0, "y": 0, "width": 10, "height": 10,
                               "mapped": False, "override_redirect": True, "state": [], "type": []}])
        self.assertNotIn("My Song", text); self.assertIn("NOT shown", text); self.assertIn("unmanaged", text)

    def test_no_window_and_no_display(self):
        self.assertIn("no window at all", self.describe([]))
        self.assertIn("could not be read", self.describe(None))

    def test_gone(self):
        self.assertIn("no longer running", diag.describe(diag.parse_probe(PROBE), {12345}, [], None))


class SavedSnapshotTest(TempData):
    def test_the_two_newest_are_kept_and_scrubbed(self):
        home = str(Path.home())
        for i in range(3):
            with mock.patch.object(diag, "snapshot", lambda p, pids, i=i: f"take {i} {home}/secret\n"):
                diag.save_snapshot(None, "VST3", "Some Synth", {1}, "stuck")
        text = diag.snapshot_for("VST3", "Some Synth")
        self.assertNotIn("take 0", text); self.assertIn("take 1", text); self.assertIn("take 2", text)
        self.assertNotIn(home, text)
        self.assertEqual(diag.snapshot_for("VST3", "Some Synth", since=time.time() + 60), "")


def _real_build():
    """Wine's own DLLs, only read: in a whole run the home folder is a temporary one (test_000_isolate)."""
    import glob, pwd
    b = wine.installed_build()
    if b: return b
    hits = sorted(glob.glob(pwd.getpwuid(os.getuid()).pw_dir + "/.local/share/vstenv/wine/wine-*/lib/wine/x86_64-windows/d2d1.dll"))
    return WineBuild(Path(hits[-1]).parents[3]) if hits else None

_BUILD = _real_build()

@unittest.skipUnless(_BUILD and (_BUILD.root / "lib/wine/x86_64-windows/d2d1.dll").exists(), "needs the Wine build")
class ImportsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name)
        self.p = Prefix(root / "prefix", _BUILD); self.sys = self.p.drive_c / "windows/system32"; self.sys.mkdir(parents=True)
        self.app = self.p.drive_c / "Program Files/Vendor"; self.app.mkdir(parents=True)
        self.wine = _BUILD.root / "lib/wine/x86_64-windows"
    def tearDown(self): self.tmp.cleanup()

    def test_wines_own_dlls_need_nothing_more(self):
        shutil.copy(self.wine / "d2d1.dll", self.app / "plugin.dll")
        res = diag.import_problems(self.p, self.app / "plugin.dll")
        self.assertEqual(res["missing"], []); self.assertEqual(res["functions"], [])
        self.assertIn("every DLL and function it needs is there", diag.imports_words(res))

    def test_a_missing_dll_and_a_missing_function(self):
        # Wine's d2d1 asks d3d10_1 and kernel32 for things: a d3d10_1 nowhere, a "kernel32" beside it that is not one
        p = self.p; build = self.tmp.name + "/wine"
        shutil.copytree(_BUILD.root / "lib/wine/x86_64-windows", Path(build) / "lib/wine/x86_64-windows",
                        ignore=lambda d, names: [n for n in names if n.lower() == "d3d10_1.dll"])
        p = Prefix(self.p.path, WineBuild(Path(build)))
        shutil.copy(self.wine / "d2d1.dll", self.app / "plugin.dll")
        shutil.copy(self.wine / "sensapi.dll", self.app / "kernel32.dll")
        res = diag.import_problems(p, self.app / "plugin.dll")
        self.assertIn(("d3d10_1.dll", "plugin.dll"), res["missing"])
        self.assertTrue(any(d == "kernel32.dll" for d, _, _ in res["functions"]))
        words = diag.imports_words(res)
        self.assertIn("MISSING DLLs (it cannot start without them): d3d10_1.dll (needed by plugin.dll)", words)
        self.assertIn("a problem only if called", words)

    def test_facts(self):
        shutil.copy(self.wine / "d2d1.dll", self.app / "plugin.dll")
        facts = diag.file_facts(self.app / "plugin.dll")
        self.assertTrue(facts.startswith("plugin.dll: "), facts); self.assertIn("64-bit", facts); self.assertIn("MB, its date", facts)
        self.assertEqual(diag.file_facts(self.app / "gone.dll"), "the file is gone")

    def test_a_bundles_binary(self):
        inner = self.app / "Synth.vst3/Contents/x86_64-win/Synth.vst3"; inner.parent.mkdir(parents=True)
        shutil.copy(self.wine / "d2d1.dll", inner)
        self.assertEqual(diag.binary_of(self.p, "VST3", str(self.app / "Synth.vst3")), inner)


class CondenseTraceTest(unittest.TestCase):
    def test_wines_own_loads_are_counted_and_exceptions_keep_their_code(self):
        text = "\n".join([
            '0024:trace:loaddll:build_module Loaded L"C:\\\\windows\\\\system32\\\\kernel32.dll" at 00006FFFFF000000: builtin',
            '0024:trace:loaddll:build_module Loaded L"C:\\\\windows\\\\system32\\\\user32.dll" at 00006FFFFE000000: builtin',
            '0024:trace:loaddll:build_module Loaded L"C:\\\\Program Files\\\\Vendor\\\\Synth.dll" at 0000000180000000: native',
            '0024:trace:seh:dispatch_exception code=e06d7363 (C++ exception) flags=1 addr=000000018001234',
            '0024:trace:seh:dispatch_exception rax=0000000000000000 rbx=0000000000bf0000',
            '0024:trace:seh:call_seh_handlers handler at 0000000000BF1010 returned 0',
            '0024:trace:loaddll:free_modref Unloaded module L"C:\\\\Program Files\\\\Vendor\\\\Synth.dll" : native',
            "Error while initializing the Wine plugin host:"]) + "\n"
        out = crashlog.condense(text)
        self.assertIn("(2 of Wine's own DLLs loaded)", out)
        self.assertIn("loaded C:\\Program Files\\Vendor\\Synth.dll at 0000000180000000 (native)", out)
        self.assertIn("code=e06d7363", out); self.assertNotIn("rax=", out); self.assertNotIn("call_seh_handlers", out)
        self.assertIn("unloaded C:\\Program Files\\Vendor\\Synth.dll", out)
        self.assertIn("Error while initializing", out)


if __name__ == "__main__": unittest.main()
