"""Tell others…: a short text about what works, for the person's own social media post.

The app only opens a site's own "new post" page in the browser, with the text filled
in. It signs in nowhere, posts nothing and counts nothing: the person reads the text,
changes it if they like, and presses Post on the site.
"""
from __future__ import annotations

from urllib.parse import quote

from . import checkin, compat

HOME = "https://github.com/dguedry/vstenv"
WORKS = "https://stagerig.org/works.html"   # what works for everyone (gui.WORKS_URL)
GOOD_STARS = 4           # this many stars count as "worth telling", even without a Works? answer
SITES = (("reddit", "Reddit"), ("bluesky", "Bluesky"), ("mastodon", "Mastodon"), ("x", "X"), ("facebook", "Facebook"))
NO_TEXT = ("facebook",)  # takes a link only: the text is copied, to paste there
LIMITS = (("X", 280), ("Bluesky", 300))


def worth_telling(fmt: str, name: str) -> bool:
    """This person said it works, or gave it good stars and did not say it is broken."""
    verdict = (compat.my_vote(fmt, name) or {}).get("verdict")
    return verdict == "works" or (verdict != "broken" and compat.my_rating(fmt, name) >= GOOD_STARS)


def text(name: str | None = None) -> str:
    """What the box starts with: about one plugin or program, or (None) about the app."""
    distro = checkin.distro_name()
    on = "my Linux computer" + (f" ({distro})" if distro != "Linux" else "")
    said = (f"{name} works on {on} with VST Environment." if name else
            f"I use Windows audio plugins on {on} with VST Environment.")
    return f"{said}\n\n{HOME}\nWhich plugins work: {WORKS}"


def url(site: str, message: str) -> str:
    """The site's own "new post" page with `message` in it."""
    message = message.strip(); q = lambda s: quote(s, safe="")
    if site == "reddit":                                # a title and a body; the person picks the community
        title, _, body = message.partition("\n")
        return f"https://www.reddit.com/submit?type=TEXT&title={q(title.strip()[:300])}&text={q(body.strip())}"
    if site == "bluesky": return f"https://bsky.app/intent/compose?text={q(message)}"
    if site == "mastodon": return f"https://share.joinmastodon.org/#text={q(message)}"     # asks which server
    if site == "x": return f"https://x.com/intent/post?text={q(message)}"
    if site == "facebook": return f"https://www.facebook.com/sharer/sharer.php?u={q(HOME)}"
    raise ValueError(site)


def too_long(message: str) -> str:
    """Which sites will not take a text this long, in words; '' when all do. X counts any link as 23."""
    n = len(message.strip()); saved = sum(len(link) - 23 for link in (HOME, WORKS) if link in message)
    over = [f"{site} takes {most}" for site, most in LIMITS
            if n - (saved if site == "X" else 0) > most]
    return f"{n} characters: {' and '.join(over)}." if over else ""
