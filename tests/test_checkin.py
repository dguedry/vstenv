import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vstenv import checkin, library, transfer


class CheckInTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = [mock.patch.object(checkin, "STATE", self.tmp / "data/install-count.json"),
                  mock.patch.object(checkin, "OFF", self.tmp / "config/count-off"),
                  mock.patch.dict(os.environ, {checkin.ENV_OFF: ""})]
        for x in self.p: x.start()
        self.calls = []
        def fake(method, path, body=None, *, auth=True, timeout=30):
            self.calls.append((method, path, auth)); return {"ok": True, "counted": True}
        self.req = mock.patch.object(library, "request", side_effect=fake); self.req.start()

    def tearDown(self):
        self.req.stop()
        for x in self.p: x.stop()

    def test_once_a_day_with_a_kept_number(self):
        self.assertTrue(checkin.check_in())
        self.assertFalse(checkin.check_in())                      # the same day: not sent again
        self.assertEqual(len(self.calls), 1)
        method, path, auth = self.calls[0]
        self.assertEqual((method, auth), ("GET", False))           # never with the sign-in
        self.assertTrue(path.startswith("/checkin?app=vstenv&v="))
        first = json.loads(checkin.STATE.read_text())["id"]
        self.assertRegex(first, r"^[0-9a-f]{32}$")
        self.assertIn(f"id={first}", path)
        checkin.STATE.write_text(json.dumps({"id": first, "day": "2000-01-01"}))
        self.assertTrue(checkin.check_in())                        # another day: the same number
        self.assertIn(f"id={first}", self.calls[1][1])

    def test_only_version_distro_and_number_are_sent(self):
        checkin.check_in()
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(self.calls[0][1]).query)
        self.assertEqual(set(q), {"app", "v", "id", "distro"})
        self.assertRegex(q["distro"][0], r"^[a-z0-9._-]{1,32}$")

    def test_off_sends_nothing(self):
        checkin.set_enabled(False)
        self.assertFalse(checkin.enabled())
        self.assertFalse(checkin.check_in())
        checkin.set_enabled(True)
        with mock.patch.dict(os.environ, {checkin.ENV_OFF: "1"}):
            self.assertFalse(checkin.check_in())
        self.assertEqual(self.calls, [])

    def test_a_failed_day_is_tried_again(self):
        self.req.stop()
        with mock.patch.object(library, "request", side_effect=library.LibraryError("offline")):
            self.assertFalse(checkin.check_in())
        self.req.start()
        self.assertTrue(checkin.due())
        self.assertTrue(checkin.check_in())

    def test_distro_prefers_the_host(self):
        files = {"/run/host/os-release": 'NAME="Fedora Linux"\nID=fedora\n', "/etc/os-release": "ID=org.freedesktop.platform\n"}
        def read(self_, errors=None):
            if str(self_) in files: return files[str(self_)]
            raise OSError
        with mock.patch.object(Path, "read_text", read):
            self.assertEqual(checkin.distro(), "fedora")

    def test_a_copy_to_another_computer_gets_its_own_number(self):
        self.assertIn(checkin.STATE.name, transfer.SKIP_DATA)


if __name__ == "__main__":
    unittest.main()
