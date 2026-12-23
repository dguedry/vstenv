"""WinSW services under Wine (#50: the UJAM App's Install Service).

WinSW registers its service through WMI, which Wine Mono lacks, so `winsw
install` fails and the vendor's app waits for a service that never comes.
vstenv registers its own vstenv-winsw.exe in WinSW's place, under the XML's id.
"""
import tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import launchwait, winefixes, winsw
from vstenv.wine import Prefix, WineBuild

UJAM_XML = """<service>
\t<id>ujaminstallservice.exe</id>
\t<name>UJAM Install Service</name>
\t<description>Make installations of UJAM Plugins smooth</description>
\t<executable>C:\\Program Files\\UJAM\\UJAM-Service\\node.exe</executable>
\t<argument>--harmony</argument>
\t<workingdirectory>C:\\Program Files\\UJAM\\UJAM-Service</workingdirectory>
</service>"""

SYSTEM_REG = """WINE REGISTRY Version 2

[System\\\\ControlSet001\\\\Services\\\\BITS] 1790357456
"ImagePath"=str(2):"C:\\\\windows\\\\system32\\\\svchost.exe -k netsvcs"

[System\\\\ControlSet001\\\\Services\\\\%s] 1790357456
"DisplayName"="X"
"ImagePath"=str(2):"C:\\\\windows\\\\system32\\\\vstenv-winsw.exe \\"C:\\\\Program Files\\\\Gone\\\\daemon\\\\gone.xml\\""
"""


class WinSWTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); t = Path(self.tmp.name)
        self.p = Prefix(t / "prefix", WineBuild(t / "wine"))
        self.daemon = self.p.drive_c / "Program Files/UJAM/UJAM-Service/daemon"
        self.daemon.mkdir(parents=True)
        (self.daemon / "ujaminstallservice.xml").write_text(UJAM_XML)
        (self.daemon / "ujaminstallservice.exe").write_bytes(b"MZ winsw")
        self.exe = t / "vstenv-winsw.exe"; self.exe.write_bytes(b"MZ host")
        self.write_reg("gone.exe")
        self.sc = []
        def sc(*args):
            self.sc.append(args)
            if args[0] == "create":      # services.exe writes the key; stand in for it
                with open(self.p.path / "system.reg", "a") as f:
                    f.write(f'\n[System\\\\ControlSet001\\\\Services\\\\{args[1]}] 1\n"ImagePath"=str(2):"x"\n')
            return ""
        self.patch = mock.patch.object(self.p, "sc", side_effect=sc); self.patch.start()
        winsw._reg_cache.clear()

    def write_reg(self, name):
        self.p.path.mkdir(parents=True, exist_ok=True)
        (self.p.path / "system.reg").write_text(SYSTEM_REG % name)

    def tearDown(self):
        self.patch.stop(); self.tmp.cleanup()

    def test_finds_the_service_node_windows_set_up(self):
        [s] = winsw.find(self.p)
        self.assertEqual((s["id"], s["name"]), ("ujaminstallservice.exe", "UJAM Install Service"))
        self.assertEqual(s["description"], "Make installations of UJAM Plugins smooth")

    def test_an_xml_without_its_winsw_copy_is_not_a_service(self):
        (self.daemon / "ujaminstallservice.exe").unlink()
        self.assertEqual(winsw.find(self.p), [])

    def test_reads_registered_services_from_system_reg(self):
        regs = winsw.registered(self.p)
        self.assertEqual(regs["bits"], "C:\\windows\\system32\\svchost.exe -k netsvcs")
        self.assertEqual(winsw._xml_of(regs["gone.exe"]), "C:\\Program Files\\Gone\\daemon\\gone.xml")
        self.assertIsNone(winsw._xml_of(regs["bits"]), "someone else's service is never ours")

    def test_registered_under_the_xml_id_and_started(self):
        with mock.patch.object(winsw, "source", return_value=self.exe):
            self.assertEqual(winsw.ensure(self.p), ["ujaminstallservice.exe"])
        self.assertEqual(winsw.target(self.p).read_bytes(), b"MZ host")
        create = next(a for a in self.sc if a[0] == "create")
        self.assertEqual(create, ("create", "ujaminstallservice.exe", "binPath=",
                                  'C:\\windows\\system32\\vstenv-winsw.exe "C:\\Program Files\\UJAM\\UJAM-Service\\daemon\\ujaminstallservice.xml"',
                                  "start=", "auto", "DisplayName=", "UJAM Install Service"))
        self.assertIn(("start", "ujaminstallservice.exe"), self.sc)
        # the gone service's XML was deleted: it goes
        self.assertIn(("delete", "gone.exe"), self.sc)
        self.sc.clear()
        winsw.ensure(self.p, clean=False)
        self.assertEqual(self.sc, [], "a registered service is left alone")

    def test_nothing_until_the_wine_fixes_carry_it(self):
        with mock.patch.object(winsw, "source", return_value=None):
            self.assertEqual(winsw.ensure(self.p, clean=False), [])
        self.assertEqual(self.sc, [])

    def test_a_service_registered_another_way_is_left_alone(self):
        self.write_reg("ujaminstallservice.exe")
        with mock.patch.object(winsw, "source", return_value=self.exe):
            self.assertEqual(winsw.ensure(self.p, clean=False), [])
        self.assertEqual(self.sc, [])

    def test_while_a_program_is_open_old_services_are_not_removed(self):
        with mock.patch.object(winsw, "source", return_value=self.exe):
            winsw.ensure(self.p, clean=False)
        self.assertNotIn(("delete", "gone.exe"), self.sc)


