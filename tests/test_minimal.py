"""Minimal Audio: the Hub's download is the program itself, installed as one,
and its WebView2 window is switched to software rendering by exe name."""
import tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import vendors, webview2
from vstenv.vendors.minimal import HUB_DIR, HUB_EXE, PRODUCTS_DIR, is_hub_app

from isolate_data import setUpModule, tearDownModule   # launches are recorded (compat.py): not into the real data folder
from vstenv.wine import Prefix, WineBuild


def _prefix(tmp):
    p = Prefix(Path(tmp) / "prefix", WineBuild(Path(tmp) / "wine"))
    (p.drive_c / "users/me").mkdir(parents=True, exist_ok=True)
    return p


class RecognitionTest(unittest.TestCase):
    def setUp(self): self.v = vendors.get("minimal")

    def test_registered_as_a_builtin(self):
        self.assertIn("minimal", [v.id for v in vendors.all()])

    def test_recognises_the_hub_download(self):
        for n in ("Minimal Hub.exe", "Minimal-Hub-1.1.11.exe", "minimal_hub.exe"):
            self.assertEqual(vendors.classify_installer(Path(n))[0], "manager", n)
            self.assertEqual([x.id for x in vendors.all() if x.accepts_manager_installer(Path(n))], ["minimal"])

    def test_does_not_claim_its_plugins_or_other_vendors(self):
        for n in ("Current Installer.exe", "Rift 2 Setup.exe", "Native-Access-2.exe", "minimalistic-icons.exe"):
            self.assertFalse(self.v.accepts_manager_installer(Path(n)), n)

    def test_the_hub_gets_a_menu_entry_unlike_other_managers(self):
        """Its fixes are registry settings, so a desktop entry (which starts it
        through `vstenv run` anyway) loses nothing; the Programs page and the
        manager row both still treat it as the vendor's manager."""
        from vstenv.programs import Program
        hub = Program(name="Minimal Hub", exe=r"C:\x\Minimal Hub.exe")
        self.assertFalse(vendors.run_through_app(hub))
        self.assertTrue(self.v.is_manager_program(hub))
        self.assertTrue(vendors.run_through_app(Program(name="Native Access", exe=r"C:\x\Native Access.exe")))

    def test_hub_app_is_told_from_a_setup_by_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Minimal Hub.exe"; app.write_bytes(b"MZ" + b"\0" * 32 + b"__TAURI_INTERNALS__")
            setup = Path(tmp) / "Minimal Hub Setup.exe"; setup.write_bytes(b"MZ" + b"\0" * 32 + b"Nullsoft")
            self.assertTrue(is_hub_app(app)); self.assertFalse(is_hub_app(setup))
            self.assertFalse(is_hub_app(Path(tmp) / "missing.exe"))


