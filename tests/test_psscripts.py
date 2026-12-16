"""PowerShell scripts the stand-in did not understand: listed, cleaned, sent only when told to."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vstenv import checkin, library, psscripts as ps, transfer


def line(app, cmd, script="", when="2026-12-15 10:00:00"): return "\t".join((when, app, cmd, script)) + "\r\n"


class ScriptsTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = Path(t.name)
        self.p = SimpleNamespace(user_dir=self.tmp / "users/me"); self.log = self.p.user_dir / ps.LOG
        self.log.parent.mkdir(parents=True)
        for k, v in (("ON", self.tmp / "on"), ("SENT", self.tmp / "sent.json")):
            m = mock.patch.object(ps, k, v); m.start(); self.addCleanup(m.stop)
        for k, v in (("enabled", lambda: True), ("check_in", lambda *a: None), ("_state", lambda: {"id": "a" * 32}), ("distro", lambda: "fedora")):
            m = mock.patch.object(checkin, k, v); m.start(); self.addCleanup(m.stop)

    def _write(self, *lines, f=None): (f or self.log).write_text("".join(lines), encoding="utf-8")

    def test_each_script_once_newest_first_with_its_text(self):
        self._write(line("Hub.exe", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\\a.ps1 go", "$a = 1⏎Set-Thing"), f=self.log.with_name(self.log.name + ".1"))
        self._write(line("Hub.exe", 'powershell.exe -Command "Get-Service x"'),
                    line("Hub.exe", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\\a.ps1 go", "$a = 1⏎Set-Thing"), "broken line\n")
        got = ps.found(self.p)
        self.assertEqual([(x["command"], x["count"]) for x in got], [("-File C:\\a.ps1 go", 2), ("Get-Service x", 1)])
        self.assertEqual(got[0]["script"], "$a = 1\nSet-Thing")

    def test_known_harmless_ones_are_left_out_but_not_what_comes_with_them(self):
        pre = 'C:\\windows\\system32\\WindowsPowerShell\\v1.0\\powershell.exe -NoProfile -NoLogo -InputFormat Text -ExecutionPolicy Unrestricted -Command "$OutputEncoding = [System.Console]::OutputEncoding = [System.Text.Encoding]::UTF8 ; '
        quiet = [pre + 'Get-CimInstance Win32_bios | select Version, SerialNumber, SMBIOSBIOSVersion"', pre + '(Get-CimInstance Win32_ComputerSystem).HypervisorPresent"',
                 pre + 'Get-CimInstance Win32_ComputerSystemProduct | select UUID | fl"',
                 "powershell.exe (Invoke-WebRequest -UseBasicParsing http://169.254.169.254/latest/dynamic/instance-identity/document).Content",
                 'powershell.exe -noLogo -command "ls -r \\"C:\\users\\me\\x\\" | measure -s Length | Select -ExpandProperty Sum"',
                 "powershell.exe -noLogo -noExit \"Register-WMIEvent -Query 'SELECT * FROM Win32_DeviceChangeEvent' -Action { 1 }\""]
        self._write(*[line("a.exe", q) for q in quiet]); self.assertEqual(ps.found(self.p), [])
        self.assertTrue(ps.status(self.p)[0])
        self._write(line("a.exe", pre + 'Get-CimInstance Win32_bios | select Version ; Restart-Service x"')); self.assertEqual(len(ps.found(self.p)), 1)

    def test_personal_things_are_taken_out(self):
        with mock.patch("vstenv.report.Path.home", return_value=Path("/home/janedoe")), mock.patch("platform.node", return_value="janes-rig"):
            t = ps.clean("& 'C:\\users\\janedoe\\AppData\\Local\\Temp\\nsm2df8.tmp\\a.ps1' -Password hunter2 -Token 'abc def' $pwd = 'x1'; "
                         "irm https://u:p@v.com/a?key=SECRET&b=1 -Headers @{Authorization='Bearer abcdefghijkl'} janes-rig jane@example.org "
                         "ConvertTo-SecureString 'plainpw' -AsPlainText; $licenseKey = \"ABCD-1\"; install 0123456789abcdef0123")
        for bad in ("janedoe", "nsm2df8", "hunter2", "abc def", "x1'", "SECRET", "u:p", "abcdefghijkl", "janes-rig", "example.org", "plainpw", "ABCD-1", "0123456789abcdef"):
            self.assertNotIn(bad, t)
        self.assertIn("ConvertTo-SecureString", t); self.assertIn("https://<login>@v.com/a?<query>", t)
        self.assertEqual(ps.clean("Get-Service -Name Spooler | Stop-Service -Force"), "Get-Service -Name Spooler | Stop-Service -Force")

    def test_what_is_shown_is_what_is_sent_and_only_once(self):
        self._write(line("Hub.exe", 'powershell.exe -Command "Get-Service x"'))
        items = ps.unsent(self.p); shown = ps.preview(items)
        self._write(line("Hub.exe", 'powershell.exe -Command "Get-Service x"'), line("New.exe", "powershell.exe Get-Other"))   # since the window opened
        with mock.patch.object(library, "request") as req: self.assertEqual(ps.send(self.p, items), 1)
        method, path, body = req.call_args.args; self.assertEqual((method, path), ("POST", "/scripts"))
        self.assertEqual([s["app"] for s in body["scripts"]], ["Hub.exe"])
        for s in body["scripts"]: self.assertIn(s["text"], shown)
        self.assertEqual([x["app"] for x in ps.unsent(self.p)], ["New.exe"])

    def test_nothing_goes_by_itself_until_turned_on(self):
        self._write(line("Hub.exe", "powershell.exe Get-X"))
        with mock.patch.object(library, "request") as req:
            self.assertEqual(ps.auto_send(self.p), 0); req.assert_not_called()
            ps.set_enabled(True); self.assertEqual(ps.auto_send(self.p), 1); self.assertEqual(ps.auto_send(self.p), 0)
            self.assertEqual(req.call_count, 1)

    def test_a_refusal_is_said_and_not_counted_as_sent(self):
        self._write(line("Hub.exe", "powershell.exe Get-X"))
        with mock.patch.object(library, "request", side_effect=library.LibraryError("Too many")):
            with self.assertRaisesRegex(RuntimeError, "Too many"): ps.send(self.p)
            ps.set_enabled(True); self.assertEqual(ps.auto_send(self.p), 0)
        self.assertEqual(len(ps.unsent(self.p)), 1)

    def test_health_names_the_program_until_it_was_sent(self):
        self._write(line("Hub.exe", "powershell.exe Get-X"))
        ok, detail, fix = ps.status(self.p); self.assertFalse(ok); self.assertIn("Hub.exe", detail); self.assertIn("vstenv scripts send", fix)
        ps.SENT.write_text(json.dumps({ps.found(self.p)[0]["key"]: "2026-12-15"})); self.assertTrue(ps.status(self.p)[0])

    def test_the_stand_in_writes_what_is_read_here(self):
        src = Path("tools/psshim/powershell.c").read_text()
        self.assertIn(ps.LOG.rsplit("/", 1)[1], src); self.assertIn("0x23ce", src)
        self.assertLess(src.index('log_line(L"stub"'), src.rindex("log_unknown(cmd)"))


if __name__ == "__main__": unittest.main()
