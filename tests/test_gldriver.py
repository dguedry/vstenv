import tempfile, unittest
from pathlib import Path
from unittest import mock
from vstenv import gldriver

LINE = "NVRM version: NVIDIA UNIX {}Kernel Module {} 595.112.13  Release Build\nGCC version: 15.2.0\n"

class GlDriver(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = Path(t.name)
        self.v = self.d / "version"; self.v.write_text(LINE.format("Open ", "for x86_64"))
        self.box = self.d / "info"; self.box.write_text("")
        self.gl = self.d / "usr/lib/x86_64-linux-gnu/GL"; (self.gl / "default").mkdir(parents=True)
    def missing(self): return gldriver.missing(self.v, self.d, self.box)

    def test_an_older_extension_does_not_count(self):
        (self.gl / "nvidia-595-112-07").mkdir(); self.assertEqual(self.missing(), "595.112.13")
        (self.gl / "nvidia-595-112-13").mkdir(); self.assertEqual(self.missing(), "")
    def test_the_closed_driver_reads_the_same(self):
        self.v.write_text(LINE.format("x86_64 ", "")); self.assertEqual(self.missing(), "595.112.13")
    def test_no_nvidia_driver_or_no_sandbox(self):
        self.v.unlink(); self.assertEqual(self.missing(), "")
        self.v.write_text(LINE.format("Open ", "for x86_64")); self.box.unlink(); self.assertEqual(self.missing(), "")
    def test_software_drawing_only_then_and_a_chosen_renderer_stays(self):
        with mock.patch.object(gldriver, "missing", return_value="595.1"):
            e = {}; gldriver.prepare(e); self.assertEqual(e, {"GSK_RENDERER": "cairo"})
            e = {"GSK_RENDERER": "gl"}; gldriver.prepare(e); self.assertEqual(e, {"GSK_RENDERER": "gl"})
        with mock.patch.object(gldriver, "missing", return_value=""):
            e = {}; gldriver.prepare(e); self.assertEqual(e, {})
