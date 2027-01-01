import isolate_data  # noqa: F401
import os, shutil, signal, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
from vstenv import dawbridge, flatpakdaws as fd, yabridge

REAPER = f"""@@id fm.reaper.Reaper
@@name REAPER
@@link
@@permissions
[Context]
shared=ipc;network;
sockets=pulseaudio;x11;
devices=all;
filesystems=xdg-run/pipewire-0;home;

@@override
[Context]
filesystems=/mnt;

@@id com.github.wwmm.easyeffects
@@name Easy Effects
@@link
@@permissions
@@override

@@id org.example.Closed
@@name
@@link !
@@permissions
[Context]
sockets=wayland;
@@override

"""

class Keyfile(unittest.TestCase):
    def test_add_then_remove_gives_the_same_text(self):
        for before in ("", "[Context]\nfilesystems=/mnt;\n", "# mine\n[Context]\ndevices=dri;\n\n[Environment]\nA=1=2\n"):
            d = fd.Daw("a.b.C", "C", fd.parse(before), before)
            need = fd.missing(d); after = fd.add(before, need)
            self.assertFalse(fd.missing(fd.Daw("a.b.C", "C", fd.parse(after), after)))
            self.assertEqual(fd.add(after, need), after)
            self.assertEqual(fd.remove(after, need), before)
    def test_remove_keeps_what_the_person_changed_since(self):
        t = "[Environment]\nYABRIDGE_TEMP_DIR=/somewhere/else\n"
        self.assertEqual(fd.remove(t, [["Environment", "YABRIDGE_TEMP_DIR", "/run/user/1/vstenv"]]), t)

class Needs(unittest.TestCase):
    def test_list(self):
        r, c = fd.parse_list(REAPER)
        self.assertEqual((r.id, r.name, r.override), ("fm.reaper.Reaper", "REAPER", "[Context]\nfilesystems=/mnt;"))
        self.assertEqual((c.name, c.link), ("org.example.Closed", "!"))
    def test_a_daw_that_sees_home_gets_no_folder_rights(self):
        need = fd.missing(fd.parse_list(REAPER)[0])
        self.assertEqual([e[2] for e in need if e[1] == "filesystems"], ["xdg-run/vstenv:create"])
        self.assertIn(["Context", "devices", "shm"], need)
        self.assertNotIn("org.freedesktop.Flatpak", str(need))
    def test_a_closed_daw_gets_to_read_them(self):
        need = fd.missing(fd.parse_list(REAPER)[1]); fs = [e[2] for e in need if e[1] == "filesystems"]
        self.assertIn(f"{yabridge.YAB_DIR}:ro", fs); self.assertIn(["Context", "sockets", "x11"], need)
        self.assertTrue(all(f.endswith((":ro", ":create")) for f in fs))
    def test_another_bridges_socket_folder_stays(self):
        d = fd.Daw("a.b.C", "C", {"Environment": {"YABRIDGE_TEMP_DIR": f"/run/user/{os.getuid()}/yabridge"}})
        self.assertFalse([e for e in fd.missing(d) if e[0] == "Environment"])

class Found(unittest.TestCase):
    def test_marker_name_or_asked_for(self):
        t = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, t)
        for i, text in (("org.a.Daw", "[Extension org.freedesktop.LinuxAudio.Plugins]"), ("com.fender.StudioPro8", ""), ("org.b.Editor", "")):
            d = t / "app" / i / "current/active"; d.mkdir(parents=True); (d / "metadata").write_text(text)
        b = t / "bin"; b.mkdir(); (b / "flatpak").write_text("#!/bin/sh\n"); (b / "flatpak").chmod(0o755)
        with mock.patch.dict(os.environ, {"FLATPAK_USER_DIR": str(t), "HOME": str(t), "PATH": f"{b}:{os.environ['PATH']}"}):
            mine = lambda *a: {d.id for d in fd.found(*a)} & {"org.a.Daw", "com.fender.StudioPro8", "org.b.Editor"}
            self.assertEqual(mine(), {"org.a.Daw", "com.fender.StudioPro8"})
            self.assertEqual(mine("org.b.Editor"), {"org.a.Daw", "com.fender.StudioPro8", "org.b.Editor"})

