import tempfile, unittest
from pathlib import Path
from vstenv.progress import Reporter


class RecordTest(unittest.TestCase):
    def test_a_task_is_kept_on_disk_with_step_times_and_the_run_before(self):
        d = Path(tempfile.mkdtemp()); f = d / "task-x.log"
        r = Reporter(); r.record_to(f); r.step("Wine fixes"); r.log("downloading"); r.fail("offline"); r.stop_recording()
        first = f.read_text()
        self.assertIn("... Wine fixes", first); self.assertIn("downloading", first)
        self.assertRegex(first, r"fail Wine fixes \(\d+\.\d s\): offline"); self.assertIn("== end", first)
        r.record_to(f); r.step("again"); r.ok(); r.stop_recording()
        self.assertEqual((d / "task-x.log.1").read_text(), first)
        r.log("after the end is not written"); self.assertNotIn("after the end", f.read_text())


if __name__ == "__main__":
    unittest.main()
