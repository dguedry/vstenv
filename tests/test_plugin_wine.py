"""Which wine runs a bridged plugin: the prefix records it (<prefix>/wineloader)
and yabridge's host launcher, which the app installs, honours the record. Every
other prefix, and an explicit WINELOADER, behave exactly as upstream."""
import os, stat, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock
from vstenv import yabridge
from vstenv.wine import Prefix, WineBuild

# yabridge-host.exe exactly as winegcc generates it (yabridge 5.1.1 and master)
UPSTREAM_LAUNCHER = '''#!/bin/sh

appname="yabridge-host.exe.so"
# determine the application directory
appdir=''
case "$0" in
  */*)
    # $0 contains a path, use it
    appdir=`dirname "$0"`
    ;;
  *)
    # no directory in $0, search in PATH
    saved_ifs=$IFS
    IFS=:
    for d in $PATH
    do
      IFS=$saved_ifs
      if [ -x "$d/$appname" ]; then appdir="$d"; break; fi
    done
    ;;
esac

# figure out the full app path
if [ -n "$appdir" ]; then
    apppath="$appdir/$appname"
    WINEDLLPATH="$appdir:$WINEDLLPATH"
    export WINEDLLPATH
else
    apppath="$appname"
fi

# determine the WINELOADER
if [ ! -x "$WINELOADER" ]; then WINELOADER="wine"; fi

# and try to start the app
exec "$WINELOADER" "$apppath" "$@"
'''

def _exe(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text); path.chmod(path.stat().st_mode | stat.S_IXUSR)

def _fake_wine(path: Path, name: str):
    _exe(path, f'#!/bin/sh\necho "{name} prefix=$WINEPREFIX fsync=${{WINEFSYNC-unset}} dll=${{WINEDLLOVERRIDES-unset}} debug=${{WINEDEBUG-unset}} hide=${{WINE_HIDE_WINE_VERSION-unset}} args=$*"\n')

class PluginWineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name)
        self.home = root / "home"; (self.home / ".wine").mkdir(parents=True)
        build = root / "wine-build"; _fake_wine(build / "bin/wine", "app wine")
        self.prefix = Prefix(root / "prefix", WineBuild(build)); (self.prefix.path / "drive_c").mkdir(parents=True)
        self.hostbin = root / "usr-bin"; _fake_wine(self.hostbin / "wine", "host wine")
        self.yab = root / "share/yabridge"
        self.launcher = self.yab / "yabridge-host.exe"; _exe(self.launcher, UPSTREAM_LAUNCHER)
        self.patches = [mock.patch.object(yabridge, "YAB_DIR", self.yab),
                        mock.patch.object(yabridge, "YCTL", self.yab / "yabridgectl"),
                        mock.patch.object(yabridge.Path, "home", staticmethod(lambda: self.home))]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()
        self.tmp.cleanup()

    def test_stale_blocks_from_an_older_app_are_refreshed(self):
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "patched")
        current = self.launcher.read_text()
        old = current.replace("${XDG_DATA_HOME:-$HOME/.local/share}/vstenv", "$HOME/.local/share/vstenv")   # what 0.1.7 wrote
        self.assertNotEqual(old, current); self.launcher.write_text(old)
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "patched")
        self.assertEqual(self.launcher.read_text(), current)
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "already")

    def activate(self):
        self.assertTrue(self.prefix.declare_wine())
        self.assertTrue(yabridge.ensure_host_launchers())
        self.assertEqual(yabridge.plugin_wine_status(self.prefix)[0], "active")

    def run_host(self, wineprefix=None, **extra):
        """Start the launcher the way libyabridge does: WINEPREFIX already set to the
        prefix it detected from the plugin's location, the DAW's PATH otherwise."""
        env = {"HOME": str(self.home), "PATH": f"{self.hostbin}:/usr/bin:/bin", **extra}   # the launcher needs mkdir, tee, mkfifo
        if wineprefix is not None: env["WINEPREFIX"] = str(wineprefix)
        cp = self.launch([str(self.launcher), "--version"], env)
        return cp.returncode, cp.stdout.strip(), cp.stderr.strip()

    def launch(self, argv, env):
        """Run the launcher. Once the app has patched it, the host's stdout and stderr
        go to the log file (Node.js in a plugin cannot open a pipe), so what the fake
        wine printed is read back from there, without the "== time pid" headers."""
        log = Path(env.get("XDG_DATA_HOME") or Path(env["HOME"]) / ".local/share") / "vstenv/logs/plugin-host.log"
        before = log.stat().st_size if log.exists() else 0
        cp = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)
        new = log.read_text()[before:] if log.exists() else ""
        new = "\n".join(l for l in new.splitlines() if l and not l.startswith("== "))
        return subprocess.CompletedProcess(argv, cp.returncode, (cp.stdout + new).strip(), (cp.stderr + new).strip())

    # ---- routing --------------------------------------------------------------------------
    def test_app_prefix_runs_app_wine(self):
        self.activate()
        rc, out, err = self.run_host(self.prefix.path)
        self.assertEqual(rc, 0, err); self.assertTrue(out.startswith("app wine"), out)
        self.assertIn("fsync=1", out); self.assertIn("yabridge-host.exe.so --version", out)

    def test_other_prefix_is_untouched(self):
        self.activate()
        other = self.home / "games-prefix"; other.mkdir()
        rc, out, _ = self.run_host(other)
        self.assertEqual(rc, 0); self.assertTrue(out.startswith("host wine"), out)
        self.assertIn("fsync=unset", out, "the record must not leak WINEFSYNC into other prefixes")

    def test_unset_prefix_is_the_users_own(self):
        self.activate()
        rc, out, _ = self.run_host(None)
        self.assertTrue(out.startswith("host wine"), out)

    def test_explicit_wineloader_still_wins(self):
        self.activate()
        mine = self.home / "mine/wine"; _fake_wine(mine, "my wine")
        rc, out, _ = self.run_host(self.prefix.path, WINELOADER=str(mine))
        self.assertTrue(out.startswith("my wine"), out)

    def test_app_wine_gone_falls_back_to_host_wine(self):
        self.activate()
        os.remove(self.prefix.build.root / "bin/wine")
        rc, out, _ = self.run_host(self.prefix.path)
        self.assertEqual(rc, 0); self.assertTrue(out.startswith("host wine"), out)

    def test_upstream_launcher_unchanged_without_the_record(self):
        # not activated: upstream behaviour, byte for byte
        rc, out, _ = self.run_host(self.prefix.path)
        self.assertTrue(out.startswith("host wine"), out); self.assertIn("fsync=unset", out)

    def test_host_output_goes_to_the_log_file_itself(self):
        """Not through a pipe: Node.js inside a plugin cannot open one as its stdout
        or stderr under Wine ("EINVAL: invalid argument, uv_pipe_open"), and the
        script that draws UJAM's VG Carbon died before drawing (#50)."""
        src = yabridge._OUR_LOG
        self.assertIn('exec >> "$_vstenv_log" 2>&1', src)
        for gone in ("mkfifo", "tee ", "_vstenv_fifo"): self.assertNotIn(gone, src)

    def test_host_stderr_is_copied_to_the_log(self):
        self.activate()
        _fake_wine(self.prefix.build.root / "bin/wine", "app wine")
        (self.prefix.build.root / "bin/wine").write_text('#!/bin/sh\necho "app wine prefix=$WINEPREFIX fsync=${WINEFSYNC-unset} args=$*"\necho "wine: Unhandled page fault on read access to 0000000000000010 at address 0000000105996612" >&2\n')
        rc, out, err = self.run_host(self.prefix.path)
        self.assertEqual(rc, 0)
        log = self.home / ".local/share/vstenv/logs/plugin-host.log"
        self.assertTrue(log.exists(), "a copy lands in the app's log directory")
        text = log.read_text()
        self.assertIn("Unhandled page fault", text); self.assertIn("== ", text, "each host start is headed with its time and arguments")
        self.assertIn("--version", text)

    def test_plugin_env_reaches_only_the_matching_plugins_host(self):
        """Hiding Wine is for one plugin's host: a PACE/iLok plugin must still find it."""
        self.activate()
        with mock.patch.object(yabridge, "PLUGIN_ENV_FILE", self.home / ".local/share/vstenv/plugin-host-env"):
            yabridge.write_plugin_env([("/x/VST3/Squash.vst3", yabridge.HIDE_WINE_VERSION)])
        env = {"HOME": str(self.home), "PATH": f"{self.hostbin}:/usr/bin:/bin", "WINEPREFIX": str(self.prefix.path)}
        cp = self.launch([str(self.launcher), "VST3", "/x/VST3/Squash.vst3/Contents/x86_64-win/Squash.vst3"], env)
        self.assertIn("hide=1", cp.stdout)
        cp = self.launch([str(self.launcher), "VST3", "/x/VST3/TH-U.vst3"], env)
        self.assertIn("hide=unset", cp.stdout)

    def test_a_plugins_variable_replaces_what_a_broader_rule_set(self):
        """Jamstix lives under /Steinberg/, whose rule gives it Wine's Direct3D; its
        own WINEDLLOVERRIDES has to win, in its host only."""
        self.activate()
        data = self.home / ".local/share/vstenv"
        with mock.patch.object(yabridge, "PLUGIN_OVERRIDES_FILE", data / "plugin-dll-overrides"), \
             mock.patch.object(yabridge, "PLUGIN_ENV_FILE", data / "plugin-host-env"):
            yabridge.write_plugin_overrides([("/Steinberg/", "d3d11,dxgi=b")])
            yabridge.write_plugin_env([("/jamstix4.", "WINEDLLOVERRIDES=rtscom=d;d3d11,dxgi=d")])
        env = {"HOME": str(self.home), "PATH": f"{self.hostbin}:/usr/bin:/bin", "WINEPREFIX": str(self.prefix.path)}
        cp = self.launch([str(self.launcher), "VST2", "/x/Steinberg/VstPlugins/jamstix4.dll"], env)
        self.assertIn("dll=rtscom=d;d3d11,dxgi=d ", cp.stdout)
        cp = self.launch([str(self.launcher), "VST2", "/x/Steinberg/VstPlugins/Ozone 9.dll"], env)
        self.assertIn("dll=d3d11,dxgi=b ", cp.stdout)

    def test_plugin_overrides_apply_to_matching_plugins_only(self):
        self.activate()
        with mock.patch.object(yabridge, "PLUGIN_OVERRIDES_FILE", self.home / ".local/share/vstenv/plugin-dll-overrides"):
            yabridge.write_plugin_overrides([("/Steinberg/", "d3d11,dxgi=b")])
        rc, out, _ = self.run_host(self.prefix.path)      # "--version": no plugin path
        self.assertIn("dll=unset", out)
        env = {"HOME": str(self.home), "PATH": f"{self.hostbin}:/usr/bin:/bin", "WINEPREFIX": str(self.prefix.path)}
        cp = self.launch([str(self.launcher), "VST3", "/x/Common Files/VST3/Steinberg/HALion Sonic.vst3"], env)
        self.assertIn("dll=d3d11,dxgi=b", cp.stdout)
        cp = self.launch([str(self.launcher), "VST3", "/x/Common Files/VST3/Kontakt 8.vst3"], {**env, "WINEDLLOVERRIDES": "winemenubuilder.exe=d"})
        self.assertIn("dll=winemenubuilder.exe=d ", cp.stdout, "other plugins keep the DAW's overrides untouched"); self.assertNotIn("d3d11", cp.stdout)
        cp = self.launch([str(self.launcher), "VST3", "/x/Steinberg/y.vst3"], {**env, "WINEDLLOVERRIDES": "winemenubuilder.exe=d"})
        self.assertIn("dll=winemenubuilder.exe=d;d3d11,dxgi=b", cp.stdout, "appended to what the DAW set")

    def test_host_is_quiet_unless_the_daw_asks_for_debug_output(self):
        self.activate()
        rc, out, _ = self.run_host(self.prefix.path)
        self.assertIn("debug=fixme-all", out)
        rc, out, _ = self.run_host(self.prefix.path, WINEDEBUG="+dcomp")
        self.assertIn("debug=+dcomp", out, "an explicit WINEDEBUG wins")
        rc, out, _ = self.run_host(self.prefix.path, WINEDEBUG="")
        self.assertIn("debug= ", out, "an explicitly empty WINEDEBUG is respected too")

    def test_plugins_in_use_are_read_from_the_running_hosts(self):
        procs = [(1, "/home/u/.local/share/yabridge/yabridge-host.exe.so VST3 /home/u/.local/share/vstenv/prefix/drive_c/Program Files/Common Files/VST3/Analog Lab V.vst3 /run/user/1000/yabridge-Analog Lab V-2OVXZeij 3777787"),
                 (2, "/home/u/.local/share/yabridge/yabridge-host.exe.so VST3 /home/u/.local/share/vstenv/prefix/drive_c/Program Files/Common Files/VST3/Steinberg/HALion Sonic.vst3/Contents/x86_64-win/HALion Sonic.vst3 /run/user/1000/yabridge-HALion Sonic-7IQijmqv 3686182"),
                 (3, "/home/u/.local/share/yabridge/yabridge-host.exe.so VST2 /home/u/.local/share/vstenv/prefix/drive_c/Program Files/Steinberg/VstPlugins/Analog Lab V.dll /run/user/1000/yabridge-x 1"),
                 (4, "/home/u/.local/share/yabridge/yabridge-host.exe.so VST3 /home/u/.local/share/vstenv/prefix/drive_c/Program Files/Common Files/VST3/Analog Lab V.vst3 /run/user/1000/yabridge-Analog Lab V-second 42")]
        with mock.patch.object(self.prefix, "processes", return_value=procs):
            self.assertEqual(yabridge.plugins_in_use(self.prefix), ["Analog Lab V.vst3", "HALion Sonic.vst3", "Analog Lab V.dll"])
        with mock.patch.object(self.prefix, "processes", return_value=[]):
            self.assertEqual(yabridge.plugins_in_use(self.prefix), [])

    def test_nilinux_shim_and_env_are_removed_but_a_users_own_shim_is_kept(self):
        with mock.patch("pathlib.Path.home", return_value=self.home):
            binp = self.home / ".local/bin"; binp.mkdir(parents=True, exist_ok=True)
            shim = binp / "wine"; shim.write_text("#!/bin/sh\n# nilinux: DAWs run yabridge plugins with the app wine\nexec /x/wine \"$@\"\n")
            conf = self.home / ".config/environment.d/50-nilinux.conf"; conf.parent.mkdir(parents=True); conf.write_text("WINELOADER=/x/wine\n")
            self.assertEqual(sorted(yabridge.nilinux_leftovers()), sorted([shim, conf]))
            self.assertEqual(len(yabridge.remove_nilinux_leftovers()), 2)
            self.assertFalse(shim.exists()); self.assertFalse(conf.exists()); self.assertEqual(yabridge.nilinux_leftovers(), [])
            shim.write_text("#!/bin/sh\nexec /opt/wine-tkg/bin/wine \"$@\"\n")      # the user's own wrapper: not ours to remove
            self.assertEqual(yabridge.nilinux_leftovers(), []); self.assertTrue(shim.exists())

    # ---- the launcher patch -----------------------------------------------------------------
    def test_patch_is_idempotent_and_keeps_the_mode(self):
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "patched")
        once = self.launcher.read_text()
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "already")
        self.assertEqual(self.launcher.read_text(), once)
        self.assertEqual(once.count("\nexec "), 1); self.assertIn(yabridge.LAUNCHER_MARK, once)
        self.assertTrue(os.access(self.launcher, os.X_OK))

    def test_unrecognised_launcher_is_left_alone(self):
        self.launcher.write_text("#!/bin/sh\nexec wine something\n")
        self.assertEqual(yabridge.patch_host_launcher(self.launcher), "unrecognised")
        self.assertEqual(self.launcher.read_text(), "#!/bin/sh\nexec wine something\n")
        self.assertFalse(yabridge.ensure_host_launchers())
        self.prefix.declare_wine()
        st, detail = yabridge.plugin_wine_status(self.prefix)
        self.assertEqual(st, "missing"); self.assertIn("host's wine", detail)

    def test_no_launcher_installed(self):
        self.launcher.unlink()
        self.assertFalse(yabridge.ensure_host_launchers())
        self.prefix.declare_wine()
        self.assertEqual(yabridge.plugin_wine_status(self.prefix), ("missing", "yabridge is not installed"))

    # ---- the prefix record ------------------------------------------------------------------
    def test_declare_wine_records_and_updates(self):
        self.assertTrue(self.prefix.declare_wine())
        self.assertEqual(self.prefix.wineloader_file.read_text(), f"{self.prefix.build.wine}\n")
        self.assertFalse(self.prefix.declare_wine(), "idempotent")
        newer = self.prefix.path.parent / "wine-newer"; _fake_wine(newer / "bin/wine", "newer")
        moved = Prefix(self.prefix.path, WineBuild(newer))
        self.assertTrue(moved.declare_wine())
        self.assertEqual(moved.wineloader_file.read_text(), f"{newer / 'bin/wine'}\n")

    def test_status_needs_both_record_and_launcher(self):
        st, detail = yabridge.plugin_wine_status(self.prefix)
        self.assertEqual(st, "missing"); self.assertIn("does not record", detail)
        self.prefix.declare_wine()
        st, detail = yabridge.plugin_wine_status(self.prefix)
        self.assertEqual(st, "missing"); self.assertIn("yabridge-host.exe", detail)
        yabridge.ensure_host_launchers()
        st, detail = yabridge.plugin_wine_status(self.prefix)
        self.assertEqual(st, "active"); self.assertIn("other prefixes keep", detail)

if __name__ == "__main__":
    unittest.main()
