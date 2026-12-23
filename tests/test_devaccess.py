import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vstenv import devaccess

OUT = """17cc|hid|/dev/hidraw7|0|Native Instruments Maschine Mikro MK3
17cc|hid|/dev/hidraw8|1|Native Instruments Maschine Mikro MK3
17cc|usb|/dev/bus/usb/003/012|0|Maschine Mikro MK3
0819|usb|/dev/bus/usb/001/009|0|Steinberg eLicenser
rule:ni=0
rule:elicenser=0
pkexec=1
"""
NI, EL = devaccess.NI, devaccess.ELICENSER

class DevAccessTest(unittest.TestCase):
    def test_parse_sorts_by_vendor(self):
        s = devaccess.parse(OUT)
        self.assertEqual(len(s["ni"]["nodes"]), 3); self.assertEqual(len(s["elicenser"]["nodes"]), 1)
        self.assertTrue(s["pkexec"]); self.assertFalse(s["ni"]["rule"])
        self.assertEqual(devaccess.names(s["ni"]), ["Native Instruments Maschine Mikro MK3", "Maschine Mikro MK3"])

    def test_what_counts_per_kind(self):
        s = devaccess.parse(OUT)
        self.assertEqual([n.path for n in devaccess.blocked(NI, s["ni"])], ["/dev/hidraw7"])      # NI: hidraw only
        self.assertEqual([n.path for n in devaccess.blocked(EL, s["elicenser"])], ["/dev/bus/usb/001/009"])
        ok, line = devaccess.summary(EL, s["elicenser"]); self.assertFalse(ok); self.assertIn("eLicenser Control Center", line)
        s = devaccess.parse(OUT.replace("hidraw7|0", "hidraw7|1"))
        self.assertTrue(devaccess.summary(NI, s["ni"])[0])
        self.assertEqual(devaccess.summary(EL, devaccess.parse("pkexec=1\n")["elicenser"]), (True, "none plugged in"))

    def test_rule_in_place_says_replug(self):
        s = devaccess.parse(OUT.replace("rule:elicenser=0", "rule:elicenser=1"))
        ok, line = devaccess.summary(EL, s["elicenser"]); self.assertFalse(ok); self.assertIn("plug it in again", line)

    def test_offer_once_per_kind(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(devaccess.paths, "DATA", Path(d)):
            st = devaccess.parse(OUT)
            self.assertEqual([k.id for k in devaccess.to_offer(st)], ["ni", "elicenser"])
            devaccess.decline(NI)
            self.assertEqual([k.id for k in devaccess.to_offer(st)], ["elicenser"])
            st = devaccess.parse(OUT.replace("rule:elicenser=0", "rule:elicenser=1"))
            self.assertEqual(devaccess.to_offer(st), [])
            self.assertEqual(devaccess.to_offer(devaccess.parse(OUT.replace("pkexec=1", "pkexec=0"))), [])

    def test_enable_writes_the_kinds_rule(self):
        cp = mock.Mock(returncode=126, stderr="", stdout="")
        with mock.patch.object(devaccess, "status", return_value=devaccess.parse(OUT)), \
             mock.patch.object(devaccess.host, "run", return_value=cp) as run:
            ok, msg = devaccess.enable(EL)
        self.assertFalse(ok); self.assertIn("cancelled", msg)
        script = run.call_args[0][0][3]
        self.assertIn("/etc/udev/rules.d/70-vstenv-elicenser.rules", script)
        self.assertIn('ATTR{idVendor}=="0819"', script); self.assertNotIn("17cc", script)

if __name__ == "__main__":
    unittest.main()
