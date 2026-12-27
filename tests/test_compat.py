import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vstenv import checkin, compat, library, transfer


class FakePrefix:
    def __init__(self, root: Path): self.drive_c = root / "drive_c"


def stamp(t: float) -> str: return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


class CompatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = FakePrefix(self.tmp / "prefix")
        for k, v in (("update_first", lambda *a, **k: None), ("VERSION_SINCE", self.tmp / "version-since"), ("version_since", lambda now=None: 0.0)):
            m = mock.patch.object(compat, k, v); m.start(); self.addCleanup(m.stop)      # the newest version, and no network
        self.vst3 = self.p.drive_c / "Program Files/Common Files/VST3"
        self.good = self.vst3 / "Good Synth.vst3/Contents/x86_64-win/Good Synth.vst3"
        self.bad = self.vst3 / "Maker/Bad Verb.vst3"
        self.vst2 = self.p.drive_c / "Program Files/VstPlugins/Old Delay.dll"
        self.gone = self.vst3 / "Removed.vst3"
        self.other = self.tmp / "other-prefix/drive_c/Program Files/Common Files/VST3/Elsewhere.vst3"
        for f in (self.good, self.bad, self.vst2, self.other):
            f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(b"MZ")
        self.logs = self.tmp / "logs"; self.logs.mkdir()
        old = time.time() - 3600
        self.write_log("plugin-host.log.1", [
            f"== {stamp(old)} pid 10: VST3 {self.good}",
            "Initializing yabridge host version 7529c2d",
            f"Preparing to load VST3 plugin at '{self.good}'",
            f"Finished initializing '{self.good}'",
            f"== {stamp(old)} pid 11: VST3 {self.bad}",
            f"Preparing to load VST3 plugin at '{self.bad}'",
            "wine: Unhandled page fault on read access to 0000000000000000",
        ])
        self.write_log("plugin-host.log", [
            f"== {stamp(old)} pid 12: VST2 {self.vst2}",
            f"Preparing to load VST2 plugin at '{self.vst2}'",
            f"== {stamp(old)} pid 13: VST3 {self.gone}",
            f"Preparing to load VST3 plugin at '{self.gone}'",
            f"Finished initializing '{self.gone}'",
            f"== {stamp(old)} pid 14: VST3 {self.other}",
            f"Preparing to load VST3 plugin at '{self.other}'",
            f"Finished initializing '{self.other}'",
        ])
        self.patches = [mock.patch.object(compat, "ON", self.tmp / "config/compat-on"),
                        mock.patch.object(compat, "LAUNCHES", self.tmp / "data/launches.json"),
                        mock.patch.object(compat, "ASKED", self.tmp / "config/compat-asked-2"),
                        mock.patch.object(compat, "VOTES", self.tmp / "config/compat-votes.json"),
                        mock.patch.object(compat, "apps", lambda p, vendor_list=None, _real=compat.apps: _real(p, vendor_list or [])),
                        mock.patch.object(compat, "SENT", self.tmp / "data/compat-sent.json"),
                        mock.patch.object(compat, "CACHE", self.tmp / "data/compat-cache.json"),
                        mock.patch.object(checkin, "STATE", self.tmp / "data/install-count.json"),
                        mock.patch.object(checkin, "OFF", self.tmp / "config/count-off"),
                        mock.patch.dict(os.environ, {checkin.ENV_OFF: ""}),
                        mock.patch.dict(os.environ, {checkin.OLD_ENV_OFF: ""}),
                        mock.patch.object(checkin, "OLD_OFF", self.tmp / "config/count-off-old"),
                        mock.patch.object(checkin, "_fallback_latest", lambda timeout: ""),
                        mock.patch.object(compat.pe, "strings", lambda f: {"CompanyName": "Maker Inc."} if "Good" in str(f) else {}),
                        mock.patch.object(compat.pe, "version", lambda f: "1.2.3" if "Good" in str(f) else None)]
        for x in self.patches: x.start()
        self.sent = []
        def fake(method, path, body=None, *, auth=True, timeout=30):
            self.sent.append((method, path, body, auth)); return {"ok": True, "kept": len(body.get("plugins", []))}
        self.req = mock.patch.object(library, "request", side_effect=fake); self.req.start()

    def tearDown(self):
        self.req.stop()
        for x in self.patches: x.stop()

    def write_log(self, name, lines): (self.logs / name).write_text("\n".join(lines) + "\n")

    def test_loads_fails_and_what_is_left_out(self):
        got = compat.plugins(self.p, self.logs)
        self.assertEqual(got, [
            {"name": "Bad Verb", "format": "VST3", "vendor": "", "version": "", "status": "fails"},
            {"name": "Good Synth", "format": "VST3", "vendor": "Maker Inc.", "version": "1.2.3", "status": "loads"},
            {"name": "Old Delay", "format": "VST2", "vendor": "", "version": "", "status": "fails"},
        ])   # a removed plugin and another prefix's are not reported

    def test_a_plugin_still_loading_has_not_failed(self):
        self.write_log("plugin-host.log", [f"== {stamp(time.time())} pid 20: VST2 {self.vst2}",
                                           f"Preparing to load VST2 plugin at '{self.vst2}'"])
        names = [x["name"] for x in compat.plugins(self.p, self.logs)]
        self.assertNotIn("Old Delay", names)

    def test_one_load_anywhere_means_it_loads(self):
        self.write_log("plugin-host.log", [f"== {stamp(time.time() - 3600)} pid 30: VST3 {self.bad}",
                                           f"Preparing to load VST3 plugin at '{self.bad}'", f"Finished initializing '{self.bad}'"])
        bad = [x for x in compat.plugins(self.p, self.logs) if x["name"] == "Bad Verb"][0]
        self.assertEqual(bad["status"], "loads")

    def test_nothing_that_says_whose_computer(self):
        d = compat.payload(self.p, self.logs)
        text = json.dumps(d)
        for leak in (str(self.tmp), "drive_c", "Program Files", "x86_64-win"):
            self.assertNotIn(leak, text)
        for x in d["plugins"]:
            self.assertEqual(set(x), {"name", "format", "vendor", "version", "status"})
            self.assertFalse(any(c in x["name"] + x["vendor"] + x["version"] for c in "/\\"))
        self.assertEqual(set(d), {"v", "distro", "plugins"})

    def test_off_until_turned_on_and_off_with_the_count(self):
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "a" * 32, "day": "2000-01-01"}))
        self.assertFalse(compat.enabled())
        self.assertFalse(compat.report(self.p, log_dir=self.logs))
        compat.set_enabled(True)
        checkin.set_enabled(False)
        self.assertFalse(compat.enabled())
        self.assertFalse(compat.report(self.p, log_dir=self.logs))
        self.assertEqual(self.sent, [])

    def test_a_change_the_same_day_is_sent_after_a_few_minutes(self):
        # the report at start goes before a store app is opened; the app's first window must not wait for tomorrow
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "d" * 32, "day": "2000-01-01"}))
        compat.set_enabled(True)
        self.assertTrue(compat.report(self.p, log_dir=self.logs))
        self.good.unlink()                                                         # changed, a moment later
        self.assertFalse(compat.report(self.p, log_dir=self.logs))                 # not within minutes
        s = json.loads(compat.SENT.read_text()); s["at"] -= compat.RESEND_MINUTES * 60 + 1
        compat.SENT.write_text(json.dumps(s))
        self.assertTrue(compat.report(self.p, log_dir=self.logs))                 # the same day, minutes on
        self.assertFalse(compat.report(self.p, log_dir=self.logs))                 # and unchanged: not again

    def test_a_first_outcome_is_news(self):
        self.assertTrue(compat.record_launch(("New.exe",), "window"))
        self.assertFalse(compat.record_launch(("New.exe",), "window"))
        self.assertTrue(compat.record_launch(("New.exe",), "exited"))
        self.assertFalse(compat.record_launch(("New.exe",), "unknown"))

    def test_sent_once_a_day_and_again_only_when_changed_or_a_week_on(self):
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "b" * 32, "day": "2000-01-01"}))
        compat.set_enabled(True)
        self.assertTrue(compat.report(self.p, log_dir=self.logs))
        method, path, body, auth = self.sent[0]
        self.assertEqual((method, path, auth), ("POST", "/compat", False))
        self.assertEqual(body["id"], "b" * 32)
        self.assertEqual(len(body["plugins"]), 3)
        self.assertFalse(compat.report(self.p, log_dir=self.logs))                 # the same day
        s = json.loads(compat.SENT.read_text()); s["day"] = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 2 * 86400))
        compat.SENT.write_text(json.dumps(s))
        self.assertFalse(compat.report(self.p, log_dir=self.logs))                 # unchanged, within the week
        self.good.unlink()                                                         # a plugin removed: the report changed
        self.assertTrue(compat.report(self.p, log_dir=self.logs))
        self.assertEqual(len(self.sent[1][2]["plugins"]), 2)

    def test_not_counted_yet_sends_nothing(self):
        compat.set_enabled(True)
        self.assertFalse(compat.report(self.p, log_dir=self.logs))
        self.assertEqual(self.sent, [])

    def test_preview_lists_the_plugins(self):
        text = compat.preview(self.p, self.logs)
        self.assertIn("3 plugin(s)", text)
        self.assertIn("0 store app(s)", text)
        self.assertIn("loads  VST3  Good Synth  (Maker Inc., 1.2.3)", text)

    def test_a_copy_to_another_computer_does_not_carry_the_report(self):
        self.assertTrue({compat.SENT.name, compat.CACHE.name, compat.LAUNCHES.name} <= transfer.SKIP_DATA)

    def test_store_app_opens_count_right_after_a_launch(self):
        from vstenv import launchwait
        class V:
            manager_name = "Native Access"
            def manager_exe_names(s): return ("Native Access.exe",)
        class P:
            def processes(s, name): return [(4242, name)]
        got = []
        with mock.patch("vstenv.vendors.all", return_value=[V()]), mock.patch.object(compat, "report"), \
             mock.patch.object(launchwait, "resync_if_maximized"), mock.patch.object(launchwait, "hand_over_new_schemes"):
            for n in (1, 2, 3):
                t = launchwait.watch_and_resync(P(), ("Native Access.exe",), windowed=lambda: {4242}, windows_of=lambda pids: [],
                                                before=set(), on_outcome=got.append)
                t.join(5)
                self.assertEqual(compat.app_use_counts(), {("App", "native access"): n})
        self.assertEqual(got, ["window"] * 3, "the GUI is told each time it opens")

    def test_a_store_app_is_asked_about_after_one_open_a_plugin_after_three(self):
        self.assertEqual(compat.ask_after("App"), 1)
        self.assertEqual(compat.ask_after("VST3"), 3)

    def test_any_program_is_counted_by_its_exe(self):
        compat.record_launch(("mercurial-software-center.exe",), "window")
        compat.record_launch(("Audio Modeling Software Center.exe",), "timeout")
        got = compat.exe_use_counts({"Mercurial Tones Hub": "Mercurial-Software-Center.exe",
                                       "Audio Modeling Software Center": "Audio Modeling Software Center.exe",
                                       "SINE Player": ""})
        self.assertEqual(got, {("App", "mercurial tones hub"): 1, ("App", "audio modeling software center"): 1},
                         "every start counts, a window or not (one that will not open is worth asking about), matched case-blind")

    def test_a_version_at_the_end_of_a_program_name_is_not_part_of_its_answer(self):
        self.assertEqual(compat.app_name("SINE Player version 1.4.3.1640"), "SINE Player")
        self.assertEqual(compat.app_name("Kontakt 8.6.1"), "Kontakt")
        self.assertEqual(compat.app_name("Cubase 14"), "Cubase 14")
        self.assertEqual(compat.app_name("HALion Sonic 7"), "HALion Sonic 7")
        self.assertEqual(compat.app_name("Gig Performer 5"), "Gig Performer 5")

    def test_store_apps_open_or_fail(self):
        class V:
            def __init__(s, name, exes, installed=True): s.name, s.manager_name, s.exes, s.installed = "Maker " + name, name, exes, installed
            def manager_installed(s, p): return s.installed
            def manager_exe_names(s): return s.exes
            def manager_version(s, p): return "3.1"
        vs = [V("Opens", ("Opens.exe",)), V("Dies", ("Dies.exe",)), V("Slow", ("Slow.exe",)), V("Twice Slow", ("TS.exe",)),
              V("Never Started", ("NS.exe",)), V("Removed", ("Gone.exe",), installed=False)]
        compat.record_launch(("Opens.exe",), "timeout"); compat.record_launch(("Opens.exe",), "window")
        compat.record_launch(("Dies.exe",), "exited")
        compat.record_launch(("Slow.exe",), "timeout")                     # once: may just be slow
        compat.record_launch(("TS.exe",), "timeout"); compat.record_launch(("TS.exe",), "timeout")
        compat.record_launch(("Gone.exe",), "window")
        compat.record_launch(("NS.exe",), "unknown")                       # no window list: nothing kept
        got = {x["name"]: x for x in compat.apps(self.p, vs)}
        self.assertEqual({k: v["status"] for k, v in got.items()}, {"Opens": "opens", "Dies": "fails", "Twice Slow": "fails"})
        self.assertEqual(got["Opens"], {"name": "Opens", "format": "App", "vendor": "Maker Opens", "version": "3.1", "status": "opens"})
        self.assertIn("opens  App   Opens  (Maker Opens, 3.1)", compat.preview(self.p, self.logs, vs))

    def test_the_one_time_screen_waits_for_an_answer_and_comes_once(self):
        with mock.patch.object(compat, "LOGS_ON", self.tmp / "config/logs-on"):
            self.assertTrue(compat.should_ask()); self.assertTrue(compat.should_ask())      # seen, not answered
            (compat.ASKED.parent).mkdir(parents=True, exist_ok=True)
            compat.answer("no")
            self.assertFalse(compat.should_ask()); self.assertFalse(compat.enabled() or compat.logs_enabled())
            compat.ASKED.unlink(); compat.answer("list")
            self.assertFalse(compat.should_ask()); self.assertTrue(compat.enabled()); self.assertFalse(compat.logs_enabled())   # the middle choice: no logs
            compat.ASKED.unlink(); compat.answer("all")
            self.assertFalse(compat.should_ask()); self.assertTrue(compat.enabled() and compat.logs_enabled())
            compat.set_logs_enabled(False); compat.ASKED.unlink()
            self.assertTrue(compat.should_ask())                           # shares the list: asked about the logs
            compat.answer("no"); self.assertTrue(compat.enabled())        # and a no leaves the list as it was
            compat.ASKED.unlink(); compat.set_logs_enabled(True); self.assertFalse(compat.should_ask())      # both on already
            compat.set_logs_enabled(False); checkin.set_enabled(False)
            self.assertFalse(compat.should_ask())                          # update check off: nothing is to be sent
            compat.set_logs_enabled(True); self.assertFalse(compat.logs_enabled())


    def test_item_of_a_bridged_row(self):
        self.assertEqual(compat.item_of("Dexed.clap"), ("CLAP", "Dexed"))
        self.assertEqual(compat.item_of("Kontakt 8.vst3"), ("VST3", "Kontakt 8"))
        self.assertEqual(compat.item_of("Old Delay.dll"), ("VST2", "Old Delay"))
        self.assertIsNone(compat.item_of("readme.txt"))

    def test_use_counts(self):
        compat.record_launch(("Opens.exe",), "window")
        c = compat.use_counts(self.logs)
        self.assertEqual(c[("VST3", "good synth")], 1)
        self.assertEqual(c[("VST3", "bad verb")], 0)

    def test_a_vote_is_sent_kept_changed_and_taken_back(self):
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "c" * 32, "day": checkin._today()}))
        compat.vote(self.p, "VST3", "Good Synth", "broken", "other", "Crackles at C:\\Users\\me/x 64 samples", log_dir=self.logs)
        method, path, body, auth = self.sent[-1]
        self.assertEqual((method, path, auth), ("POST", "/compat/vote", False))
        self.assertEqual((body["id"], body["format"], body["name"], body["verdict"], body["problem"]), ("c" * 32, "VST3", "Good Synth", "broken", "other"))
        self.assertNotIn("\\", body["note"]); self.assertNotIn("/", body["note"])
        self.assertEqual(body["vendor"], "Maker Inc.")                   # from the plugin's file
        self.assertEqual(compat.my_vote("VST3", "good synth"), {"verdict": "broken", "problem": "other", "v": compat.__version__})
        compat.vote(self.p, "VST3", "Good Synth", "broken", "licence", f"It shows an error message: no file in {Path.home()} for a@b.org", log_dir=self.logs)
        self.assertEqual(self.sent[-1][2]["note"], "It shows an error message: no file in ~ for <email>")   # kept for every problem, cleaned
        compat.vote(self.p, "VST3", "Good Synth", "broken", "crash", log_dir=self.logs)
        self.assertNotIn("note", self.sent[-1][2])
        compat.vote(self.p, "VST3", "Good Synth", "works")
        self.assertNotIn("problem", self.sent[-1][2])
        self.assertEqual(compat.my_vote("VST3", "Good Synth")["verdict"], "works")
        compat.vote(self.p, "VST3", "Good Synth", "none")
        self.assertIsNone(compat.my_vote("VST3", "Good Synth"))

    def test_stars_are_sent_kept_shown_and_taken_back(self):
        from unittest import mock
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "c" * 32, "day": checkin._today()}))
        answers = {"POST": {"ok": True, "stars": 4.5, "ratings": 2}, "GET": {"ratings": [
            {"format": "VST3", "name": "Other Synth", "vendor": "", "stars": 3.0, "ratings": 1}]}}
        def fake(method, path, body=None, *, auth=True, timeout=30):
            self.sent.append((method, path, body, auth)); return answers[method]
        with mock.patch.object(compat, "RATINGS", self.tmp / "config/plugin-ratings.json"), \
             mock.patch.object(compat, "RATINGS_CACHE", self.tmp / "cache/plugin-ratings.json"), \
             mock.patch.object(library, "request", side_effect=fake):
            self.assertEqual(compat.rating_of("VST3", "Other Synth"), (0.0, 0))
            self.assertTrue(compat.refresh_ratings())
            self.assertEqual(self.sent[-1][:2], ("GET", "/ratings"))
            self.assertEqual(compat.rating_of("VST3", "other synth"), (3.0, 1))
            self.assertFalse(compat.refresh_ratings(), "fetched again only after a few hours")
            self.assertEqual(compat.rate("VST3", "Good Synth", 5, vendor="Maker Inc."), (4.5, 2))
            method, path, body, auth = self.sent[-1]
            self.assertEqual((method, path, auth), ("POST", "/ratings", False))
            self.assertEqual((body["app"], body["id"], body["format"], body["name"], body["stars"], body["vendor"]),
                             ("vstenv", "c" * 32, "VST3", "Good Synth", 5, "Maker Inc."))
            self.assertEqual(compat.my_rating("VST3", "good synth"), 5)
            self.assertEqual(compat.rating_of("VST3", "Good Synth"), (4.5, 2), "the new average shows at once")
            self.assertEqual(compat.rating_of("VST3", "Other Synth"), (3.0, 1), "the others stay")
            self.assertEqual(compat.stars_text(4.5, 2), "★ 4.5 from 2 ratings")
            self.assertEqual(compat.stars_text(0, 0), "")
            answers["POST"] = {"ok": True, "stars": 0, "ratings": 0}
            compat.rate("VST3", "Good Synth", 0)
            self.assertEqual(compat.my_rating("VST3", "Good Synth"), 0)
            self.assertEqual(compat.rating_of("VST3", "Good Synth"), (0.0, 0))
            with self.assertRaises(ValueError): compat.rate("App", "Native Access", 3)
            with self.assertRaises(ValueError): compat.rate("VST3", "Good Synth", 6)
            checkin.OFF.parent.mkdir(parents=True, exist_ok=True); checkin.OFF.write_text("")
            n = len(self.sent)
            with self.assertRaises(RuntimeError): compat.rate("VST3", "Good Synth", 4)
            self.assertEqual(len(self.sent), n, "nothing is sent while the update check is off")

    def test_best_rated_first_weighs_how_many_rated(self):
        from unittest import mock
        cache = self.tmp / "cache/plugin-ratings.json"; cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"at": time.time(), "ratings": [
            {"format": "VST3", "name": "Once Five", "stars": 5.0, "ratings": 1},
            {"format": "VST3", "name": "Many Good", "stars": 4.8, "ratings": 50},
            {"format": "VST3", "name": "Many Poor", "stars": 2.0, "ratings": 40}]}))
        with mock.patch.object(compat, "RATINGS_CACHE", cache):
            got = compat.rated_order(["Unrated", "Once Five", "Many Poor", "Many Good"], lambda n: ("VST3", n))
        self.assertEqual(got, ["Many Good", "Once Five", "Unrated", "Many Poor"])     # unknown: neither good nor poor
        self.assertEqual(compat.rank_score(0, 0, 3.5), 3.5)

    def test_an_address_goes_only_with_does_not_work(self):
        from unittest import mock
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "c" * 32, "day": checkin._today()}))
        with mock.patch.object(compat, "NOTIFY_EMAIL", self.tmp / "notify-email"):
            with self.assertRaises(RuntimeError): compat.vote(self.p, "VST3", "Good Synth", "broken", "crash", email="not an address")
            self.assertEqual(self.sent, [])
            compat.vote(self.p, "VST3", "Good Synth", "broken", "crash", email=" me@example.org ")
            self.assertEqual(self.sent[-1][2]["email"], "me@example.org")
            self.assertTrue(compat.my_vote("VST3", "Good Synth")["notify"])
            self.assertEqual(compat.notify_email(), "me@example.org")       # offered again next time
            compat.vote(self.p, "VST3", "Good Synth", "works", email="me@example.org")
            self.assertNotIn("email", self.sent[-1][2])
            self.assertNotIn("notify", compat.my_vote("VST3", "Good Synth"))

    def test_a_plugin_with_spaces_in_its_name_gets_its_own_log(self):
        # its socket has the same spaces; the headers are as the launcher writes them
        d = "/home/x/.local/share/vstenv/prefix/drive_c/Program Files/Common Files/VST3"
        self.write_log("plugin-host.log", [
            f"== {stamp(time.time() - 90)} pid 1: VST3 {d}/Kontakt 8.vst3 /run/user/1000/yabridge-Kontakt 8-3456JLMT 213010", "kontakt line",
            f"== {stamp(time.time() - 80)} pid 2: VST3 {d}/Zen/Zen V2 Light.vst3/Contents/x86_64-win/Zen V2 Light.vst3 /run/user/1000/yabridge-Zen V2 Light-aB3 9", "zen line",
            f"== {stamp(time.time() - 70)} pid 3: VST2 /home/x/vst/WaveShell1-VST 14.12_x64.dll /tmp/yabridge-WaveShell1-VST 14.12_x64-Zz9 7", "waves line"])
        for fmt, name, line in (("VST3", "Kontakt 8", "kontakt line"), ("VST3", "Zen V2 Light", "zen line"), ("VST2", "WaveShell1-VST 14.12_x64", "waves line")):
            log = compat.crash_log(fmt, name, self.logs)
            self.assertIn(line, log); self.assertEqual(log.count(" line"), 1)

    def test_the_facts_say_how_it_is_drawn_and_which_windows_are_open(self):
        from unittest import mock
        from vstenv import xwin, yabridge, diag
        root = self.logs.parent / "pfx"; (root / "drive_c/Program Files (x86)/Microsoft/EdgeWebView/Application/140.0.1").mkdir(parents=True)
        (root / "drive_c/Program Files (x86)/Microsoft/EdgeWebView/Application/140.0.1/msedgewebview2.exe").write_text("")
        (root / "user.reg").write_text('WINE REGISTRY Version 2\n\n[Software\\\\Wine\\\\AppDefaults\\\\Zen.exe\\\\DllOverrides] 1\n"d3d11"="builtin"\n')
        win = {"title": "Zen", "class": "zen.exe", "x": 0, "y": 0, "width": 800, "height": 600, "mapped": True, "override_redirect": False, "state": [], "type": []}
        p = mock.Mock(path=root, drive_c=root / "drive_c"); p.processes.side_effect = lambda n=None: [(7, "Zen.exe")] if n == "Zen.exe" else []
        ovr = self.logs / "ovr"; ovr.write_text("# x\nGood Synth|d3d11=b\nOther|d3d11=n\n")
        with mock.patch.object(xwin, "describe_windows", lambda pids: [win]), mock.patch.object(diag, "_screens", lambda: None), \
             mock.patch.object(yabridge, "PLUGIN_OVERRIDES_FILE", ovr), mock.patch.object(yabridge, "PLUGIN_ENV_FILE", self.logs / "none"), \
             mock.patch.object(compat, "_seen", lambda d: {"/x/Good Synth.vst3": {"format": "VST3"}}):
            app = "\n".join(compat._drawing_words(p, "App", "Zen", "C:\\Zen\\Zen.exe", self.logs))
            plug = "\n".join(compat._drawing_words(p, "VST3", "Good Synth", None, self.logs))
        self.assertIn("d3d11=builtin", app); self.assertIn("WebView2 140.0.1", app); self.assertIn("800x600", app)
        self.assertIn("overrides     d3d11=b", plug); self.assertNotIn("d3d11=n", plug); self.assertNotIn("windows now", plug)

    def test_a_does_not_work_answer_may_carry_the_plugins_own_log_scrubbed(self):
        from unittest import mock
        home = str(Path.home())
        self.write_log("plugin-host.log", [
            f"== {stamp(time.time() - 60)} pid 40: VST3 {self.bad} /run/user/1000/yabridge-Bad-x 39",
            "another plugin's lines",
            f"== {stamp(time.time() - 50)} pid 41: VST3 {self.good} /run/user/1000/yabridge-Good-x 40",
            f"0024:err:seh:crash in {home}/thing for someone@example.org", "last line",
            f"== {stamp(time.time() - 40)} pid 42: VST2 {self.vst2}", "the old delay's lines"])
        log = compat.crash_log("VST3", "good synth", self.logs)
        self.assertIn("err:seh:crash", log); self.assertTrue(log.rstrip().endswith("last line"))
        self.assertNotIn("another plugin", log); self.assertNotIn("old delay", log)
        self.assertNotIn(home, log); self.assertNotIn("someone@example.org", log)
        self.assertEqual(compat.crash_log("App", "Native Access", self.logs), "")
        # A program's answer carries what Wine wrote the last two times it was started.
        (self.logs / "program-RX_Editor.log.1").write_text("the launch before\n")
        (self.logs / "program-RX_Editor.log").write_text(f"0024:err:mmdevapi:no device for {home}\nlast app line\n")
        app = compat.crash_log("App", "iZotope RX 12 Audio Editor", self.logs, exe="C:\\Program Files\\iZotope\\RX Editor.exe")
        self.assertLess(app.index("the launch before"), app.index("err:mmdevapi"))
        self.assertTrue(app.rstrip().endswith("last app line")); self.assertNotIn(home, app)
        self.assertEqual(compat.crash_log("App", "Other", self.logs, exe="Other.exe"), "")
        # Every "does not work" carries the setup facts first, then the item's own log, within the limit
        full = compat.problem_log(None, "App", "iZotope RX 12 Audio Editor", exe="C:\\Program Files\\iZotope\\RX Editor.exe", log_dir=self.logs)
        self.assertTrue(full.startswith("== App iZotope RX 12 Audio Editor")); self.assertIn("vstenv", full)
        self.assertTrue(full.rstrip().endswith("last app line")); self.assertLessEqual(len(full), compat.LOG_LIMIT)
        none = compat.problem_log(None, "App", "Other", exe="Other.exe", log_dir=self.logs)
        self.assertIn("no log of its own", none)
        self.assertEqual(compat.crash_log("VST3", "Never Loaded", self.logs), "")
        checkin.STATE.parent.mkdir(parents=True, exist_ok=True)
        checkin.STATE.write_text(json.dumps({"id": "c" * 32, "day": checkin._today()}))
        compat.vote(self.p, "VST3", "Good Synth", "broken", "crash", log=log)
        self.assertEqual(self.sent[-1][2]["log"], log)
        compat.vote(self.p, "VST3", "Good Synth", "broken", "other", "never opens", log=log)   # any "does not work"
        self.assertEqual(self.sent[-1][2]["log"], log)
        compat.vote(self.p, "VST3", "Good Synth", "works", log=log)                  # never with "works"
        self.assertNotIn("log", self.sent[-1][2])
        compat.vote(self.p, "VST3", "Good Synth", "broken", "crash")                # and only when the person said so
        self.assertNotIn("log", self.sent[-1][2])

    def test_no_vote_without_the_count(self):
        checkin.set_enabled(False)
        self.assertFalse(compat.can_vote())
        with self.assertRaises(RuntimeError): compat.vote(self.p, "VST3", "Good Synth", "works")
        with self.assertRaises(ValueError): compat.vote(self.p, "VST3", "Good Synth", "broken", "bored")
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()


