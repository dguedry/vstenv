import unittest
from unittest import mock
from vstenv import yabridge


class SystemYabridgeTest(unittest.TestCase):
    def test_lists_what_the_host_has(self):
        with mock.patch("vstenv.host.sh", return_value="/usr/lib/libyabridge-vst3.so\n/usr/bin/yabridge-host.exe\n") as sh:
            self.assertEqual(yabridge.system_installs(), ["/usr/lib/libyabridge-vst3.so", "/usr/bin/yabridge-host.exe"])
        self.assertIn("/usr/lib/libyabridge*.so", sh.call_args.args[0])

    def test_none(self):
        with mock.patch("vstenv.host.sh", return_value=""):
            self.assertEqual(yabridge.system_installs(), [])


if __name__ == "__main__": unittest.main()


class SecondYabridgeIsShownTest(unittest.TestCase):
    """Issue #37: Health named the second yabridge, on a tab nobody had open. The Plugins tab says it too."""
    def test_the_aur_package_layout_is_found(self):
        # yabridge-wine10-git: /usr/bin/yabridge-host.exe{,.so} and /usr/lib/libyabridge-{,chainloader-}{clap,vst2,vst3}.so
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            for f in ("usr/bin/yabridge-host.exe", "usr/bin/yabridge-host.exe.so", "usr/lib/libyabridge-vst3.so", "usr/lib/libyabridge-chainloader-clap.so"):
                (Path(d) / f).parent.mkdir(parents=True, exist_ok=True); (Path(d) / f).touch()
            globs = tuple(d + g for g in yabridge._SYSTEM_YABRIDGE_GLOBS)
            with mock.patch.object(yabridge, "_SYSTEM_YABRIDGE_GLOBS", globs), \
                 mock.patch("vstenv.host.sh", side_effect=lambda cmd, **k: __import__("subprocess").run(["sh", "-c", cmd], capture_output=True, text=True).stdout):
                found = [f[len(d):] for f in yabridge.system_installs()]
            self.assertIn("/usr/bin/yabridge-host.exe", found); self.assertIn("/usr/lib/libyabridge-vst3.so", found)

    def test_the_plugins_tab_has_a_banner_for_it(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "vstenv" / "gui.py").read_text()
        self.assertIn("self.sysyab_banner = Adw.Banner(", src)
        self.assertIn("yabridge.system_installs()", src)
        self.assertIn("self.sysyab_banner.set_revealed(bool(sysyab))", src)
