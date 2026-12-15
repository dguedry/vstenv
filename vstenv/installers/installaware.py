"""InstallAware setups (a stub exe carrying an MSI and a FileBag of payload).

Several vendors ship these; Native Instruments' "<Product> Setup PC.exe" is the
one this was written against. Under Wine they may fail, or stop dead: payload
extracted, then zero CPU forever, querying an MSI virtual table Wine's SQL
parser rejects. So a setup is run silently under an MSI trace, and if it does
not succeed the trace gives every payload -> destination root and the registry
keys, and the payload is deployed by hand from the FileBag. An install a
vendor's manager started and left half-done leaves the extracted installer in
the user's Temp folder; that is enough to finish it the same way.
"""
from __future__ import annotations

import json

import os, re, shutil, subprocess, tempfile, time, zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import paths, host, tools
from ..progress import null_reporter
from ..wine import Prefix

TRACE_RE = re.compile(r"VALUES \( '(P[0-9A-F]+)_(\d+)' , '([^']*)'")
SKIP_ROOTS = ("Installer Log", "Start Menu", "\\Desktop", "Avid\\Audio", "ProgramData\\Native Instruments")
SETUP_RE = re.compile(r"\s+Setup PC\.exe$", re.I)

def is_setup(f: Path) -> bool:
    """A '<Product> Setup PC.exe', or the .zip a manager downloads that wraps one."""
    f = Path(f)
    if SETUP_RE.search(f.name): return True
    if f.suffix.lower() == ".zip" and f.is_file():
        try:
            with zipfile.ZipFile(f) as z: return any(SETUP_RE.search(n) for n in z.namelist())
        except (OSError, zipfile.BadZipFile): return False
    return False

def parse_trace(trace: Path) -> tuple[dict[str, str], dict[str, str]]:
    """(roots: 'P<hash>_1' -> windows dir, regkeys: 'SOFTWARE\\...\\Value' -> data)"""
    props: dict[str, dict[int, str]] = {}
    with open(trace, errors="ignore") as f:
        for line in f:
            for m in TRACE_RE.finditer(line):
                props.setdefault(m.group(1), {})[int(m.group(2))] = m.group(3).replace("\\\\", "\\")
    roots, regkeys = {}, {}
    last_key = ""
    for bag, v in props.items():
        if v.get(2) == "REGISTRY KEYS" and 3 in v and 4 in v and not v[3].startswith("HKCU"):
            name = v[3]
            # a bare value name (e.g. 'ContentVersion') belongs to the product key that
            # the previous REGISTRY KEYS entry addressed (SOFTWARE\Vendor\<Product>)
            if "\\" not in name:
                if not last_key: continue
                name = last_key + "\\" + name
            regkeys[name] = v[4]; last_key = name.rpartition("\\")[0]
        dest = v.get(1, "")
        if dest[:3].upper() == "C:\\" and not any(x in dest for x in SKIP_ROOTS):
            roots[bag + "_1"] = dest.rstrip("\\")
    return roots, regkeys