class FixesTest(unittest.TestCase):
    def setUp(self):
        import tempfile, json
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "fixes.json").write_text(json.dumps({"fixes": [
            {"names": ["Trash 2"], "status": "fixed", "fixed_in": "0.1.215", "note": "labels"},
            {"names": ["TX16Wx"], "formats": ["VST2"], "status": "known", "note": "freezes"},
            {"names": ["Bad"], "status": "maybe", "note": "ignored"}]}))
        self.votes = self.tmp / "votes.json"
        for p in (mock.patch.object(compat, "FIXES", self.tmp / "fixes.json"), mock.patch.object(compat, "VOTES", self.votes)):
            p.start(); self.addCleanup(p.stop)

    def said(self, verdict, v=None):
        import json
        d = {"verdict": verdict, "problem": "display" if verdict == "broken" else ""}
        if v: d["v"] = v
        self.votes.write_text(json.dumps({"VST3:trash 2": d}))

    def test_matching_by_name_and_format(self):
        self.assertEqual(compat.fix_for("VST3", "trash 2")["fixed_in"], "0.1.215")
        self.assertEqual(compat.fix_for("VST2", "TX16Wx")["status"], "known")
        self.assertIsNone(compat.fix_for("VST3", "TX16Wx"))
        self.assertIsNone(compat.fix_for("VST3", "Bad"), "unknown status is skipped")
        self.assertIsNone(compat.fix_for("VST3", "Trash"))

    def test_asks_again_only_after_a_fix_newer_than_the_answer(self):
        with mock.patch.object(compat, "__version__", "0.1.215"):
            self.said("broken", "0.1.210"); self.assertIsNotNone(compat.ask_again("VST3", "Trash 2"))
            self.said("broken"); self.assertIsNotNone(compat.ask_again("VST3", "Trash 2"), "answers from before versions were kept")
            self.said("broken", "0.1.215"); self.assertIsNone(compat.ask_again("VST3", "Trash 2"), "said broken with the fix")
            self.said("works", "0.1.210"); self.assertIsNone(compat.ask_again("VST3", "Trash 2"))
        with mock.patch.object(compat, "__version__", "0.1.214"):
            self.said("broken", "0.1.210"); self.assertIsNone(compat.ask_again("VST3", "Trash 2"), "this version lacks the fix")

    def test_shipped_file_is_valid(self):
        import json
        d = json.loads((Path(compat.__file__).with_name("fixes.json")).read_text())
        for f in d["fixes"]:
            self.assertIn(f["status"], ("fixed", "known")); self.assertTrue(f["names"]); self.assertTrue(f["note"])
            if f["status"] == "fixed": self.assertRegex(f["fixed_in"], r"^\d+\.\d+\.\d+$")
            for x in f.get("formats", []): self.assertIn(x, ("VST2", "VST3", "CLAP", "App"))
