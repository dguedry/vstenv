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


if __name__ == "__main__": unittest.main()
