"""The release files a setup downloads, with the fingerprints they must match.

The Wine fixes (patched DLLs, a wineserver) and yabridge are built by CI and
attached to the app's GitHub release. They run on the person's computer, so a
file that was swapped on the release must not be installed. CI publishes each
file's sha256 on the project's page (scripts/checksums.py, checksums.json): a
second place, which someone able to replace a release file cannot change.

The newest listed release that has the wanted file is the one used. That also
means a release is only ever taken once its files are attached and listed.
When the list cannot be read (offline, or before the first list was published)
there is nothing to check against; the callers fall back to the release itself.
"""
from __future__ import annotations

import json, re, time

URL = "https://dguedry.github.io/vstenv/checksums.json"
REPO = "dguedry/vstenv"
_SHA = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")          # a plain file name: never a path
_TAG = re.compile(r"^v[0-9]+(\.[0-9]+)*$")
_cache: tuple[float, list] | None = None


def listing(timeout: float = 10, max_age: float = 600) -> list[dict]:
    """[{"tag", "files": {name: sha256}}, ...] newest first; [] when it cannot be read."""
    global _cache
    if _cache and time.monotonic() - _cache[0] < max_age: return _cache[1]
    from .download import text
    try: raw = json.loads(text(f"{URL}?t={int(time.time())}", timeout=timeout))
    except Exception: return []
    out = []
    for r in (raw.get("releases") if isinstance(raw, dict) else None) or []:
        if not isinstance(r, dict) or not isinstance(r.get("tag"), str) or not _TAG.match(r["tag"]): continue
        files = {n: h for n, h in (r.get("files") or {}).items()
                 if isinstance(n, str) and isinstance(h, str) and _NAME.match(n) and _SHA.match(h)} if isinstance(r.get("files"), dict) else {}
        if files: out.append({"tag": r["tag"], "files": files})
    out.sort(key=lambda r: tuple(int(x) for x in re.findall(r"\d+", r["tag"])), reverse=True)
    _cache = (time.monotonic(), out)
    return out


def find(name: str | None = None, pattern: "re.Pattern | None" = None, releases: list[dict] | None = None) -> dict | None:
    """The newest published file with this exact name (or matching this pattern):
    {"name", "tag", "sha256", "browser_download_url"}; None when none is listed."""
    for r in (listing() if releases is None else releases):
        for n, h in r["files"].items():
            if (name is not None and n == name) or (pattern is not None and pattern.match(n)):
                return {"name": n, "tag": r["tag"], "sha256": h,
                        "browser_download_url": f"https://github.com/{REPO}/releases/download/{r['tag']}/{n}"}
    return None