class AllowUndo(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t)
        yab = self.t / "yabridge"; yab.mkdir(); (yab / "yabridge-host.exe").write_text("#!/bin/sh\n" + yabridge._UPSTREAM_LOADER + yabridge._UPSTREAM_EXEC)
        src = self.t / "helper"; src.write_bytes(b"x")
        for p in (mock.patch.dict(os.environ, {"HOME": str(self.t), "FLATPAK_USER_DIR": str(self.t / "fp")}), mock.patch.object(yabridge, "YAB_DIR", yab),
                  mock.patch.object(fd, "HELPER_SOURCE", src), mock.patch.object(fd, "available", lambda: True),
                  mock.patch.object(fd, "service_starts", lambda: True), mock.patch.object(fd, "RECORD", self.t / "rec.json")):
            p.start(); self.addCleanup(p.stop)
        self.file = self.t / "fp/overrides/fm.reaper.Reaper"; self.link = self.t / ".var/app/fm.reaper.Reaper/data/yabridge"; self.yab = yab
    def test_round_trip(self):
        self.file.parent.mkdir(parents=True); before = "[Context]\nfilesystems=/mnt;\n"; self.file.write_text(before)
        d = fd.parse_list(REAPER)[0]; ok, msg = fd.allow(d); self.assertTrue(ok, msg)
        text = self.file.read_text(); self.assertIn(f"{dawbridge.BUS_NAME}=talk", text); self.assertIn("/mnt;", text)
        self.assertEqual(os.readlink(self.link), str(self.yab)); self.assertTrue(os.access(self.yab / fd.HELPER_NAME, os.X_OK))
        self.assertIn(yabridge.SANDBOX_BEGIN, (self.yab / "yabridge-host.exe").read_text())
        now = fd.Daw(d.id, d.name, {"Context": {"sockets": "x11;", "devices": "all;shm;", "filesystems": "home;xdg-run/vstenv:create;"},
                     **{k: v for k, v in fd.parse(text).items() if k != "Context"}}, text, str(self.yab))
        self.assertTrue(now.allowed); self.assertTrue(fd.allow(now)[0])         # again: nothing forgotten
        ok, msg = fd.undo(now); self.assertTrue(ok, msg)
        self.assertEqual(self.file.read_text(), before); self.assertFalse(self.link.is_symlink()); self.assertFalse(fd.was_set_up(d))
    def test_a_yabridge_of_its_own_is_left_alone(self):
        self.assertFalse(fd.allow(fd.parse_list(REAPER)[1])[0]); self.assertFalse(self.file.exists())

