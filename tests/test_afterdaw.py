"""After the DAW closes, one question about the plugins it used (afterdaw.py, yabridge's launcher block)."""
import json, os, subprocess, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vstenv import afterdaw, compat, yabridge


def wait_for(f, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if f(): return True
        time.sleep(0.1)
    return False


class WatcherScriptTest(unittest.TestCase):
    """The script the launcher starts: one watcher per program, the command once it has ended."""
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.root = Path(self.t.name)
        self.out = self.root / "ran.txt"
        stub = self.root / "vstenv-stub"; stub.write_text(f'#!/bin/sh\necho "$*" >> {self.out}\n'); stub.chmod(0o755)
        self.script = self.root / "after-daw.sh"
        text = afterdaw.script_text([str(stub)]).replace("sleep 15", "sleep 0.2").replace("sleep 5", "sleep 0.1")
        self.script.write_text(text)
        (self.root / "run").mkdir()
        self.env = {**os.environ, "XDG_RUNTIME_DIR": str(self.root / "run")}

    def tearDown(self): self.t.cleanup()

    def start(self, pid):
        return subprocess.Popen(["sh", str(self.script), str(pid)], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_once_per_program_and_only_after_it_ended(self):
        daw = subprocess.Popen(["sleep", "30"])
        try:
            first = self.start(daw.pid)
            # the second starts once the first holds the lock: started together, either may win it
            self.assertTrue(wait_for((self.root / "run" / f"vstenv-after-daw-{daw.pid}").is_dir))
            second = self.start(daw.pid)
            self.assertEqual(second.wait(10), 0)                     # the second watcher leaves at once
            time.sleep(1); self.assertFalse(self.out.exists())       # nothing while the DAW runs
            daw.terminate(); daw.wait()
            self.assertTrue(wait_for(self.out.exists)); first.wait(10)
            line = self.out.read_text().strip()
            self.assertRegex(line, r"^after-daw --since \d+ --by sleep$")
            self.assertEqual(len(self.out.read_text().splitlines()), 1)
        finally:
            if daw.poll() is None: daw.kill()

    def test_not_a_pid(self):
        for arg in ("", "abc", "999999999"):
            self.assertEqual(subprocess.run(["sh", str(self.script), arg], env=self.env, timeout=10).returncode, 0)
        self.assertFalse(self.out.exists())

    def test_written_with_the_apps_command(self):
        with mock.patch.object(afterdaw, "SCRIPT", self.root / "w/after-daw.sh"):
            self.assertTrue(afterdaw.write_script()); self.assertFalse(afterdaw.write_script())
            self.assertTrue(os.access(afterdaw.SCRIPT, os.X_OK))
            self.assertIn("after-daw --since", afterdaw.SCRIPT.read_text())


class LauncherBlockTest(unittest.TestCase):
    """The launcher starts the watcher detached, with yabridge's last argument (the DAW's pid), and goes on at once."""
    def test_block_starts_the_script_with_the_last_argument(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t); data = home / ".local/share/vstenv"; data.mkdir(parents=True)
            got = home / "got.txt"
            (data / "after-daw.sh").write_text(f'echo "$1" > {got}\n')
            script = home / "launch.sh"
            script.write_text("#!/bin/sh\n" + yabridge._OUR_AFTER + "echo host-started\n")
            t0 = time.monotonic()
            cp = subprocess.run(["sh", str(script), "plugin.vst3", "socket", "4242"], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                                capture_output=True, text=True, timeout=10)
            self.assertEqual(cp.stdout.strip(), "host-started"); self.assertLess(time.monotonic() - t0, 2)
            self.assertTrue(wait_for(got.exists)); self.assertEqual(got.read_text().strip(), "4242")
            got.unlink()
            subprocess.run(["sh", str(script), "plugin.vst3", "socket", "notapid"], env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, timeout=10)
            time.sleep(0.5); self.assertFalse(got.exists())

    def test_added_to_the_launcher(self):
        self.assertIn((yabridge.LAUNCHER_AFTER_MARK, yabridge._OUR_AFTER), yabridge._BLOCKS)


class QuestionTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); root = Path(self.t.name)
        self.logs = root / "logs"; self.logs.mkdir()
        self.p = SimpleNamespace()
        self.patches = [mock.patch.object(compat, "CONFIRM", root / "confirm.json"),
                        mock.patch.object(afterdaw, "CONFIRM_NOW", root / "confirm-now.json"),
                        mock.patch.object(compat, "can_vote", lambda: True),
                        mock.patch.object(compat, "logs_enabled", lambda: False),
                        mock.patch.object(compat, "should_ask", lambda: False),
                        mock.patch.object(afterdaw.checkin, "check_in", lambda: False),
                        mock.patch.object(compat, "to_confirm", lambda p, log_dir=None, vendor_list=None: [
                            {"format": "VST3", "name": "Diva", "status": "loads"}, {"format": "VST3", "name": "Pigments", "status": "loads"},
                            {"format": "VST3", "name": "Old One", "status": "loads"}, {"format": "App", "name": "Hub", "status": "opens"}])]
        for x in self.patches: x.start()
        self.since = time.time() - 600
        self.used = {("VST3", "diva"), ("VST3", "pigments")}
        self.patches.append(mock.patch.object(compat, "used", lambda log_dir=None, since=0: self.used if since >= self.since - 1 else self.used | {("VST3", "old one")}))
        self.patches[-1].start()
        self.asked = []; self.votes = []
        self.patches.append(mock.patch.object(compat, "confirm", lambda p, works, rest=(): self.votes.extend(works) or len(works))); self.patches[-1].start()
        self.patches.append(mock.patch.object(afterdaw, "open_list", lambda found: self.asked.append(("list", found)))); self.patches[-1].start()

    def tearDown(self):
        for x in self.patches: x.stop()
        self.t.cleanup()

    def ask(self, answer):
        def f(title, body): self.asked.append((title, body)); return answer
        return f

    def test_only_this_sessions_plugins_and_no_apps(self):
        self.assertEqual([x["name"] for x in afterdaw.items(self.p, self.since, self.logs)], ["Diva", "Pigments"])

    def test_they_work_sends_works_for_each(self):
        self.assertEqual(afterdaw.run(self.p, self.since, "reaper", self.logs, ask=self.ask("works")), "works: 2 sent")
        title, body = self.asked[0]
        self.assertIn("Diva, Pigments in REAPER.", body); self.assertIn("No name", body)
        self.assertEqual([x["name"] for x in self.votes], ["Diva", "Pigments"])

    def test_not_all_opens_the_list(self):
        self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("check")), "opened the list")
        self.assertEqual(self.asked[-1][0], "list"); self.assertEqual(self.votes, [])

    def test_once_a_day(self):
        afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("works"))
        self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("works")), "not due")

    def test_ignored_three_times_never_again(self):
        for i in range(afterdaw.IGNORED_MAX):
            d = json.loads(compat.CONFIRM.read_text()) if compat.CONFIRM.exists() else {}
            d["notified"] = 0; compat.CONFIRM.write_text(json.dumps(d))
            self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("")), "no answer")
        d = json.loads(compat.CONFIRM.read_text()); d["notified"] = 0; compat.CONFIRM.write_text(json.dumps(d))
        self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("works")), "not due")

    def test_not_asked(self):
        with mock.patch.object(compat, "logs_enabled", lambda: True):        # said yes to everything: promised no more questions
            self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("works")), "not due")
        with mock.patch.object(compat, "can_vote", lambda: False):           # update check off: nothing is sent
            self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("works")), "not due")
        self.used = set()
        self.assertEqual(afterdaw.run(self.p, self.since, "", self.logs, ask=self.ask("works")), "nothing to ask")
        self.assertEqual(self.asked, [])

    def test_many_names_are_counted(self):
        found = [{"name": n} for n in ("A", "B", "C", "D", "E")]
        self.assertIn("A, B, C and 2 more in Bitwig Studio.", afterdaw.wording(found, "BitwigStudio")[1])
        self.assertIn("You used A, B, C and 2 more. One", afterdaw.wording(found, "java")[1])

    def test_the_list_for_the_app_is_taken_once(self):
        afterdaw.CONFIRM_NOW.write_text(json.dumps({"at": time.time(), "items": [{"format": "VST3", "name": "Diva"}, {"bad": 1}]}))
        self.assertEqual(afterdaw.take_list(), [{"format": "VST3", "name": "Diva"}])
        self.assertEqual(afterdaw.take_list(), [])
        afterdaw.CONFIRM_NOW.write_text(json.dumps({"at": time.time() - 7200, "items": [{"format": "VST3", "name": "Diva"}]}))
        self.assertEqual(afterdaw.take_list(), [])


class UsedSinceTest(unittest.TestCase):
    def test_loads_before_since_are_left_out(self):
        with tempfile.TemporaryDirectory() as t:
            logs = Path(t); now = time.time()
            def block(when, name): return (f"== {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(when))} pid 1: x\n"
                                           f"Preparing to load VST3 plugin at '/p/{name}.vst3'\nFinished initializing '/p/{name}.vst3'\n")
            (logs / "plugin-host.log").write_text(block(now - 7200, "Early") + block(now - 60, "Late"))
            self.assertEqual(compat.used(logs), {("VST3", "early"), ("VST3", "late")})
            self.assertEqual(compat.used(logs, since=now - 600), {("VST3", "late")})
