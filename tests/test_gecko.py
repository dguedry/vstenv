"""Wine Gecko for web pages inside plugins: the engine and mshtml's registration."""
import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from vstenv import gecko
from vstenv.wine import Prefix, WineBuild


class GeckoTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.p = Prefix(Path(t.name) / "prefix", WineBuild(Path(t.name) / "wine")); self.p.drive_c.mkdir(parents=True)
        self.ran = []; self.registered = False

    def _engine(self):
        f = self.p.drive_c / f"windows/system32/gecko/{gecko.VERSION}/wine_gecko/xul.dll"
        f.parent.mkdir(parents=True); f.touch()

    def _run(self, args, **kw):
        self.ran.append((args, kw.get("env") or {}))
        if args[0] == "msiexec": self._engine()
        if args[0] == "regsvr32": self.registered = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def _install(self):
        with mock.patch.object(self.p, "run", side_effect=self._run), \
             mock.patch.object(self.p, "reg_query", side_effect=lambda k: {"CLSID": "{x}"} if self.registered else {}), \
             mock.patch.object(gecko, "fetch", return_value=Path("/x/g.msi")) as fetch:
            return gecko.install(self.p), fetch

    def test_engine_then_registration_with_mshtml_enabled(self):
        done, fetch = self._install()
        self.assertTrue(done); self.assertEqual(fetch.call_args.kwargs["sha256"], gecko.SHA256)
        self.assertEqual([a[0] for a, _ in self.ran], ["msiexec", "regsvr32"])
        o = self.ran[1][1]["WINEDLLOVERRIDES"]
        self.assertNotIn("mshtml", o); self.assertIn("winemenubuilder.exe=d", o)

    def test_a_missing_registration_is_repaired_without_a_download(self):
        self._engine(); done, fetch = self._install()
        self.assertTrue(done); fetch.assert_not_called(); self.assertEqual([a[0] for a, _ in self.ran], ["regsvr32"])

    def test_nothing_to_do(self):
        self._engine(); self.registered = True; done, fetch = self._install()
        self.assertFalse(done); fetch.assert_not_called(); self.assertEqual(self.ran, [])

    def test_programs_keep_mshtml_disabled(self):
        self._engine(); self.assertIn("mshtml=d", self.p.dll_overrides())


if __name__ == "__main__": unittest.main()
