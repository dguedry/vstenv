#!/usr/bin/env python3
"""Write the release-file fingerprints the app checks its downloads against.

    checksums.py <the list published so far> <folder of this build's files> <output>

Output: {"releases": [{"tag": "v0.1.230", "files": {"<file name>": "<sha256>"}}, ...]},
newest first, this build's entry added to (or replacing its own in) the published list.
The app (vstenv/published.py) takes the newest release that has the file it wants.
"""
import hashlib, json, pathlib, re, sys

KEEP = 30

def version() -> str:
    return re.search(r'__version__\s*=\s*"([^"]+)"', pathlib.Path("vstenv/__init__.py").read_text()).group(1)

def vkey(tag: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", tag))

def main(old: str, folder: str, out: str):
    try: releases = json.loads(pathlib.Path(old).read_text()).get("releases", [])
    except (OSError, ValueError, AttributeError): releases = []
    releases = [r for r in releases if isinstance(r, dict) and isinstance(r.get("tag"), str) and isinstance(r.get("files"), dict)]
    files = {}
    for f in sorted(pathlib.Path(folder).rglob("*")):
        if f.is_file() and re.search(r"\.tar\.(gz|xz)$", f.name):
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""): h.update(block)
            files[f.name] = h.hexdigest()
    if not files: sys.exit(f"no release files in {folder}")
    tag = "v" + version()
    releases = [r for r in releases if r["tag"] != tag] + [{"tag": tag, "files": files}]
    releases.sort(key=lambda r: vkey(r["tag"]), reverse=True)
    pathlib.Path(out).write_text(json.dumps({"releases": releases[:KEEP]}, indent=1) + "\n")
    print(f"{tag}: " + ", ".join(f"{n} {h[:12]}" for n, h in files.items()))

if __name__ == "__main__": main(*sys.argv[1:4])
