import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vstenv import checkin, library, selfupdate, transfer


class CheckInTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = [mock.patch.object(checkin, "STATE", self.tmp / "data/install-count.json"),
                  mock.patch.object(checkin, "OFF", self.tmp / "config/update-check-off"),
                  mock.patch.object(checkin, "OLD_OFF", self.tmp / "config/count-off"),
                  mock.patch.object(checkin, "SAID", self.tmp / "config/update-check-said"),
                  mock.patch.object(checkin, "_fallback_latest", lambda timeout: self.fallback),
                  mock.patch.dict(os.environ, {checkin.ENV_OFF: "", checkin.OLD_ENV_OFF: ""})]
        self.fallback = ""
        self.reply = {"ok": True, "counted": True}
        for x in self.p: x.start()
        self.calls = []
        def fake(method, path, body=None, *, auth=True, timeout=30):
            self.calls.append((method, path, auth)); return dict(self.reply)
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

    def test_a_release_later_the_same_day_is_still_offered(self):
        """2026-12-13: the day's ask heard 0.1.231 while the site was behind; 0.1.242
        to 0.1.244 came out that afternoon and no banner showed until the next day."""
        self.reply = {"ok": True, "counted": True, "version": "0.1.231",
                      "url": "https://github.com/dguedry/vstenv/releases/tag/v0.1.231"}
        checkin.check_in()
        self.assertEqual(checkin.latest()[0], "0.1.231")
        self.fallback = "0.1.244"
        self.assertFalse(checkin.refresh_latest(), "not again within the hour")
        with mock.patch.object(checkin.time, "time", return_value=__import__("time").time() + 3601):
            self.assertFalse(checkin.check_in(), "the same day: not counted again")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(checkin.latest(), ("0.1.244", "https://github.com/dguedry/vstenv/releases/tag/v0.1.244"))
        self.fallback = "0.1.200"            # an older answer never takes a version back
        self.assertFalse(checkin.refresh_latest(now=lambda: 10 ** 12))
        self.assertEqual(checkin.latest()[0], "0.1.244")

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


    def test_the_newest_version_is_kept_and_offered(self):
        self.reply.update(version="99.0.1", url="https://github.com/dguedry/vstenv/releases/tag/v99.0.1")
        checkin.check_in()
        self.assertEqual(checkin.latest(), ("99.0.1", "https://github.com/dguedry/vstenv/releases/tag/v99.0.1"))
        self.assertTrue(checkin.update_available())
        checkin.set_enabled(False)
        self.assertFalse(checkin.update_available())               # off: no bar either

    def test_this_version_or_older_offers_nothing(self):
        self.reply.update(version="0.0.1", url="https://example.invalid/x")
        checkin.check_in()
        self.assertEqual(checkin.latest()[1], checkin.RELEASES)     # only GitHub links are followed
        self.assertFalse(checkin.update_available())

    def test_the_repository_answers_when_the_library_does_not(self):
        self.req.stop()
        self.fallback = "99.0.2"
        with mock.patch.object(library, "request", side_effect=library.LibraryError("offline")):
            self.assertFalse(checkin.check_in())                    # nothing counted
        self.req.start()
        self.assertEqual(checkin.latest(), ("99.0.2", checkin.RELEASES))
        self.assertTrue(checkin.due())                              # and the count is tried again

    def test_a_count_off_from_before_the_rename_still_turns_it_off(self):
        checkin.OLD_OFF.parent.mkdir(parents=True, exist_ok=True); checkin.OLD_OFF.write_text("off")
        self.assertFalse(checkin.enabled())
        with mock.patch.dict(os.environ, {checkin.OLD_ENV_OFF: "1"}):
            checkin.OLD_OFF.unlink(); self.assertFalse(checkin.enabled())
        checkin.OLD_OFF.write_text("off"); checkin.set_enabled(True)
        self.assertTrue(checkin.enabled()); self.assertFalse(checkin.OLD_OFF.exists())

    def test_said_once(self):
        self.assertTrue(checkin.first_time())
        self.assertFalse(checkin.first_time())

    def test_versions_compare_by_number(self):
        self.assertTrue(checkin.is_newer("0.1.210", "0.1.209"))
        self.assertTrue(checkin.is_newer("0.2", "0.1.999"))
        self.assertFalse(checkin.is_newer("0.1.99", "0.1.100"))
        self.assertFalse(checkin.is_newer("0.1.209", "0.1.209"))
        self.assertFalse(checkin.is_newer("", "0.1.1"))
        self.assertFalse(checkin.is_newer("garbage", "0.1.1"))


