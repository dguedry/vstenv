"""USB devices that Windows programs in Wine cannot open.

Wine reaches a USB device through its Linux device files: /dev/hidraw* for the
HID side (an NI controller's buttons, lights and screens) and /dev/bus/usb/* for
a device it drives itself through a Windows driver (wineusb: Steinberg's
eLicenser key, synusb64.sys). Most distributions give the logged-in user only
the devices they know (keyboards, game pads), so the vendor's software finds
nothing: "Maschine Mikro MK3 not detected" (a Works? vote on CachyOS), the
eLicenser's "Access denied" in wineusb.

For each kind of device below, a udev rule with TAG+="uaccess" hands the
logged-in user its files, as distributions do for game pads. It is written
once, through the host's password prompt (pkexec), only when such a device is
plugged in and cannot be opened, and only when the person agrees. The rule is
the computer's, not the environment's: a copy to another computer
(transfer.py) does not carry it, and the app there offers it again.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass

from . import host, paths


@dataclass(frozen=True)
class Kind:
    id: str
    vendor: str            # USB vendor id, lower-case hex
    who: str               # what the person calls these devices
    software: str          # what cannot find them
    rule_file: str
    rule: str
    counts: tuple          # the node kinds ("hid", "usb") that must open
    check: str             # Health check name

    @property
    def declined(self): return paths.DATA / f"{self.id}-access-declined"


def _rule(comment: str, lines: list[str]) -> str:
    return f"# vstenv: {comment}\n" + "".join(l + "\n" for l in lines)


NI = Kind("ni", "17cc", "Native Instruments controllers", "Native Access, Komplete Kontrol and Maschine",
          "/etc/udev/rules.d/70-vstenv-native-instruments.rules",
          _rule("let Windows programs (Wine) use Native Instruments controllers",
                ['SUBSYSTEM=="hidraw", ATTRS{idVendor}=="17cc", MODE="0660", TAG+="uaccess"',
                 'SUBSYSTEM=="usb", ATTR{idVendor}=="17cc", MODE="0660", TAG+="uaccess"']),
          # Wine talks to the controllers through hidraw; the raw USB files are read-only for
          # users on most systems and an S88 MK1 worked without them: reported, not counted
          ("hid",), "Native Instruments controllers can be used")
ELICENSER = Kind("elicenser", "0819", "the Steinberg eLicenser USB key", "the eLicenser Control Center",
                 # the file name the rule had when it was first written by hand (2026-12-13)
                 "/etc/udev/rules.d/70-vstenv-elicenser.rules",
                 _rule("let Windows programs (Wine) use the Steinberg eLicenser USB key",
                       ['SUBSYSTEM=="usb", ATTR{idVendor}=="0819", MODE="0660", TAG+="uaccess"']),
                 # wineusb drives the key itself (synusb64.sys): the raw USB file is what it opens
                 ("usb",), "the eLicenser USB key can be used")
KINDS = (NI, ELICENSER)


def kind(kid: str) -> Kind:
    return next(k for k in KINDS if k.id == kid)


# On the host: "vendor|hid|node|access|name" per HID device file of the vendors asked for,
# "vendor|usb|node|access|product" per USB device, "rule:<id>=0/1" per kind, "pkexec=0/1".
def _probe(kinds=KINDS) -> str:
    vendors = " ".join(k.vendor for k in kinds)
    rules = "".join(f'if [ -e {shlex.quote(k.rule_file)} ]; then echo rule:{k.id}=1; else echo rule:{k.id}=0; fi\n' for k in kinds)
    return f"""
