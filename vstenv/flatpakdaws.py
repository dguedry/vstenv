"""Let a DAW that is itself a Flatpak use the bridged Windows plugins (experimental).

A Flatpak DAW finds the bridged plugins but not yabridge ("Could not find
'libyabridge-vst2.so'", #62), because Flatpak gives it a data folder of its own,
and it can neither start Wine nor share memory with it. Allowing one:

- adds to the DAW's own Flatpak override (~/.local/share/flatpak/overrides):
  shared memory for the audio, the folder $XDG_RUNTIME_DIR/vstenv for the
  sockets, and the right to contact vstenv's service (dawbridge.py), which starts
  plugin hosts and nothing else. Not org.freedesktop.Flatpak, which would let
  the DAW run any program. A DAW that cannot see the home folder also gets to
  read the plugin folders, yabridge and the Windows folder;
- links ~/.var/app/<id>/data/yabridge to ~/.local/share/yabridge.

Exactly what was added is recorded, and "undo" takes back just that, so the
permissions a person set for the DAW themselves stay. vstenv's sandbox sees
neither folder, so everything here goes through the host.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from . import APP_ID, dawbridge, host, paths, yabridge

HELPER_NAME = "vstenv-daw-helper"
HELPER_SOURCE = Path("/app/lib/vstenv") / HELPER_NAME
RECORD = paths.DATA / "flatpak-daws.json"
CHECK = "Flatpak DAW: "                  # + the DAW's name, in Health
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}")
# Every music program on Flathub declares this extension point; so do a few that load no VST plugins
_PLUGIN_POINT = "org.freedesktop.LinuxAudio.Plugins"
_BY_NAME = "*[Ss]tudio[Pp]ro*|*[Ss]tudio-[Pp]ro*|*[Ss]tudio_[Pp]ro*|*[Pp]re[Ss]onus*|*[Ff]ender*|*[Bb]itwig*|*[Rr]eaper*"
NOT_DAWS = {"com.github.wwmm.easyeffects", "org.shotcut.Shotcut", "org.kde.kdenlive", "com.obsproject.Studio", APP_ID}
_UD = '"${FLATPAK_USER_DIR:-$HOME/.local/share/flatpak}"'


@dataclass
class Daw:
    id: str
    name: str
    permissions: dict = field(default_factory=dict)     # {section: {key: value}} in effect
    override: str = ""                                  # the person's override file
    link: str = ""                                      # "" none, a target, or "!" something else is there

    @property
    def allowed(self) -> bool:
        return self.link == str(yabridge.YAB_DIR) and not missing(self)


# --- the keyfile ---------------------------------------------------------------------------------
def parse(text: str) -> dict:
    out: dict = {}; sec = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"): sec = out.setdefault(line[1:-1], {})
        elif sec is not None and "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1); sec[k.strip()] = v.strip()
    return out

def _items(v: str) -> list[str]: return [x for x in v.split(";") if x]

def _set(text: str, section: str, key: str, value: str | None) -> str:
    """The text with section/key set (None: removed); everything else as it was."""
    lines = text.splitlines(); head = f"[{section}]"
    at = next((i for i, l in enumerate(lines) if l.strip() == head), None)
    if at is None:
        if value is None: return text
        if lines and lines[-1].strip(): lines.append("")
        return "\n".join(lines + [head, f"{key}={value}"]) + "\n"
    stop = next((i for i in range(at + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    k = next((i for i in range(at + 1, stop) if "=" in lines[i] and lines[i].split("=", 1)[0].strip() == key), None)
    if value is None:
        if k is not None: del lines[k]; stop -= 1
        if not any(l.strip() for l in lines[at + 1:stop]): del lines[at:stop]
    elif k is not None: lines[k] = f"{key}={value}"
    else:
        while stop > at + 1 and not lines[stop - 1].strip(): stop -= 1
        lines.insert(stop, f"{key}={value}")
    while lines and not lines[-1].strip(): lines.pop()
    return "\n".join(lines) + "\n" if lines else ""

def add(text: str, entries: list) -> str:
    for sec, key, item in entries:
        cur = parse(text).get(sec, {}).get(key, "")
        text = _set(text, sec, key, ";".join([x for x in _items(cur) if x != item] + [item]) + ";" if sec == "Context" else item)
    return text

def remove(text: str, entries: list) -> str:
    for sec, key, item in entries:
        cur = parse(text).get(sec, {}).get(key)
        if cur is None: continue
        if sec == "Context":
            left = [x for x in _items(cur) if x != item]
            if left != _items(cur): text = _set(text, sec, key, ";".join(left) + ";" if left else None)
        elif cur == item: text = _set(text, sec, key, None)
    return text


# --- what a DAW needs ----------------------------------------------------------------------------
def missing(d: Daw) -> list:
    """The override entries the DAW still lacks, as [section, key, value]."""
    ctx = d.permissions.get("Context", {}); out = []
    fs = _items(ctx.get("filesystems", "")); bare = {f.split(":")[0] for f in fs if not f.startswith("!")}
    def need(key, item):
        if item not in _items(ctx.get(key, "")): out.append(["Context", key, item])
    need("devices", "shm")                  # "all" does not include it
    if "x11" not in _items(ctx.get("sockets", "")): out.append(["Context", "sockets", "x11"])
    need("filesystems", f"xdg-run/{dawbridge.RUN_NAME}:create")
    if not bare & {"home", "host", "~"}:    # most DAWs see the home folder; :ro there would take rights away
        home = Path.home()
        for p in (yabridge.YAB_DIR, home / ".vst", home / ".vst3", home / ".clap", paths.PREFIX.resolve()):
            need("filesystems", f"{p}:ro")
    if d.permissions.get("Session Bus Policy", {}).get(dawbridge.BUS_NAME) not in ("talk", "own"):
        out.append(["Session Bus Policy", dawbridge.BUS_NAME, "talk"])
    # any folder both sides see will do: one set for another bridge is left as it is
    if not d.permissions.get("Environment", {}).get("YABRIDGE_TEMP_DIR", "").startswith(f"/run/user/{os.getuid()}/"):
        out.append(["Environment", "YABRIDGE_TEMP_DIR", f"/run/user/{os.getuid()}/{dawbridge.RUN_NAME}"])
    return out


# --- reading and writing, on the host --------------------------------------------------------------
_LIST = f"""
command -v flatpak >/dev/null 2>&1 || exit 0
U={_UD}
names=$(flatpak list --app --columns=application,name 2>/dev/null)
for m in "$U"/app/*/current/active/metadata /var/lib/flatpak/app/*/current/active/metadata; do
    [ -r "$m" ] || continue
    id=${{m%/current/active/metadata}}; id=${{id##*/}}
    # makers that ship their DAW themselves may not declare the extension point
    case "$id" in "$1"|{_BY_NAME}) ;; *) grep -q '{_PLUGIN_POINT}' "$m" || continue;; esac
    echo "@@id $id"
    printf '@@name %s\\n' "$(printf '%s\\n' "$names" | awk -F '\\t' -v i="$id" '$1==i{{print $2; exit}}')"
    l="$HOME/.var/app/$id/data/yabridge"
    if [ -L "$l" ]; then echo "@@link $(readlink "$l")"; elif [ -e "$l" ]; then echo "@@link !"; else echo "@@link "; fi
    echo "@@permissions"; flatpak info --show-permissions "$id" 2>/dev/null
    echo "@@override"; cat "$U/overrides/$id" 2>/dev/null
    echo
