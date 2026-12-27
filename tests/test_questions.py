import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vstenv import checkin, compat, library, questions, transfer

Q = {"id": "a" * 20, "format": "VST3", "name": "Zen Synth", "question": "What does the message say?\nAll of it helps.", "at": "2026-12-26T10:00:00Z"}


class QuestionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for m in (mock.patch.object(questions, "OFF", self.tmp / "config/questions-off"),
                  mock.patch.object(questions, "STATE", self.tmp / "data/questions.json"),
                  mock.patch.object(compat, "VOTES", self.tmp / "votes.json"),
                  mock.patch.object(compat, "LOGS_SENT", self.tmp / "logs-sent.json"),
                  mock.patch.object(checkin, "STATE", self.tmp / "install-count.json"),
                  mock.patch.object(checkin, "OFF", self.tmp / "update-check-off"),
                  mock.patch.object(checkin, "OLD_OFF", self.tmp / "count-off"),
                  mock.patch.dict(os.environ, {checkin.ENV_OFF: "", checkin.OLD_ENV_OFF: ""}),
                  mock.patch.object(library, "request", side_effect=self.request)):
            m.start(); self.addCleanup(m.stop)
        checkin.STATE.write_text(json.dumps({"id": "c" * 32, "day": checkin._today()}))
        self.calls, self.reply, self.error = [], {"questions": [dict(Q)]}, None

    def request(self, method, path, body=None, *, auth=True, timeout=30):
        self.calls.append((method, path, body, auth))
        if self.error: raise self.error
        return self.reply

    def reported(self): compat.VOTES.write_text(json.dumps({"VST3:zen synth": {"verdict": "broken", "problem": "licence"}}))

    def test_the_library_is_not_asked_when_nothing_was_reported(self):
        self.assertEqual(questions.fetch(force=True), [])
        compat.VOTES.write_text(json.dumps({"VST3:zen synth": {"verdict": "works"}}))
        self.assertEqual(questions.fetch(force=True), []); self.assertEqual(self.calls, [])
        compat.LOGS_SENT.write_text(json.dumps({"App:x": "0.1.300"}))            # a log that was sent is a report too
        self.assertEqual(len(questions.fetch(force=True)), 1)

    def test_a_question_comes_in_and_is_not_asked_for_again_at_once(self):
        self.reported()
        self.assertEqual(questions.fetch(), [Q])
        self.assertEqual(self.calls, [("POST", "/questions", {"id": "c" * 32, "v": questions.__version__}, False)])   # nothing else, and no sign-in
        self.assertEqual(questions.fetch(), [Q]); self.assertEqual(len(self.calls), 1)
        s = json.loads(questions.STATE.read_text()); s["at"] -= questions.FETCH_HOURS * 3600; questions.STATE.write_text(json.dumps(s))
        self.reply = {"questions": []}
        self.assertEqual(questions.fetch(), []); self.assertEqual(len(self.calls), 2)      # taken back meanwhile

    def test_a_question_about_a_fix_is_answered_yes_or_no_and_the_report_follows(self):
        self.reported(); self.reply = {"questions": [dict(Q, fix="0.1.331")]}
        self.assertEqual(questions.fetch(force=True)[0]["fix"], "0.1.331")
        questions.answer(Q["id"], works=False, log="its new log")
        self.assertEqual({k: self.calls[-1][2].get(k) for k in ("works", "log", "answer")}, {"works": False, "log": "its new log", "answer": ""})
        self.assertEqual(compat.my_vote("VST3", "Zen Synth")["verdict"], "broken"); self.assertEqual(questions.waiting(), [])
        questions.fetch(force=True); questions.answer(Q["id"], works=True, log="never sent")
        self.assertNotIn("log", self.calls[-1][2]); self.assertIs(self.calls[-1][2]["works"], True)
        self.assertEqual(compat.my_vote("VST3", "Zen Synth")["verdict"], "works")
        self.reply = {"questions": [dict(Q, fix="<b>")]}; self.reported(); self.assertNotIn("fix", questions.fetch(force=True)[0])

    def test_off_means_off(self):
        self.reported(); questions.fetch(force=True); n = len(self.calls)
        questions.set_enabled(False)
        self.assertEqual((questions.fetch(force=True), questions.waiting(), len(self.calls)), ([], [], n))
        questions.set_enabled(True); self.assertEqual(questions.waiting(), [Q])
        checkin.set_enabled(False)
        self.assertEqual((questions.fetch(force=True), len(self.calls)), ([], n))

    def test_no_connection_keeps_what_is_known(self):
        self.reported(); questions.fetch(force=True)
        self.error = library.LibraryError("no connection")
        self.assertEqual(questions.fetch(force=True), [Q])

    def test_only_a_real_question_is_shown(self):
        self.reported()
        self.reply = {"questions": [None, "x", {"id": "../../x", "name": "a", "question": "b"}, {**Q, "question": " "}, {**Q, "question": "a\x1b[2Jb\u202ec" + "d" * 900}]}
        got = questions.fetch(force=True)
        self.assertEqual(len(got), 1); self.assertTrue(got[0]["question"].startswith("a[2Jbcd")); self.assertEqual(len(got[0]["question"]), 500)
        self.reply = ["odd"]; self.assertEqual(questions.fetch(force=True), [])

    def test_later_puts_it_off_for_a_day(self):
        self.reported(); questions.fetch(force=True); questions.later(Q["id"])
        self.assertEqual(questions.waiting(), [])
        questions.fetch(force=True); self.assertEqual(questions.waiting(), [])             # fetching again does not bring it back early
        self.assertEqual(questions.waiting(time.time() + questions.LATER_HOURS * 3600 + 5), [Q])

    def test_an_answer_is_cleaned_sent_once_and_gone(self):
        self.reported(); questions.fetch(force=True)
        self.reply = {"ok": True}
        questions.answer(Q["id"], f"  It says error 28 in {Path.home()}/x\nask me@example.org ")
        method, path, body, auth = self.calls[-1]
        self.assertEqual((method, path, auth), ("POST", "/questions/" + Q["id"], False))
        self.assertEqual(body["answer"], "It says error 28 in ~/x\nask <email>")
        self.assertEqual(questions.waiting(), [])

    def test_no_thanks_sends_no_words(self):
        self.reported(); questions.fetch(force=True)
        questions.answer(Q["id"], "typed, then changed their mind", declined=True)
        self.assertEqual(self.calls[-1][2], {"id": "c" * 32, "v": questions.__version__, "declined": True})
        self.assertEqual(questions.waiting(), [])

    def test_what_could_not_be_sent_stays(self):
        self.reported(); questions.fetch(force=True)
        with self.assertRaises(RuntimeError): questions.answer(Q["id"], "  ")
        self.error = library.LibraryError("no connection")
        with self.assertRaisesRegex(RuntimeError, "no connection"): questions.answer(Q["id"], "yes")
        self.assertEqual(questions.waiting(), [Q])
        self.error.status = 404                                    # taken back, or answered from another window
        with self.assertRaisesRegex(RuntimeError, "not needed any more"): questions.answer(Q["id"], "yes")
        self.assertEqual(questions.waiting(), [])

    def test_a_copy_does_not_take_the_questions_along(self): self.assertIn("questions.json", transfer.SKIP_DATA)


class FollowUpTest(unittest.TestCase):
    def test_every_named_problem_has_one(self):
        self.assertEqual(set(compat.FOLLOW_UPS), set(compat.PROBLEMS) - {"other"})
        for q, picks, hint in compat.FOLLOW_UPS.values():
            self.assertTrue(q.endswith("?") and hint and 2 <= len(picks) <= 5)

    def test_the_note(self):
        self.assertEqual(compat.note_of("It shows an error message", " Error 28 \n enable "), "It shows an error message: Error 28 enable")
        self.assertEqual(compat.note_of("", ""), ""); self.assertEqual(compat.note_of("As it opens", " "), "As it opens")
        self.assertEqual(len(compat.note_of("a", "b" * 500)), compat.NOTE_MAX)
