"""A program whose launcher is gone: followed where it moved, else said plainly
(Arturia MIDI Control Center, 2026-12-26: exit 53 read as "a DLL it needs is missing")."""
import io, tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import crashlog, programs, remedies
from vstenv.wine import Prefix


class LauncherPresentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.p = Prefix(Path(self.tmp.name), build=None)
        (self.p.drive_c / "windows").mkdir(parents=True)

    def put(self, rel):
        f = self.p.drive_c / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(b"MZ"); return f

    def prog(self, exe, **kw):
        return programs.Program(name="MIDI Control Center", exe=exe, workdir=exe.rsplit("\\", 1)[0], **kw)

    def test_there(self):
        self.put("Program Files (x86)/Arturia/MIDI Control Center/MIDI Control Center.exe")
        x = self.prog(r"C:\Program Files (x86)\Arturia\MIDI Control Center\MIDI Control Center.exe")
        self.assertTrue(programs.launcher_present(self.p, x))

    def test_case_differs(self):
        self.put("Program Files (x86)/ARTURIA/MIDI Control Center/MIDI Control Center.exe")
        x = self.prog(r"C:\Program Files (x86)\Arturia\MIDI Control Center\MIDI Control Center.exe")
        self.assertTrue(programs.launcher_present(self.p, x))
        self.assertTrue(x.exe.endswith(r"\Arturia\MIDI Control Center\MIDI Control Center.exe"))   # unchanged: Wine finds it

    def test_moved_to_the_other_program_files(self):
        self.put("Program Files/Arturia/MIDI Control Center/MIDI Control Center.exe")
        x = self.prog(r"C:\Program Files (x86)\Arturia\MIDI Control Center\MIDI Control Center.exe")
        self.assertTrue(programs.launcher_present(self.p, x))
        self.assertEqual(x.exe, r"C:\Program Files\Arturia\MIDI Control Center\MIDI Control Center.exe")
        self.assertEqual(x.workdir, r"C:\Program Files\Arturia\MIDI Control Center")

    def test_gone(self):
        x = self.prog(r"C:\Program Files (x86)\Arturia\MIDI Control Center\MIDI Control Center.exe")
        self.assertFalse(programs.launcher_present(self.p, x))
        self.assertIn("moved or removed", programs.gone_words(x))

    def test_other_drives_and_wine_own_not_judged(self):
        for exe in (r"Z:\media\usb\Tool.exe", r"C:\windows\system32\notepad.exe", "notepad.exe", ""):
            self.assertTrue(programs.launcher_present(self.p, self.prog(exe or "x")), exe)

    def test_run_refuses_a_gone_launcher(self):
        x = self.prog(r"C:\Program Files\Gone\Gone.exe")
        with mock.patch("vstenv.vendors.for_program", return_value=None), \
             mock.patch.object(programs.quirks, "apply"):
            with self.assertRaises(RuntimeError) as c: programs.run(self.p, x)
        self.assertIn("moved or removed", str(c.exception))


class GoneWordsTest(unittest.TestCase):
    def test_diagnose(self):
        log = 'wine: failed to open "C:\\\\Program Files (x86)\\\\Arturia\\\\x.exe"\n'
        d = remedies.diagnose("", 53, log)
        self.assertTrue(any("moved or removed" in s for s in d))
        self.assertFalse(any("DLL" in s for s in d))
        self.assertTrue(any("DLL" in s for s in remedies.diagnose("", 53, "err:module:import_dll Library X.dll not found\n")))

    def test_exit_line(self):
        with tempfile.TemporaryDirectory() as d:
            out = open(Path(d) / "l.log", "ab+"); out.write(b'wine: failed to open "C:\\\\x.exe"\n'); out.flush()
            proc = mock.Mock(); proc.poll.return_value = 53; proc.returncode = 53
            crashlog.watch(proc, out, sleep=lambda s: None).join(5)
            text = (Path(d) / "l.log").read_text()
        self.assertIn("exit code 53 (its program file is not there: moved or removed)", text)


if __name__ == "__main__":
    unittest.main()