done
"""

def parse_list(text: str) -> list[Daw]:
    out: list[Daw] = []; part = None; buf: dict = {}
    def finish():
        if out: out[-1].permissions = parse("\n".join(buf.get("permissions", []))); out[-1].override = "\n".join(buf.get("override", [])).strip("\n")
    for line in text.splitlines():
        if line.startswith("@@"):
            tag, _, rest = line[2:].partition(" ")
            if tag == "id": finish(); buf = {}; out.append(Daw(rest, rest))
            elif tag == "name" and out: out[-1].name = rest.strip() or out[-1].id
            elif tag == "link" and out: out[-1].link = rest
            part = tag
        elif part in ("permissions", "override"): buf.setdefault(part, []).append(line)
    finish(); seen = set()
    return [d for d in out if d.id not in NOT_DAWS and _ID.fullmatch(d.id) and not (d.id in seen or seen.add(d.id))]

def found(named: str = "") -> list[Daw]:
    """The music programs installed as Flatpaks, and the program `named` by its id, whatever it is."""
    return parse_list(host.sh(f"set -- {shlex.quote(named)}\n{_LIST}", timeout=30))

def _write(d: Daw, text: str) -> bool:
    script = f'f={_UD}/overrides/{shlex.quote(d.id)}; mkdir -p "${{f%/*}}" && ' + (
        'cat > "$f.vstenv" && mv -f "$f.vstenv" "$f"' if text else 'rm -f "$f"')
    try: return host.run(["sh", "-c", script], input=text, text=True, capture_output=True, timeout=20).returncode == 0
    except Exception: return False

def _record() -> dict:
    try: r = json.loads(RECORD.read_text()); return r if isinstance(r, dict) else {}
    except (OSError, ValueError): return {}

def _save(r: dict): paths.write_atomic(RECORD, json.dumps(r, indent=1) + "\n")


def available() -> bool:
    """Only vstenv's own Flatpak carries the service and the helper."""
    return host.in_flatpak() and HELPER_SOURCE.exists()

def install_helper(reporter=None):
    """Put the helper beside yabridge's launcher, where the DAW sees it."""
    if not HELPER_SOURCE.exists() or not yabridge.YAB_DIR.is_dir(): return
    dst = yabridge.YAB_DIR / HELPER_NAME; data = HELPER_SOURCE.read_bytes()
    try:
        if dst.read_bytes() == data and os.access(dst, os.X_OK): return
    except OSError: pass
    tmp = dst.with_name(f".{HELPER_NAME}.new"); tmp.write_bytes(data); tmp.chmod(0o755); tmp.replace(dst)

