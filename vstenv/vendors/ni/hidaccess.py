"""Native Instruments controllers that Wine cannot open.

Wine reaches a USB controller through its Linux device files: /dev/hidraw* for
the HID side (buttons, knobs, lights, the screens of a Komplete Kontrol MK2/MK3
or Maschine are commands on it) and /dev/bus/usb/* for the rest. Most
distributions give a user access to those files only for devices they know
(keyboards, game pads), so NI's services find no controller: "Maschine Mikro
MK3 not detected" (Works? vote, 2026-12-22, CachyOS). This machine works
only because a vendor rule makes every hidraw node usable.

A udev rule for NI's vendor id (17CC) with TAG+="uaccess" hands the logged-in
user the devices, as distributions do for game pads. It is written once,
through the host's password prompt (pkexec), only when an NI device is plugged
in and cannot be opened, and only when the person agrees.
"""
from __future__ import annotations

from dataclasses import dataclass

from ... import host, paths

VENDOR_ID = "17cc"
RULE_FILE = "/etc/udev/rules.d/70-vstenv-native-instruments.rules"
RULE = ("# vstenv: let Windows programs (Wine) use Native Instruments controllers\n"
        f'SUBSYSTEM=="hidraw", ATTRS{{idVendor}}=="{VENDOR_ID}", MODE="0660", TAG+="uaccess"\n'
        f'SUBSYSTEM=="usb", ATTR{{idVendor}}=="{VENDOR_ID}", MODE="0660", TAG+="uaccess"\n')
DECLINED = paths.DATA / "ni-access-declined"
CHECK = "Native Instruments controllers can be used"

# On the host: one line per NI device file, "kind|node|access|name"; then pkexec=0/1, rule=0/1.
_PROBE = f"""
for d in /sys/class/hidraw/hidraw*; do
    [ -e "$d/device/uevent" ] || continue
    id=$(grep -m1 '^HID_ID=' "$d/device/uevent" | cut -d= -f2)
    case "$(echo "$id" | tr A-F a-f)" in *:0000{VENDOR_ID}:*) ;; *) continue ;; esac
    name=$(grep -m1 '^HID_NAME=' "$d/device/uevent" | cut -d= -f2-)
    n=/dev/${{d##*/}}
    if [ -r "$n" ] && [ -w "$n" ]; then a=1; else a=0; fi
    echo "hid|$n|$a|$name"
done
for d in /sys/bus/usb/devices/*; do
    [ "$(cat "$d/idVendor" 2>/dev/null)" = "{VENDOR_ID}" ] || continue
    n=$(printf '/dev/bus/usb/%03d/%03d' "$(cat "$d/busnum")" "$(cat "$d/devnum")")
    if [ -r "$n" ] && [ -w "$n" ]; then a=1; else a=0; fi
    echo "usb|$n|$a|$(cat "$d/product" 2>/dev/null)"
done
if command -v pkexec >/dev/null 2>&1; then echo pkexec=1; else echo pkexec=0; fi
if [ -e {RULE_FILE} ]; then echo rule=1; else echo rule=0; fi
"""

ENABLE_SCRIPT = f"""set -e
cat > {RULE_FILE} <<'RULE'
{RULE}RULE
udevadm control --reload-rules
udevadm trigger --action=change --subsystem-match=hidraw --subsystem-match=usb --attr-match=idVendor={VENDOR_ID} || true
udevadm trigger --action=change --subsystem-match=hidraw || true
udevadm settle --timeout=10 || true
"""


@dataclass
class Node:
    kind: str       # "hid" or "usb"
    path: str
    usable: bool
    name: str


def parse(text: str) -> dict:
    """{nodes: [Node], pkexec: bool, rule: bool} from _PROBE's output."""
    out = {"nodes": [], "pkexec": False, "rule": False}
    for line in text.splitlines():
        if line.startswith(("pkexec=", "rule=")):
            k, _, v = line.partition("="); out[k] = v.strip() == "1"; continue
        parts = line.split("|", 3)
        if len(parts) == 4 and parts[0] in ("hid", "usb"):
            out["nodes"].append(Node(parts[0], parts[1], parts[2] == "1", parts[3].strip()))
    return out


def status() -> dict:
    """The NI device files on the HOST and whether this user can open them."""
    return parse(host.sh(_PROBE, timeout=15))


def names(s: dict) -> list[str]:
    seen = []
    for n in s["nodes"]:
        if n.name and n.name not in seen: seen.append(n.name)
    return seen


def blocked(s: dict) -> list[Node]:
    """The HID device files this user cannot open. Wine talks to the controllers through
    those; the raw USB files are read-only for users on most systems and an S88 MK1
    worked without them, so they are reported but not counted."""
    return [n for n in s["nodes"] if n.kind == "hid" and not n.usable]


def summary(s: dict) -> tuple[bool, str]:
    """(fine, one line) for Health and the logs."""
    if not any(n.kind == "hid" for n in s["nodes"]):
        return True, ("none plugged in" if not s["nodes"] else f"{', '.join(names(s))}: no controller part (HID) to check")
    who = ", ".join(names(s)) or "an NI device"
    b = blocked(s)
    if not b: return True, f"{who}: usable"
    if s["rule"]:
        return False, (f"{who}: {len(b)} of its device files cannot be opened although the rule is in place; "
                       "unplug it and plug it in again, or log out and in")
    return False, (f"{who}: this computer does not let you open {len(b)} of its device files, "
                   "so Native Instruments' software cannot find it")


def facts() -> str:
    """One line for problem logs: each NI device file and whether it opens."""
    s = status()
    if not s["nodes"]: return "none plugged in"
    return "; ".join(f"{n.name or '?'} {n.path} {'ok' if n.usable else 'NO ACCESS'}" for n in s["nodes"]) + \
        ("; vstenv rule in place" if s["rule"] else "")


def enable() -> tuple[bool, str]:
    """Write the udev rule through the host's password prompt and apply it to plugged-in devices."""
    s = status()
    if s["nodes"] and not blocked(s): return True, "already usable"
    if not s["pkexec"]:
        return False, f"no pkexec on this system; as root, put these lines in {RULE_FILE}:\n{RULE}"
    try:
        cp = host.run(["pkexec", "sh", "-c", ENABLE_SCRIPT], capture_output=True, text=True, timeout=300)
    except Exception as e:
        return False, f"could not ask for the password: {e}"
    if cp.returncode in (126, 127):
        return False, "not changed: the password prompt was cancelled or refused"
    if cp.returncode != 0:
        return False, (cp.stderr.strip().splitlines() or [f"failed (exit {cp.returncode})"])[-1][:160]
    s = status()
    if blocked(s):
        return False, "the rule is in place; unplug the controller and plug it in again (or log out and in)"
    return True, ("done. Close Native Access, Komplete Kontrol or Maschine and open it again"
                  if s["nodes"] else "done")


def should_offer() -> bool:
    """Ask once: an NI device is plugged in, cannot be opened, no rule yet, and no earlier 'no'."""
    if DECLINED.exists(): return False
    try:
        s = status()
        return bool(blocked(s)) and not s["rule"] and s["pkexec"]
    except Exception: return False


def decline():
    DECLINED.parent.mkdir(parents=True, exist_ok=True); DECLINED.write_text("asked once; the person chose not to\n")
