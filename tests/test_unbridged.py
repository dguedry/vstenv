"""Plugins that arrive while nothing follows the program installing them.

Waves Central, 2026-12-15: its installer started it, vstenv restarted it with its
fixes, and no watcher was on it. L2 was installed, Central closed, Repair pressed,
and the plugin was in no DAW."""
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from vstenv import paths, yabridge

A, B = frozenset({("a", 1)}), frozenset({("a", 1), ("b", 2)})


class UnbridgedTest(unittest.TestCase):
    def test_compares_with_the_last_completed_sync(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(paths, "DATA", Path(tmp)):
            self.assertTrue(yabridge.unbridged(None, A)); self.assertFalse(yabridge.unbridged(None, frozenset()))
            yabridge.mark_bridged(A)
            self.assertFalse(yabridge.unbridged(None, A)); self.assertTrue(yabridge.unbridged(None, B))

    def test_repair_bridges_what_is_not_bridged(self):
        src = Path("vstenv/setup.py").read_text()
        self.assertIn("yabridge.sync(p, r) if yabridge.unbridged(p)", src[src.index("def prepare"):src.index("def setup")])


class GuiWatchTest(unittest.TestCase):
    def _run(self, sigs, bridged=A, busy=False):
        try: from vstenv import gui
        except (ImportError, ValueError) as e: self.skipTest(str(e))
        calls = []; seq = list(sigs)
        win = types.SimpleNamespace(busy=busy, prefix=None, is_ready=lambda: True, after_change=lambda *a, **k: calls.append(k))
        with mock.patch.object(gui.yabridge, "plugin_signature", side_effect=lambda _p: seq.pop(0)), \
             mock.patch.object(gui.yabridge, "unbridged", side_effect=lambda _p, s: s != bridged), \
             mock.patch.object(gui, "ui", side_effect=lambda f: f()):
            gui.Window._watch_unbridged(win, sleep=lambda s: None, rounds=len(sigs))
        return len(calls)

    def test_bridges_once_the_files_hold_still_and_only_once(self): self.assertEqual(self._run([A, B, B, B, B, B]), 1)
    def test_nothing_new(self): self.assertEqual(self._run([A, A, A]), 0)
    def test_still_copying(self): self.assertEqual(self._run([A, B, B | {("c", 3)}]), 0)
    def test_waits_while_a_task_runs(self): self.assertEqual(self._run([B, B, B], busy=True), 0)


if __name__ == "__main__":
    unittest.main()