def service_starts() -> bool:
    """Whether the login session can start the service (a session that began before this version
    was installed may not know it yet)."""
    # the sandbox's view of the bus has no ReloadConfig: from the host, with whichever tool is there
    host.sh("gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1 || "
            "dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1", timeout=15)
    try:
        from gi.repository import Gio, GLib
        Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "StartServiceByName",
            GLib.Variant("(su)", (dawbridge.BUS_NAME, 0)), None, 0, 15000, None)
        return True
    except Exception: return False      # GLib.Error, or no session bus


def allow(d: Daw) -> tuple[bool, str]:
    if not available(): return False, "this needs the Flatpak version of VST Environment"
    if d.link == "!": return False, f"{d.name} has a yabridge of its own in ~/.var/app/{d.id}/data/yabridge: move that folder away first"
    if not yabridge.host_launchers(): return False, "yabridge is not installed yet: finish setup first"
    install_helper()
    for l in yabridge.host_launchers():
        if yabridge.patch_host_launcher(l) == "unrecognised": return False, f"{l.name} is not the one this app knows"
    need = missing(d); rec = _record(); mine = rec.setdefault("daws", {}).setdefault(d.id, {"added": [], "link": False})
    here = parse(d.override)
    for e in need:                          # what the person had set themselves is not ours to take back
        had = here.get(e[0], {}).get(e[1], "")
        if e not in mine["added"] and e[2] not in (_items(had) if e[0] == "Context" else [had]): mine["added"].append(e)
    target = str(yabridge.YAB_DIR)
    if d.link != target: mine["link"] = True
    _save(rec)                              # before the change, so that it can always be undone
    if need and not _write(d, add(d.override, need)): return False, "its Flatpak permissions could not be written"
    if d.link != target:
        q = shlex.quote(d.id)
        out = host.sh(f'D="$HOME/.var/app/"{q}/data; mkdir -p "$D" && ln -sfn {shlex.quote(target)} "$D/yabridge" && echo done', timeout=20)
        if "done" not in out: return False, "its link to yabridge could not be made"
    if not service_starts(): return True, f"{d.name} is allowed. Log out and in once, then start {d.name}"
    return True, f"{d.name} is allowed. Close it if it is open, start it again and rescan its plugins"

def undo(d: Daw) -> tuple[bool, str]:
    rec = _record(); mine = rec.get("daws", {}).get(d.id)
    if mine is None: return False, f"{d.name} was not set up by VST Environment"
    text = remove(d.override, mine.get("added", []))
    if text.strip() != d.override.strip() and not _write(d, text): return False, "its Flatpak permissions could not be written"
    if mine.get("link") and d.link == str(yabridge.YAB_DIR):
        host.sh(f'l="$HOME/.var/app/"{shlex.quote(d.id)}/data/yabridge; [ -L "$l" ] && rm -f "$l"', timeout=20)
    rec["daws"].pop(d.id); _save(rec)
    return True, f"{d.name} can no longer use Windows plugins. Restart it if it is open"

def undo_all(reporter=None):
    """For removing the environment. A DAW that was uninstalled since is skipped."""
    from .progress import null_reporter
    rec = _record().get("daws", {})
    if not rec: return
    r = null_reporter(reporter); r.step("Taking back what Flatpak DAWs were allowed")
    done = [undo(d)[0] for i in rec for d in found(i) if d.id == i]
    (r.ok if all(done) else r.fail)(f"{sum(done)} program(s)")


def was_set_up(d: Daw) -> bool: return d.id in _record().get("daws", {})
def decline(d: Daw):
    rec = _record(); rec["declined"] = sorted({*rec.get("declined", []), d.id}); _save(rec)
def declined(d: Daw) -> bool: return d.id in _record().get("declined", [])
def to_offer() -> list[Daw]:
    """The DAWs to ask about once."""
    try: return [d for d in found() if not d.allowed and not declined(d) and d.link != "!"] if available() else []
    except Exception: return []

def summary(d: Daw) -> tuple[bool, str]:
    """(fine, one line) for Health. Not allowing one is a choice, not a fault."""
    if d.allowed: return True, "may use your Windows plugins (experimental)"
    if d.link == "!": return True, "uses a yabridge of its own"
    if was_set_up(d): return False, "was allowed to use your Windows plugins, but part of that is gone: allow it again"
    return True, "runs closed off from the rest of your system: allow it to use your Windows plugins (experimental)"

EXPLAIN = ("{name} was installed as a Flatpak, which closes it off from the rest of your system, so it cannot start "
           "Windows plugins by itself.\n\nIf you allow it, {name} may ask VST Environment to start the plugins you installed "
           "here, and nothing else. The plugins themselves then run outside {name}\u2019s closed-off area, as they do for every "
           "other DAW.\n\nThis is new and experimental. You can undo it under Health at any time.")