class InstallTest(unittest.TestCase):
    def setUp(self): self.v = vendors.get("minimal")

    def test_the_app_itself_is_copied_into_program_files_and_given_its_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            src = Path(tmp) / "Minimal Hub.exe"; src.write_bytes(b"MZ" + b"\0" * 32 + b"__TAURI_INTERNALS__")
            calls = []
            with mock.patch.object(Prefix, "run", lambda self, args, **kw: calls.append(args) or mock.Mock(returncode=0)):
                self.v.install_manager(p, src)
            self.assertTrue((p.drive_c / HUB_DIR / HUB_EXE).is_file())
            self.assertTrue(self.v.manager_installed(p))
            reg = [a for a in calls if a[:2] == ["reg", "add"]]
            self.assertEqual(len(reg), 1)
            self.assertEqual(reg[0][4], HUB_EXE)
            self.assertIn(webview2.SOFTWARE_GL_FLAGS, reg[0][8])
            self.assertIn(webview2.PRESENTATION_FLAGS, reg[0][8])

    def test_a_real_setup_would_be_run_not_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            src = Path(tmp) / "Minimal Hub Setup.exe"; src.write_bytes(b"MZ" + b"\0" * 32 + b"Nullsoft")
            with mock.patch("vstenv.programs.install") as inst:
                self.v.install_manager(p, src)
            inst.assert_called_once()
            self.assertFalse((p.drive_c / HUB_DIR / HUB_EXE).exists())

    def test_prepare_does_nothing_without_the_hub(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            with mock.patch.object(Prefix, "run") as run:
                self.v.prepare(p)
            run.assert_not_called()

    def test_software_gl_is_forced_even_when_the_prefix_setting_is_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            with mock.patch.object(webview2, "software_gl", return_value=False):
                f = self.v.flags(p)
            self.assertIn("--use-gl=swiftshader", f)
            self.assertEqual(f.count("--use-gl=swiftshader"), 1)
            with mock.patch.object(webview2, "software_gl", return_value=True):
                self.assertEqual(self.v.flags(p).count("--use-gl=swiftshader"), 1)


class InventoryTest(unittest.TestCase):
    def setUp(self): self.v = vendors.get("minimal")

    def test_hub_is_listed_as_a_program_only_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            self.assertEqual(self.v.programs(p), [])
            exe = p.drive_c / HUB_DIR / HUB_EXE; exe.parent.mkdir(parents=True); exe.write_bytes(b"MZ")
            progs = self.v.programs(p)
            self.assertEqual([x.name for x in progs], ["Minimal Hub"])
            self.assertTrue(progs[0].exe.endswith("\\" + HUB_EXE))
            self.assertEqual(progs[0].sources, ["vendor"])
            self.assertTrue(self.v.is_manager_program(progs[0]))
            self.assertFalse(progs[0].background)

    def test_launching_starts_the_exe_once_and_does_not_recurse(self):
        """programs.run sends a vendor-sourced manager to launch_manager; the
        module's launch must take the generic path, or the two call each other."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            exe = p.drive_c / HUB_DIR / HUB_EXE; exe.parent.mkdir(parents=True); exe.write_bytes(b"MZ")
            spawned, envs = [], []
            with mock.patch.object(Prefix, "spawn", lambda self, argv, **kw: spawned.append(argv) or envs.append(kw.get("env") or {}) or mock.Mock(pid=1)), \
                 mock.patch("vstenv.launchwait.watch_and_resync", return_value=None):
                from vstenv import programs
                programs.run(p, self.v.programs(p)[0])      # the Programs page's Run
                self.v.launch_manager(p)                     # the manager row's Open
            self.assertEqual(len(spawned), 2)
            self.assertTrue(all(a[0].endswith("\\" + HUB_EXE) for a in spawned), spawned)
            # both starts hand the Hub the list its Open button passes to the apps it opens
            self.assertEqual([e.get("WINE_HIDE_WINE_VERSION_FOR") for e in envs], [r"C:\Program Files\Minimal" + "\\"] * 2)
            self.assertFalse(any("WINE_HIDE_WINE_VERSION" in e for e in envs))

    def test_only_its_own_plugins_hide_wine_from_their_host(self):
        """Squash under Wine paints an empty sign-in card unless JUCE's Wine check
        fails; other plugins in the same folders (iLok ones) need that check to pass."""
        from vstenv import dcomp, paths, yabridge
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp); d = p.drive_c / "VST3"
            bundle = d / "Squash.vst3/Contents/x86_64-win"; bundle.mkdir(parents=True)
            (bundle / "Squash.vst3").write_bytes(b"x https://api.minimal.audio y")
            (d / "Squash.dll").write_bytes(b"x https://api.minimal.audio y")
            (d / "Other.vst3").write_bytes(b"another JUCE plugin")
            (d / "Unrelated.dll").write_bytes(b"api.minimal.audio, but no dcomp")
            with mock.patch.object(yabridge, "plugin_dirs", return_value=[d]), mock.patch.object(paths, "DATA", Path(tmp)), \
                 mock.patch.object(dcomp, "_load", return_value={}), mock.patch.object(dcomp, "_save"), \
                 mock.patch.object(dcomp, "imports_dcomp", side_effect=lambda f, c=None: f.name != "Unrelated.dll"):
                env = self.v.plugin_host_env(p)
                self.assertEqual(sorted(e[0] for e in env), sorted([str(d / "Squash.dll"), str(d / "Squash.vst3")]))
                self.assertTrue(all(e[1] == yabridge.HIDE_WINE_VERSION for e in env))
                # the answer is cached: a second pass does not read the files again
                with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read again")):
                    self.assertEqual(len(self.v.plugin_host_env(p)), 2)

    def test_its_standalone_apps_hide_wine_but_not_the_hub(self):
        """Current's standalone app showed the same gray card as the plugins
        (Works? report, 0.1.317): its launches hide Wine too. The Hub keeps seeing
        Wine, but hands the apps it opens the list that hides it from them."""
        from vstenv import paths
        from vstenv.programs import Program
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            app = p.drive_c / "Program Files/Minimal/Current"; app.mkdir(parents=True)
            (app / "Current.exe").write_bytes(b"MZ x https://api.minimal.audio y")
            (app / "Tool.exe").write_bytes(b"MZ nothing of theirs")
            hub = p.drive_c / HUB_DIR; hub.mkdir(parents=True)
            (hub / HUB_EXE).write_bytes(b"MZ __TAURI_INTERNALS__ api.minimal.audio")
            def prog(win): return Program(name="x", exe=win, publisher="Minimal")
            with mock.patch.object(paths, "DATA", Path(tmp)):
                self.assertEqual(self.v.launch_env(p, prog(r"C:\Program Files\Minimal\Current\Current.exe")),
                                 {"WINE_HIDE_WINE_VERSION": "1"})
                self.assertEqual(self.v.launch_env(p, prog(r"C:\Program Files\Minimal\Current\Tool.exe")), {})
                hub_env = self.v.launch_env(p, prog("C:\\" + str(HUB_DIR).replace("/", "\\") + "\\" + HUB_EXE))
                self.assertNotIn("WINE_HIDE_WINE_VERSION", hub_env)     # the Hub itself keeps seeing Wine
                # its children, through its Open button: the apps' folder, and the apps there by name
                self.assertEqual(hub_env, {"WINE_HIDE_WINE_VERSION_FOR": "C:\\Program Files\\Minimal\\;Current.exe"})
                self.assertEqual(self.v.launch_env(p, prog(r"C:\Program Files\Minimal\Gone\Gone.exe")), {})

    def test_a_standalone_app_known_only_by_its_shortcut_is_minimals(self):
        """Current's setup writes no uninstall record: no publisher, only a shortcut."""
        from vstenv import vendors
        from vstenv.programs import Program
        def of(exe): return vendors.for_program(Program(name="Current", exe=exe, sources=["shortcut"]))
        self.assertEqual(of(r"C:\Program Files\Minimal\Current\Current.exe").id, "minimal")
        self.assertIsNone(of(r"C:\Program Files\Minimalist\Current.exe"))
        self.assertIsNone(of(""))

    def test_starting_current_from_the_app_hides_wine(self):
        """The whole way, from a shortcut-only program to the process: launch_env alone was
        tested before, and the launch never asked for it (0.1.318 to 0.1.331)."""
        from vstenv import launchwait, paths, programs
        from vstenv.programs import Program
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp); p.spawn = mock.Mock()
            app = p.drive_c / "Program Files/Minimal/Current"; app.mkdir(parents=True)
            (app / "Current.exe").write_bytes(b"MZ x https://api.minimal.audio y")
            prog = Program(name="Current", exe=r"C:\Program Files\Minimal\Current\Current.exe", sources=["shortcut"])
            with mock.patch.object(paths, "DATA", Path(tmp)), mock.patch.object(paths, "LOGS", Path(tmp) / "logs"), \
                 mock.patch("vstenv.webview2.write_dxvk_conf"), mock.patch("vstenv.fmx.apply_if_fmx"), \
                 mock.patch("vstenv.recipes.drop_impossible_gdi"), mock.patch("vstenv.diag.take_trace", return_value=False), \
                 mock.patch.object(launchwait, "running_pids", return_value=set()), mock.patch.object(launchwait, "watch_and_resync"):
                programs.run(p, prog)
            self.assertEqual(p.spawn.call_args.kwargs["env"], {"WINE_HIDE_WINE_VERSION": "1"})

    def test_products_come_from_the_minimal_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            for n in ("Current", "Rift"): (p.drive_c / PRODUCTS_DIR / n).mkdir(parents=True)
            with mock.patch("vstenv.programs.installed", return_value=[]):
                self.assertEqual([x.name for x in self.v.products(p)], ["Current", "Rift"])

    def test_health_notices_hub_installs_that_never_landed(self):
        """A user installed four products in the Hub and saw none bridged: an
        older app's PowerShell stub let the Hub's install script report success
        without running it (2026-11-05). The Hub's own log says what it
        installed; what is actually in the prefix says whether it landed."""
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            exe = p.drive_c / HUB_DIR / HUB_EXE; exe.parent.mkdir(parents=True); exe.write_bytes(b"MZ")
            log = p.user_dir / "AppData/Local/Minimal/Hub/logs/minimal-hub.log"; log.parent.mkdir(parents=True)
            log.write_text("[2026-11-05][01:12:19][minimal_hub_lib::downloader][INFO] Download: finished C:\\users\\me\\AppData\\Local\\Temp\\squash.exe (19051896 bytes)\n"
                           "[2026-11-05][01:12:20][minimal_hub_lib::analytics][INFO] [analytics] v3_hub_install_succeeded sent\n"
                           "[2026-11-05][01:13:00][minimal_hub_lib::downloader][INFO] Download: finished C:\\users\\me\\AppData\\Local\\Temp\\morph-eq.exe (1 bytes)\n"
                           "[2026-11-05][01:14:00][minimal_hub_lib::downloader][INFO] Download: finished C:\\users\\me\\AppData\\Local\\Temp\\hub_1.2.0.exe (1 bytes)\n")
            (p.drive_c / "Program Files/Common Files/VST3/Squash.vst3").mkdir(parents=True)
            self.assertEqual(self.v.hub_installs(p), ["squash", "morph-eq"])      # the Hub's own update is not a product
            self.assertEqual(self.v.missing_installs(p), ["morph-eq"])
            with mock.patch.object(Prefix, "reg_query", return_value={HUB_EXE: self.v.flags(p)}):
                c = {x.name: x for x in self.v.checks(p)}
            self.assertFalse(c["Minimal Hub installs landed"].ok); self.assertIn("morph-eq", c["Minimal Hub installs landed"].detail)
            (p.drive_c / "Program Files/Common Files/VST3/Morph EQ.vst3").mkdir()
            self.assertEqual(self.v.missing_installs(p), [])

    def test_health_flags_a_missing_software_gl_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _prefix(tmp)
            exe = p.drive_c / HUB_DIR / HUB_EXE; exe.parent.mkdir(parents=True); exe.write_bytes(b"MZ")
            with mock.patch.object(Prefix, "reg_query", return_value={HUB_EXE: webview2.PRESENTATION_FLAGS}):
                c = {x.name: x.ok for x in self.v.checks(p)}
            self.assertTrue(c["Minimal Hub installed"]); self.assertFalse(c["Minimal Hub software rendering"])
            with mock.patch.object(Prefix, "reg_query", return_value={HUB_EXE: self.v.flags(p)}):
                self.assertTrue({x.name: x.ok for x in self.v.checks(p)}["Minimal Hub software rendering"])


if __name__ == "__main__":
    unittest.main()
