"""Recipes: a fixed menu of settings per program or plugin, the user's choice
over a table over detection, applied through the registry and the host
launcher's override file, and shareable as a prefilled issue."""
import json, tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import recipes


class FakePrefix:
    """The registry surface recipes.py uses, plus a drive_c for its files."""
    def __init__(self, root):
        self.path = Path(root); self.drive_c = self.path / "drive_c"; self.drive_c.mkdir(parents=True, exist_ok=True)
        self.values = {}; self.build = None
    def reg_query(self, key): return dict(self.values.get(key, {}))
    def reg_add(self, key, name, value, kind="REG_SZ"): self.values.setdefault(key, {})[name] = value
    def reg_delete_value(self, key, name): self.values.get(key, {}).pop(name, None)
    def run(self, *a, **k): return mock.Mock(returncode=0)


def _table(tmp, data):
    f = Path(tmp) / "fetched.json"; f.write_text(json.dumps(data)); return f


class TableTest(unittest.TestCase):
    def test_only_known_kinds_knobs_and_values_survive(self):
        raw = {"programs": {"X.exe": {"rendering": "wine", "wm_away": "maybe", "command": "rm -rf", "why": "blank window"},
                            "Y.exe": {"rendering": "auto"}, "Z.exe": "wine"},
               "plugins": {"S.vst3": {"rendering": "gdi", "wm_away": "on"}}, "other": {"a": {}}}
        t = recipes._clean(raw)
        self.assertEqual(t["programs"], {"X.exe": {"rendering": "wine", "why": "blank window"}})
        self.assertEqual(t["plugins"], {"S.vst3": {"rendering": "gdi"}})
        self.assertEqual(set(t), set(recipes.KINDS))
        self.assertEqual(recipes._clean("junk")["programs"], {})

    def test_shipped_table_is_valid_and_what_the_library_has_is_only_offered(self):
        """A person decides to use a shared recipe: the fetched table is never laid over what the app applies."""
        self.assertTrue(recipes.SHIPPED.exists())
        with tempfile.TemporaryDirectory() as tmp:
            f = _table(tmp, {"programs": {"New.exe": {"rendering": "gdi", "id": "r1", "helped": 4, "failed": 0, "by": "Al B."}}})
            with mock.patch.object(recipes, "FETCHED", f), mock.patch.object(recipes, "OFFERED_ALL", Path(tmp) / "none.json"):
                p = FakePrefix(tmp)
                self.assertNotIn("New.exe", recipes.table()["programs"])
                self.assertEqual(recipes.effective(p, "programs", "New.exe")["rendering"], ("auto", "auto"))
                self.assertEqual(recipes.apply_all(p), [])
                self.assertEqual(recipes.offered_settings("programs", "New.exe"), {"rendering": "gdi"})
                self.assertFalse(recipes.using_offered(p, "programs", "New.exe"))
                self.assertEqual(recipes.use_offered(p, "programs", "New.exe"), {"rendering": "gdi"})      # the person's decision
                self.assertEqual(recipes.effective(p, "programs", "New.exe")["rendering"], ("gdi", "you"))
                self.assertTrue(recipes.using_offered(p, "programs", "New.exe"))
                self.assertEqual(recipes.tried(p, "programs", "New.exe")[-1]["changes"], {"rendering": ["auto", "gdi"]})
                with self.assertRaises(ValueError): recipes.use_offered(p, "programs", "Nothing.exe")

    def test_update_keeps_only_a_valid_table_and_fails_quietly(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "dl" / "recipes.json"
            with mock.patch.object(recipes, "FETCHED", f), mock.patch("vstenv.library.recipes_text", side_effect=OSError("offline")), \
                 mock.patch("vstenv.library.table_text", return_value=json.dumps({"programs": {"A.exe": {"rendering": "wine", "evil": 1, "id": "abc", "helped": 3, "failed": 1, "by": "Al B."}}})):
                self.assertTrue(recipes.update())
            self.assertEqual(json.loads(f.read_text())["programs"], {"A.exe": {"rendering": "wine", "id": "abc", "helped": 3, "failed": 1, "by": "Al B."}})
            with mock.patch.object(recipes, "FETCHED", f), mock.patch("vstenv.library.table_text", side_effect=OSError("offline")):
                self.assertFalse(recipes.update())
            self.assertTrue(f.exists())            # the earlier copy stays
            # Fetched once a day: a fresh copy is left alone, a stale one is fetched again
            with mock.patch.object(recipes, "FETCHED", f), mock.patch("vstenv.library.recipes_text", side_effect=OSError("offline")), mock.patch("vstenv.library.table_text", return_value="{}") as t:
                self.assertFalse(recipes.update_if_stale()); t.assert_not_called()
                self.assertTrue(recipes.update_if_stale(max_age=0)); t.assert_called_once()


class ChoicesTest(unittest.TestCase):
    def test_choices_round_trip_and_auto_forgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            self.assertEqual(recipes.set_choice(p, "programs", "X.exe", rendering="wine", wm_away="on"), {"rendering": "wine", "wm_away": "on"})
            self.assertEqual(recipes.choices(p)["programs"]["X.exe"], {"rendering": "wine", "wm_away": "on"})
            self.assertEqual(recipes.set_choice(p, "programs", "X.exe", rendering="auto"), {"wm_away": "on"})
            self.assertEqual(recipes.set_choice(p, "programs", "X.exe", wm_away="auto"), {})
            self.assertNotIn("X.exe", recipes.choices(p)["programs"])
            with self.assertRaises(ValueError): recipes.set_choice(p, "programs", "X.exe", rendering="fast")
            with self.assertRaises(ValueError): recipes.set_choice(p, "plugins", "S.vst3", wm_away="on")
            with self.assertRaises(ValueError): recipes.set_choice(p, "things", "S.vst3", rendering="wine")

    def test_effective_is_choice_over_table_over_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            f = _table(tmp, {"programs": {"X.exe": {"rendering": "gdi", "wm_away": "on"}}})
            with mock.patch.object(recipes, "SHIPPED", f):
                recipes.set_choice(p, "programs", "X.exe", rendering="wine")
                e = recipes.effective(p, "programs", "X.exe")
                self.assertEqual(e["rendering"], ("wine", "you"))
                self.assertEqual(e["wm_away"], ("on", "recipe"))
                self.assertEqual(e["browser_software_gl"], ("auto", "auto"))
                self.assertTrue(recipes.pinned(p, "programs", "X.exe", "rendering"))
                self.assertTrue(recipes.pinned(p, "programs", "X.exe", "wm_away"))
                self.assertFalse(recipes.pinned(p, "programs", "X.exe", "browser_software_gl"))
                self.assertFalse(recipes.pinned(p, "programs", "Other.exe", "rendering"))


class ApplyTest(unittest.TestCase):
    def test_program_rendering_writes_the_per_exe_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp); key = recipes.overrides_key("X.exe")
            self.assertEqual(recipes.apply_program(p, "X.exe", {"rendering": "wine"}), ["rendering=wine"])
            self.assertEqual(p.values[key], {"d3d10core": "builtin", "d3d11": "builtin", "dxgi": "builtin"})
            self.assertEqual(recipes.apply_program(p, "X.exe", {"rendering": "wine"}), [])        # idempotent
            recipes.apply_program(p, "X.exe", {"rendering": "gdi"})
            self.assertEqual(p.values[key]["d3d11"], "disabled"); self.assertEqual(p.values[key]["dxgi"], "disabled")
            self.assertNotIn("d3d9", p.values[key])                    # never: a program may import it directly
            recipes.apply_program(p, "X.exe", {"rendering": "dxvk"})
            self.assertEqual(p.values[key]["d3d11"], "native,builtin")
            self.assertEqual(recipes.apply_program(p, "X.exe", {}), ["rendering=auto"])
            self.assertEqual(p.values[key], {})

    def test_auto_hands_back_to_detection_when_the_exe_is_at_hand(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp); key = recipes.overrides_key("Fmx.exe")
            exe = Path(tmp) / "Fmx.exe"; exe.write_bytes(b"MZ" + b"\0" * 64 + b"FMX.Platform.Win\0FMX.Canvas.GDIP\0")
            recipes.apply_program(p, "Fmx.exe", {"rendering": "wine"})
            recipes.apply_program(p, "Fmx.exe", {}, exe_path=exe)
            self.assertEqual(p.values[key].get("d3d11"), "disabled")     # fmx's detection put its value back

    def test_no_direct3d_is_never_given_to_a_program_that_imports_it(self):
        # SINE Player and Splice INSTRUMENT died at once (exit 53) after a person picked it
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp); key = recipes.overrides_key("SINE Player.exe"); exe = Path(tmp) / "SINE Player.exe"
            exe.write_bytes(b"MZ")
            recipes.set_choice(p, "programs", "SINE Player.exe", rendering="gdi")
            p.reg_add(key, "d3d11", "disabled"); p.reg_add(key, "dxgi", "disabled")   # what an earlier version wrote
            with mock.patch("vstenv.pe.imports", return_value=["kernel32.dll", "d2d1.dll", "dcomp.dll"]), \
                 mock.patch("vstenv.dcomp.imports_dcomp", return_value=False):
                self.assertTrue(recipes.needs_d3d11(exe))
                done = recipes.apply_program(p, "SINE Player.exe", {"rendering": "gdi"}, exe_path=exe)
                self.assertEqual(done, ["rendering=auto (it needs Direct3D 11)"])
                self.assertNotIn("disabled", p.values[key].values())
                self.assertNotIn("SINE Player.exe", recipes.choices(p)["programs"])     # the choice is forgotten
                self.assertFalse(recipes.drop_impossible_gdi(p, "SINE Player.exe", exe))  # and stays so
            with mock.patch("vstenv.pe.imports", return_value=["kernel32.dll", "gdiplus.dll"]):
                self.assertFalse(recipes.needs_d3d11(exe))                    # a FireMonkey program still gets it
                recipes.apply_program(p, "SINE Player.exe", {"rendering": "gdi"}, exe_path=exe)
                self.assertEqual(p.values[key]["dxgi"], "disabled")

    def test_no_direct3d_is_never_given_to_a_plugin_that_imports_it(self):
        # Reason Rack Plugin imports d2d1: with d3d11 disabled the DAW could not load it (2026-12-27)
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp); d = Path(tmp) / "VST3"
            for n in ("Reason Rack Plugin", "Old Synth"):
                f = d / f"{n}.vst3/Contents/x86_64-win/{n}.vst3"; f.parent.mkdir(parents=True); f.write_bytes(b"MZ")
                recipes.set_choice(p, "plugins", n, rendering="gdi")
            with mock.patch("vstenv.yabridge.plugin_dirs", return_value=[d]), \
                 mock.patch("vstenv.pe.imports", side_effect=lambda f: ["d2d1.dll"] if "Reason" in f.name else ["gdi32.dll"]):
                self.assertTrue(recipes.plugin_needs_d3d11(p, "Reason Rack Plugin"))
                self.assertEqual(recipes.plugin_overrides(p), [("Old Synth", "d3d11,dxgi=d")])

    def test_window_manager_and_browser_knobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            from vstenv import unmanaged, webview2
            done = recipes.apply_program(p, "K.exe", {"wm_away": "on", "browser_software_gl": "on"})
            self.assertEqual(sorted(done), ["browser_software_gl=on", "wm_away=on"])
            self.assertEqual(p.values[unmanaged.key("K.exe")]["Managed"], "N")
            self.assertIn(webview2.SOFTWARE_GL_FLAGS, p.values[webview2.POLICY_KEY]["K.exe"])
            recipes.apply_program(p, "K.exe", {"wm_away": "off", "browser_software_gl": "off"})
            self.assertNotIn("Managed", p.values[unmanaged.key("K.exe")])
            self.assertNotIn("swiftshader", p.values[webview2.POLICY_KEY]["K.exe"])

    def test_detection_leaves_a_pinned_program_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            from vstenv import dcomp, fmx
            recipes.set_choice(p, "programs", "J.exe", rendering="dxvk")
            self.assertEqual(dcomp.apply_program_overrides(p, ["J.exe"]), [])
            self.assertFalse(fmx.apply(p, "J.exe"))
            self.assertEqual(p.values, {})

    def test_plugin_rendering_becomes_a_launcher_override_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            f = _table(tmp, {"plugins": {"Tabled.vst3": {"rendering": "wine"}}})
            with mock.patch.object(recipes, "SHIPPED", f):
                recipes.set_choice(p, "plugins", "Squash.vst3", rendering="gdi")
                self.assertEqual(recipes.plugin_overrides(p), [("Squash.vst3", "d3d11,dxgi=d"), ("Tabled.vst3", "d3d10core,d3d11,dxgi=b")])
                from vstenv import dcomp
                with mock.patch.object(dcomp, "plugin_overrides", return_value=[("Squash.vst3", "x=b"), ("Scanned.vst3", "d3d11=b")]), \
                     mock.patch("vstenv.vendors.all", return_value=[]):
                    allo = dcomp.all_plugin_overrides(p)
                self.assertEqual(allo[0], ("Squash.vst3", "d3d11,dxgi=d"))     # the choice beats the scan's entry
                self.assertIn(("Scanned.vst3", "d3d11=b"), allo)
                self.assertEqual([e for e in allo if e[0] == "Squash.vst3"], [("Squash.vst3", "d3d11,dxgi=d")])

    def test_hide_wine_is_per_plugin_and_can_be_turned_off(self):
        from vstenv import dcomp, yabridge
        class Vendor:
            def plugin_host_env(self, p): return [("/x/Squash.vst3", yabridge.HIDE_WINE_VERSION), ("/x/Formant.vst3", yabridge.HIDE_WINE_VERSION)]
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            f = _table(tmp, {"plugins": {"Tabled.vst3": {"hide_wine": "on"}}})
            with mock.patch.object(recipes, "SHIPPED", f), mock.patch("vstenv.vendors.all", return_value=[Vendor()]):
                recipes.set_choice(p, "plugins", "Formant.vst3", hide_wine="off")
                recipes.set_choice(p, "plugins", "Mine.vst3", hide_wine="on")
                self.assertEqual(recipes.plugin_hide_wine(p), (["Mine.vst3", "Tabled.vst3"], ["Formant.vst3"]))
                self.assertEqual([e[0] for e in dcomp.all_plugin_host_env(p)], ["Mine.vst3", "Tabled.vst3", "/x/Squash.vst3"])

    def test_in_effect_lists_who_set_what(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = FakePrefix(tmp)
            f = _table(tmp, {"programs": {"T.exe": {"rendering": "gdi"}}})
            with mock.patch.object(recipes, "SHIPPED", f):
                recipes.set_choice(p, "plugins", "S.vst3", rendering="wine")
                lines = recipes.in_effect(p)
            self.assertIn("T.exe: rendering=gdi (recipe)", lines)
            self.assertIn("S.vst3: rendering=wine (yours)", lines)


class ShareTest(unittest.TestCase):
    def test_share_text_carries_the_recipe_as_the_table_takes_it(self):
        with mock.patch.object(recipes, "environment", return_value={"vstenv": "0.1.0", "wine": "w", "dxvk": "3.1", "gpu": "GPU", "session": "x11 / X-Cinnamon", "distribution": "d"}):
            title, body = recipes.share_text(None, "programs", "X.exe", {"rendering": "wine", "wm_away": "auto"}, "blank window", "1.2")
        self.assertEqual(title, "Recipe: X.exe (1.2)")
        block = body[body.index("```json") + 7:body.index("```", body.index("```json") + 7)]
        entry = json.loads(block)["programs"]["X.exe"]
        self.assertEqual(entry["rendering"], "wine"); self.assertNotIn("wm_away", entry)
        self.assertEqual(entry["why"], "blank window"); self.assertEqual(entry["confirmed"], ["GPU; x11 / X-Cinnamon; vstenv 0.1.0"])
        self.assertEqual(recipes._clean(json.loads(block))["programs"]["X.exe"]["rendering"], "wine")   # the table accepts it as is
        self.assertIn("- gpu: GPU", body)

    def test_a_share_with_nothing_chosen_is_a_report(self):
        with mock.patch.object(recipes, "environment", return_value={"vstenv": "0.1.0", "wine": "w", "dxvk": "-", "gpu": "G", "session": "s", "distribution": "d"}):
            title, body = recipes.share_text(None, "programs", "X.exe", {"rendering": "auto"}, "it crashes")
        self.assertTrue(title.startswith("Report: X.exe")); self.assertIn("nothing changed", body)

    def test_share_url_is_a_prefilled_issue_link(self):
        with mock.patch.object(recipes, "environment", return_value={"vstenv": "0.1.0", "wine": "w", "dxvk": "-", "gpu": "G", "session": "s", "distribution": "d"}):
            url = recipes.share_url(None, "plugins", "S.vst3", {"rendering": "gdi"}, "controls vanish", worked=False)
        self.assertTrue(url.startswith(recipes.ISSUES_URL + "?"))
        self.assertIn("labels=recipe", url); self.assertIn("did+not+help", url); self.assertIn("controls+vanish", url)


if __name__ == "__main__":
    unittest.main()


class MoreKnobsTest(unittest.TestCase):
    """Fixes that were one vendor's alone, as settings anyone can try: hide Wine and the
    Windows version for a program, a DPI-aware host for a plugin."""
    def test_hide_wine_for_a_program_is_a_launch_variable(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            self.assertEqual(recipes.program_env(p, "X.exe"), {})
            recipes.set_choice(p, "programs", "X.exe", hide_wine="on")
            self.assertEqual(recipes.program_env(p, "X.exe"), {"WINE_HIDE_WINE_VERSION": "1"})
            self.assertEqual(recipes.program_env(p, "Y.exe"), {})

    def test_high_resolution_support_for_a_program_overrules_its_manifest_both_ways(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            self.assertNotIn("WINE_DPI_AWARENESS", recipes.program_env(p, "X.exe"))
            recipes.set_choice(p, "programs", "X.exe", dpi_aware="on"); self.assertEqual(recipes.program_env(p, "X.exe")["WINE_DPI_AWARENESS"], "2")
            recipes.set_choice(p, "programs", "X.exe", dpi_aware="off"); self.assertEqual(recipes.program_env(p, "X.exe")["WINE_DPI_AWARENESS"], "0")

    def test_windows_version_is_written_for_the_exe_and_taken_back(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp); key = r"HKCU\Software\Wine\AppDefaults\X.exe"
            self.assertIn("winver=win11", recipes.apply_program(p, "X.exe", {"winver": "win11"}))
            self.assertEqual(p.values[key]["Version"], "win11")
            self.assertEqual(recipes.apply_program(p, "X.exe", {"winver": "win11"}), [])        # in place: nothing to do
            self.assertIn("winver=auto", recipes.apply_program(p, "X.exe", {}))
            self.assertNotIn("Version", p.values[key])

    def test_a_version_someone_else_wrote_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp); key = r"HKCU\Software\Wine\AppDefaults\V.exe"
            p.reg_add(key, "Version", "win81")                                                   # a vendor module's
            self.assertEqual(recipes.apply_program(p, "V.exe", {}), [])
            self.assertEqual(p.values[key]["Version"], "win81")

    def test_a_dpi_aware_host_for_a_plugin_and_off_for_a_vendors(self):
        from vstenv import dcomp
        class V:
            def plugin_host_env(self, p): return [("/jamstix4.", "WINE_DPI_AWARENESS=2"), ("/jamstix4.", "WINEDLLOVERRIDES=rtscom=d")]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"), \
             mock.patch("vstenv.vendors.all", return_value=[V()]):
            p = FakePrefix(tmp)
            recipes.set_choice(p, "plugins", "Other.vst3", dpi_aware="on")
            env = dcomp.all_plugin_host_env(p)
            self.assertIn(("Other.vst3", "WINE_DPI_AWARENESS=2"), env); self.assertIn(("/jamstix4.", "WINE_DPI_AWARENESS=2"), env)
            recipes.set_choice(p, "plugins", "Jamstix4.dll", dpi_aware="off")
            env = dcomp.all_plugin_host_env(p)
            self.assertNotIn(("/jamstix4.", "WINE_DPI_AWARENESS=2"), env)
            self.assertIn(("/jamstix4.", "WINEDLLOVERRIDES=rtscom=d"), env)                      # only that variable is turned off


class TriedTest(unittest.TestCase):
    """A running list of what was changed for a program or plugin, and whether it helped."""
    def test_every_change_is_listed_with_what_it_was_before(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            recipes.set_choice(p, "programs", "X.exe", hide_wine="on")
            recipes.set_choice(p, "programs", "X.exe", hide_wine="on")                           # nothing changed: not listed again
            recipes.set_choice(p, "programs", "X.exe", rendering="wine", winver="win8")
            t = recipes.tried(p, "programs", "X.exe")
            self.assertEqual([e["changes"] for e in t], [{"hide_wine": ["auto", "on"]}, {"rendering": ["auto", "wine"], "winver": ["auto", "win8"]}])
            self.assertEqual(recipes.change_text(t[0]), "Hide Wine: Auto → On")
            self.assertEqual(recipes.tried(p, "programs", "Other.exe"), [])
            self.assertIn("no verdict yet", recipes.tried_lines(p, "programs", "X.exe")[0])

    def test_a_reset_is_listed_too(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            recipes.set_choice(p, "plugins", "S.vst3", dpi_aware="on"); recipes.reset(p, "plugins", "S.vst3")
            self.assertEqual(recipes.tried(p, "plugins", "S.vst3")[-1]["changes"], {"dpi_aware": ["on", "auto"]})

    def test_helped_is_remembered(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            recipes.set_choice(p, "programs", "X.exe", hide_wine="on")
            self.assertTrue(recipes.set_verdict(p, "programs", "X.exe", -1, "helped"))
            self.assertEqual(recipes.tried(p, "programs", "X.exe")[-1]["verdict"], "helped")
            self.assertFalse(recipes.set_verdict(p, "programs", "Nothing.exe", -1, "helped"))

    def test_undo_puts_the_setting_back_and_says_it_did_not_help(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            recipes.set_choice(p, "programs", "X.exe", rendering="wine")
            recipes.set_choice(p, "programs", "X.exe", hide_wine="on")
            cur = recipes.undo_try(p, "programs", "X.exe")
            self.assertEqual(cur, {"rendering": "wine"})                                          # only the last change went back
            t = recipes.tried(p, "programs", "X.exe")
            self.assertEqual(len(t), 2); self.assertEqual(t[-1]["verdict"], "no")                 # the undo is not a new entry

    def test_a_damaged_list_reads_as_empty_and_an_installers_remedy_is_not_listed(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp); (p.drive_c / recipes.TRIED).write_text("{not json")
            self.assertEqual(recipes.tried(p, "programs", "X.exe"), [])
            recipes.set_choice(p, "installs", "Setup.exe", winver="win8")
            self.assertEqual(recipes.tried(p, "installs", "Setup.exe"), [])

    def test_a_shared_recipe_carries_what_was_tried(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"), \
             mock.patch.object(recipes, "environment", return_value={"vstenv": "0", "gpu": "g", "session": "s"}):
            p = FakePrefix(tmp)
            recipes.set_choice(p, "programs", "X.exe", hide_wine="on")
            _title, body = recipes.share_text(p, "programs", "X.exe", {"hide_wine": "on"}, history=recipes.tried_lines(p, "programs", "X.exe"))
            self.assertIn("Hide Wine: Auto → On", body)


class AudioHelpersTest(unittest.TestCase):
    """Realtime audio helper threads are per program and off until the user or a shared recipe turns them on: no guessing by name."""
    def test_off_for_every_program_by_default(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", Path(tmp) / "none.json"):
            p = FakePrefix(tmp)
            for exe in ("Cubase14.exe", "SINE Player.exe", "Native Access.exe"): self.assertNotIn("WINE_RT_THREADS", recipes.program_env(p, exe), exe)
    def test_a_shared_recipe_is_offered_picking_it_turns_it_on_and_the_users_choice_wins(self):
        table = {"programs": {"Daw.exe": {"audio_helpers": "on", "id": "r1", "helped": 1, "failed": 0, "by": "Al B."}}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipes, "FETCHED", _table(tmp, table)):
            p = FakePrefix(tmp)
            self.assertEqual(recipes.program_env(p, "Daw.exe"), {})                 # offered, not applied
            self.assertEqual(recipes.use_offered(p, "programs", "Daw.exe", "r1"), {"audio_helpers": "on"})
            self.assertEqual(recipes.program_env(p, "Daw.exe"), {"WINE_RT_THREADS": "1"}); self.assertEqual(recipes.program_env(p, "Other.exe"), {})
            recipes.set_choice(p, "programs", "Daw.exe", audio_helpers="off"); self.assertEqual(recipes.program_env(p, "Daw.exe"), {})
            recipes.set_choice(p, "programs", "Other.exe", audio_helpers="on"); self.assertEqual(recipes.program_env(p, "Other.exe"), {"WINE_RT_THREADS": "1"})
    def test_the_knob_is_for_programs_only(self):
        self.assertIn("audio_helpers", recipes.KNOBS["programs"]); self.assertNotIn("audio_helpers", recipes.KNOBS["plugins"])


class SharedRecipeWordsTest(unittest.TestCase):
    """The app shows a shared recipe as the library's page does: the dialog's words for its settings, a star per person it worked for."""
    def test_settings_in_the_dialogs_words(self):
        self.assertEqual(recipes.settings_text({"rendering": "wine", "hide_wine": "on"}), "Direct3D: Wine's Direct3D; Hide Wine: On")
        self.assertEqual(recipes.settings_text({"new_knob": "x"}), "new_knob: x")
    def test_the_tally_counts_stars(self):
        self.assertEqual(recipes.tally_text(1, 0), "★ 1 person says it worked")
        self.assertEqual(recipes.tally_text(12, 1), "★ 12 people say it worked · 1 says it did not")
        self.assertEqual(recipes.tally_text(3, 2), "★ 3 people say it worked · 2 say it did not")


class OfferedRecipesTest(unittest.TestCase):
    """Every recipe people shared for a program is kept with its stars, so a person can pick the one to trust; none is applied unasked."""
    LIST = {"recipes": [
        {"id": "a1", "kind": "plugins", "name": "S.vst3", "settings": {"hide_wine": "on"}, "helped": 2, "failed": 0, "uploaderName": "Al B.", "why": "empty panel"},
        {"id": "b2", "kind": "plugins", "name": "S.vst3", "settings": {"rendering": "wine"}, "helped": 9, "failed": 1, "uploaderName": "Bo C.", "why": ""},
        {"id": "c3", "kind": "plugins", "name": "S.vst3", "settings": {"rendering": "gdi"}, "helped": 1, "failed": 4, "uploaderName": "Cy D."},
        {"id": "d4", "kind": "plugins", "name": "S.vst3", "settings": {"command": "rm -rf", "rendering": "bogus"}, "helped": 50, "failed": 0, "uploaderName": "Ev L."},
        {"id": "e5", "kind": "installs", "name": "Setup_*.exe", "settings": {"winver": "win8"}, "helped": 3, "failed": 0, "uploaderName": "Fi G."},
        {"id": "f6", "kind": "elsewhere", "name": "x", "settings": {"rendering": "wine"}, "helped": 3, "failed": 0},
        {"id": "g7", "kind": "installs", "name": "Hub-Windows.msi", "settings": {"as_program": "on"}, "helped": 1, "failed": 0, "uploaderName": "Gu H."},
        {"id": "h8", "kind": "installs", "name": "Other.msi", "settings": {"as_program": "on", "silent": "on"}, "helped": 1, "failed": 0},
        {"id": "i9", "kind": "programs", "name": "Built.exe", "settings": {"rendering": "wine"}, "helped": 4, "failed": 0, "absorbedIn": "0.1.300"}]}

    def _fetched(self, tmp):
        f = Path(tmp) / "dl" / "recipes.json"
        with mock.patch.object(recipes, "FETCHED", f), mock.patch("vstenv.library.table_text", return_value="{}"), \
             mock.patch("vstenv.library.recipes_text", return_value=json.dumps(self.LIST)):
            self.assertTrue(recipes.update())
        return f

    def test_all_of_a_programs_recipes_most_starred_first_and_only_clean_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(recipes, "FETCHED", self._fetched(tmp)):
                got = recipes.offered_all("plugins", "S.vst3")
                self.assertEqual([e["id"] for e in got], ["b2", "a1"])          # 9-1 before 2-0; more failures than stars is left out; nothing off the menus
                self.assertEqual(got[0], {"rendering": "wine", "id": "b2", "helped": 9, "failed": 1, "by": "Bo C."})
                self.assertEqual(recipes.offered_all("installs", "setup_2.1.exe")[0]["winver"], "win8")
                self.assertEqual(recipes.offered_all("plugins", "Other.vst3"), [])

    def test_an_msi_is_never_offered_as_a_program(self):
        # An .msi copied into Program Files installs nothing; such a recipe is not offered, and what else it sets still is.
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(recipes, "FETCHED", self._fetched(tmp)):
                self.assertEqual(recipes.offered_all("installs", "Hub-Windows.msi"), [])
                self.assertEqual(recipes.offered_settings("installs", "Other.msi"), {"silent": "on"})

    def test_a_recipe_built_into_this_version_is_no_longer_offered(self):
        # Recipes are short-term fixes: the library marks one with the version that built it in.
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(recipes, "FETCHED", self._fetched(tmp)):
                with mock.patch.object(recipes, "__version__", "0.1.299"):
                    self.assertEqual([e["id"] for e in recipes.offered_all("programs", "Built.exe")], ["i9"])
                for v in ("0.1.300", "0.2"):
                    with mock.patch.object(recipes, "__version__", v):
                        self.assertEqual(recipes.offered_all("programs", "Built.exe"), [])
        with tempfile.TemporaryDirectory() as tmp:      # the table's one recipe carries the mark too
            f = _table(tmp, {"programs": {"X.exe": {"rendering": "wine", "id": "r1", "helped": 2, "failed": 0, "absorbed_in": "0.1.10"}}})
            with mock.patch.object(recipes, "FETCHED", f), mock.patch.object(recipes, "OFFERED_ALL", Path(tmp) / "none.json"):
                self.assertEqual(recipes.offered_all("programs", "X.exe"), [])
        for mark in ("", "soon", None, 3):              # a mark that is not a version changes nothing
            self.assertFalse(recipes.built_in({"absorbed_in": mark}, "9.9.9"))
        self.assertTrue(recipes.built_in({"absorbed_in": "v1.2"}, "1.2.0"))
        self.assertFalse(recipes.built_in({"absorbed_in": "1.10"}, "1.9"))

    def test_the_person_picks_one_and_nothing_else_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(recipes, "FETCHED", self._fetched(tmp)):
                p = FakePrefix(tmp)
                self.assertEqual(recipes.plugin_hide_wine(p), ([], [])); self.assertEqual(recipes.plugin_overrides(p), [])     # offered, not applied
                self.assertEqual(recipes.use_offered(p, "plugins", "S.vst3", "a1"), {"hide_wine": "on"})
                self.assertTrue(recipes.using_offered(p, "plugins", "S.vst3", "a1")); self.assertFalse(recipes.using_offered(p, "plugins", "S.vst3", "b2"))
                self.assertEqual(recipes.plugin_hide_wine(p), (["S.vst3"], []))
                with self.assertRaises(ValueError): recipes.use_offered(p, "plugins", "S.vst3", "c3")

    def test_without_the_full_list_the_tables_one_recipe_is_offered(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = _table(tmp, {"programs": {"X.exe": {"rendering": "wine", "id": "r1", "helped": 2, "failed": 0, "by": "Al B."}}})
            with mock.patch.object(recipes, "FETCHED", f):
                self.assertEqual([e["id"] for e in recipes.offered_all("programs", "X.exe")], ["r1"])
