"""PowerShell scripts this app's stand-in did not understand: shown, and sent to us.

Windows programs run small PowerShell scripts, and Wine has no PowerShell. The
app's stand-in (tools/psshim) carries out the kinds seen so far and reports
success for the rest without doing anything, as Wine's placeholder does. That is
often harmless and sometimes the cause of a failure much later, in another
window. It writes each such call to vstenv-powershell-unknown.log, with the
program that asked and the script's own text.

Health lists them, less the ones known not to matter (HARMLESS). Nothing is sent
until the person presses Send, having seen the text, or turns on Health → "Send
unrecognised scripts to us". What goes: the program's file name, the command and
the script with personal things taken out (clean), and how often it ran; with the
app's version, the distribution's short name and the random number from
checkin.py. Each script goes once. preview() is exactly what would go.
"""
from __future__ import annotations

import hashlib
import json
import platform
import re
import time

from . import __version__, checkin, paths, report

LOG = "AppData/Local/vstenv-powershell-unknown.log"     # in the Windows profile; .1 is the one before it
ON = paths.CONFIG / "scripts-on"                        # present: new ones are sent without asking again
SENT = paths.DATA / "scripts-sent.json"                 # {key: day sent}
CHECK = "Windows scripts are understood"                # the Health check's name
MAX_SEND = 20                                           # at most this many at once (the library's limit)
MAX_TEXT = 8000                                         # characters of one script that are sent

# Seen, and fine with "success" and no answer. Amazon's library asks whether it runs on
# a rented server; Waves Central watches for USB sticks and adds up its folders' sizes;
# the systeminformation package (Electron apps) describes the computer; and
# electron-builder's setups ask whether PowerShell can be used, where success means yes.
HARMLESS = [re.compile(x, re.I) for x in (
    r"169\.254\.169\.254",
    r"Register-WMIEvent\b.*Win32_DeviceChangeEvent",
    r"^ls -r [^|;]*\| measure -s Length \| Select -ExpandProperty Sum\W*$",
    r"Get-CimInstance (Win32_(ComputerSystemProduct|OperatingSystem|bios)|MS_Systeminformation)\b[^|;]*\|\s*select [\w, ]+(\|\s*fl\s*)?\W*$",
    r"^\W*\(Get-CimInstance Win32_ComputerSystem\)\.HypervisorPresent\W*$",
    r"SystemInformation\]::TerminalServerSession\W*$",
    r"^\W*reg query [^;|]*CurrentVersion\W+/v DisplayVersion\W*$",
    r"^if \(Get-Command Get-CimInstance [^;]*exit 0 \} else \{ exit 1 \}\W*$",
    r"^if \(\(Get-ExecutionPolicy [^;]*exit 1 \} else \{ exit 0 \}\W*$",
)]
_EXE = re.compile(r"""^\s*("[^"]*powershell(\.exe)?"|\S*powershell(\.exe)?)\s*""", re.I)
_SWITCHES = re.compile(r"^(-(NoProfile|NoLogo|NonInteractive|NoExit|Sta|Mta)\s+|-(ExecutionPolicy|ep|InputFormat|OutputFormat|WindowStyle|w|Version)\s+\S+\s+)+", re.I)
_COMMAND = re.compile(r"^-(Command|C)\s+", re.I)
_UTF8 = re.compile(r"^\"?\$OutputEncoding = [^;]*UTF8\s*;\s*")
_SECRET = r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|auth\w*|credential|serial(?:[_-]?number)?|licen[sc]e[_-]?(?:key|code)|activation[_-]?(?:key|code))"
REDACT = [
    (re.compile(r"(https?://[^\s'\"?<>]+)\?[^\s'\"<>)]+", re.I), r"\1?<query>"),
    (re.compile(r"(https?://)[^\s/'\"@]+@", re.I), r"\1<login>@"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9+/=._-]{8,}", re.I), r"\1 <token>"),
    (re.compile(r"(ConvertTo-SecureString\s+(?:-String\s+)?)(['\"])[^'\"]*\2", re.I), r"\1\2<removed>\2"),
    (re.compile(r"(\b" + _SECRET + r"\w*['\"]?\s*[=:]\s*)(['\"])[^'\"]*\2", re.I), r"\1\2<removed>\2"),
    (re.compile(r"([-/]" + _SECRET + r"\w*[\s=:]+)(?![$\s<])(?:'[^']*'|\"[^\"]*\"|[^\s;|)'\"]+)", re.I), r"\1<removed>"),
    (re.compile(r"(?i)((?:\\|/)Temp(?:\\|/))[^\\/\s'\"]+"), r"\1<temp>"),
    (re.compile(r"\b[0-9a-fA-F]{16,}\b"), "<id>"),
]


def clean(text: str) -> str:
    """Without the person's user name, computer name, email addresses, serials, passwords and tokens,
    as far as they can be recognised. Folders of programs stay: a script is unreadable without."""
    for rx, sub in REDACT[:2]: text = rx.sub(sub, text)       # web addresses first: a login in one reads as an email address
    text = report.scrub(text)
    node = platform.node()
    if len(node) >= 4: text = re.sub(r"(?i)(?<![A-Za-z0-9])" + re.escape(node) + r"(?![A-Za-z0-9])", "<computer>", text)
    for rx, sub in REDACT[2:]: text = rx.sub(sub, text)
    return text


