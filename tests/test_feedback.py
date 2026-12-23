"""Asking at the right moment: what was really used (not scanned), and what just failed."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vstenv import __version__, checkin, compat


def stamp(t): return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = Path(t.name); self.now = float(int(time.time()))
        self.logs = self.tmp / "logs"; self.logs.mkdir()
        self.p = SimpleNamespace(drive_c=self.tmp / "prefix/drive_c"); self.dir = self.p.drive_c / "VST3"; self.dir.mkdir(parents=True)
        for k in ("CONFIRM", "OFFERED", "VOTES", "ASKED", "LAUNCHES", "CACHE", "LOGS_ON", "LOGS_SENT"):
            m = mock.patch.object(compat, k, self.tmp / k.lower()); m.start(); self.addCleanup(m.stop)
        m = mock.patch.object(checkin, "enabled", lambda: True); m.start(); self.addCleanup(m.stop)
        for k, v in (("update_first", lambda *a, **k: None), ("VERSION_SINCE", self.tmp / "version-since"), ("version_since", lambda now=None: 0.0)):
            m = mock.patch.object(compat, k, v); m.start(); self.addCleanup(m.stop)      # the newest version, and no network
        self.text = ""

    def _load(self, name, at, ok=True):
        f = self.dir / f"{name}.vst3"; f.write_bytes(b"MZ")
        self.text += f"== {stamp(at)} pid 1: VST3 {name}\nPreparing to load VST3 plugin at '{f}'\n" + (f"Finished initializing '{f}'\n" if ok else "")
        (self.logs / "plugin-host.log").write_text(self.text)

    def _ask(self): return [x["name"] for x in compat.to_confirm(self.p, self.logs, vendor_list=[])]

    def test_a_scan_is_not_use(self):
        for i in range(20): self._load(f"Scanned {i}", self.now - 9000 + i)
        for i, n in enumerate(("Synth", "Verb", "Scanned 3")): self._load(n, self.now - 5000 + i * 600)
        self.assertEqual(self._ask(), ["Scanned 3", "Synth", "Verb"])

    def test_answered_and_unticked_ones_are_not_listed_again(self):
        for i, n in enumerate(("A", "B", "C", "WaveShell1-VST3 12.7_x64")): self._load(n, self.now - 5000 + i * 600)
        items = compat.to_confirm(self.p, self.logs, vendor_list=[]); self.assertEqual([x["name"] for x in items], ["A", "B", "C"])
        with mock.patch.object(compat, "vote") as vote: self.assertEqual(compat.confirm(self.p, items[:1], items[1:2]), 1)
        self.assertEqual([c.args[1:4] for c in vote.call_args_list], [("VST3", "A", "works")])      # nothing said about B
        compat.VOTES.write_text(json.dumps({"VST3:a": {"verdict": "works"}}))
        self.assertEqual(self._ask(), ["C"])

    def test_asked_rarely_and_never_after_two_refusals(self):
        three = [{"format": "VST3", "name": n} for n in "abc"]
        self.assertTrue(compat.confirm_due(three)); self.assertFalse(compat.confirm_due(three[:2]))
        compat.mark_confirm(shown=True); self.assertFalse(compat.confirm_due(three))
        later = time.time() + 15 * 86400; self.assertTrue(compat.confirm_due(three, now=later))
        compat.mark_confirm(no=True); self.assertTrue(compat.confirm_due(three, now=later))
        compat.mark_confirm(no=True); self.assertFalse(compat.confirm_due(three, now=later))

    def test_not_on_the_day_of_the_sharing_question(self):
        compat.ASKED.write_text("x"); three = [{"format": "VST3", "name": n} for n in "abc"]
        self.assertFalse(compat.confirm_due(three)); self.assertTrue(compat.confirm_due(three, now=time.time() + 2 * 86400))

    def test_logs_go_by_themselves_once_and_only_after_a_yes(self):
        from vstenv import library
        compat.record_launch(("hub.exe",), "exited"); names = {"Hub": ("hub.exe",), "Other": ("other.exe",)}
        self._load("Bad Synth", self.now - 3 * 86400, ok=False)            # crashed in the DAW, vstenv opened days later
        with mock.patch.object(library, "request") as req, mock.patch.object(checkin, "check_in"), \
             mock.patch.object(checkin, "_state", lambda: {"id": "a" * 32}), mock.patch.object(compat, "problem_log", lambda *a, **k: "the log"):
            self.assertEqual(compat.send_failures(self.p, names, self.logs), []); req.assert_not_called()      # nobody said yes
            compat.set_logs_enabled(True)
            req.side_effect = OSError("offline")
            self.assertEqual(compat.send_failures(self.p, names, self.logs), [])
            req.side_effect = None; req.reset_mock()
            self.assertEqual([x["name"] for x in compat.send_failures(self.p, names, self.logs)], ["Hub", "Bad Synth"])      # tried again
            body = req.call_args_list[0].args[2]; self.assertEqual(req.call_args_list[0].args[:2], ("POST", "/compat/log"))
            self.assertEqual((body["format"], body["name"], body["what"], body["log"]), ("App", "Hub", "closed without opening a window", "the log"))
            self.assertEqual(compat.send_failures(self.p, names, self.logs), [])                               # once per version
            self.assertEqual(compat.failures(self.p, names, self.logs), [])                                    # and not offered either
            compat.LOGS_SENT.unlink(); compat.set_logs_enabled(False)
            self.assertEqual(compat.send_failures(self.p, names, self.logs), [])                               # turned off

    def test_a_refused_log_does_not_hold_up_the_others(self):
        from vstenv import library
        compat.record_launch(("hub.exe",), "exited"); self._load("Bad Synth", self.now - 3 * 86400, ok=False)
        no = library.LibraryError("Which plugin or app?"); no.status = 400
        with mock.patch.object(library, "request", side_effect=[no, {}]), mock.patch.object(checkin, "check_in"), \
             mock.patch.object(checkin, "_state", lambda: {"id": "a" * 32}), mock.patch.object(compat, "problem_log", lambda *a, **k: "the log"):
            compat.set_logs_enabled(True)
            self.assertEqual([x["name"] for x in compat.send_failures(self.p, {"Hub": ("hub.exe",)}, self.logs)], ["Bad Synth"])
            self.assertEqual(compat.send_failures(self.p, {"Hub": ("hub.exe",)}, self.logs), [])        # nor is it tried for ever
            compat.LOGS_SENT.unlink(); compat.set_logs_enabled(False)

    def test_a_crash_is_seen_where_the_desktop_lists_no_windows(self):
        (self.logs / "program-hub.log").write_text("\nX Error of failed request: BadMatch\n== ended after 9 s, exit code 1\n")
        self.assertEqual([x["what"] for x in compat.failures(self.p, {"Hub": ("hub.exe",), "Never Started": ("x.exe",)}, self.logs)], ["Hub crashed"])

    def test_nothing_is_asked_with_the_update_check_off(self):
        compat.record_launch(("hub.exe",), "exited")
        with mock.patch.object(checkin, "enabled", lambda: False):
            self.assertFalse(compat.confirm_due([{"format": "VST3", "name": n} for n in "abc"]))
            self.assertEqual(compat.failures(self.p, {"Hub": ("hub.exe",)}, self.logs), [])

    def test_a_program_that_did_not_open_is_offered_once_a_version(self):
        exes = {"Hub": ("hub.exe",), "Slow": ("slow.exe",), "Fine": ("fine.exe",), "Never": ("never.exe",)}
        compat.record_launch(("hub.exe",), "exited"); compat.record_launch(("fine.exe",), "exited"); compat.record_launch(("fine.exe",), "window")
        compat.record_launch(("slow.exe",), "window"); compat.record_launch(("slow.exe",), "timeout"); compat.record_launch(("never.exe",), "timeout")
        got = compat.failures(self.p, exes, self.logs); self.assertEqual(sorted(x["name"] for x in got), ["Hub", "Never"])
        for x in got: compat.mark_offered(x)
        self.assertEqual(compat.failures(self.p, exes, self.logs), [])
        compat.OFFERED.write_text(json.dumps({"App:hub": "0.0.1", "App:never": __version__}))
        self.assertEqual([x["name"] for x in compat.failures(self.p, exes, self.logs)], ["Hub"])
        self.assertEqual(compat.failures(self.p, exes, self.logs, now=time.time() + 2 * 86400), [])          # old news

    def test_launches_kept_before_this_version_are_not_failures(self):
        compat.LAUNCHES.write_text(json.dumps({"hub.exe": {"exited": 3}}))
        self.assertEqual(compat.failures(self.p, {"Hub": ("hub.exe",)}, self.logs), [])

    def test_a_plugin_whose_newest_load_did_not_finish(self):
        self._load("Good", self.now - 5000); self._load("Broke", self.now - 5000); self._load("Broke", self.now - 3000, ok=False)
        self._load("Busy", self.now - 60, ok=False)                                                       # may still be loading
        self.assertEqual([x["name"] for x in compat.failures(self.p, {}, self.logs)], ["Broke"])
        compat.VOTES.write_text(json.dumps({"VST3:broke": {"verdict": "broken"}}))                        # already told us
        self.assertEqual(compat.failures(self.p, {}, self.logs), [])


if __name__ == "__main__": unittest.main()
