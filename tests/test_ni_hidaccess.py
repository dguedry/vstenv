import unittest
from unittest import mock

from vstenv.vendors.ni import hidaccess

OUT = """hid|/dev/hidraw7|0|Native Instruments Maschine Mikro MK3
hid|/dev/hidraw8|1|Native Instruments Maschine Mikro MK3
usb|/dev/bus/usb/003/012|0|Maschine Mikro MK3
pkexec=1
rule=0
"""

class HidAccessTest(unittest.TestCase):
    def test_parse(self):
        s = hidaccess.parse(OUT)
        self.assertEqual(len(s["nodes"]), 3); self.assertTrue(s["pkexec"]); self.assertFalse(s["rule"])
        self.assertEqual(s["nodes"][0].path, "/dev/hidraw7"); self.assertFalse(s["nodes"][0].usable)
        self.assertEqual(hidaccess.names(s), ["Native Instruments Maschine Mikro MK3", "Maschine Mikro MK3"])

    def test_only_hid_files_count(self):
        s = hidaccess.parse(OUT)
        self.assertEqual([n.path for n in hidaccess.blocked(s)], ["/dev/hidraw7"])
        ok, line = hidaccess.summary(s); self.assertFalse(ok); self.assertIn("1 of its device files", line)
        s = hidaccess.parse(OUT.replace("hidraw7|0", "hidraw7|1"))
        self.assertEqual(hidaccess.summary(s)[0], True)           # the read-only usb file alone is fine
        self.assertTrue(hidaccess.summary(hidaccess.parse("usb|/dev/bus/usb/1/2|0|Komplete Audio 6\npkexec=1\n"))[0])
        self.assertEqual(hidaccess.summary(hidaccess.parse("pkexec=1\nrule=0\n")), (True, "none plugged in"))

    def test_rule_in_place_says_replug(self):
        ok, line = hidaccess.summary(hidaccess.parse(OUT.replace("rule=0", "rule=1")))
        self.assertFalse(ok); self.assertIn("plug it in again", line)

    def test_offer_only_when_blocked_without_rule(self):
        with mock.patch.object(hidaccess, "DECLINED") as dec, mock.patch.object(hidaccess, "status") as st:
            dec.exists.return_value = False
            st.return_value = hidaccess.parse(OUT); self.assertTrue(hidaccess.should_offer())
            st.return_value = hidaccess.parse(OUT.replace("rule=0", "rule=1")); self.assertFalse(hidaccess.should_offer())
            st.return_value = hidaccess.parse(OUT.replace("hidraw7|0", "hidraw7|1")); self.assertFalse(hidaccess.should_offer())
            dec.exists.return_value = True; st.return_value = hidaccess.parse(OUT); self.assertFalse(hidaccess.should_offer())

    def test_enable_reports_a_cancelled_prompt(self):
        cp = mock.Mock(returncode=126, stderr="", stdout="")
        with mock.patch.object(hidaccess, "status", return_value=hidaccess.parse(OUT)), \
             mock.patch.object(hidaccess.host, "run", return_value=cp) as run:
            ok, msg = hidaccess.enable()
        self.assertFalse(ok); self.assertIn("cancelled", msg)
        self.assertEqual(run.call_args[0][0][:3], ["pkexec", "sh", "-c"])
        self.assertIn('ATTRS{idVendor}=="17cc"', run.call_args[0][0][3])

if __name__ == "__main__":
    unittest.main()