def _command(cmd: str) -> str:
    """What was asked, without PowerShell's own path and switches in front of it."""
    cmd = _EXE.sub("", cmd, count=1); cmd = _SWITCHES.sub("", cmd, count=1)
    cmd = _COMMAND.sub("", cmd, count=1).strip()
    if len(cmd) > 1 and cmd[0] == cmd[-1] == '"': cmd = cmd[1:-1]
    return _UTF8.sub("", cmd).strip()


def harmless(command: str, script: str = "") -> bool:
    return not script and any(rx.search(command) for rx in HARMLESS)


def _read(app: str, cmd: str, script: str) -> dict | None:
    cmd = _command(cmd)
    if harmless(cmd, script): return None
    app = clean(app)[:80]; cmd = clean(cmd.replace("⏎", "\n")); script = clean(script.replace("⏎", "\n")).strip()
    key = hashlib.sha256(f"{app.lower()}\0{cmd}\0{script}".encode()).hexdigest()[:32]
    return {"key": key, "app": app, "command": cmd, "script": script}


def found(p) -> list[dict]:
    """The scripts not understood here, newest first, each once: {"key", "app", "command",
    "script", "count", "last"}, cleaned. Nothing that is known not to matter."""
    out: dict[str, dict] = {}; known: dict[tuple, dict | None] = {}     # a script that ran a hundred times is cleaned once
    if p is None: return []
    try: base = p.user_dir / LOG
    except OSError: return []
    for f in (base.with_name(base.name + ".1"), base):
        try: lines = f.read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError: continue
        for line in lines:
            parts = line.rstrip("\r").split("\t")
            if len(parts) != 4: continue
            raw = tuple(parts[1:])
            if raw not in known: known[raw] = _read(*raw)
            x = known[raw]
            if x is None: continue
            n = out.pop(x["key"], {"count": 0})["count"] + 1     # put back at the end: the last seen is the newest
            out[x["key"]] = {**x, "count": n, "last": parts[0]}
    return list(reversed(out.values()))


def _sent() -> dict:
    try: d = json.loads(SENT.read_text())
    except (OSError, ValueError): d = {}
    return d if isinstance(d, dict) else {}


def unsent(p) -> list[dict]:
    done = _sent()
    return [x for x in found(p) if x["key"] not in done]


def enabled() -> bool:
    return ON.exists() and checkin.enabled()


def set_enabled(on: bool):
    if on:
        ON.parent.mkdir(parents=True, exist_ok=True)
        ON.write_text("Scripts VST Environment did not understand are sent to its makers (Health).\n")
    else: ON.unlink(missing_ok=True)


def _text(x: dict) -> str:
    """One script as it is sent."""
    return (x["command"] + ("\n\n-- the script --\n" + x["script"] if x["script"] else ""))[:MAX_TEXT]


def payload(items: list[dict]) -> list[dict]:
    return [{"app": x["app"], "text": _text(x), "count": min(x["count"], 9999)} for x in items[:MAX_SEND]]


def preview(items: list[dict]) -> str:
    """Exactly what send() sends, readable."""
    head = (f"VST Environment {__version__} on {checkin.distro()}, with this computer's random number.\n"
            "Your user name, email addresses, serials, passwords and tokens were taken out where the app\n"
            "recognised them. Look it over before you send it.\n")
    body = [f"== {x['app'] or 'unknown program'}, {x['count']} time{'s' if x['count'] != 1 else ''}\n{x['text']}" for x in payload(items)]
    return head + "\n" + ("\n\n".join(body) if body else "Nothing: every script so far was understood, is known not to matter, or was sent.")


def send(p, items: list[dict] | None = None, timeout: float = 20) -> int:
    """Send these (the ones shown to the person), or every one not sent yet. Returns how many.
    Raises RuntimeError with a sentence for the person when it cannot."""
    if items is None: items = unsent(p)
    items = items[:MAX_SEND]
    if not items: return 0
    if not checkin.enabled(): raise RuntimeError("Turn on Health → Check for updates first: what is sent is tied to it")
    checkin.check_in()
    install = checkin._state().get("id", "")
    if not install: raise RuntimeError("Could not reach the library. Try again in a minute")
    from . import library
    body = {"id": install, "v": __version__, "distro": checkin.distro(), "scripts": payload(items)}
    try: library.request("POST", "/scripts", body, auth=False, timeout=timeout)
    except Exception as e: raise RuntimeError(str(e)) from None
    d = _sent(); d.update({x["key"]: time.strftime("%Y-%m-%d") for x in items})
    try: SENT.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(SENT, json.dumps(d))
    except OSError: pass
    return len(items)


def auto_send(p) -> int:
    """At the app's start: the new ones, when the person turned that on. Never raises."""
    try: return send(p) if enabled() else 0
    except Exception: return 0


def status(p) -> tuple[bool, str, str]:
    """(ok, detail, fix) for Health."""
    all_, new = found(p), unsent(p)
    if not all_: return True, "every PowerShell script a program ran was carried out, or does not matter", ""
    if not new: return True, f"{len(all_)} not understood, sent to us: an update will follow if one matters", ""
    apps = sorted({x["app"] or "unknown program" for x in new}, key=str.lower); n = len(new)
    return (False, f"{n} PowerShell script{'s' if n != 1 else ''} did nothing here, from {', '.join(apps[:4])}"
                   + (f" and {len(apps) - 4} more" if len(apps) > 4 else "")
                   + ". If that program works, ignore this; if not, this may be why", "send it to us: vstenv scripts send")
