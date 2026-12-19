import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from vstenv import urlschemes

REG = r'''WINE REGISTRY Version 2

[Software\\Classes\\kchub] 1794447550
@="URL:kchub"
"URL Protocol"=""

[Software\\Classes\\kchub\\shell\\open\\command] 1794447550
@="\"C:\\Program Files\\KORG\\KORG Software Pass.exe\" \"%1\""

[Software\\Classes\\sam] 1
"URL Protocol"=""

[Software\\Classes\\sam\\shell\\open\\command] 1
@="\"C:\\Program Files\\Sam\\Sam.exe\" --redirect \"%1\""

[Software\\Classes\\http] 1
"URL Protocol"=""

[Software\\Classes\\http\\shell\\open\\command] 1
@="\"C:\\windows\\system32\\winebrowser.exe\" -nohome \"%1\""

[Software\\Classes\\ownbrowser] 1
"URL Protocol"=""

[Software\\Classes\\ownbrowser\\shell\\open\\command] 1
@="\"C:\\windows\\system32\\winebrowser.exe\" \"%1\""

[Software\\Classes\\gone] 1
"URL Protocol"=""

[Software\\Classes\\gone\\shell\\open\\command] 1
@="\"C:\\Program Files\\Gone\\Gone.exe\" \"%1\""

[Software\\Classes\\middle] 1
"URL Protocol"=""

[Software\\Classes\\middle\\shell\\open\\command] 1
@="\"C:\\Program Files\\Sam\\Sam.exe\" \"%1\" --then"

[Software\\Classes\\Flux-center] 1
@="URL:flux-center"
"URL Protocol"=""

[Software\\Classes\\Flux-center\\shell\\open\\command] 1
@="C:\\Program Files\\Flux\\FluxCenter.app\\Contents\\x64\\FluxCenter.exe %0"

[Software\\Classes\\.txt] 1
@="txtfile"
'''


# A user hive as Wine saves it: an empty string in hex(1): form, and a command in a
# multi-line hex(2): value ("C:\\Program Files\\Cradle\\Cradle Hub.exe" --open "%1").
def _hex(text):
    b = ",".join(f"{x:02x}" for x in (text + "\0").encode("utf-16-le"))
    return b[:60] + "\\\n  " + b[60:]
USER_REG = ('''WINE REGISTRY Version 2

[Software\\\\Classes\\\\app.cradle] 1797700807
@="URL:Cradle Hub"
"URL Protocol"=hex(1):

[Software\\\\Classes\\\\app.cradle\\\\shell\\\\open\\\\command] 1797700807
@="\\"C:\\\\Program Files\\\\Cradle\\\\Cradle Hub.exe\\" \\"%1\\""

[Software\\\\Classes\\\\hexcmd] 1797700807
"URL Protocol"=""

[Software\\\\Classes\\\\hexcmd\\\\shell\\\\open\\\\command] 1797700807
@=hex(2):''' + _hex(r'"C:\Program Files\Cradle\Cradle Hub.exe" --open "%1"') + "\n")

class DiscoveredSchemesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = Path(self.tmp.name)
        (d / "system.reg").write_text(REG)
        for exe in ("Program Files/KORG/KORG Software Pass.exe", "Program Files/Sam/Sam.exe",
                    "Program Files/Flux/FluxCenter.app/Contents/x64/FluxCenter.exe"):
            f = d / "drive_c" / exe; f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(b"MZ")
        def to_host(w):
            return d / "drive_c" / w[3:].replace("\\", "/")
        self.p = SimpleNamespace(path=d, drive_c=d / "drive_c", to_host=to_host,
                                 build=SimpleNamespace(wine=Path("/w/bin/wine")))
    def tearDown(self): self.tmp.cleanup()

    def test_finds_program_schemes_only(self):
        got = {s.scheme: s for s in urlschemes.program_schemes(self.p)}
        self.assertEqual(sorted(got), ["flux-center", "kchub", "sam"])     # not Wine's, not a missing exe, not %1 mid-line
        self.assertEqual(got["kchub"].argv(self.p),
                         ["/w/bin/wine", str(self.p.drive_c / "Program Files/KORG/KORG Software Pass.exe")])
        self.assertEqual(got["sam"].argv(self.p)[-1], "--redirect")
        self.assertEqual(got["kchub"].title, "KORG Software Pass link handler")

    def test_unquoted_path_and_percent_zero(self):
        """FluxCenter registers its sign-in link unquoted, with %0 for the URL: the sign-in
        hung at "You are being redirected" because no handler was made for it."""
        got = {s.scheme: s for s in urlschemes.program_schemes(self.p)}
        self.assertEqual(got["flux-center"].argv(self.p),
                         ["/w/bin/wine", str(self.p.drive_c / "Program Files/Flux/FluxCenter.app/Contents/x64/FluxCenter.exe")])

    def test_hex_url_protocol_in_user_hive(self):
        """Cradle Hub (and UVI Portal) register their sign-in scheme under HKCU with
        "URL Protocol"=hex(1): (an empty string Wine saves as hex): it was not seen."""
        d = Path(self.tmp.name)
        (d / "user.reg").write_text(USER_REG)
        f = d / "drive_c/Program Files/Cradle/Cradle Hub.exe"; f.parent.mkdir(parents=True); f.write_bytes(b"MZ")
        got = {s.scheme: s for s in urlschemes.program_schemes(self.p)}
        self.assertEqual(got["app.cradle"].argv(self.p), ["/w/bin/wine", str(f)])
        self.assertEqual(got["hexcmd"].argv(self.p), ["/w/bin/wine", str(f), "--open"])

    def test_a_vendor_declared_scheme_wins(self):
        self.assertEqual([s.scheme for s in urlschemes.program_schemes(self.p, {"kchub"})], ["flux-center", "sam"])

    def test_split_command(self):
        self.assertEqual(urlschemes._split_command(r'"C:\A B\x.exe" --r "%1"'), [r"C:\A B\x.exe", "--r", "%1"])

    def test_register_new_registers_only_what_is_missing(self):
        """#50: the UJAM App registers ujam:// when it first runs; a pass while it
        is open must hand the new scheme over and leave current ones alone."""
        from unittest import mock
        d = Path(self.tmp.name)
        with mock.patch.object(urlschemes, "BIN", d / "bin"), mock.patch.object(urlschemes, "APPS", d / "apps"), \
             mock.patch.object(urlschemes, "all_schemes",
                               lambda p: [(None, s) for s in urlschemes.program_schemes(p)]), \
             mock.patch.object(urlschemes.host, "desktop_tool", return_value=mock.Mock(stdout="", returncode=0)):
            self.assertEqual(sorted(urlschemes.register_new(self.p)), ["flux-center", "kchub", "sam"])
            self.assertEqual(urlschemes.register_new(self.p), [])          # all current now
            (d / "drive_c/Program Files/UJAM/UJAM").mkdir(parents=True)
            (d / "drive_c/Program Files/UJAM/UJAM/UJAM.exe").write_bytes(b"MZ")
            with open(d / "system.reg", "a") as reg:
                reg.write('\n[Software\\\\Classes\\\\ujam] 2\n"URL Protocol"=""\n\n'
                          '[Software\\\\Classes\\\\ujam\\\\shell\\\\open\\\\command] 2\n'
                          '@="\\"C:\\\\Program Files\\\\UJAM\\\\UJAM\\\\UJAM.exe\\" \\"%1\\""\n')
            self.assertEqual(urlschemes.register_new(self.p), ["ujam"])
            self.assertIn("UJAM.exe", (d / "bin/vstenv-url-ujam").read_text())


if __name__ == "__main__": unittest.main()