class WiringTest(unittest.TestCase):
    def test_checked_while_the_program_is_open_and_stops_when_it_closes(self):
        alive = iter([{1}, {1}, set()])
        with mock.patch.object(winsw, "ensure", side_effect=[[], ["ujaminstallservice.exe"]]) as e:
            got = launchwait.register_new_services(object(), lambda: next(alive), sleep=lambda s: None)
        self.assertEqual(got, ["ujaminstallservice.exe"]); self.assertEqual(e.call_count, 2)

    def test_after_every_install_too(self):
        src = Path("vstenv/setup.py").read_text()
        self.assertIn("winsw.ensure(p, r)", src)
        self.assertLess(src.index("winsw.ensure(p, r)"), src.index("CHANGE_SIG.read_text() == sig"),
                        "the install signature does not see Program Files\\<vendor>")

    def test_shipped_and_built(self):
        self.assertIn(winsw.EXE, winefixes.FIXES)
        sh = Path("scripts/build-wine-fixes.sh").read_text()
        self.assertIn("tools/winswhost/winswhost.c", sh)

    def test_the_host_does_what_winsw_does(self):
        src = Path("tools/winswhost/winswhost.c").read_text()
        for needle in ('L"executable"', 'L"argument"', 'L"arguments"', 'L"workingdirectory"', "<env ", "%BASE%",
                       "StartServiceCtrlDispatcherW", "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE", "SERVICE_CONTROL_STOP",
                       'L"out"', 'L"err"'):
            self.assertIn(needle, src)


if __name__ == "__main__":
    unittest.main()


class ProgramLogTest(unittest.TestCase):
    """A program's Wine output is kept (the UJAM App closed itself mid-install,
    2026-12-13, and nothing said why: the output went to /dev/null)."""
    def test_each_launch_keeps_the_one_before(self):
        import types
        from vstenv import paths, programs
        with tempfile.TemporaryDirectory() as d, mock.patch.object(paths, "LOGS", Path(d)):
            prog = types.SimpleNamespace(exe="C:\\Program Files\\UJAM\\UJAM\\UJAM.exe", name="UJAM")
            first = programs.program_log(prog)
            self.assertEqual(first.name, "program-UJAM.log")
            first.write_text("wine: Unhandled page fault")
            programs.program_log(prog)
            self.assertEqual((Path(d) / "program-UJAM.log.1").read_text(), "wine: Unhandled page fault")

    def test_run_passes_it_to_wine(self):
        src = Path("vstenv/programs.py").read_text()
        self.assertIn("log = program_log(prog)", src); self.assertIn("env=env, log=log)", src)
