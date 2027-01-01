import re
import unittest
from pathlib import Path

from vstenv import winefixes


class PowerShellShimTest(unittest.TestCase):
    """Wine's powershell.exe stub exits 0 for anything, so electron-builder
    installers were told their app was always running (Softube Central,
    2026-10-30). Disabling PowerShell for them broke the Softube Helper's
    service scripts, which rely on the stub's "success". The shim answers the
    process question honestly and keeps the stub's answer for the rest."""

    SRC = Path("tools/psshim/powershell.c")

    def test_shipped_in_both_bitnesses(self):
        self.assertIn("powershell.exe", winefixes.FIXES)
        self.assertIn("i386-windows/powershell.exe", winefixes.FIXES)

    def test_folders_in_names_land_under_lib_wine(self):
        import types
        b = types.SimpleNamespace(root=Path("/w"))
        self.assertEqual(winefixes.dest(b, "dcomp.dll"), Path("/w/lib/wine/x86_64-windows/dcomp.dll"))
        self.assertEqual(winefixes.dest(b, "i386-windows/powershell.exe"), Path("/w/lib/wine/i386-windows/powershell.exe"))

    def test_source_answers_the_process_question_and_stubs_the_rest(self):
        src = self.SRC.read_text()
        for needle in ("Win32_Process", "StartsWith(", "QueryFullProcessImageNameW", "Stop-Process", "log_line(L\"stub\""):
            self.assertIn(needle, src)

    def test_service_scripts_are_carried_out_not_stubbed(self):
        """The stub's success for Softube's service.ps1 stop/start left the old
        daemon running and the service on a deleted exe ("Installer Daemon is
        outdated", 2026-10-30)."""
        src = self.SRC.read_text()
        for needle in ("ControlService(svc, SERVICE_CONTROL_STOP", "ChangeServiceConfigW", "CreateServiceW",
                       "StartServiceW", "DeleteService", 'quoted_after(text, L"$name")', 'quoted_after(text, L"$pace")'):
            self.assertIn(needle, src)

    def test_start_with_a_path_is_carried_out(self):
        """`start "C:\\...\\Kontakt 8\\/Kontakt 8.exe"`: Native Access opening a product."""
        src = self.SRC.read_text()
        self.assertIn("static int start_path(", src); self.assertIn("rc = start_path(text)", src)

    def test_start_process_is_carried_out(self):
        """Minimal Hub installs its products through `Start-Process` in a script
        it runs elevated via PowerShell (2026-11-04); the stub's success meant
        "installed" with nothing run and the download deleted."""
        src = self.SRC.read_text()
        for needle in ("Start-Process", "-FilePath", "-ArgumentList", "CreateProcessW", "WaitForSingleObject",
                       "GetExitCodeProcess", "start_process_script", "start_process_command",
                       "SHCreateDirectoryExW", "DeleteFileW", 'L"install script"', 'L"start-process"'):
            self.assertIn(needle, src)
        # a -Command without -Wait must not block on the program it started
        self.assertIn('find_ci(text, L"-Wait") != NULL', src)
        # the stub answer still comes last, after every understood form
        self.assertLess(src.index("start_process_command()) >= 0"), src.index('log_line(L"stub"'))

    def test_a_bare_command_is_a_command(self):
        """`powershell.exe Start-Process ... -Verb runAs -Wait`, with no -Command:
        PowerShell runs the first argument that is not one of its switches as the
        command. The shim answered it with the stub's success, so the UJAM App's
        Install Service was never set up (#50: "Could not connect to Installation
        Service"); a -File or an encoded command is still not taken for one."""
        src = self.SRC.read_text()
        bare = src[src.index("No -Command"):]
        for needle in ('L"-WindowStyle"', 'L"-ExecutionPolicy"', 'L"-File"', 'L"-EncodedCommand"'):
            self.assertIn(needle, bare[:1500])

    def test_a_web_address_is_opened_in_the_browser(self):
        """`Start "https://..."`, mostly as -EncodedCommand: how the "open" package of
        Electron apps shows a sign-in page. The stub's success opened nothing."""
        src = self.SRC.read_text()
        for needle in ("static int open_link(", 'L"::Start("', 'L"explorer.exe"', "ShellExecuteW(NULL", 'what = L"link"'):
            self.assertIn(needle, src)
        self.assertLess(src.index("open_link(cmd)) >= 0"), src.index("start_process_command()) >= 0"))

    def test_a_signature_is_only_valid_when_everything_holds(self):
        """electron-updater asks who signed an update before running it. WinVerifyTrust alone
        called a made-up certificate and a signature moved to another file valid under Wine
        (2026-12-28), so all four checks must hold before Status 0."""
        src = self.SRC.read_text()
        self.assertIn("if (rc == 0 && errors == 0 && whole && subject) { status = 0;", src)
        self.assertEqual(src.count("status = 0;"), 1)
        for needle in ("DWORD errors = ~0u;", "int whole = 0;", "szOID_PKIX_KP_CODE_SIGNING",
                       "szOID_RSA_messageDigest", "prov->csSigners == 1", "return ok && found == 1;"):
            self.assertIn(needle, src)
        self.assertLess(src.index("signature(cmd)) >= 0"), src.index("open_link(cmd)) >= 0"))

    def test_code_signing_roots_are_whole_fingerprints(self):
        src = self.SRC.read_text()
        table = src[src.index("code_roots[] ="):]
        prints = re.findall(r'L"([^"]*)"', table[:table.index("};")])
        self.assertEqual(len(prints), 13)
        self.assertEqual(len(set(prints)), 13)
        for fp in prints:
            self.assertRegex(fp, r"^[0-9A-F]{64}$")

    def test_build_script_tags_it_as_a_wine_builtin(self):
        sh = Path("scripts/build-wine-fixes.sh").read_text()
        self.assertIn("tools/psshim/powershell.c", sh)
        self.assertIn("Wine builtin DLL", sh)
        self.assertIn("i686-w64-mingw32-gcc", sh)
        self.assertEqual(sh.count("-ladvapi32 -lshell32"), 2)

    def test_nothing_disables_powershell_any_more(self):
        for f in ("vstenv/programs.py", "vstenv/quirks.py"):
            self.assertNotIn("powershell.exe=d", Path(f).read_text())


class PowerShellVersionTest(unittest.TestCase):
    """Waves Central V17 asks `'{0}.{1}' -f $PSVersionTable.PSVersion.Major,
    $PSVersionTable.PSVersion.Minor` as it starts; the stub printed nothing and
    it stopped with "Waves Central cannot access PowerShell" (2026-12-15)."""

    def test_version_question_is_answered_with_windows_powershell_5_1(self):
        src = PowerShellShimTest.SRC.read_text()
        self.assertIn('find_ci(cmd, L"$PSVersionTable")', src)
        self.assertIn('"5.1\\r\\n"', src)
        self.assertIn("STD_OUTPUT_HANDLE", src)
        # answered before the stub's silent success
        self.assertLess(src.index("ps_version(cmd)) >= 0"), src.index('log_line(L"stub"'))
