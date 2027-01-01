"""A diagnostic bundle a user can send when something goes wrong.

Support by conversation is slow: the questions that matter (which wine, which
manager version, which prefix, what the installer did before it stopped) take
several round trips to ask. This collects them once into a single file.

What it deliberately does NOT collect: serial numbers, licence tokens, the
user's own file names, or anything from outside the prefix and this app's own
logs. Paths under $HOME are shortened to ~ so a username does not travel with
the report either.
"""
from __future__ import annotations

import io, json, os, platform, re, subprocess, tarfile, time
from pathlib import Path

from . import APP_NAME, paths, wine, host

REDACT = [
    (re.compile(r"(https?://)[^\s/'\"@]+@", re.I), r"\1<login>@"),
    (re.compile(r"(\b[a-z][a-z0-9+.-]{2,}://[^\s'\"?<>]+)\?[^\s'\"<>)]+", re.I), r"\1?<query>"),      # a sign-in link carries its token there
    (re.compile(r"\b(Bearer|Basic)\s+(?=[A-Za-z0-9+/=._-]*\d)[A-Za-z0-9+/=._-]{16,}", re.I), r"\1 <token>"),
    (re.compile(r"\b[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}\b"), "<serial>"),
    # An id can be the computer's or the person's. One that Wine names as a class or an interface is a
    # part of Windows, the same everywhere, and is the whole point of "class {...} not registered".
    (re.compile(r"(\b(?:class|class object|iface|interface|clsid|rclsid|riid|iid)[ :=]{0,2}\{)?"
                r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
     lambda m: m.group(0) if m.group(1) else "<uuid>"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+"), "<token>"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), "<email>"),
    (re.compile(r"(\b(?:machine|device|hardware|computer)[ _-]?(?:id|identifier|fingerprint)\b[\"']?[ :=]{1,3}[\"']?)[0-9a-f]{16,}\b", re.I), r"\1<id>"),
    # What a licence is tied to, as Spitfire Audio's app writes it down on every start: the network
    # card's address, fingerprints of the hardware, and the number of the account.
    (re.compile(r"(?<![0-9a-f:-])[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}(?![0-9a-f:-])", re.I), "<network card>"),
    (re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{8}){3,}\b", re.I), "<id>"),
    (re.compile(r"\b[0-9a-f]{41,}\b", re.I), "<id>"),                # 40 is a git commit: yabridge's says which build it is
    (re.compile(r"\b\d{4,}(?= (?:is )?(?:logged|signed) in\b)", re.I), "<account>"),
]

# The person's own name, as programs greet or name whoever is signed in ("Welcome Jane Doe.").
# A greeting is followed by capitalised words only when it is a name; "Welcome to ..." is not.
_WORD = r"[^\W\d_a-z][^\W\d_]*(?:['\u2019-][^\W\d_]+)*\.?"
_NAMED = [
    re.compile(r"\b(?:[Ww]elcome(?: [Bb]ack)?|WELCOME(?: BACK)?|[Hh]ello),? (?!(?:To|TO|Back|BACK)\b)(" + _WORD + r"(?: " + _WORD + r"){0,3})(?<!\.)"),
    re.compile(r"\b(?i:signed in as|logged in as|logged in user|licensed to|registered to)[ :=]{1,3}[\"']?(" + _WORD + r"(?: " + _WORD + r"){0,3})(?<!\.)"),
    re.compile(r"\b(?i:user[ _]?name|full[ _]?name|first[ _]?name|last[ _]?name|account[ _]?name|account[ _]?holder)[\"']?\s?[:=]\s?[\"']?([^\s\"'<>,;][^\"'<>,;\r\n]*)"),
]

def _real_name() -> str:
    """The name this login was set up with, when it is a full one ("" for "ubuntu" and the like)."""
    try:
        import pwd
        name = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    except (ImportError, KeyError, OSError): return ""
    return name if " " in name else ""

def _without_names(text: str) -> str:
    found = {_real_name()}
    def hide(m):
        if " " in m[1].strip(): found.add(m[1].strip())
        return m[0][:m.start(1) - m.start()] + "<name>" + m[0][m.end(1) - m.start():]
    for rx in _NAMED: text = rx.sub(hide, text)
    for n in sorted(found - {""}, key=len, reverse=True):          # the same name anywhere else in the log
        text = re.sub(r"(?i)(?<!\w)" + re.escape(n) + r"(?!\w)", "<name>", text)
    return text

# A computer named like its distribution says nothing about anybody, and the word is needed in the log
_PLAIN_NODES = {"ubuntu", "fedora", "debian", "mint", "arch", "archlinux", "linux", "localhost", "cachyos", "manjaro", "zorin",
                "nobara", "bazzite", "opensuse", "endeavouros", "wine", "steinberg", "audio", "studio", "desktop", "laptop"}
WINE_PROBE_SECONDS = 30

def scrub(text: str) -> str:
    """Remove the identifying things vendors' software writes into its logs."""
    home = str(Path.home())
    text = text.replace(home, "~").replace(home.replace("/", "\\"), "~")     # Z:\home\name as Wine writes it
    # The Wine profile folder is the login name (C:\users\name\...), and that is what
    # vendors' logs are full of: the name must not travel, with either slash, in any case.
    names = {n for n in (Path.home().name, os.environ.get("USER", ""), os.environ.get("LOGNAME", "")) if len(n) >= 2}
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(r"(?i)((?:users|home)[\\/]+)" + re.escape(n) + r"(?=[\\/\s\"']|$)", r"\1<user>", text)
        if len(n) >= 4: text = re.sub(r"(?<![A-Za-z0-9])" + re.escape(n) + r"(?![A-Za-z0-9])", "<user>", text)
    for rx, sub in REDACT: text = rx.sub(sub, text)
    text = _without_names(text)
    node = platform.node().split(".")[0]          # people name computers after themselves
    if len(node) >= 4 and node.lower() not in _PLAIN_NODES:
        text = re.sub(r"(?i)(?<![A-Za-z0-9])" + re.escape(node) + r"(?![A-Za-z0-9])", "<computer>", text)
    return text

def summary(p: wine.Prefix | None = None) -> str:
    """The human-readable part: what this machine is and what state the app is in."""
    from . import yabridge, prefixes, doctor, dxvk, vendors, __version__
    out = io.StringIO(); w = out.write
    w(f"{APP_NAME} {__version__} report — {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n")
    w("=" * 60 + "\n\n")
    w("## Machine\n")
    w(f"python        {platform.python_version()}\n")
    w(f"kernel        {platform.release()}\n")
    from . import checkin
    w(f"distribution  {checkin.distro_name()}\n")
    w(f"flatpak       {'yes' if host.in_flatpak() else 'no'}\n")
    ok, detail = host.available()
    w(f"host access   {'yes' if ok else 'no'} ({detail})\n")
    w(f"session       {os.environ.get('XDG_SESSION_TYPE', '?')} / {os.environ.get('XDG_CURRENT_DESKTOP', '?')}\n")
    w(f"vulkan        {dxvk.vulkan_ok()[1]}\n\n")

    b = wine.installed_build()
    if p is None and b is not None: p = wine.Prefix(paths.PREFIX, b)
    w("## Wine and prefix\n")
    build = p.build if p is not None and getattr(p, "build", None) is not None else b
    ver = None
    if build is not None:
        try: ver = build.version()
        except Exception: ver = None
    w(f"wine build    {ver or (str(build.root).replace(str(Path.home()), '~') if build else 'not provisioned')}\n")
    if p is not None:
        w(f"prefix        {str(p.path).replace(str(Path.home()), '~')} (exists: {p.exists})\n")
        others = prefixes.other_prefixes(p) if p.exists else []
        if others: w(f"other prefixes {', '.join(prefixes.short(o) for o in others)}\n")
    w("\n")

    # After a plugin crash the Wine session can stop answering. Every check below
    # that asks the prefix would then wait out its own timeout (a minute each,
    # dozens of them) and the report seemed to hang (#42). Ask once; when Wine
    # does not answer, say so and keep to what needs no Wine: the running
    # processes here, and the logs write_bundle adds.
    responsive = True
    if p is not None and p.exists:
        try: p.run([p.REG64, "query", r"HKCU\Software\Wine"], timeout=WINE_PROBE_SECONDS)
        except subprocess.TimeoutExpired: responsive = False
        except Exception: pass
        if not responsive:
            w(f"## Wine is not responding\nA registry query did not finish in {WINE_PROBE_SECONDS} s, so the checks "
              "that ask the prefix were skipped. A crashed plugin often leaves Wine like this; "
              "the processes below show what is still running.\n\n")

    if p is not None and p.exists and responsive:
        for v in vendors.all():
            w(f"## {v.name}\n")
            try:
                for k, val in v.status(p).items(): w(f"{k:<22} {val}\n")
                prods = v.products(p)
                if prods:
                    w("products:\n")
                    for x in prods[:60]: w(f"  {x.name}  [{x.kind}]  {'registered' if x.registered else 'NOT registered'}\n")
                st = v.staged_installs(p)
                if st:
                    w("interrupted installs:\n")
                    for x in st:
                        size = sum(f.stat().st_size for f in x.dir.rglob("*") if f.is_file()) // (1024 * 1024)
                        w(f"  {x.name}: {size} MB staged in {x.dir.name}, download {'kept' if getattr(x, 'download', None) else 'gone'}\n")
            except Exception as e: w(f"(failed: {e})\n")
            w("\n")
        w("## yabridge\n")
        try:
            w(f"installed     {yabridge.installed()}\n")
            w(f"compatible    {yabridge.compatibility()}\n")
            broken = yabridge.broken_bundles()
            w(f"broken links  {[b.name for b in broken] if broken else 'none'}\n")
        except Exception as e: w(f"(failed: {e})\n")
        w("\n## DXVK\n")
        try: w(json.dumps(dxvk.status(p), indent=2) + "\n")
        except Exception as e: w(f"(failed: {e})\n")
        w("\n")
    if p is not None and p.exists:
        w("## Running in this prefix\n")
        try:
            procs = p.processes()
            if not procs: w("  nothing\n")
            for pid, cmd in procs[:30]: w(f"  {pid}  {cmd[:110]}\n")
        except Exception as e: w(f"(failed: {e})\n")

    w("\n## Health checks\n")
    if not responsive:
        w("  skipped: Wine is not responding\n")
        return scrub(out.getvalue())
    try:
        for c in doctor.run(p):
            w(f"  [{'ok ' if c.ok else 'FAIL'}] {c.name}{(': ' + c.detail) if c.detail else ''}\n")
            if not c.ok and c.fix: w(f"         fix: {c.fix}\n")
    except Exception as e: w(f"(failed: {e})\n")
    return scrub(out.getvalue())

def write_bundle(dest: Path | None = None, p: wine.Prefix | None = None) -> Path:
    """Write summary + logs to a .tar.gz the user can attach to a bug report."""
    from . import vendors
    paths.ensure_dirs()
    dest = Path(dest) if dest else Path.home() / f"{APP_NAME}-report-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    text = summary(p)
    def add(t, name, body: str):
        b = body.encode(); i = tarfile.TarInfo(name); i.size = len(b); i.mtime = int(time.time()); t.addfile(i, io.BytesIO(b))
    with tarfile.open(dest, "w:gz") as t:
        add(t, "report/summary.txt", text)
        for log in sorted(paths.LOGS.glob("*")) if paths.LOGS.is_dir() else []:     # our logs, scrubbed; tail only
            if not log.is_file(): continue
            try: add(t, f"report/logs/{log.name}", scrub(log.read_text(errors="replace"))[-400_000:])
            except OSError: continue
        if p is not None and p.exists:                                             # PowerShell calls; the vendors' own logs
            from . import psscripts
            for name in ("vstenv-powershell.log", "vstenv-powershell-unknown.log"):
                try: add(t, f"report/logs/{name}", psscripts.clean((p.user_dir / "AppData/Local" / name).read_text(errors="replace")[-400_000:]))
                except OSError: pass
            for v in vendors.all():
                for name, f in v.logs(p).items():
                    if f.is_file():
                        try: add(t, f"report/logs/{v.id}-{name}", scrub(f.read_text(errors="replace"))[-400_000:])
                        except OSError: pass
    return dest
