"""Copying the environment to another computer (transfer.py): which outside
folders count as libraries, the archive round trip (split parts, cut-short
archives), and relocation to another user, home and library place."""
import json, os, tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import transfer, paths


class FakePrefix:
    def __init__(self, path, procs=()): self.path = Path(path); self.procs = list(procs)
    @property
    def exists(self): return (self.path / "drive_c/windows").is_dir()
    def processes(self, exe=None): return self.procs
    def wineserver_running(self): return False


REG = r'''WINE REGISTRY Version 2
[Software\\Microsoft\\Cryptography] 1700000000
"MachineGuid"="1234-abcd"

[Software\\Native Instruments\\Alicia's Keys] 1700000000
"ContentDir"="D:\\Alicia's Keys\\"
"InstallVSTDir"="C:\\Program Files\\Common Files\\VST2"

[Software\\Spitfire] 1700000000
"Library"="ZHOME\\Samples\\Spitfire"
"Profile"="C:\\users\\alice\\AppData\\Roaming\\Spitfire"
"Font"="Z:\\usr\\share\\fonts\\truetype\\x.ttf"
'''


class Env:
    """A fake machine: HOME, the app's folders, a prefix, a library on 'D:'."""
    def __init__(self, root: Path, user: str):
        self.root = root; self.user = user
        self.home = root / "home" / user
        self.data = self.home / ".local/share/vstenv"; self.config = self.home / ".config/vstenv"
        self.cache = self.home / ".cache/vstenv"; self.prefix = self.data / "prefix"

    def patches(self):
        return [mock.patch.object(paths, "DATA", self.data), mock.patch.object(paths, "CONFIG", self.config),
                mock.patch.object(paths, "CACHE", self.cache), mock.patch.object(paths, "PREFIX", self.prefix),
                mock.patch.object(transfer, "MARKER", self.data / "copied-away.json"),
                mock.patch.object(transfer, "INCOMING", self.cache / "incoming"),
                mock.patch("pathlib.Path.home", lambda: self.home),
                mock.patch.dict(os.environ, {"USER": self.user})]

    def __enter__(self):
        self._p = self.patches()
        for p in self._p: p.start()
        return self
    def __exit__(self, *a):
        for p in reversed(self._p): p.stop()


def zw(p, sep="\\"): return "Z:" + str(p).replace("/", sep)

def build_source(root: Path) -> Env:
    e = Env(root, "alice")
    zh = zw(e.home)
    dc = e.prefix / "drive_c"
    (dc / "windows/temp").mkdir(parents=True); (dc / "windows/temp/junk.tmp").write_text("x")
    (dc / "windows/system32").mkdir(); (dc / "windows/system32/a.dll").write_bytes(b"MZ" + b"\0" * 5000)
    prof = dc / "users/alice"; (prof / "AppData/Roaming/Spitfire").mkdir(parents=True)
    (prof / "AppData/Local/Temp").mkdir(parents=True); (prof / "AppData/Local/Temp/big.tmp").write_text("x" * 100)
    os.symlink(str(e.home / "Documents"), prof / "Documents")
    (dc / "ProgramData/NI").mkdir(parents=True)
    (dc / "ProgramData/NI/libs.xml").write_text(f'<lib path="{zh}\\Samples\\Spitfire\\Strings"/>\n'
                                                 f'<lib path="{zw(e.home, "/")}/Samples/Spitfire"/>\n')
    (prof / "AppData/Roaming/Spitfire/settings.json").write_text(json.dumps(
        {"lib": zh + "\\Samples\\Spitfire", "unix": f"{e.home}/Samples/Spitfire/x",
         "profile": "C:\\users\\alice\\AppData", "other": zh + "x\\keep"}))
    (prof / "AppData/Roaming/Spitfire/wide.ini").write_bytes(f"[a]\r\npath={zh}\\Samples\\Spitfire\r\n".encode("utf-16"))
    (dc / "Program Files/Common Files/VST3").mkdir(parents=True)
    (dc / "Program Files/Common Files/VST3/a.vst3").write_bytes(os.urandom(70_000))
    os.link(dc / "Program Files/Common Files/VST3/a.vst3", dc / "Program Files/Common Files/VST3/b.vst3")
    (e.prefix / "system.reg").write_text(REG.replace("ZHOME", zh.replace("\\", "\\\\"))); (e.prefix / "user.reg").write_text('"P"="C:\\\\users\\\\alice\\\\Documents"\n')
    lib_d = root / "mnt/ssd/NI"; (lib_d / "Alicia's Keys").mkdir(parents=True)
    (lib_d / "Alicia's Keys/k.ncw").write_bytes(os.urandom(50_000))
    spit = e.home / "Samples/Spitfire/Strings"; spit.mkdir(parents=True); (spit / "s.wav").write_bytes(os.urandom(30_000))
    (e.home / "Documents").mkdir(parents=True)
    dd = e.prefix / "dosdevices"; dd.mkdir()
    os.symlink("../drive_c", dd / "c:"); os.symlink("/", dd / "z:"); os.symlink(str(lib_d), dd / "d:"); os.symlink("/dev/sdz", dd / "d::")
    (e.data / "wine/build").mkdir(parents=True); (e.data / "wine/build/wine").write_text("big")
    (e.data / "logs").mkdir(); (e.data / "logs/x.log").write_text("log")
    (e.data / "recipes.json").write_text(json.dumps({"exe": f"{e.prefix}/drive_c/x.exe"}))
    e.config.mkdir(parents=True); (e.config / "settings.json").write_text("{}")
    return e


class TransferTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); self.root = Path(self.td.name)
        p = mock.patch.object(transfer, "SYSTEM_ROOTS", ("/usr", "/etc", "/proc", "/dev"))
        p.start(); self.addCleanup(p.stop); self.addCleanup(self.td.cleanup)
        self.src = build_source(self.root / "a")

    def test_finds_the_drive_letter_library_and_the_settings_library(self):
        with self.src as e:
            libs = transfer.find_libraries(e.prefix)
        got = {l.path: l.via for l in libs}
        self.assertEqual(got, {str(self.root / "a/mnt/ssd/NI"): "drive D:",
                               str(e.home / "Samples/Spitfire"): "settings"})
        self.assertTrue(all(l.size > 0 for l in libs))

    def test_user_folders_fonts_and_the_home_itself_are_not_libraries(self):
        with self.src as e:
            ex = lambda p: transfer._excluded(str(p), e.prefix, e.home)
            self.assertTrue(ex(e.home / "Documents")); self.assertTrue(ex(e.home))
            self.assertTrue(ex(e.home / ".local/share/fonts")); self.assertTrue(ex(e.data / "wine"))
            self.assertTrue(ex("/usr/share/fonts")); self.assertFalse(ex(e.home / "Documents/Kontakt"))

    def test_running_programs_refuse_the_copy(self):
        with self.src as e:
            with self.assertRaises(RuntimeError):
                transfer.export_archive(FakePrefix(e.prefix, [(1, "C:\\x.exe")]), self.root, [], set())

    def roundtrip(self, part_limit=None, found=None, take=("lib0", "lib1")):
        with self.src as e:
            libs = transfer.find_libraries(e.prefix)
            parts = transfer.export_archive(FakePrefix(e.prefix), self.root, libs, set(take), part_limit=part_limit)
            self.assertTrue(transfer.copied_away())
            transfer.dismiss_copied_away()
            self.assertTrue(transfer.copied_away()["dismissed"]); self.assertTrue(transfer.copied_away()["when"])
            transfer.mark_copied_away("again")                  # another copy says it again
            self.assertNotIn("dismissed", transfer.copied_away())
        dst = Env(self.root / "b", "bob")
        # The new computer already ran setup once: a fresh prefix to set aside
        (dst.prefix / "drive_c/windows").mkdir(parents=True)
        with dst:
            transfer.mark_copied_away("elsewhere, long ago")       # this one had been copied away before
            man = transfer.read_manifest(parts[0])
            self.assertEqual((man.user, man.home), ("alice", str(self.src.home)))
            res = transfer.import_copy(parts[0], lib_found=found, finish=False)
            self.assertIsNone(transfer.copied_away())
        return parts, dst, res

    def test_archive_roundtrip_relocates_to_another_user_and_home(self):
        parts, dst, res = self.roundtrip(part_limit=40_000)
        self.assertGreater(len(parts), 3)                                    # split like FAT32
        dc = dst.prefix / "drive_c"
        self.assertTrue((dc / "users/bob/AppData/Roaming/Spitfire").is_dir())
        self.assertFalse((dc / "users/alice").exists())
        self.assertTrue(res["aside"] and Path(res["aside"]).is_dir())
        # left behind: Wine, logs, temp folders; carried: hard links, settings
        self.assertFalse((dst.data / "wine/build").exists()); self.assertFalse((dst.data / "logs/x.log").exists())
        self.assertFalse((dc / "windows/temp/junk.tmp").exists())
        self.assertFalse((dc / "users/bob/AppData/Local/Temp/big.tmp").exists())
        a, b = dc / "Program Files/Common Files/VST3/a.vst3", dc / "Program Files/Common Files/VST3/b.vst3"
        self.assertEqual(a.read_bytes(), b.read_bytes()); self.assertEqual(a.stat().st_ino, b.stat().st_ino)
        self.assertTrue((dst.config / "settings.json").exists())
        # libraries: the home one under bob's home, the D: one at the same place (writable)
        self.assertTrue((dst.home / "Samples/Spitfire/Strings/s.wav").is_file())
        lib_d = self.root / "a/mnt/ssd/NI"
        self.assertEqual(os.readlink(dst.prefix / "dosdevices/d:"), str(lib_d))
        self.assertFalse(os.path.lexists(dst.prefix / "dosdevices/d::"))
        self.assertEqual(os.readlink(dst.prefix / "dosdevices/z:"), "/")
        # registry: profile and library paths moved, machine identity kept, other paths untouched
        reg = (dst.prefix / "system.reg").read_text()
        self.assertIn('"Library"="' + zw(dst.home).replace("\\", "\\\\") + r'\\Samples\\Spitfire"', reg)
        self.assertIn(r'"Profile"="C:\\users\\bob\\AppData\\Roaming\\Spitfire"', reg)
        self.assertIn('"MachineGuid"="1234-abcd"', reg)
        self.assertIn('"ContentDir"="D:\\\\Alicia\'s Keys\\\\"', reg)
        self.assertIn(r"Z:\\usr\\share\\fonts", reg)
        self.assertIn(r'C:\\users\\bob\\Documents', (dst.prefix / "user.reg").read_text())
        s = json.loads((dc / "users/bob/AppData/Roaming/Spitfire/settings.json").read_text())
        self.assertEqual(s, {"lib": zw(dst.home) + "\\Samples\\Spitfire", "unix": f"{dst.home}/Samples/Spitfire/x",
                             "profile": "C:\\users\\bob\\AppData", "other": zw(self.src.home) + "x\\keep"})
        xml = (dc / "ProgramData/NI/libs.xml").read_text()
        self.assertIn(zw(dst.home) + "\\Samples\\Spitfire\\Strings", xml); self.assertIn(zw(dst.home, "/") + "/Samples/Spitfire", xml)
        wide = (dc / "users/bob/AppData/Roaming/Spitfire/wide.ini").read_bytes().decode("utf-16")
        self.assertIn(zw(dst.home) + "\\Samples\\Spitfire", wide)
        self.assertEqual(os.readlink(dc / "users/bob/Documents"), str(dst.home / "Documents"))
        rec = json.loads((dst.data / "recipes.json").read_text())
        self.assertEqual(rec["exe"], str(dst.prefix / "drive_c/x.exe"))

    def test_a_library_left_behind_can_be_found_elsewhere(self):
        elsewhere = self.root / "b/media/bob/Samples2"; elsewhere.mkdir(parents=True)
        _parts, dst, _res = self.roundtrip(found={"lib1": str(elsewhere)}, take=("lib0",))   # lib0: the home one, lib1: D:
        self.assertEqual(os.readlink(dst.prefix / "dosdevices/d:"), str(elsewhere))

    def test_a_cut_short_archive_is_refused_and_the_old_environment_restored(self):
        with self.src as e:
            parts = transfer.export_archive(FakePrefix(e.prefix), self.root, [], set())
        data = parts[0].read_bytes(); parts[0].write_bytes(data[: len(data) // 2])
        dst = Env(self.root / "b", "bob"); (dst.prefix / "drive_c/windows").mkdir(parents=True)
        (dst.prefix / "mine").write_text("fresh")
        with dst:
            with self.assertRaises(RuntimeError):
                transfer.import_copy(parts[0], finish=False)
        self.assertEqual((dst.prefix / "mine").read_text(), "fresh")

    def test_a_newer_copy_needs_the_app_updated_here(self):
        with self.src as e:
            parts = transfer.export_archive(FakePrefix(e.prefix), self.root, [], set())
        with Env(self.root / "b", "bob"), mock.patch("vstenv.__version__", "0.0.1"):
            with self.assertRaisesRegex(RuntimeError, "Update the app"):
                transfer.import_copy(parts[0], finish=False)

    def test_received_folder_is_moved_into_place(self):
        """The SSH route: the same layout arrives in the incoming folder."""
        with self.src as e:
            libs = transfer.find_libraries(e.prefix)
            parts = transfer.export_archive(FakePrefix(e.prefix), self.root, libs, {"lib0"})
        dst = Env(self.root / "b", "bob")
        inc = dst.cache / "incoming"; inc.mkdir(parents=True)
        import tarfile
        with tarfile.open(parts[0]) as t: t.extractall(inc, filter="tar")
        (inc / transfer.END).unlink()
        with dst:
            self.assertIsNotNone(transfer.incoming_ready())
            transfer.import_copy(inc, finish=False)
        self.assertFalse(inc.exists())
        self.assertTrue((dst.home / "Samples/Spitfire/Strings/s.wav").is_file())
        self.assertTrue((dst.prefix / "drive_c/users/bob").is_dir())

    def test_default_destination(self):
        man = transfer.Manifest(1, "0", "", "h", "alice", "/home/alice", "", "", "")
        self.assertEqual(transfer.default_destination({"path": "/home/alice/S"}, man, Path("/home/bob")), "/home/bob/S")
        self.assertEqual(transfer.default_destination({"path": "/nonexistent-root/S"}, man, Path("/home/bob")),
                         "/home/bob/Sample Libraries/S")


if __name__ == "__main__":
    unittest.main()


class HostileArchiveTest(unittest.TestCase):
    """An archive from someone else must not write outside the environment."""
    def _archive(self, root: Path, build) -> Path:
        import io, tarfile
        f = root / ("x" + transfer.SUFFIX)
        with tarfile.open(f, "w") as tar:
            build(tar)
            ti = tarfile.TarInfo(transfer.END); ti.size = 0; tar.addfile(ti, io.BytesIO(b""))
        return f

    def test_a_planted_link_is_never_written_through(self):
        import io, tarfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); victim = root / "victim"; victim.mkdir(); (victim / "keep.txt").write_text("mine")
            def build(tar):
                ln = tarfile.TarInfo("data/prefix/dosdevices/z:"); ln.type = tarfile.SYMTYPE; ln.linkname = str(victim); tar.addfile(ln)
                data = b"overwritten"
                ti = tarfile.TarInfo("data/prefix/dosdevices/z:/keep.txt"); ti.size = len(data); tar.addfile(ti, io.BytesIO(data))
                ok = tarfile.TarInfo("data/prefix/dosdevices/c:"); ok.type = tarfile.SYMTYPE; ok.linkname = "../drive_c"; tar.addfile(ok)
            f = self._archive(root, build)
            with Env(root / "b", "bob") as e:
                man = mock.Mock(size=0)
                transfer._extract_archive(f, man, {}, mock.Mock())
                self.assertEqual((victim / "keep.txt").read_text(), "mine")
                self.assertTrue((e.prefix / "dosdevices/c:").is_symlink(), "ordinary links are still made")
                self.assertFalse((e.prefix / "dosdevices/z:").is_symlink())

    def test_a_hard_link_out_of_the_archive_is_refused(self):
        import tarfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def build(tar):
                ln = tarfile.TarInfo("data/stolen"); ln.type = tarfile.LNKTYPE; ln.linkname = "data/../../../../etc/passwd"; tar.addfile(ln)
            f = self._archive(root, build)
            with Env(root / "b", "bob"):
                with self.assertRaises(RuntimeError):
                    transfer._extract_archive(f, mock.Mock(size=0), {}, mock.Mock())


class FailedReceiveTest(unittest.TestCase):
    def test_the_received_prefix_survives_a_failed_library_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Env(root / "b", "bob") as e:
                inc = e.cache / "incoming"
                (inc / "data/prefix/drive_c").mkdir(parents=True); (inc / "data/prefix/drive_c/x.txt").write_text("received")
                (inc / "libraries/lib0").mkdir(parents=True); (inc / "libraries/lib0/a.wav").write_text("s")
                real = transfer._move_into
                def failing(src, dst):
                    if "lib0" in str(src): raise OSError(28, "No space left on device")
                    return real(src, dst)
                with mock.patch.object(transfer, "_move_into", failing):
                    with self.assertRaises(OSError):
                        transfer._take_incoming(inc, {"lib0": str(root / "disk/lib0")}, mock.Mock())
                self.assertEqual((inc / "data/prefix/drive_c/x.txt").read_text(), "received", "the prefix had not moved yet")


class IdleCheckTest(unittest.TestCase):
    """Background Windows services never exit: export stops them instead of refusing."""
    SYS = ('WINE REGISTRY Version 2\n[System\\\\ControlSet001\\\\Services\\\\NIHardwareService] 1\n'
           '"ImagePath"=str(2):"\\"C:\\\\Program Files\\\\Common Files\\\\Native Instruments\\\\Hardware\\\\NIHardwareService.exe\\""\n\n'
           '[System\\\\ControlSet001\\\\Services\\\\MSIServer] 1\n"ImagePath"=str(2):"C:\\\\windows\\\\system32\\\\msiexec.exe /V"\n')

    def prefix(self, d, procs):
        (Path(d) / "drive_c/windows").mkdir(parents=True); (Path(d) / "system.reg").write_text(self.SYS)
        p = FakePrefix(d, procs); p.killed = 0
        def kill(): p.killed += 1; p.procs = []
        p.kill = kill
        return p

    def test_services_only_are_stopped_and_the_copy_goes_on(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.prefix(d, [(1, "C:\\windows\\system32\\services.exe"),
                                (2, "C:\\Program Files\\Common Files\\Native Instruments\\Hardware\\NIHardwareService.exe"),
                                (3, "/opt/wine/bin/wineserver")])
            self.assertEqual(transfer.open_programs(p), [])
            transfer._check_idle(p)
            self.assertEqual(p.killed, 1)

    def test_an_open_program_or_plugin_still_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.prefix(d, [(1, "C:\\windows\\system32\\services.exe"), (2, "yabridge-host.exe /x.so"),
                                (3, "C:\\windows\\system32\\msiexec.exe /i x.msi"), (4, "C:\\Program Files\\Kontakt\\Kontakt 8.exe")])
            with self.assertRaises(RuntimeError) as e: transfer._check_idle(p)
            self.assertIn("plugins in your DAW", str(e.exception)); self.assertIn("Kontakt 8", str(e.exception))
            self.assertIn("msiexec", str(e.exception)); self.assertEqual(p.killed, 0)

    def test_a_server_that_would_not_stop_says_restart_the_computer(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.prefix(d, [(1, "C:\\windows\\system32\\services.exe")])
            p.kill = lambda: "the Wine server is still running (process 7, State: D)"
            with self.assertRaises(RuntimeError) as e: transfer._check_idle(p)
            self.assertIn("Restart your computer", str(e.exception))

    def test_nothing_running_does_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.prefix(d, []); transfer._check_idle(p); self.assertEqual(p.killed, 0)
