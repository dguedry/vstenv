import subprocess, tempfile, time, unittest
from pathlib import Path
from unittest import mock
from vstenv import host
from vstenv.wine import Prefix, WineBuild

class Scope(unittest.TestCase):
    def make(self, running, procs, holders=[]):
        p = Prefix(Path("/nonexistent/prefix"), WineBuild(Path("/nonexistent/wine")))
        p.wineserver_running = lambda: running
        p.processes = lambda exe_name=None: procs
        p.lock_holders = lambda: holders
        return p
    def test_none(self): self.assertEqual(self.make(False, []).wineserver_scope(), "none")
    def test_ours(self): self.assertEqual(self.make(True, [(1, "/x/bin/wineserver"), (2, "C:\\a.exe")]).wineserver_scope(), "ours")
    def test_foreign(self): self.assertEqual(self.make(True, []).wineserver_scope(), "foreign")
    def test_foreign_with_only_clients_visible(self):
        # our own clients can be visible while the server that serves them is not
        self.assertEqual(self.make(True, [(2, "C:\\windows\\system32\\cmd.exe")]).wineserver_scope(), "foreign")
    def test_lock_holder_wins_over_environment_scan(self):
        # a wineserver started with an unusual environment is still ours if the host sees its pid
        self.assertEqual(self.make(True, [], holders=[4242]).wineserver_scope(), "ours")
    def test_unreadable_locks_and_empty_scan_is_unknown_not_foreign(self):
        self.assertEqual(self.make(True, [], holders=None).wineserver_scope(), "unknown")
    def test_unreadable_locks_but_server_in_scan_is_ours(self):
        self.assertEqual(self.make(True, [(1, "/x/bin/wineserver")], holders=None).wineserver_scope(), "ours")

class Kill(unittest.TestCase):
    """`wineserver -k` is silent when the server outlives it (2026-12-28: Restart Wine said "restarted")."""
    def kill(self, holders, code=0):
        p = Prefix(Path("/nonexistent/prefix"), WineBuild(Path("/nonexistent/wine")))
        seen = iter(holders); last = holders[-1]
        p.lock_holders = lambda: next(seen, last)
        p.wine_env = lambda *a, **k: {}
        cp = mock.Mock(returncode=code, stderr=""); self.sent = []
        p.kill_pids = lambda pids, sig="TERM", wait=2.0: self.sent.append((sorted(pids), sig))
        with mock.patch.object(host, "run", return_value=cp), mock.patch.object(host, "sh", return_value="State:\tD (disk sleep)\n"), \
             mock.patch("vstenv.wine.time.sleep"): return p.kill()
    def test_gone(self): self.assertEqual(self.kill([[7], []]), "")
    def test_none_ran(self): self.assertEqual(self.kill([[]]), "")
    def test_a_new_server_is_not_the_old_one(self): self.assertEqual(self.kill([[7], [9]]), "")
    def test_unreadable_locks_are_not_a_failure(self): self.assertEqual(self.kill([None]), "")
    def test_still_there(self):
        said = self.kill([[7]]); self.assertIn("process 7", said); self.assertIn("disk sleep", said)

    def test_a_server_the_command_did_not_find_is_stopped_here(self):
        self.assertEqual(self.kill([[7]] * 9 + [[]], code=1), ""); self.assertEqual(self.sent, [([7], "INT")])
    def test_and_ended_when_it_does_not_listen(self):
        self.assertIn("process 7", self.kill([[7]], code=1)); self.assertEqual([x for _, x in self.sent], ["INT", "KILL"])
    def test_a_server_that_got_the_signal_is_left_alone(self):
        self.kill([[7]], code=0); self.assertEqual(self.sent, [])

class DeletedLock(unittest.TestCase):
    """/tmp cleaners delete the lock of a server that runs for weeks, and leave its socket."""
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = Path(t.name).resolve()
        self.p = Prefix(self.d, WineBuild(Path("/nonexistent/wine"))); self.p.wineserver_dir = lambda: self.d
    def server(self):
        exe = self.d / "wineserver"; exe.write_text("#!/bin/sh\nread x\n"); exe.chmod(0o755)   # a script's comm is its name
        proc = subprocess.Popen([str(exe)], cwd=self.d, stdin=subprocess.PIPE)
        self.addCleanup(proc.stdin.close); self.addCleanup(proc.wait); self.addCleanup(proc.kill)
        for _ in range(100):
            if Path(f"/proc/{proc.pid}/comm").read_text().strip() == "wineserver": break
            time.sleep(0.02)
        return proc.pid
    def test_found_by_its_folder(self):
        pid = self.server(); (self.d / "socket").touch()
        for lock in (False, True):      # deleted, then made again by a `wineserver -k` that found nobody
            if lock: (self.d / "lock").touch()
            self.assertTrue(self.p.wineserver_running()); self.assertEqual(self.p.lock_holders(), [pid])
    def test_no_socket_no_server(self):
        self.server(); self.assertFalse(self.p.wineserver_running()); self.assertEqual(self.p.lock_holders(), [])
    def test_a_socket_left_by_a_crash(self):
        (self.d / "socket").touch(); (self.d / "lock").touch()
        self.assertFalse(self.p.wineserver_running()); self.assertEqual(self.p.lock_holders(), [])

class LockHolders(unittest.TestCase):
    def make(self, tmp):
        p = Prefix(Path(tmp), WineBuild(Path("/nonexistent/wine")))
        d = Path(tmp) / "server"; d.mkdir(); (d / "lock").write_bytes(b"")
        p.wineserver_dir = lambda: d
        return p, d / "lock"
    def test_parses_holder_of_our_lock(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p, lock = self.make(tmp); st = lock.stat()
            key = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
            locks = (f"1: POSIX  ADVISORY  WRITE 111 {key} 0 EOF\n"
                     f"1: -> POSIX  ADVISORY  WRITE 222 {key} 0 EOF\n"      # a waiter, not a holder
                     f"2: POSIX  ADVISORY  WRITE 0 {key} 0 EOF\n"           # holder in another pid namespace
                     f"3: FLOCK  ADVISORY  WRITE 333 ff:ff:{st.st_ino} 0 EOF\n")  # some other file (same inode, another device)
            with mock.patch.object(host, "sh", lambda script, **kw: locks + "__locks_read__\n"):
                self.assertEqual(p.lock_holders(), [111])
    def test_unreadable_proc_locks_is_none(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p, _ = self.make(tmp)
            with mock.patch.object(host, "sh", lambda script, **kw: ""):
                self.assertIsNone(p.lock_holders())
    def test_no_lock_file_means_no_holders(self):
        p = Prefix(Path("/nonexistent/prefix"), WineBuild(Path("/nonexistent/wine")))
        self.assertEqual(p.lock_holders(), [])

if __name__ == "__main__": unittest.main()
