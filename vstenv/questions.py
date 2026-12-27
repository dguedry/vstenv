"""Questions about something this computer reported, asked by the people who work
on VST Environment and answered here, without anybody's address.

A report ("does not work", or the log of what crashed) often needs one more
fact, and hardly anybody leaves an email address. So the question goes to the
report instead: the library keeps it for the computer that sent the report (it
knows it only by a keyed hash of checkin.py's random number), this app asks for
it, shows it, and sends back what the person types.

The library is asked only when something was reported from here (relevant), at
most every FETCH_HOURS, while the update check is on; Health → "Ask me about
problems I reported" turns it off. An answer goes only when the person presses
Send, with the user name, folders, email addresses and serial numbers taken out
(report.scrub) as from a log. A question with a `fix` was asked by the library itself:
a version that should fix what was reported is here, does it work now? Yes or no is
an answer to it, and the report is changed to match. "No thanks" is an answer too: that question does
not come back. "Later" keeps it, and it is not shown again for LATER_HOURS.
"""
from __future__ import annotations

import json
import re
import time

from . import __version__, checkin, compat, paths

OFF = paths.CONFIG / "questions-off"          # present: never asks the library, never shows one
STATE = paths.DATA / "questions.json"         # {"at": last fetch, "waiting": [{id, format, name, question, at}], "later": {id: epoch}}
FETCH_HOURS = 3
LATER_HOURS = 24
ANSWER_MAX = 1000
_ID = re.compile(r"^[0-9a-f]{20}$")


def enabled() -> bool: return checkin.enabled() and not OFF.exists()


def set_enabled(on: bool):
    if on: OFF.unlink(missing_ok=True); return
    OFF.parent.mkdir(parents=True, exist_ok=True)
    OFF.write_text("No questions about reported problems (Health > Ask me about problems I reported).\n")


def relevant() -> bool:
    """Something was reported from here: an answer "does not work", or a log that was sent."""
    if any(isinstance(v, dict) and v.get("verdict") == "broken" for v in compat._votes().values()): return True
    return bool(compat._read_json(compat.LOGS_SENT))


def _state() -> dict:
    try: s = json.loads(STATE.read_text())
    except (OSError, ValueError): s = {}
    return s if isinstance(s, dict) else {}


def _save(s: dict):
    try: STATE.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(STATE, json.dumps(s), mode=0o600)
    except OSError: pass


def _plain(q) -> dict | None:
    """A question as the library sent it, or None when it is not one: shown as text, never as markup."""
    if not isinstance(q, dict) or not _ID.match(str(q.get("id", ""))): return None
    text = "".join(c for c in str(q.get("question", "")) if c == "\n" or c.isprintable()).strip()[:500]
    name = "".join(c for c in str(q.get("name", "")) if c.isprintable()).strip()[:80]
    if not text or not name: return None
    return {"id": q["id"], "format": str(q.get("format", ""))[:8], "name": name, "question": text, "at": str(q.get("at", ""))[:30],
            **({"fix": q["fix"]} if re.fullmatch(r"[0-9][0-9.]{0,19}", str(q.get("fix") or "")) else {})}


def fetch(force: bool = False, timeout: float = 15) -> list[dict]:
    """Ask the library what is waiting, when it is time to. Quiet on any failure. Returns waiting()."""
    if not enabled() or not relevant(): return []
    s = _state()
    try: last = float(s.get("at", 0))
    except (TypeError, ValueError): last = 0.0
    if not force and 0 <= time.time() - last < FETCH_HOURS * 3600: return waiting()
    install = checkin._state().get("id", "")
    if not install: return []                            # not counted yet: the library would refuse it
    from . import library
    try: r = library.request("POST", "/questions", {"id": install, "v": __version__}, auth=False, timeout=timeout)
    except Exception: return waiting()
    got = r.get("questions") if isinstance(r, dict) else None
    qs = [q for q in map(_plain, got if isinstance(got, list) else []) if q][:10]
    s = _state(); ids = {q["id"] for q in qs}
    _save({"at": time.time(), "waiting": qs, "later": {k: v for k, v in (s.get("later") or {}).items() if k in ids}})
    return waiting()


def waiting(now: float | None = None) -> list[dict]:
    """The questions to show now: those put off with "Later" stay out for a day."""
    if not enabled(): return []
    s = _state(); now = now or time.time()
    later = s.get("later") if isinstance(s.get("later"), dict) else {}
    qs = [q for q in map(_plain, s.get("waiting") if isinstance(s.get("waiting"), list) else []) if q]
    def put_off(q):
        t = later.get(q["id"])
        return isinstance(t, (int, float)) and 0 <= now - t < LATER_HOURS * 3600
    return [q for q in qs if not put_off(q)]


def later(qid: str):
    s = _state(); d = s.get("later") if isinstance(s.get("later"), dict) else {}
    d[qid] = time.time(); s["later"] = d; _save(s)


def _done(qid: str):
    s = _state(); s["waiting"] = [q for q in s.get("waiting") or [] if isinstance(q, dict) and q.get("id") != qid]; _save(s)


def cleaned(text: str) -> str:
    """What would be sent of an answer: the personal things out, as from a log."""
    from . import report
    return report.scrub(text.strip())[:ANSWER_MAX]


def answer(qid: str, text: str = "", declined: bool = False, timeout: float = 20, works: bool | None = None, log: str = ""):
    """Send the answer, or "no thanks"; `works` answers a question about a fix, with the new `log` when it does not. Raises RuntimeError with a sentence for the person when it cannot be sent."""
    text = "" if declined else cleaned(text)
    if declined: works = None
    if not declined and not text and works is None: raise RuntimeError("Type an answer first")
    install = checkin._state().get("id", "")
    if not install or not checkin.enabled(): raise RuntimeError("Turn on Health → Check for updates first: answers are tied to it")
    from . import library
    body = {"id": install, "v": __version__, **({"declined": True} if declined else {"answer": text})}
    if works is not None:
        body.update(works=works, distro=checkin.distro())
        if not works and log: body["log"] = log[-compat.LOG_LIMIT:]
    about = next((q for q in waiting() if q["id"] == qid), None)
    try: library.request("POST", f"/questions/{qid}", body, auth=False, timeout=timeout)
    except Exception as e:
        if getattr(e, "status", 0) == 404:               # taken back, or answered already: nothing to try again
            _done(qid)
            if declined: return
            raise RuntimeError("That question is not needed any more. Thank you all the same") from None
        raise RuntimeError(str(e)) from None
    _done(qid)
    if works is not None and about: compat.remember_vote(about["format"], about["name"], "works" if works else "broken")
