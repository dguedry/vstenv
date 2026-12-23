import tempfile
import unittest
from pathlib import Path

from vstenv import winid

SYSTEM = """WINE REGISTRY Version 2
[Software\\\\Microsoft\\\\Cryptography] 1797992178
"MachineGuid"="1f61ed51-d6f2-4403-8ef9-b5fbfff051c0"

[Software\\\\Microsoft\\\\Windows\\\\CurrentVersion] 1797992178
"CommonFilesDir"="C:\\\\Program Files\\\\Common Files"
"FirstInstallDateTime"=hex:{v}
"ProgramFilesDir"="C:\\\\Program Files"

[Software\\\\Wow6432Node\\\\Microsoft\\\\Windows\\\\CurrentVersion] 1797992178
"FirstInstallDateTime"=hex:{v}
"""

class FakePrefix:
    def __init__(self, d, value="21,81,7c,23", user=""):
        self.path = Path(d); self.exists = True; self.imported = []
        (self.path / "system.reg").write_text(SYSTEM.replace("{v}", value))
        (self.path / "user.reg").write_text("WINE REGISTRY Version 2\n" + user)
    def reg_import(self, text, name):
        self.imported.append(text); return 0

class WinIdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.d = self.tmp.name
    def tearDown(self): self.tmp.cleanup()

    def test_wines_value_is_shared(self):
        p = FakePrefix(self.d)
        self.assertEqual(winid.current(p), winid.WINE_DEFAULT)
        self.assertTrue(winid.shared(p))
        self.assertFalse(winid.shared(FakePrefix(self.d, "fd,b5,4a,54")))

    def test_own_value_follows_the_machine_guid_and_looks_like_a_date(self):
        a = winid.own_value("guid-a")
        self.assertEqual(a, winid.own_value("guid-a"))
        self.assertNotEqual(a, winid.own_value("guid-b"))
        v = int.from_bytes(a, "little"); date, time_ = v >> 16, v & 0xffff
        self.assertTrue(2016 <= 1980 + (date >> 9) <= 2025)
        self.assertTrue(1 <= (date >> 5) & 15 <= 12 and 1 <= date & 31 <= 28)
        self.assertTrue(time_ >> 11 < 24 and (time_ >> 5) & 63 < 60)
        for i in range(200): self.assertNotEqual(winid.own_value(str(i)), winid.WINE_DEFAULT)

    def test_ensure_writes_both_views_from_the_machine_guid(self):
        p = FakePrefix(self.d)
        self.assertEqual(winid.machine_guid(p), "1f61ed51-d6f2-4403-8ef9-b5fbfff051c0")
        self.assertTrue(winid.ensure(p))
        text = p.imported[0]
        want = ",".join(f"{b:02x}" for b in winid.own_value("1f61ed51-d6f2-4403-8ef9-b5fbfff051c0"))
        self.assertEqual(text.count(f'"FirstInstallDateTime"=hex:{want}'), 2)
        self.assertIn(r"[HKEY_LOCAL_MACHINE\Software\Wow6432Node\Microsoft\Windows\CurrentVersion]", text)

    def test_ensure_leaves_an_own_value_alone(self):
        p = FakePrefix(self.d, "fd,b5,4a,54")
        self.assertFalse(winid.ensure(p)); self.assertEqual(p.imported, [])

    def test_an_xln_authorization_keeps_the_shared_value_until_asked(self):
        p = FakePrefix(self.d, user="[Software\\\\XLN Audio\\\\XLN Online Installer] 1797992178\n\"Activation\"=hex:01\n")
        self.assertTrue(winid.xln_activated(p))
        self.assertFalse(winid.ensure(p)); self.assertEqual(p.imported, [])
        ok, detail, fix = winid.status(p)
        self.assertFalse(ok); self.assertIn("XLN", detail); self.assertEqual(fix, "vstenv winid new")
        self.assertEqual(winid.set_own(p), 0); self.assertEqual(len(p.imported), 1)

    def test_status_ok_without_xln(self):
        self.assertTrue(winid.status(FakePrefix(self.d))[0])
        self.assertEqual(winid.status(FakePrefix(self.d, "fd,b5,4a,54")), (True, "", ""))

if __name__ == "__main__":
    unittest.main()
