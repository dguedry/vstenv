"""What a crash leaves in the logs, and how much of it travels.

Wine starts its debugger (winedbg) when a program crashes. Left alone, winedbg
opens a "serious problem" window and waits: the log gets one line with a bare
address, which names neither the DLL nor what called it, and the program hangs
until someone closes that window. With ShowCrashDialog=0 it writes the whole
report to the program's own output instead (the faulting DLL, the stack, the
loaded modules) and the program ends: 0.5 s for a small one, 2.3 s with 80
modules and 60 threads (measured 2026-12-15).

That held for console programs only. winedbg is one itself, and started by a windowed
program (nearly all of them, and the plugin hosts) it writes to a console of its own that
nobody sees: no crash of those was ever noticed or sent (found 2026-12-16). So
vstenv-crashout.exe (tools/crashout, shipped with the Wine fixes) starts it instead, with
the crashed program's output.

Wine's errors (err) were switched off for programs until then, so one that
could not start for a missing DLL left an empty log.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
from collections import Counter

from .progress import null_reporter
from . import winefixes

EXE = "vstenv-crashout.exe"
DEBUGGER = rf"C:\windows\{EXE} %ld %ld"                # not system32: a 32-bit program would look in syswow64
WINES_OWN = "winedbg --auto %ld %ld"
DEBUG_KEYS = tuple(rf"HKLM\Software\{x}Microsoft\Windows NT\CurrentVersion\AeDebug" for x in ("", "Wow6432Node\\"))
KEY = r"HKCU\Software\Wine\WineDbg"
CRASH_DIR = "windows/vstenv-crashes"   # under drive_c: every report, also of helper processes whose output reached no log
KEEP_FILES, KEEP_DAYS = 50, 30
DEBUG = "fixme-all"                  # errors are written, the chatter about unimplemented details is not
MAX_LOG = 20_000_000                 # a program repeating one error must not fill the disk
KEEP = 2_000_000                     # what stays of a log that reached it: the end

# A Windows exit code reaches Linux as its last byte; these are worth a word.
GONE = "wine: failed to open"      # Wine, when the .exe it is asked to start does not exist
EXIT_WORDS = {5: "what a crash ends with", 53: "a DLL it needs is missing", 57: "a DLL lacks a function it needs",
              66: "a DLL failed to start"}


def apply(p, reporter=None) -> bool:
    """Crash reports go to the log, not to a window. True when it changed something."""
    r = null_reporter(reporter); r.step("Crash reports go to the log")
    now = {k.lower(): str(v).strip().lower() for k, v in p.reg_query(KEY).items()}.get("showcrashdialog", "")
    changed = not re.fullmatch(r"(dword:|0x)?0+", now)
    if changed: p.reg_add(KEY, "ShowCrashDialog", "0", "REG_DWORD")
    changed = _windowed_too(p) or changed
    prune(p)
    (r.ok if changed else lambda: r.skip("already"))(); return changed


def _windowed_too(p) -> bool:
    """Put the helper into the prefix and have Wine start it at a crash, unless someone chose a debugger of their own."""
    if getattr(p, "build", None) is None or not winefixes.has(p.build, EXE): return False
    src, dst = winefixes.dest(p.build, EXE), p.drive_c / "windows" / EXE
    if not src.is_file(): return False
    changed = False
    if not dst.is_file() or dst.read_bytes() != src.read_bytes():
        tmp = dst.with_name(EXE + ".new"); shutil.copyfile(src, tmp); tmp.replace(dst); changed = True
    for k in DEBUG_KEYS:
        now = {n.lower(): str(v) for n, v in p.reg_query(k).items()}.get("debugger", "").strip('"')
        if now in ("", WINES_OWN): p.reg_add(k, "Debugger", DEBUGGER); changed = True
    return changed


def watch(proc, out, sleep=time.sleep, now=time.monotonic) -> threading.Thread:
    """Follow a started program: its log ends with how long it ran and its exit code,
    and stays below MAX_LOG. `out` is its log, opened for appending and reading; it is
    kept open, so the line lands in the right file after a later launch renamed it."""
    def work():
        t0 = now()
        try:
            while proc.poll() is None:
                sleep(1 if now() - t0 < 60 else 5)
                if os.fstat(out.fileno()).st_size > MAX_LOG:
                    out.seek(-KEEP, 2); tail = out.read(); out.truncate(0)
                    out.write(b"== (the start of this log was dropped: it grew too long)\n" + tail); out.flush()
            rc = proc.returncode
            word = EXIT_WORDS.get(rc)
            if rc == 53:           # 53 is also what Wine ends with when the .exe itself is not there
                try:
                    out.seek(max(0, os.fstat(out.fileno()).st_size - 4096))
                    if GONE.encode() in out.read(): word = "its program file is not there: moved or removed"
                except (OSError, ValueError): pass
            out.write(f"== ended after {now() - t0:.0f} s, exit code {rc}{f' ({word})' if word else ''}\n".encode()); out.flush()
        except (OSError, ValueError): pass
        finally:
            try: out.close()
            except OSError: pass
    t = threading.Thread(target=work, daemon=True, name="program-log"); t.start(); return t


# ---- the reports kept as files (tools/crashout) ----
_CHAIN = re.compile(r"^crashed: (.*)$", re.M)
_LINK = re.compile(r"(.+?) pid \d+$")


def prune(p, now=time.time):
    """The crash folder keeps the newest KEEP_FILES reports of the last KEEP_DAYS days."""
    if getattr(p, "drive_c", None) is None: return
    d = p.drive_c / CRASH_DIR
    try: files = sorted((f.stat().st_mtime, f) for f in d.glob("*.txt"))
    except OSError: return
    old = now() - KEEP_DAYS * 86400
    for i, (mtime, f) in enumerate(files):
        if mtime < old or i < len(files) - KEEP_FILES:
            try: f.unlink()
            except OSError: pass


def chain(text: str) -> list[str]:
    """The crashed program and the ones that started it, lower-case file names, the crashed one first."""
    m = _CHAIN.search(text[:2000])
    if not m: return []
    return [x.group(1).strip().lower() for part in m.group(1).split(" < ") if (x := _LINK.match(part.strip()))]


def reports_for(p, exe: str, since: float = 0) -> list[tuple[float, str, str]]:
    """Kept reports of crashes in `exe` or in a program it started (directly or further down),
    written at or after `since`, oldest first: (when, the crashed program's name, the report)."""
    name = exe.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    out = []
    try: files = list((p.drive_c / CRASH_DIR).glob("*.txt"))
    except OSError: return []
    for f in files:
        try:
            st = f.stat()
            if st.st_mtime < since: continue
            with open(f, encoding="utf-8", errors="replace") as fh: text = fh.read(4_000_000)
        except OSError: continue
        c = chain(text)
        if c and name in c: out.append((st.st_mtime, c[0], text))
    return sorted(out)


# ---- reading and shortening winedbg's report ----
_START = re.compile(r"^Unhandled exception: ")
_HEADINGS = ("Register dump:", "Stack dump:", "Backtrace:", "Modules:", "Threads:", "System information:")
_LAST = re.compile(r"^\s+Host version:")
_MODULE = re.compile(r"^(PE|PE-Wine|ELF)\s+[0-9a-f]+-\s*[0-9a-f]+\s+\S+\s+(.+?)\s*$", re.I)
FRAMES = 60                          # of a stack: a runaway recursion has thousands


def dumps(text: str) -> list[tuple[str, set[str]]]:
    """Every crash report in a log: (its text, the lower-case names of the vendor's own modules loaded then)."""
    out = []; lines = text.splitlines(); i = 0
    while i < len(lines):
        if not _START.match(lines[i]): i += 1; continue
        j = i + 1
        while j < len(lines) and not _START.match(lines[j]) and not lines[j].startswith("== "):
            j += 1
            if _LAST.match(lines[j - 1]): break
        part = lines[i:j]
        mods = {m.group(2).lower() for l in part if (m := _MODULE.match(l)) and m.group(1).upper() == "PE"}
        out.append(("\n".join(part) + "\n", mods)); i = j
    return out


def names_module(mods: set[str], name: str) -> bool:
    """Whether a plugin or program (a file's name, with or without its extension) is among a dump's modules."""
    stem = re.sub(r"\.(vst3|dll|clap|exe)$", "", name.lower())
    return any(re.sub(r"\.(vst3|dll|clap|exe)$", "", m) == stem for m in mods)


# A traced start (diag.TRACE_DEBUG): which DLLs loaded, and the exceptions thrown
_LOADDLL = re.compile(r'^[0-9a-f]{4,}:trace:loaddll:\w+ Loaded L"(.+?)" at ([0-9A-Fa-f]+): (\w+)', re.I)
_UNLOADED = re.compile(r'^[0-9a-f]{4,}:trace:loaddll:\w+ Unloaded module L"(.+?)"', re.I)
_SEH = re.compile(r"^[0-9a-f]{4,}:trace:seh:")
_SEH_CODE = re.compile(r"^[0-9a-f]{4,}:trace:seh:dispatch_exception code=")

def condense(text: str) -> str:
    """The same log without what helps nobody: the stack's raw bytes, Wine's and Linux's own
    modules, every other program's threads, and a message repeated hundreds of times. A traced
    start keeps the DLLs that are not Wine's own and each exception's code line."""
    out: list[str] = []; seen: Counter = Counter(); section = None; frames = 0; wines = 0
    def flush_wines():
        nonlocal wines
        if wines: out.append(f"  ({wines} of Wine's own DLLs loaded)"); wines = 0
    for line in text.splitlines():
        if section is None and (m := _LOADDLL.match(line)):
            if m.group(3).lower() == "builtin" and m.group(1).lower().startswith("c:\\\\windows\\\\"): wines += 1; continue
            flush_wines(); out.append(f"loaded {m.group(1).replace(chr(92) * 2, chr(92))} at {m.group(2)} ({m.group(3)})"); continue
        if section is None and (m := _UNLOADED.match(line)):
            if not m.group(1).lower().startswith("c:\\\\windows\\\\"): flush_wines(); out.append(f"unloaded {m.group(1).replace(chr(92) * 2, chr(92))}")
            continue
        if section is None and _SEH.match(line) and not _SEH_CODE.match(line): continue
        flush_wines()
        if line.startswith("== "): section = None; seen.clear(); out.append(line); continue
        if _START.match(line): section = "top"; out.append(line); continue
        if section is not None:
            if line.strip() in _HEADINGS:
                section = line.strip(); frames = 0
                if section not in ("Stack dump:", "Threads:"): out.append(line)
                continue
            if section in ("Stack dump:", "Threads:"): continue
            if section == "Modules:" and (m := _MODULE.match(line)) and m.group(1).upper() != "PE": continue
            if section == "Backtrace:":
                frames += 1
                if frames > FRAMES:
                    if frames == FRAMES + 1: out.append("  ... (more frames)")
                    continue
            out.append(line)
            if _LAST.match(line): section = None
            continue
        k = re.sub(r"0x[0-9a-f]+|\b[0-9a-f]{4,}\b|\d+", "#", line, flags=re.I)
        seen[k] += 1
        if line.strip() and seen[k] > 12:
            if seen[k] == 13: out.append("  ... (that message goes on repeating)")
            continue
        out.append(line)
    flush_wines()
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")
