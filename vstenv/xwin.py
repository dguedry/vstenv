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


class _Attributes(ctypes.Structure):          # XWindowAttributes
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
                ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p), ("root", Window),
                ("c_class", ctypes.c_int), ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
                ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong),
                ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong), ("map_installed", ctypes.c_int),
                ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long),
                ("do_not_propagate_mask", ctypes.c_long), ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p)]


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
        lib.XQueryTree.argtypes = [ctypes.c_void_p, Window, ctypes.POINTER(Window), ctypes.POINTER(Window),
                                   ctypes.POINTER(ctypes.POINTER(Window)), ctypes.POINTER(ctypes.c_uint)]
        lib.XGetWindowAttributes.argtypes = [ctypes.c_void_p, Window, ctypes.POINTER(_Attributes)]
        lib.XTranslateCoordinates.argtypes = [ctypes.c_void_p, Window, Window, ctypes.c_int, ctypes.c_int,
                                              ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(Window)]
        lib.XGetAtomName.restype = ctypes.c_void_p; lib.XGetAtomName.argtypes = [ctypes.c_void_p, Atom]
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
    def text(self, win: int, prop: str) -> str | None:
        """An 8-bit text property (UTF8_STRING or STRING); None when absent. NULs separate WM_CLASS's two parts."""
        t, f, n, after, data = Atom(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p()
        rc = self.lib.XGetWindowProperty(self.d, win, self.atom(prop), 0, 1024, 0, 0, ctypes.byref(t), ctypes.byref(f),
                                         ctypes.byref(n), ctypes.byref(after), ctypes.byref(data))
        try:
            if rc != 0 or not data.value or f.value != 8: return None
            return ctypes.string_at(data, n.value).decode("utf-8", "replace")
        finally:
            if data.value: self.lib.XFree(data)
    def atom_name(self, atom: int) -> str:
        p = self.lib.XGetAtomName(self.d, atom)
        if not p: return ""
        try: return ctypes.string_at(p).decode("latin1")
        finally: self.lib.XFree(p)
    def children(self, win: int) -> list[int]:
        root, parent, kids, n = Window(), Window(), ctypes.POINTER(Window)(), ctypes.c_uint()
        if not self.lib.XQueryTree(self.d, win, ctypes.byref(root), ctypes.byref(parent), ctypes.byref(kids), ctypes.byref(n)): return []
        try: return [kids[i] for i in range(n.value)]
        finally:
            if kids: self.lib.XFree(kids)
    def describe(self, win: int) -> dict | None:
        """What describe_windows() gives for one window; None when it is gone."""
        a = _Attributes()
        if not self.lib.XGetWindowAttributes(self.d, win, ctypes.byref(a)): return None
        x, y, child = ctypes.c_int(), ctypes.c_int(), Window()
        root = self.lib.XDefaultRootWindow(self.d)
        if not self.lib.XTranslateCoordinates(self.d, win, root, 0, 0, ctypes.byref(x), ctypes.byref(y), ctypes.byref(child)):
            x.value, y.value = a.x, a.y
        state = [self.atom_name(s).removeprefix("_NET_WM_STATE_").lower() for s in (self.cardinals(win, "_NET_WM_STATE") or [])]
        kind = [self.atom_name(s).removeprefix("_NET_WM_WINDOW_TYPE_").lower() for s in (self.cardinals(win, "_NET_WM_WINDOW_TYPE") or [])]
        title = self.text(win, "_NET_WM_NAME")
        if title is None: title = self.text(win, "WM_NAME")
        cls = (self.text(win, "WM_CLASS") or "").split("\0")
        pid = self.cardinals(win, "_NET_WM_PID")
        return {"id": win, "pid": pid[0] if pid else 0, "title": title or "", "class": cls[1] if len(cls) > 1 else cls[0],
                "x": x.value, "y": y.value, "width": a.width, "height": a.height,
                "mapped": a.map_state == 2, "override_redirect": bool(a.override_redirect), "state": state, "type": kind}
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


def describe_windows(pids) -> list[dict] | None:
    """Every top-level window these processes own, the ones the window manager lists and its
    own (menus, tooltips, splash screens it never manages), shown or not: {"id", "pid", "title",
    "class", "x", "y", "width", "height", "mapped", "override_redirect", "state" (hidden, above...),
    "type" (dialog, normal...)}. None when the display cannot be read."""
    pids = set(pids)
    with _Display() as x:
        if x is None: return None
        root = x.lib.XDefaultRootWindow(x.d)
        ids = list(x.cardinals(root, "_NET_CLIENT_LIST") or [])
        ids += [w for w in x.children(root) if w not in ids]
        out = []
        for w in ids[:4000]:
            pid = x.cardinals(w, "_NET_WM_PID")
            if not pid or pid[0] not in pids: continue
            d = x.describe(w)
            if d is not None: out.append(d)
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


def screen_areas() -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]] | None:
    """(the whole screen, the part the panels leave free) as (x, y, width, height);
    the free part is the whole screen when the window manager does not say. None
    when the display cannot be read."""
    with _Display() as x:
        if x is None: return None
        root = x.lib.XDefaultRootWindow(x.d)
        a = _Attributes()
        if not x.lib.XGetWindowAttributes(x.d, root, ctypes.byref(a)): return None
        whole = (0, 0, a.width, a.height)
        wa = x.cardinals(root, "_NET_WORKAREA") or []
        free = tuple(int(v) for v in wa[:4]) if len(wa) >= 4 and wa[2] and wa[3] else whole
        return whole, free


def move(win: int, left: int, top: int) -> bool:
    """Ask the window manager to move a window, keeping its size (_NET_MOVERESIZE_WINDOW).
    Wine follows such a move even while the window is disabled by a dialog, which it does
    not do for a maximize request."""
    with _Display() as x:
        return bool(x and x.message(win, "_NET_MOVERESIZE_WINDOW", (1 << 8) | (1 << 9) | (2 << 12), left, top, 0, 0))