def setup_exe_from(path: Path, workdir: Path) -> Path:
    """Accept a 'X Setup PC.exe' or the .zip that wraps it."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".exe")]
            if not names: raise RuntimeError("zip contains no setup exe")
            z.extract(names[0], workdir); return workdir / names[0]
    return path

def run_watched(p: Prefix, exe: Path, trace: Path, r) -> tuple[int, bool]:
    """Run a setup silently, giving up early if it stops making progress. Returns
    (exit code, stalled). A stalled setup is killed so the staged payload it
    holds is free for the deploy fallback."""
    from ..stall import StallWatch
    # The trace is ours, not the install's: a setup looping on a Wine stub
    # (Absynth 5 logged NtUserLockWindowUpdate thousands of times a minute)
    # fills it without writing one installed file, and would otherwise look
    # busy for ever.
    watch = StallWatch(trace=trace)
    with open(trace, "wb") as f:
        proc = host.popen([str(p.build.wine), str(exe), "/s"], env=p.wine_env(None, "+msi,+seh"), stdout=subprocess.DEVNULL, stderr=f)
        deadline = time.time() + 3600; rc = None
        while True:
            if rc is None:
                try: rc = proc.wait(timeout=10)
                except subprocess.TimeoutExpired: pass
            else: time.sleep(10)
            pids = install_pids(p)
            # The stub can exit (re-launched through start.exe, or done with its part)
            # while the inner setup and msiexec still run the actual install: keep
            # watching those until they finish or stall.
            if rc is not None and not pids: return rc, False
            if watch.update(pids):
                r.log(f"no disk writes for {watch.quiet_for():.0f}s: treating as stalled")
                kill_installs(p)
                try: proc.wait(timeout=30)
                except subprocess.TimeoutExpired: host.stop(proc)
                return -1, True
            if time.time() > deadline:
                kill_installs(p); host.stop(proc)
                return -1, True

TRACE_TAIL_LINES = 400

def keep_trace_tail(trace: Path) -> Path | None:
    """The end of a failed setup's trace, kept as logs/<setup>-failed-trace.log: where it
    stopped (the last MSI query, an exception it swallowed) is what a fix starts from. A
    "does not work" answer about the vendor carries it (compat.install_story)."""
    try:
        with open(trace, "rb") as fh:
            size = fh.seek(0, 2); fh.seek(max(0, size - 2_000_000)); lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError: return None
    out = trace.with_name(trace.stem.rsplit("-", 1)[0] + "-failed-trace.log")
    try: out.write_text(f"== {time.strftime('%Y-%m-%d %H:%M:%S')} last {TRACE_TAIL_LINES} lines of {trace.name}\n" + "\n".join(lines[-TRACE_TAIL_LINES:]) + "\n")
    except OSError: return None
    return out

def install(p: Prefix, setup: Path, reporter=None, keep_trace=False) -> dict:
    """Install from a setup exe (or its zip). Returns a summary dict."""
    r = null_reporter(reporter); paths.ensure_dirs()
    sz = tools.seven_zip(r)
    work = Path(tempfile.mkdtemp(prefix="vstenv-app-", dir=paths.CACHE))
    try:
        exe = setup_exe_from(setup, work)
        name = SETUP_RE.sub("", exe.name)
        trace = paths.LOGS / f"{name}-install.trace"
        r.step(f"Running installer silently: {exe.name}")
        t0 = time.time()
        rc, stalled = run_watched(p, exe, trace, r)
        roots, regkeys = parse_trace(trace)
        installed_ok = (not stalled) and rc in SUCCESS_CODES and (any(p.reg_query(_split_key(k)[0]).get(_split_key(k)[1]) for k in regkeys) if regkeys else True)
        if installed_ok:
            r.ok(f"installer succeeded ({time.time()-t0:.0f}s)")
            if not keep_trace: trace.unlink(missing_ok=True)
            return {"name": name, "method": "installer", "regkeys": regkeys}
        keep_trace_tail(trace)
        if stalled: r.fail("installer stopped making progress; falling back to manual deploy")
        else:       r.fail(f"installer exit {rc}; falling back to manual deploy")
        r.step("Extracting installer payload"); bag = work / "bag"; bag.mkdir()
        subprocess.run([sz, "x", "-y", f"-o{bag}", str(exe)], check=True, capture_output=True)
        msis = list(bag.glob("*.msi"))
        if not msis: raise RuntimeError("no inner MSI in installer")
        r.ok(msis[0].name)
        if not roots: roots, regkeys = _infer(msis[0], bag / "data", name, regkeys, r)
        n = _deploy_and_register(p, msis[0], bag / "data", roots, regkeys, r)
        if not keep_trace: trace.unlink(missing_ok=True)
        return {"name": name, "method": "deploy", "files": n, "regkeys": regkeys}
    finally:
        shutil.rmtree(work, ignore_errors=True)

def _deploy_and_register(p: Prefix, msi: Path, bag: Path, roots: dict, regkeys: dict, r) -> int:
    n = deploy_payload(p, msi, bag, roots, r)
    r.step("Writing registry keys")
    vals = {}
    for k, v in regkeys.items():
        key, val = _split_key(k)
        if not key: r.log(f"skipping registry entry without a key: {k}"); continue
        vals.setdefault("HKLM\\" + key, {})[val] = ("REG_SZ", v)
    if vals: p.reg_import_values(vals, "vstenv-app-install.reg")
    r.ok(f"{sum(len(x) for x in vals.values())} value(s)")
    write_installed_record(p, regkeys, r)
    return n

def write_installed_record(p: Prefix, regkeys: dict, r=None) -> Path | None:
    """The record NI's own setup writes on Windows (NIInstallAction.dll):
    Public Documents\\Native Instruments\\installed_products\\<Product>.json, the
    product's registry values as JSON. Native Access, Komplete Kontrol and this
    app's product list all read it; a deployed product without one is
    "not installed" to every one of them, and NA keeps offering to install it
    (Absynth 5, 2026-10-16). Returns the file written, None when the registry
    values name no product."""
    r = null_reporter(r)
    by_product: dict[str, dict[str, str]] = {}
    for k, v in regkeys.items():
        key, val = _split_key(k)
        parts = key.split("\\")
        if len(parts) >= 3 and parts[1].lower() == "native instruments": by_product.setdefault(parts[2], {})[val] = v
    if not by_product: return None
    d = p.public_docs / "Native Instruments/installed_products"; d.mkdir(parents=True, exist_ok=True)
    out = None
    for name, vals in by_product.items():
        out = d / f"{name}.json"
        out.write_text(json.dumps({k: v.rstrip("\\") if k.endswith("Dir") else v for k, v in vals.items()}, separators=(",", ":")))
        r.log(f"installed-products record: {out.name}")
    return out

# --- installs a manager started and did not finish --------------------------------------------------
# The manager runs these setups itself. Under Wine one can remove the previous
# version's files and then die before deploying the new ones, leaving the extracted
# installer (stub exe, inner MSI and the FileBag) in the user's Temp folder. That
# folder is the evidence and, with the download the manager kept, enough to finish.
@dataclass
class StagedInstall:
    name: str            # product, from "<name> Setup PC.exe"
    dir: Path            # the mia*.tmp folder
    exe: Path
    msi: Path
    download: Path | None = None   # the installer the manager downloaded, if still around

FindDownload = Callable[[Prefix, str], "Path | None"]

def staged_installs(p: Prefix, find_download: FindDownload | None = None) -> list[StagedInstall]:
    temp = p.user_dir / "AppData/Local/Temp"
    out = []
    if not temp.is_dir(): return out
    for d in sorted(temp.glob("mia*.tmp")):
        exes = list(d.glob("* Setup PC.exe")); msis = list((d / "data").glob("*.msi")) or list(d.glob("*.msi"))
        if not exes or not msis or not (d / "data").is_dir(): continue
        name = SETUP_RE.sub("", exes[0].name)
        out.append(StagedInstall(name, d, exes[0], msis[0], find_download(p, name) if find_download else None))
    return out

# Exit codes NI's InstallAware setups end a good install with: Native Access
# recorded 100 (Super 8, FM8, Kontakt 8 with the msi fix) and 110 (Komplete
# Kontrol) as installed. The registry check after it stays the real test.
SUCCESS_CODES = (0, 100, 110)

SETUP_HINT = "Setup PC.exe"     # what a running setup's command line contains
MSI_HINT = "msiexec"            # the MSI service the stub hands the actual copying to

def install_pids(p: Prefix) -> list[int]:
    """Every process doing an InstallAware install in this prefix: the outer stub,
    the inner setup it extracts and runs, and msiexec. All three must be watched
    together: while msiexec copies files the stubs sit idle, and a stuck inner
    setup spins while the stub waits."""
    procs = p.processes()
    stubs = [pid for pid, cmd in procs if SETUP_HINT.lower() in cmd.lower()]
    # msiexec belongs to these installs only while one of their setups is alive. Without
    # that tie, any other vendor's MSI installer waiting at a dialog counted as a stalled
    # NI setup and was killed half-way by the rescue.
    if not stubs: return []
    return sorted(stubs + [pid for pid, cmd in procs if MSI_HINT in cmd.lower() and pid not in stubs])

def kill_installs(p: Prefix) -> list[int]:
    """Stop every setup stub and the msiexec serving it (a lingering msiexec
    -Embedding blocks the next MSI run). Returns the pids signalled."""
    pids = install_pids(p)
    if pids: host.run(["kill", "-KILL", *map(str, pids)], capture_output=True, timeout=20); time.sleep(2)
    return pids

def stalled_setup(p: Prefix, watch=None, quiet_seconds: float = 300.0):
    """A setup the manager started that has stopped making progress. Keep the
    returned watch and pass it back on the next call: the judgement needs
    history, not a single sample. Returns (watch, stalled, pids)."""
    from ..stall import StallWatch
    pids = install_pids(p)
    if watch is None: watch = StallWatch(quiet_seconds=quiet_seconds)
    return watch, watch.update(pids), pids

def rescue(p: Prefix, reporter=None, find_download: FindDownload | None = None, busy: Callable[[Prefix, str], bool] | None = None) -> list[dict]:
    """Kill a stalled setup and finish the install from what it already staged.
    The manager drives these, so when one wedges nothing else can complete it:
    the staged folder is held open by the dead-in-the-water process."""
    r = null_reporter(reporter)
    pids = install_pids(p)
    if pids:
        r.step(f"Stopping the stalled installer (pid {', '.join(map(str, pids))})")
        kill_installs(p); r.ok()
    return finish_staged(p, r, find_download, busy)

def finish_staged(p: Prefix, reporter=None, find_download: FindDownload | None = None, busy: Callable[[Prefix, str], bool] | None = None) -> list[dict]:
    """Complete every install left half-done. Prefers re-running the installer the
    manager downloaded (install(), with its deploy fallback); without it, runs the
    staged stub under an MSI trace to learn the destination roots and deploys the
    staged FileBag. `busy(p, name)` lets a vendor name a reason to wait (none does today:
    a manager being open is not one, see vendors/ni)."""
    r = null_reporter(reporter)
    results = []
    for st in staged_installs(p, find_download):
        if p.is_running(f"{st.name} Setup") or (busy and busy(p, st.name)):
            r.step(f"Finishing {st.name} install"); r.skip("its installer is still running; try again after it exits"); continue
        try:
            if st.download is not None:
                r.log(f"{st.name}: using the installer the manager downloaded ({st.download.name})")
                res = install(p, st.download, r)
            else:
                res = _finish_from_staged(p, st, r)
            shutil.rmtree(st.dir, ignore_errors=True)
            results.append(res)
        except Exception as e:
            r.step(f"Finishing {st.name} install"); r.fail(str(e)[:120])
    return results

def _finish_from_staged(p: Prefix, st: StagedInstall, r) -> dict:
    paths.ensure_dirs()
    trace = paths.LOGS / f"{st.name}-finish.trace"
    r.step(f"Re-running staged installer: {st.exe.name}")
    rc, stalled = run_watched(p, st.exe, trace, r)     # the staged stub can stall exactly like the original did
    roots, regkeys = parse_trace(trace)
    if not stalled and rc in SUCCESS_CODES and regkeys and any(p.reg_query(_split_key(k)[0]).get(_split_key(k)[1]) for k in regkeys):
        r.ok("installer succeeded"); trace.unlink(missing_ok=True)
        return {"name": st.name, "method": "installer", "regkeys": regkeys}
    keep_trace_tail(trace)
    r.fail(("installer stopped making progress" if stalled else f"installer exit {rc}") + "; deploying the staged payload")
    if not roots: roots, regkeys = _infer(st.msi, st.dir / "data", st.name, regkeys, r)
    n = _deploy_and_register(p, st.msi, st.dir / "data", roots, regkeys, r)
    trace.unlink(missing_ok=True)
    return {"name": st.name, "method": "deploy", "files": n, "regkeys": regkeys}

def _infer(msi: Path, bag: Path, name: str, regkeys: dict, r) -> tuple[dict, dict]:
    """The trace said nothing about destinations (a setup that never reached
    Windows Installer, like Absynth 5's): read them off the payload instead."""
    from ..msi import Msi
    from .iaroots import infer_roots
    r.step("Working out destinations from the payload")
    roots, inferred, notes = infer_roots(Msi(msi), bag, name)
    for n in notes: r.log(n)
    if not roots: r.fail("no destination could be inferred"); raise RuntimeError("trace has no destination roots and none could be inferred; cannot deploy")
    r.ok(f"{len(roots)} destination(s), {len(inferred)} registry value(s)")
    return roots, {**inferred, **regkeys}      # anything the trace did say wins

def _split_key(k: str) -> tuple[str, str]:
    key, _, val = k.rpartition("\\"); return key, val

def deploy_payload(p: Prefix, msi_path: Path, bag: Path, roots: dict[str, str], reporter=None) -> int:
    """Copy FileBag payload into the prefix using the MSI's File->Component->Directory tables."""
    from ..msi import Msi
    r = null_reporter(reporter)
    r.step("Deploying payload files")
    m = Msi(msi_path)
    dirs = {d["Directory"]: (d["Directory_Parent"], d["DefaultDir"]) for d in m.rows("Directory")}
    comp_dir = {c["Component"]: c["Directory_"] for c in m.rows("Component")}
    long = lambda part: part.split("|", 1)[-1]
    cache: dict[str, tuple[str, str] | None] = {}
    def resolve(key):
        if key in cache: return cache[key]
        res = None
        if key in roots: res = (str(p.to_host(roots[key])), "")
        elif key in dirs:
            parent, dd = dirs[key]
            if parent and key != "TARGETDIR":
                base = resolve(parent)
                if base is not None:
                    tpart, spart = dd.split(":", 1) if ":" in dd else (dd, dd)
                    t, s = long(tpart), long(spart)
                    res = (base[0] if t == "." else os.path.join(base[0], t), base[1] if s == "." else os.path.join(base[1], s))
        cache[key] = res; return res
    copied = missing = 0
    for f in m.rows("File"):
        d = comp_dir.get(f["Component_"]); res = resolve(d) if d else None
        if res is None: continue
        tdir, sdir = res; name = long(f["FileName"])
        src = Path(bag) / sdir / name; dst = Path(tdir) / name
        if not src.exists(): missing += 1; continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.stat().st_size != src.stat().st_size: shutil.copy2(src, dst)
        copied += 1
    r.ok(f"{copied} files" + (f", {missing} missing" if missing else ""))
    return copied
