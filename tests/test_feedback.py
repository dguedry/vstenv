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
        for k in ("CONFIRM", "OFFERED", "VOTES", "ASKED", "LAUNCHES", "CACHE"):
            m = mock.patch.object(compat, k, self.tmp / k.lower()); m.start(); self.addCleanup(m.stop)
        m = mock.patch.object(checkin, "enabled", lambda: True); m.start(); self.addCleanup(m.stop)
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