class FarBehindTest(unittest.TestCase):
    """Some computers sat 30 releases back with the banner showing: from FAR_BEHIND the app says so and asks every few days."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.p = [mock.patch.object(checkin, "REMINDED", self.tmp / "config/update-reminded"),
                  mock.patch.object(checkin, "update_available", lambda: True),
                  mock.patch.object(checkin, "latest", lambda: (self.latest, checkin.RELEASES))]
        for x in self.p: x.start()

    def tearDown(self):
        for x in self.p: x.stop()

    def test_how_far(self):
        self.assertEqual(checkin.releases_behind("0.1.287", "0.1.254"), 33)
        self.assertEqual(checkin.releases_behind("0.1.287", "0.1.287"), 0)
        self.assertEqual(checkin.releases_behind("0.1.280", "0.1.287"), 0)
        self.assertEqual(checkin.releases_behind("0.2.1", "0.1.287"), 99)

    def test_asks_every_few_days_only_when_far_behind(self):
        import datetime
        d = datetime.date(2026, 12, 20)
        with mock.patch.object(checkin, "__version__", "0.1.280"):
            self.latest = "0.1.287"; self.assertFalse(checkin.remind_due(today=d))        # 7 behind: the banner is enough
            self.latest = "0.1.289"; self.assertFalse(checkin.remind_due(today=d))        # 9
            self.latest = "0.1.290"
            self.assertTrue(checkin.remind_due(today=d))
            self.assertFalse(checkin.remind_due(today=d))
            self.assertFalse(checkin.remind_due(today=d + datetime.timedelta(days=2)))
            self.assertTrue(checkin.remind_due(today=d + datetime.timedelta(days=3)))


class SelfUpdateTest(unittest.TestCase):
    def test_installation_from_the_app_path(self):
        self.assertEqual(selfupdate.installation("[Instance]\napp-path=/home/u/.local/share/flatpak/app/x/files\n"), "user")
        self.assertEqual(selfupdate.installation("[Instance]\napp-path=/var/lib/flatpak/app/x/files\n"), "system")
        self.assertIsNone(selfupdate.installation("[Application]\nname=x\n"))

    def test_installed_version_and_update_command(self):
        calls = []
        def run(cmd, **kw):
            calls.append(cmd)
            out = "          ID: io.github.dguedry.vstenv\n     Version: 0.1.210\n" if cmd[1] == "info" else "done"
            return mock.Mock(returncode=0, stdout=out, stderr="")
        with mock.patch.object(selfupdate, "installation", return_value="user"), mock.patch.object(selfupdate.host, "run", run):
            self.assertEqual(selfupdate.installed_version(), "0.1.210")
            self.assertEqual(selfupdate.install(), (True, "done"))
        self.assertEqual(calls[1], ["flatpak", "update", "--user", "-y", "--noninteractive", "io.github.dguedry.vstenv"])

    def test_outside_flatpak_nothing_is_installed_or_restarted(self):
        with mock.patch.object(selfupdate, "installation", return_value=None):
            self.assertFalse(selfupdate.install()[0])
            self.assertIsNone(selfupdate.restart_command())
            quit = mock.Mock()
            self.assertFalse(selfupdate.restart(quit)); quit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