class Requests(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()).resolve(); self.addCleanup(shutil.rmtree, self.t)
        self.pfx = self.t / "pfx"; (self.pfx / "drive_c").mkdir(parents=True); self.dll = self.pfx / "drive_c/A B.vst3"; self.dll.write_text("")
        (self.t / "other.dll").write_text(""); (self.pfx / "drive_c/out.dll").symlink_to(self.t / "other.dll")
        y = self.t / "yab"; y.mkdir(); self.host = y / "yabridge-host.exe"
        for p in (mock.patch.object(yabridge, "YAB_DIR", y), mock.patch.object(yabridge, "plugin_dirs", lambda p: []), mock.patch.object(dawbridge, "LOG", self.t / "log"),
                  mock.patch("vstenv.prefixes.app_prefixes", lambda: [self.pfx])): p.start(); self.addCleanup(p.stop)
        self.host.write_text("#!/bin/sh\n"); self.ep = f"/run/user/{os.getuid()}/vstenv/yabridge-A-1"
    def ask(self, **k):
        f = dict(launcher="yabridge-host.exe", prefix=str(self.pfx), app="a.b.C", kind="VST3", plugin=str(self.dll), ep=self.ep, pid="5"); f.update(k); return list(f.values())
    def test_only_our_plugins(self):
        self.assertEqual(dawbridge.check(self.ask())["args"], ["VST3", str(self.dll), self.ep])
        for bad in (dict(launcher="../sh"), dict(launcher="sh"), dict(prefix="/"), dict(prefix=""), dict(kind="group"), dict(plugin="/etc/passwd"),
                    dict(plugin=f"{self.pfx}/drive_c/../../other.dll"), dict(plugin=f"{self.pfx}/drive_c/out.dll"), dict(plugin="A B.vst3"),
                    dict(ep="/tmp/yabridge-x"), dict(ep=f"/run/user/{os.getuid()}/../yabridge-x"), dict(ep=f"/run/user/{os.getuid()}/a/b/yabridge-x")):
            with self.subTest(bad), self.assertRaises(dawbridge.Refused): dawbridge.check(self.ask(**bad))
        with self.assertRaises(dawbridge.Refused): dawbridge.check(self.ask()[:-1])

    @unittest.skipUnless(shutil.which("gcc"), "no compiler")
    def test_helper_and_service(self):
        run = Path(tempfile.mkdtemp(prefix="v", dir="/tmp")); self.addCleanup(shutil.rmtree, run)
        exe = self.t / "helper"; src = Path(__file__).resolve().parent.parent / "tools/dawhelper/dawhelper.c"
        subprocess.run(["gcc", "-Wall", "-Werror", "-o", str(exe), str(src)], check=True)
        svc = dawbridge.Service(run / "vstenv"); svc.listen(); threading.Thread(target=svc.loop, daemon=True).start(); self.addCleanup(svc.close)
        env = {**os.environ, "XDG_RUNTIME_DIR": str(run), "WINEPREFIX": str(self.pfx), "FLATPAK_ID": "a.b.C"}
        def go(**k): a = self.ask(**k); return [str(exe), a[0], *a[3:]]
        self.host.write_text(f'#!/bin/sh\necho "$VSTENV_DAW|$WINEPREFIX|$YABRIDGE_NO_WATCHDOG|$*" > {self.t}/said\nexit 7\n'); self.host.chmod(0o755)
        cp = subprocess.run(go(), env=env, timeout=20); self.assertEqual(cp.returncode, 7)
        self.assertEqual((self.t / "said").read_text().strip(), f"a.b.C|{self.pfx}|1|VST3 {self.dll} {self.ep} 0")
        cp = subprocess.run(go(plugin="/etc/passwd"), env=env, timeout=20, capture_output=True, text=True)
        self.assertEqual(cp.returncode, 126); self.assertIn("Windows folder", cp.stderr)
        # the DAW dies: a host that would not end by itself is ended
        self.host.write_text(f'#!/bin/sh\ntrap "" TERM\necho $$ > {self.t}/pid\nwhile :; do sleep .1; done\n')
        with mock.patch.object(dawbridge, "GRACE", .2):
            h = subprocess.Popen(go(), env=env)
            for _ in range(100):
                if (self.t / "pid").exists() and (self.t / "pid").read_text().strip(): break
                time.sleep(.05)
            pid = int((self.t / "pid").read_text()); self.assertFalse(svc.idle(-1)); h.kill(); h.wait()
            for _ in range(100):
                if not Path(f"/proc/{pid}").exists(): break
                time.sleep(.05)
            self.assertFalse(Path(f"/proc/{pid}").exists())
        time.sleep(.2); self.assertTrue(svc.idle(-1))

class Launcher(unittest.TestCase):
    def test_block_is_first_and_refreshed(self):
        s = "#!/bin/sh\n" + yabridge._UPSTREAM_LOADER; once = yabridge._with_sandbox_part(s)
        self.assertTrue(once.startswith("#!/bin/sh\n" + yabridge.SANDBOX_BEGIN)); self.assertEqual(yabridge._with_sandbox_part(once), once)
        old = once.replace("FLATPAK_ID", "OLD_ID"); self.assertEqual(yabridge._with_sandbox_part(old), once)

if __name__ == "__main__": unittest.main()
