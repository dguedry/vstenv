"""What a shared report must not carry: the login name, in the forms Wine and vendors write it."""
import os, unittest
from pathlib import Path
from unittest import mock

from vstenv import report


class ScrubTest(unittest.TestCase):
    def scrub(self, text):
        with mock.patch("pathlib.Path.home", lambda: Path("/home/alexandra")), \
             mock.patch.dict(os.environ, {"USER": "alexandra", "LOGNAME": "alexandra"}):
            return report.scrub(text)

    def test_what_a_licence_is_tied_to_does_not_travel(self):
        for said, want in (("[1212] [I] wlan0: 02-00-5e-10-00-ff", "[1212] [I] wlan0: <network card>"),
                           ("ether 02:00:5E:10:00:FF up", "ether <network card> up"),
                           ("REQUEST0: " + "-".join(["BEFD4F84"] * 16), "REQUEST0: <id>"),
                           ('<X Fs="' + "a3" * 32 + '"/>', '<X Fs="<id>"/>'),
                           ("[I] 1234567 logged in", "[I] <account> logged in")):
            self.assertEqual(self.scrub(said), want)
        for keep in ("yabridge (git 6a48d8cff59263a650e2b48d421580695a8efdb5)", "2026-12-27 21:14:10.333233 [1212]",
                     "at address 00006FFFFF6B9E82 (thread 01a8)", "3 users logged in"): self.assertEqual(self.scrub(keep), keep)

    def test_the_login_name_is_removed_in_every_form(self):
        out = self.scrub("open C:\\users\\alexandra\\Temp\\x.log\n"
                         "open C:\\Users\\Alexandra\\AppData\\y\n"
                         "copy Z:\\home\\alexandra\\Downloads\\a.exe\n"
                         "load /home/alexandra/.vst3/a.so\n"
                         "owner=alexandra done\n")
        self.assertNotIn("alexandra", out.lower())
        self.assertIn("C:\\users\\<user>\\Temp\\x.log", out)

    def test_ordinary_words_and_public_folders_stay(self):
        out = self.scrub("C:\\users\\Public\\Documents\\lib and alexandrite.dll")
        self.assertIn("C:\\users\\Public\\Documents\\lib", out)
        self.assertIn("alexandrite.dll", out)

    def test_an_email_address_is_removed(self):
        self.assertEqual(self.scrub("signed in as some.one+x@example.co.uk ok"), "signed in as <email> ok")

    def test_a_short_login_name_only_goes_from_paths(self):
        with mock.patch("pathlib.Path.home", lambda: Path("/home/al")), mock.patch.dict(os.environ, {"USER": "al", "LOGNAME": "al"}):
            out = report.scrub("C:\\users\\al\\x and also algorithm, signal")
        self.assertEqual(out, "C:\\users\\<user>\\x and also algorithm, signal")

    def test_a_windows_class_id_stays_and_any_other_id_goes(self):
        i = "0002df01-0000-0000-c000-000000000046"
        line = f"0814:err:ole:com_get_class_object class {{{i}}} not registered"
        self.assertEqual(self.scrub(line), line)
        self.assertIn(i, self.scrub(f"no class object {{{i}}} could be created"))
        for s in (f"MachineGuid={i}", f"device {{{i.upper()}}}", f"HKEY_CLASSES {{{i}}}"): self.assertNotIn(i, self.scrub(s).lower())

    def test_the_computer_name_and_sign_in_links_go(self):
        with mock.patch("platform.node", lambda: "alexandras-pc.lan"):
            self.assertEqual(self.scrub("host=ALEXANDRAS-PC up"), "host=<computer> up")
        with mock.patch("platform.node", lambda: "ubuntu"): self.assertIn("ubuntu", self.scrub("running on ubuntu 24.04"))
        self.assertEqual(self.scrub("open ujam://transfer-authentication-token?token=abc123 now"), "open ujam://transfer-authentication-token?<query> now")
        self.assertNotIn("secret", self.scrub("GET https://me:secret@x.org/a"))
        self.assertNotIn("a1b2c3d4", self.scrub("Authorization: Bearer a1b2c3d4e5f6a7b8c9"))
        for keep in ("0024:trace:seh:dispatch_exception code=c0000005 addr=00006FFFFFB50000", "err:module:import_dll Library X.dll (which is needed by L\"C:\\\\a.exe\") not found",
                     "basic initialization1 done", "what? yes: http://x.org/a"): self.assertEqual(self.scrub(keep), keep)

    def test_the_persons_name_goes_when_a_program_greets_them(self):
        for said, want in (("[License] App activated with a fallback account. Welcome Jane Doe.\nnext", "[License] App activated with a fallback account. Welcome <name>.\nnext"),
                           ("Welcome back, Zo\u00eb O'Neil-Smith!", "Welcome back, <name>!"),
                           ("Signed in as Jane Doe", "Signed in as <name>"),
                           ('{"first_name": "jane", "x": 1}', '{"first_name": "<name>", "x": 1}'),
                           ("Welcome Jane Doe\nowner JANE DOE ok", "Welcome <name>\nowner <name> ok")):
            self.assertEqual(self.scrub(said), want)
        for keep in ("Welcome to Kontakt 8", "Welcome To Kontakt", "welcome screen shown", "Hello node=app-1 heartbeat=20s", "DisplayName=Kontakt 8",
                     "[Hardware] found: External Effect"): self.assertEqual(self.scrub(keep), keep)

    def test_the_name_of_the_login_and_the_machine_identifier_go(self):
        with mock.patch.object(report, "_real_name", lambda: "Jane Doe"):
            self.assertEqual(self.scrub("project by jane doe, 2026"), "project by <name>, 2026")
        self.assertEqual(self.scrub("[Hardware] Machine identifier " + "ab12" * 16), "[Hardware] Machine identifier <id>")


if __name__ == "__main__": unittest.main()
