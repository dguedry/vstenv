"""The window list and two window-manager requests, straight from the X server.

launchwait and wedge used to run `wmctrl` on the host. Many distributions do not
install it (a fresh Ubuntu, Fedora...), and without it every launch read as
"cannot tell": store apps were never counted as opening (no Works? button),
maximized windows were not resynced, an already-running program was not
raised, and the wedge detector was blind. This reads the same EWMH properties
wmctrl reads (_NET_CLIENT_LIST, _NET_WM_PID) through libX11 with ctypes, so it
works wherever the app can open the display (the Flatpak has --socket=x11).

Each call opens its own display connection and closes it, so callers on
different threads never share one. X errors (a window destroyed between the
list and the property read) are ignored, not fatal.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os

_lib = None
_handler = None          # the error handler must outlive every call
_failed = False

Window = Atom = ctypes.c_ulong


class _ClientMessage(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", Window), ("message_type", Atom),
                ("format", ctypes.c_int), ("data", ctypes.c_long * 5)]


class _Event(ctypes.Union):                     # XEvent is 24 longs
    _fields_ = [("xclient", _ClientMessage), ("pad", ctypes.c_long * 24)]


def _x11():
    """libX11, set up once; None when it or a display is not available."""
    global _lib, _handler, _failed
    if _lib is not None or _failed: return _lib
    try:
        name = ctypes.util.find_library("X11") or "libX11.so.6"
        lib = ctypes.CDLL(name)
        lib.XOpenDisplay.restype = ctypes.c_void_p; lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XDefaultRootWindow.restype = Window; lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XInternAtom.restype = Atom; lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XGetWindowProperty.argtypes = [ctypes.c_void_p, Window, Atom, ctypes.c_long, ctypes.c_long, ctypes.c_int, Atom,
                                           ctypes.POINTER(Atom), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
                                           ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]
        lib.XFree.argtypes = [ctypes.c_void_p]
        lib.XSendEvent.argtypes = [ctypes.c_void_p, Window, ctypes.c_int, ctypes.c_long, ctypes.POINTER(_Event)]
        lib.XFlush.argtypes = [ctypes.c_void_p]
        handler_t = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        _handler = handler_t(lambda d, e: 0)
        lib.XSetErrorHandler.argtypes = [handler_t]; lib.XSetErrorHandler(_handler)
        _lib = lib
    except (OSError, AttributeError):
        _failed = True
    return _lib


class _Display:
    def __init__(self):
        self.lib = _x11(); self.d = None
        if self.lib is not None and os.environ.get("DISPLAY"):
            self.d = self.lib.XOpenDisplay(None)
    def __enter__(self): return self if self.d else None
    def __exit__(self, *exc):
        if self.d: self.lib.XCloseDisplay(self.d)
    def atom(self, name: str) -> int: return self.lib.XInternAtom(self.d, name.encode(), 0)
    def cardinals(self, win: int, prop: str) -> list[int] | None:
        """A 32-bit list property (WINDOW or CARDINAL); None when absent."""
        t, f, n, after, data = Atom(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        rc = self.lib.XGetWindowProperty(self.d, win, self.atom(prop), 0, 65536, 0, 0, ctypes.byref(t), ctypes.byref(f),
                                         ctypes.byref(n), ctypes.byref(after), ctypes.byref(data))
        try:
            if rc != 0 or not data.value or f.value != 32: return None
            return list(ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[:n.value])   # format 32 comes as C longs
        finally:
            if data.value: self.lib.XFree(data)
    def message(self, win: int, kind: str, *values: int) -> bool:
        """An EWMH client message to the root window, as wmctrl sends it."""
        ev = _Event(); c = ev.xclient
        c.type = 33; c.send_event = 1; c.display = self.d; c.window = win; c.message_type = self.atom(kind); c.format = 32
        for i, v in enumerate(values[:5]): c.data[i] = v
        mask = (1 << 19) | (1 << 20)                # SubstructureNotify | SubstructureRedirect
        ok = self.lib.XSendEvent(self.d, self.lib.XDefaultRootWindow(self.d), 0, mask, ctypes.byref(ev)) != 0
        self.lib.XFlush(self.d)
        return ok


def windows() -> list[tuple[int, int]] | None:
    """(window id, pid) of every window the window manager lists (pid 0 when the
    window does not say); None when the display or its list cannot be read."""
    with _Display() as x:
        if x is None: return None
        ids = x.cardinals(x.lib.XDefaultRootWindow(x.d), "_NET_CLIENT_LIST")
        if ids is None: return None
        out = []
        for w in ids:
            pid = x.cardinals(w, "_NET_WM_PID")
            out.append((w, pid[0] if pid else 0))
        return out


def activate(win: int) -> bool:
    """Ask the window manager to raise and focus a window (wmctrl -i -a)."""
    with _Display() as x:
        return bool(x and x.message(win, "_NET_ACTIVE_WINDOW", 2, 0, 0))


def set_maximized(win: int, on: bool) -> bool:
    """Add or remove both maximized states (wmctrl -i -r W -b add|remove,maximized_vert,maximized_horz)."""
    with _Display() as x:
        return bool(x and x.message(win, "_NET_WM_STATE", 1 if on else 0, x.atom("_NET_WM_STATE_MAXIMIZED_VERT"),
                                    x.atom("_NET_WM_STATE_MAXIMIZED_HORZ"), 2))


def maximized(win: int) -> bool | None:
    """Whether the window manager has the window maximized (either way); None when it cannot be read."""
    with _Display() as x:
        if x is None: return None
        state = x.cardinals(win, "_NET_WM_STATE") or []
        return bool({x.atom("_NET_WM_STATE_MAXIMIZED_VERT"), x.atom("_NET_WM_STATE_MAXIMIZED_HORZ")} & set(state))
