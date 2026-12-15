"""What a person is told as a store app opens: close it when done.

A store app can stay open for hours, and the last of its work here (finishing its
installs, bridging what it left behind) is done when it closes. People left it open,
or closed this app first, and looked for the new plugin in the DAW in vain.
Shown every time until "Don't show this again" is ticked."""
from __future__ import annotations

from . import paths

HIDDEN = paths.CONFIG / "store-notice-hidden"
NO_PLUGINS = ("iLok License Manager",)            # in the store list, but it installs none


def is_store(prog) -> bool:
    """A vendor's manager, or a store app listed without a module."""
    from . import vendors
    v = vendors.for_program(prog)
    if v is not None and v.manager_name and v.is_manager_program(prog): return True
    return any(n.lower() in prog.name.lower() for n, _v, _u in vendors.STORES)


def wanted(name: str) -> bool:
    return not any(n.lower() in name.lower() for n in NO_PLUGINS) and not HIDDEN.exists()


def hide() -> None:
    try:
        HIDDEN.parent.mkdir(parents=True, exist_ok=True)
        HIDDEN.write_text("The note about closing a store app when done is not shown any more. Delete this file to see it again.\n")
    except OSError: pass


def heading(name: str) -> str: return f"Close {name} when you are done"


def body(name: str, from_menu: bool = False) -> str:
    first = f"Install what you need, then close {name}. Your new plugins are made ready for your DAW once it is closed."
    return first + (" Then rescan plugins in your DAW." if from_menu else
                    "\n\nKeep VST Environment open until it says it has finished, then rescan plugins in your DAW.")