VENDORS="{vendors}"
for d in /sys/class/hidraw/hidraw*; do
    [ -e "$d/device/uevent" ] || continue
    id=$(grep -m1 '^HID_ID=' "$d/device/uevent" | cut -d= -f2 | tr A-F a-f)
    v=$(echo "$id" | cut -d: -f2); v=${{v#????}}     # 000017cc -> 17cc
    case " $VENDORS " in *" $v "*) ;; *) continue ;; esac
    name=$(grep -m1 '^HID_NAME=' "$d/device/uevent" | cut -d= -f2-)
    n=/dev/${{d##*/}}
    if [ -r "$n" ] && [ -w "$n" ]; then a=1; else a=0; fi
    echo "$v|hid|$n|$a|$name"
done
for d in /sys/bus/usb/devices/*; do
    [ -e "$d/idVendor" ] || continue
    v=$(cat "$d/idVendor")
    case " $VENDORS " in *" $v "*) ;; *) continue ;; esac
    n=$(printf '/dev/bus/usb/%03d/%03d' "$(cat "$d/busnum")" "$(cat "$d/devnum")")
    if [ -r "$n" ] && [ -w "$n" ]; then a=1; else a=0; fi
    echo "$v|usb|$n|$a|$(cat "$d/product" 2>/dev/null)"
done
{rules}if command -v pkexec >/dev/null 2>&1; then echo pkexec=1; else echo pkexec=0; fi
"""


def _enable_script(k: Kind) -> str:
    return f"""set -e
cat > {shlex.quote(k.rule_file)} <<'RULE'
{k.rule}RULE
udevadm control --reload-rules
udevadm trigger --action=change --subsystem-match=hidraw --subsystem-match=usb --attr-match=idVendor={k.vendor} || true
udevadm trigger --action=change --subsystem-match=hidraw || true
udevadm settle --timeout=10 || true
"""


@dataclass
class Node:
    kind: str       # "hid" or "usb"
    path: str
    usable: bool
    name: str


def parse(text: str, kinds=KINDS) -> dict:
    """{kind id: {"nodes": [Node], "rule": bool}, "pkexec": bool} from the probe's output."""
    out = {k.id: {"nodes": [], "rule": False} for k in kinds}; out["pkexec"] = False
    by_vendor = {k.vendor: k.id for k in kinds}
    for line in text.splitlines():
        if line.startswith("pkexec="): out["pkexec"] = line.endswith("1"); continue
        if line.startswith("rule:"):
            kid, _, v = line[5:].partition("=")
            if kid in out: out[kid]["rule"] = v.strip() == "1"
            continue
        parts = line.split("|", 4)
        if len(parts) == 5 and parts[1] in ("hid", "usb") and parts[0] in by_vendor:
            out[by_vendor[parts[0]]]["nodes"].append(Node(parts[1], parts[2], parts[3] == "1", parts[4].strip()))
    return out


def status(kinds=KINDS) -> dict:
    """The device files of each kind on the HOST and whether this user can open them."""
    return parse(host.sh(_probe(kinds), timeout=15), kinds)


def names(s: dict) -> list[str]:
    """The device names of one kind's status (s[kind.id])."""
    seen = []
    for n in s["nodes"]:
        if n.name and n.name not in seen: seen.append(n.name)
    return seen


def blocked(k: Kind, s: dict) -> list[Node]:
    return [n for n in s["nodes"] if n.kind in k.counts and not n.usable]


def summary(k: Kind, s: dict) -> tuple[bool, str]:
    """(fine, one line) for Health; s is status()[k.id]."""
    if not s["nodes"]: return True, "none plugged in"
    if not any(n.kind in k.counts for n in s["nodes"]):
        return True, f"{', '.join(names(s))}: nothing of it to check"
    who = ", ".join(names(s)) or k.who
    b = blocked(k, s)
    if not b: return True, f"{who}: usable"
    if s["rule"]:
        return False, (f"{who}: {len(b)} of its device files cannot be opened although the rule is in place; "
                       "unplug it and plug it in again, or log out and in")
    return False, (f"{who}: this computer does not let you open {len(b)} of its device files, "
                   f"so {k.software} cannot find it")


def facts(st: dict | None = None) -> str:
    """One line for problem logs: each device file of every kind and whether it opens."""
    st = st or status()
    parts = []
    for k in KINDS:
        s = st[k.id]
        parts += [f"{n.name or k.who} {n.path} {'ok' if n.usable else 'NO ACCESS'}" for n in s["nodes"]]
        if s["rule"]: parts.append(f"vstenv {k.id} rule in place")
    return "; ".join(parts) or "none plugged in"


def enable(k: Kind) -> tuple[bool, str]:
    """Write k's udev rule through the host's password prompt and apply it to plugged-in devices."""
    s = status()
    if s[k.id]["nodes"] and not blocked(k, s[k.id]): return True, "already usable"
    if not s["pkexec"]:
        return False, f"no pkexec on this system; as root, put these lines in {k.rule_file}:\n{k.rule}"
    try:
        cp = host.run(["pkexec", "sh", "-c", _enable_script(k)], capture_output=True, text=True, timeout=300)
    except Exception as e:
        return False, f"could not ask for the password: {e}"
    if cp.returncode in (126, 127):
        return False, "not changed: the password prompt was cancelled or refused"
    if cp.returncode != 0:
        return False, (cp.stderr.strip().splitlines() or [f"failed (exit {cp.returncode})"])[-1][:160]
    s = status()[k.id]
    if blocked(k, s):
        return False, "the rule is in place; unplug the device and plug it in again (or log out and in)"
    return True, (f"done. Close {k.software} and open it again" if s["nodes"] else "done")


def to_offer(st: dict | None = None) -> list[Kind]:
    """The kinds to ask about once: plugged in, cannot be opened, no rule yet, no earlier 'no'."""
    try:
        st = st or status()
        if not st["pkexec"]: return []
        return [k for k in KINDS if not k.declined.exists() and blocked(k, st[k.id]) and not st[k.id]["rule"]]
    except Exception: return []


def decline(k: Kind):
    k.declined.parent.mkdir(parents=True, exist_ok=True); k.declined.write_text("asked once; the person chose not to\n")
