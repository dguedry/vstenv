#!/usr/bin/env python3
"""Where our Wine patches stand against upstream Wine: a Markdown report.

    scripts/upstream-check.py [--ref wine-11.23|master] [-o report.md]

vstenv pins a Wine release and carries patches for it (patches/wine/*-<version>.patch).
Upstream moves every two weeks. For each patch this fetches, from upstream's
GitLab, the files the patch changes at the newest release (or --ref) and tries
the patch on them:

  still needed     it applies: upstream has not changed this
  fixed upstream   it applies in reverse: upstream has the same change (a
                   backport, or the same fix) -- drop it at the next Wine move
  code moved       neither: upstream changed this code; look at it by hand
                   (upstream may have fixed the bug differently)
  staging only     a file it changes is not in upstream Wine (it rides on
                   Wine-Staging, e.g. DirectComposition)

and lists upstream's commits to those files since the pinned release, which is
where an upstream fix for one of our bugs shows up (6aba44f1 was found that
way, 2026-11-30). CI runs it weekly and keeps the report in a GitHub issue.
Read-only: it changes nothing here and sends nothing upstream.
"""
from __future__ import annotations

import argparse, json, re, subprocess, sys, tempfile, urllib.parse, urllib.request
from pathlib import Path

API = "https://gitlab.winehq.org/api/v4/projects/wine%2Fwine"
TOP = Path(__file__).resolve().parent.parent
PATCHES = TOP / "patches" / "wine"


def get(url: str, raw=False):
    req = urllib.request.Request(url, headers={"User-Agent": "vstenv-upstream-check"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return data if raw else json.loads(data)


def pinned_version() -> str:
    m = re.search(r'"name":\s*"wine-([\d.]+)-', (TOP / "vstenv" / "wine.py").read_text())
    if not m: sys.exit("cannot find the pinned Wine version in vstenv/wine.py")
    return m.group(1)


def latest_release() -> tuple[str, str]:
    tags = get(f"{API}/repository/tags?per_page=20")
    for t in tags:
        if re.fullmatch(r"wine-\d+\.\d+", t["name"]):
            return t["name"], t["commit"]["committed_date"]
    sys.exit("no wine-X.Y tag found upstream")


def tag_date(tag: str) -> str:
    return get(f"{API}/repository/tags/{urllib.parse.quote(tag, safe='')}")["commit"]["committed_date"]


def files_of(patch: Path) -> list[str]:
    return sorted({m.group(1) for m in re.finditer(r"^\+\+\+ b/(\S+)", patch.read_text(errors="replace"), re.M)})


def fetch(path: str, ref: str, dest: Path) -> bool:
    url = f"{API}/repository/files/{urllib.parse.quote(path, safe='')}/raw?ref={urllib.parse.quote(ref, safe='')}"
    try: data = get(url, raw=True)
    except urllib.error.HTTPError as e:
        if e.code == 404: return False
        raise
    dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(data)
    return True


def dry_run(tree: Path, patch: Path, reverse=False) -> bool:
    cmd = ["patch", "-p1", "--dry-run", "-s", "-f"] + (["-R"] if reverse else [])
    with open(patch, "rb") as f:
        return subprocess.run(cmd, cwd=tree, stdin=f, capture_output=True).returncode == 0


def apply(tree: Path, patch: Path):
    with open(patch, "rb") as f:
        subprocess.run(["patch", "-p1", "-s", "-f"], cwd=tree, stdin=f, capture_output=True, check=True)


def backport_of(patch: Path) -> str | None:
    """The upstream commit a backport patch carries (its "From <sha>" header)."""
    m = re.search(r"^From ([0-9a-f]{40}) ", patch.read_text(errors="replace"), re.M)
    return m.group(1) if m else None


def commit_in(sha: str, ref: str) -> bool:
    try: refs = get(f"{API}/repository/commits/{sha}/refs?type=all&per_page=100")
    except urllib.error.HTTPError: return False
    return any(r["name"] == ref for r in refs)


def commits_since(path: str, ref: str, since: str) -> list[dict]:
    q = f"ref_name={urllib.parse.quote(ref, safe='')}&path={urllib.parse.quote(path, safe='')}&since={urllib.parse.quote(since, safe='')}&per_page=50"
    return get(f"{API}/repository/commits?{q}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ref", help="upstream tag or branch to compare with (default: the newest release)")
    ap.add_argument("-o", "--output", help="write the report here (default: stdout)")
    a = ap.parse_args()

    pinned = pinned_version()
    ref, ref_date = (a.ref, "") if a.ref else latest_release()
    since = tag_date(f"wine-{pinned}")
    patches = sorted(PATCHES.glob(f"*-{pinned}.patch"))
    rows, notes = [], []
    # One tree, patches applied in their build order, so a patch that builds on an
    # earlier one of ours (dcomp-zz-* on dcomp-*) is tried on top of it, as the build does.
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp)
        fetched: dict[str, bool] = {}
        staging_dirs: set[str] = set()   # folders where a file exists only in Wine-Staging
        for patch in patches:
            files = files_of(patch)
            for f in files:
                if f not in fetched: fetched[f] = fetch(f, ref, tree / f)
            missing = [f for f in files if not fetched[f]]
            staging_dirs |= {str(Path(f).parent) for f in missing}
            sha = backport_of(patch)
            if sha and commit_in(sha, ref): status = "**fixed upstream** (backport of " + sha[:8] + ")"
            elif missing or any(str(Path(f).parent) in staging_dirs for f in files):
                status = "staging only"     # builds on Wine-Staging's code: check it by hand at the Wine move
            elif dry_run(tree, patch): status = "still needed"; apply(tree, patch)
            elif dry_run(tree, patch, reverse=True): status = "**fixed upstream**"
            else: status = "**code moved**"
            touched = {}
            for f in files:
                if f in missing: continue
                for c in commits_since(f, ref, since):
                    touched[c["short_id"]] = c["title"]
            name = patch.name[:-len(f"-{pinned}.patch")]
            rows.append((name, status, len(touched)))
            if touched and status != "staging only":
                notes.append((name, touched))

    out = [f"# Our Wine patches against upstream {ref}", "",
           f"vstenv pins Wine {pinned}; upstream's newest release is {ref}" + (f" ({ref_date[:10]})." if ref_date else "."),
           "", "| Patch | Status | Upstream commits to its files since " + pinned + " |", "|---|---|---|"]
    out += [f"| {n} | {s} | {c} |" for n, s, c in rows]
    kinds = [re.sub(r"\*|\s*\(.*", "", x) for _, x, _ in rows]
    out += ["", "Totals: " + ", ".join(f"{kinds.count(k)} {k}" for k in sorted(set(kinds))) + "."]
    if notes:
        out += ["", "## Upstream commits touching our patches' files", "",
                "Read these when a patch is \"code moved\": an upstream fix for the same bug shows up here."]
        for name, touched in notes:
            out += ["", f"<details><summary>{name} ({len(touched)})</summary>", ""]
            out += [f"- [{sid}](https://gitlab.winehq.org/wine/wine/-/commit/{sid}) {t}" for sid, t in list(touched.items())[:25]]
            out += ["", "</details>"]
    out += ["", "_Made by scripts/upstream-check.py. Read-only: nothing here is sent upstream "
            "(Wine accepts no LLM-written code; report bugs with evidence instead)._"]
    text = "\n".join(out) + "\n"
    if a.output: Path(a.output).write_text(text)
    else: sys.stdout.write(text)


if __name__ == "__main__":
    main()
