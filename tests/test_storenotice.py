"""The note shown as a store app opens."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from vstenv import storenotice


class StoreNotice(unittest.TestCase):
    def test_shown_until_told_not_to(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(storenotice, "HIDDEN", Path(tmp) / "c/hidden"):
            self.assertTrue(storenotice.wanted("Waves Central"))
            storenotice.hide()
            self.assertFalse(storenotice.wanted("Waves Central"))

    def test_not_for_a_store_row_that_installs_no_plugins(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(storenotice, "HIDDEN", Path(tmp) / "hidden"):
            self.assertFalse(storenotice.wanted("iLok License Manager"))

    def test_which_programs_are_stores(self):
        prog = lambda n, pub="": NS(name=n, publisher=pub, exe="x.exe", sources=())
        self.assertTrue(storenotice.is_store(prog("Waves Central 17.1.8")))
        self.assertTrue(storenotice.is_store(prog("SINE Player")))
        self.assertFalse(storenotice.is_store(prog("Cubase 14")))

    def test_every_way_in_the_window_asks_first(self):
        src = (Path(__file__).resolve().parent.parent / "vstenv/gui.py").read_text()
        for m in ("run_program", "open_manager"):
            self.assertIn("self.store_notice(", src.split(f"def {m}(self", 1)[1].split("\n    def ", 1)[0])


if __name__ == "__main__": unittest.main()
