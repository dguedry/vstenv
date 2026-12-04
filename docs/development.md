# Developing vstenv

```sh
python3 -m unittest discover -s tests -t .
flatpak/build.sh                     # build and install the Flatpak from the working tree
```

Pushing to `main` auto-tags the next patch release and publishes the bundle; the
push's last commit subject becomes the release note. `scripts/release.sh`
cuts a release with a chosen version and note.

**Recipes.** A user's *Share this recipe…* goes straight to the community
library (`vstenv/library.py`; the service and its API are in stagerig.org's
`library/`), where it is published at once: nothing to review before it
reaches people. What keeps the table honest is the players' *It helped* /
*It did not help* on each recipe, and the library's rule that a recipe with
more failures than successes leaves the table. Moderation is the library
admin's: a reported or nonsensical recipe is hidden (`PATCH
/v1/recipes/<id> {"hidden": true}` with an admin session) and a sharer can
be banned, as for sounds. The table shipped in `vstenv/recipes.json` is the
base layer under the fetched one; `scripts/merge-recipe.py` still merges a
recipe block into it by hand, for a recipe worth shipping with the app.
Against a library running locally (`wrangler dev` in
stagerig.org/library/worker, with `DEV_FAKE_GOOGLE=1`):
`VSTENV_LIBRARY_URL=http://127.0.0.1:8787/v1 VSTENV_LIBRARY_FAKE_UID=me vstenv recipe share ...`.
The email sign-in against the same local library, started with
`wrangler dev --var DEV_FAKE_MAIL:1` (no mail is sent; the code comes back and is filled in):
`VSTENV_LIBRARY_URL=http://127.0.0.1:8787/v1 vstenv recipe signin --email you@example.org`.

An install report (*Share this fix…* after a remedy worked, *Share this
failure…* after one did not) also carries **The file** (size, installer
technology, the maker, product and description from its version resource, the
file version, and the first 16 hex digits of its SHA-256) and **Attempts so
far** (each run of that file from `logs/installs.jsonl`: the remedy, the exit
code, and what the app made of a failure). Read those before approving: a file
name alone says nothing, and "install it as a program" copies the file without
running it, so it reports success for anything. The report says so, and asks
whether the program actually runs.

## Layout

- `vstenv/`: the app (CLI in `cli.py`, window in `gui.py`, setup in `setup.py`).
- `vstenv/vendors/`: one module per vendor. `vstenv/vendors/__init__.py`
  defines the interface (see [How it works](how-it-works.md#how-it-works)).
- `vstenv/installers/`: installer engines shared by vendors (InstallAware).
- `patches/wine/`: the Wine patches the app ships, with
  [their own README](../patches/wine/README.md); `scripts/build-wine-fixes.sh`
  builds them, `scripts/build-yabridge.sh` builds yabridge against the pinned Wine.
  `scripts/install-from-source.sh` builds the Wine fixes from this checkout and
  installs them into the app's Wine runtime in one go (`--dry-run` checks the
  tools and prints the steps; `--version`, `--work DIR`, `--keep-work`, `--force`):
  `scripts/install-from-source.sh`. Restart running Windows programs afterwards.
- `flatpak/`: the Flatpak manifests and `build.sh`.
- `tests/`: unit tests.

## Running from source

See [the command line](command-line.md#running-from-source).
