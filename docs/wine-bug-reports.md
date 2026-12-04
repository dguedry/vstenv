# Wine bug reports (drafts)

Seven Wine bugs that vstenv works around with its own patches (`patches/wine/`),
written up for the Wine project's Bugzilla (https://bugs.winehq.org). The first five were
checked against Wine master on 2026-11-30 (after wine-11.23); the bug is still
there in all five. Reports 6 and 7 were added 2026-12-02: 6 still fails with Wine 11.23; 7 was measured on 11.17 only (check master before filing).

**These reports carry evidence and a suggested direction in words, never code.**
The Wine project accepts no LLM-written code, and vstenv's patches were written
with an AI assistant, so neither the patches nor code from them may be offered,
quoted or linked. A Wine developer writes the fix.

How to file each one:
1. Search Bugzilla first for the summary's key words; if a matching bug exists,
   add the evidence there as a comment instead of filing a new one.
2. File under product **Wine**, the component given, version **11.17** (and say
   it is still in master, as the text does).
3. Paste the description. Attach logs only from your own runs.

---

## 1. advapi32: CredWrite drops credential attributes, CredRead returns none

- **Component:** advapi32
- **Summary:** advapi32: CredWriteW does not store Attributes; CredReadW/CredEnumerateW return AttributeCount 0

**Description**

`CredWriteW` stores a credential but drops its `Attributes` array, and
`CredReadW` / `CredEnumerateW` always return `AttributeCount = 0` and
`Attributes = NULL`. In master, `dlls/advapi32/cred.c` has
`/* FIXME: Attributes */` on the read path and logs
`FIXME("custom attributes not supported")` on the write path.

On Windows, attributes written with `CredWriteW` (up to
`CRED_MAX_ATTRIBUTES` = 64, each with a keyword, flags and a value of up to
`CRED_MAX_VALUE_SIZE` = 256 bytes) are returned by `CredReadW` and
`CredEnumerateW`.

**Affected program:** Steinberg's License Engine (Activation Manager, used by
Cubase, Dorico, HALion) stores its sign-in refresh token as a generic
credential with one attribute that marks the token format. Reading it back
without the attribute, the engine treats the token as an old format, logs
"Format refresh token detecting -- resetting", deletes it and signs the user
out at every start. After that, every Steinberg product start pops the
Activation Manager up asking for a sign-in.

**Steps to reproduce**
1. Write a `CRED_TYPE_GENERIC` credential with `CredWriteW` and one attribute
   (any keyword, a few bytes of value).
2. Read it back with `CredReadW`.
3. Windows: `AttributeCount` is 1 and the attribute round-trips. Wine:
   `AttributeCount` is 0.

**Suggested direction (in words):** store each attribute with the credential
(keyword, flags and value, for example as one value per attribute next to the
credential's existing values) and rebuild the `Attributes` array when reading
and enumerating, inside the single allocation the caller frees with
`CredFree`. The existing advapi32 credential tests write credentials with
`AttributeCount = 0` only; a write/read round trip with one or two attributes
would cover it and can be checked on Windows by TestBot.

---

## 2. sensapi: IsNetworkAlive returns TRUE without clearing the last error

- **Component:** sensapi (or -unknown if Bugzilla has no sensapi component)
- **Summary:** sensapi: IsNetworkAlive leaves a stale last error on success

**Description**

Microsoft's documentation for `IsNetworkAlive` tells callers to check
`GetLastError()` after the call: when the function returns TRUE, a last error
of 0 means a network is connected. Wine's `IsNetworkAlive` (master,
`dlls/sensapi/sensapi.c`) returns TRUE and sets `NETWORK_ALIVE_LAN`, but does
not touch the last error, so any error left by an earlier call is still there.

**Affected program:** KORG Software Pass opens on "No Internet Connection"
while the network works. It calls `IsNetworkAlive`, then `GetLastError`, and
counts itself online only when the result is TRUE and the last error is 0. In
Wine the last error is never 0 at that point, so it never makes a request.

**Steps to reproduce**
1. `SetLastError(ERROR_FILE_NOT_FOUND)` (or any nonzero value).
2. `IsNetworkAlive(&flags)` returns TRUE.
3. Windows: `GetLastError()` is 0 with a network up. Wine: it is still
   `ERROR_FILE_NOT_FOUND`.

**Suggested direction (in words):** set the last error to `ERROR_SUCCESS`
when returning TRUE. A sensapi test that sets a nonzero last error, calls
`IsNetworkAlive` and checks `GetLastError() == 0` whenever it returns TRUE
would show the Windows behaviour on TestBot.

---

## 3. hidparse: descriptors with more than 256 usages in one main item are rejected

- **Component:** hid
- **Summary:** hidparse.sys: report descriptor with 264 usages in one main item fails ("HID parser usages stack overflow")

**Description**

Native Instruments' Komplete Kontrol S-series MK1 keyboards (S88: USB
17cc:1410, interface 2) expose their buttons, knobs and light guide as one
vendor-defined HID interface (usage page 0xff01). The 1831-byte report
descriptor declares 264 usages in a single Output main item (the light guide:
88 keys x 3 colours). Wine's HID parser refuses it, winebus never creates the
HID device, and Komplete Kontrol finds no keyboard. Windows accepts the device
(input report 49 bytes, output 265, feature 33).

In master, `dlls/hidparse.sys/main.c` keeps the local usages of an item in a
fixed array of 256 and fails with `HID parser usages stack overflow!` beyond
that. On Wine 11.17 the value-caps array also failed to grow for an item that
large (`HID parser values overflow!`); either error ends in
`Failed to get device ... report descriptor, status 0xc0110008`.

**Steps to reproduce:** with an S88 MK1 (or any device whose descriptor has a
main item with more than 256 usages) connected, `WINEDEBUG=+hid` shows the
errors above and no HID device appears for the interface. The descriptor can
be captured with `usbhid-dump` and replayed through a test without the
hardware.

**Suggested direction (in words):** make the per-item usage list grow (or
raise its limit well above 256; the descriptor here needs 264), and grow the
value-caps array by at least the number of usages a single item adds, rather
than by a fixed step. A hidparse/hid test that parses a synthetic descriptor
with ~300 usages in one item would cover it; Windows' own limit could be
probed the same way on TestBot.

---

## 4. d2d1: D2D1_PRIMITIVE_BLEND_COPY is ignored, every draw blends

- **Component:** d2d
- **Summary:** d2d1: SetPrimitiveBlend(D2D1_PRIMITIVE_BLEND_COPY) has no effect on drawing

**Description**

`ID2D1DeviceContext::SetPrimitiveBlend(D2D1_PRIMITIVE_BLEND_COPY)` is
stored (master, `dlls/d2d1/device.c`: `drawing_state.primitiveBlend`, and it
is recorded into command lists) but the drawing paths never read it: every
draw source-over blends. With COPY, Windows replaces the destination pixels
with the source, alpha included.

**Affected programs:** JUCE 8 plugins and apps. JUCE 8 clears a cached
component image by filling it with transparent colour in COPY mode. Blending a
transparent fill changes nothing, so each repaint lands on top of the previous
one: in Minimal Audio's Squash and Morph EQ a changing value turns into a white
smear, and drop shadows darken into black patches. Probably related to bug
57833 ("JUCE 8 incompatibility").

**Steps to reproduce**
1. Create a device context on a premultiplied-alpha bitmap target, clear it
   to opaque white.
2. `SetPrimitiveBlend(D2D1_PRIMITIVE_BLEND_COPY)`, fill a rectangle with a
   solid brush of colour (0,0,0,0).
3. Read the pixels back. Windows: transparent (0,0,0,0) inside the rectangle.
   Wine: still white.

**Suggested direction (in words):** when the primitive blend is COPY, draw
with blending disabled (the source written as is) for brush and geometry
draws, as Windows does. The d2d1 tests already draw and read back pixels; a
case with COPY and a transparent brush on an opaque target would show it.

---

## 5. winex11: the click that activates a background window is lost

- **Component:** winex11.drv
- **Summary:** winex11: first click on an inactive window does nothing when XI2 raw button events are selected after FocusIn

**Description**

Since 6aba44f1 ("winex11: Don't ignore some focus events wrt. XI2 raw mouse
events", bug 60290), the root window's XInput2 raw button selection follows
the focus correctly: on when a Wine window gets the X focus, off when it
loses it. While it is on, `X11DRV_ButtonPress` / `X11DRV_ButtonRelease` return
early (`root_window_users` is nonzero) and the raw events are the clicks.

The click that activates an inactive Wine window falls between the two:
- it is pressed while the raw selection is off, so no raw press arrives;
- the window manager delivers the core ButtonPress only after it has moved
  the focus (Cinnamon/Muffin here, with click-to-focus), and by then FocusIn
  has turned the raw selection back on, so the core handler skips it too.

Only the release arrives (as a raw event), so the press is lost: the window
comes to the front but the button under the pointer does nothing.

**Seen with:** Cubase 16 (any Wine window behaves the same) on Wine 11.17 with
6aba44f1 applied; the code path is the same in master. Linux Mint 22.3,
Cinnamon (Muffin), X11.

**Log (`WINEDEBUG=+event,+cursor`), one click on the inactive window:**
```
FocusIn for hwnd/window ...  detail NotifyNonlinear, mode NotifyNormal
x11drv_xinput2_enable Incrementing root_window_users to 1
call_event_handler ... ButtonPress for hwnd/window ...      <- skipped: root_window_users is 1
X11DRV_RawButtonEvent raw button 0 (raw: 1) up              <- only the release is delivered
call_event_handler ... ButtonRelease for hwnd/window ...
```

**Steps to reproduce**
1. Open any Wine program, then click into a native window so the Wine window
   loses focus.
2. Click once on a button in the Wine window.
3. Windows: the window activates and the button responds. Wine: the window
   activates, the button does not respond; a second click works.

**Suggested direction (in words):** have the core handlers step aside only
for a click whose raw twin was actually delivered (the raw and core events of
one click carry the same server time), and have the raw handler skip an event
whose core twin was already handled, so each click is delivered exactly once
whichever arrives first. Alternatively, keep the raw selection on long enough
to cover the press that causes the focus change. Probably related to the older
bug 49229 (first click only activates the window, since 5.0-rc3).

---

## 6. winex11: caption-less WS_POPUP|WS_SYSMENU tool windows are managed; the WM's ConfigureNotify moves them

- **Component:** winex11.drv
- **Summary:** winex11: a WS_POPUP|WS_SYSMENU tool window without caption or frame is handed to the window manager; a ConfigureNotify then moves it to (0,0) and JUCE popup menus close at once

**Description**

`is_window_managed()` returns TRUE for any `WS_POPUP` with `WS_SYSMENU` ("popup
with sysmenu == caption are managed"). JUCE creates its popup menus and their
drop-shadow windows as `WS_POPUP|WS_SYSMENU` with `WS_EX_TOOLWINDOW` (the shadows
also `WS_EX_LAYERED|WS_EX_TRANSPARENT`), shown with `SW_SHOWNA`. As managed
windows they go through the window manager. On a compositing desktop (seen on
Cinnamon/Muffin and reported on KDE), when a shadow window's X window is
recreated, the window manager's first `ConfigureNotify` reports it at (0,0) with
a serial newer than Wine's own move request; `window_update_client_config` then
syncs the Win32 window to (0,0) with `SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE`.
JUCE watches `WM_WINDOWPOSCHANGING` on its windows with a `WH_CALLWNDPROC` hook
and dismisses an open popup menu when one of them moves, so the menu closes
about 100 ms after opening, before it is drawn.

**Affected programs:** every Arturia V Collection instrument (SQ80 V, Analog Lab
V, CZ V, ...), standalone and as plugins; likely any JUCE program with drop
shadows on its popup menus. Not reproducible on Xvfb (different WM timing).

**Log (`WINEDEBUG=+x11drv`), one click on the menu button:**
```
window_set_config window 0x2009a/... requesting config (320,285)-(332,553) ... serial 1126
handle_state_change window 0x2009a/... mismatch config (0,0)-(12,268)/1132, expected (320,285)-(332,553)/1126
window_update_client_config window 0x2009a/... config changed (320,285)-(332,553) -> (0,0)-(12,268), flags 0x15
```

**Steps to reproduce:** open any Arturia V Collection instrument (the free demo
works) under a compositing window manager on X11 and click its top-left menu
button. On Windows the menu opens; under Wine nothing appears (the menu window is
created and destroyed within ~100 ms).

**Suggested direction (in words):** a tool window with neither a caption nor a
thick frame has nowhere to show a system menu, so `WS_SYSMENU` alone should not
make it a managed window; such overlays are positioned by the application. Not
managing `WS_EX_TOOLWINDOW` popups for the sysmenu rule alone (other rules —
activation, `WS_EX_APPWINDOW`, owned popups, full screen — unchanged) makes the
menu open 18 of 18 times here, 0 of 18 before.

---

## 7. d2d1: each shape creates and releases two buffers and swaps the whole D3D state twice

- **Component:** d2d
- **Summary:** d2d1: FillGeometry/DrawGeometry create a vertex and an index buffer per shape and call SwapDeviceContextState twice per draw (high CPU in JUCE 8 GUIs)

**Description**

`d2d_device_context_fill_geometry()` and `d2d_device_context_draw_geometry()`
create a new index and vertex buffer with the shape's data for every shape, draw
once and release them, and `d2d_device_context_draw()` swaps Direct2D's
`ID3DDeviceContextState` into the immediate context and the previous one back for
every draw. Each swap re-emits all pipeline state to wined3d's command stream.
JUCE 8 GUIs draw many small shapes per frame; sampling such a plugin host shows
most of its time in `wined3d_cs_queue_submit`, SRW lock acquisition and the
wined3d CS thread.

**Affected program:** Minimal Audio Squash (and other JUCE 8 GUIs): about one
full core with only its editor open (NVIDIA, wined3d).

**Suggested direction (in words):** upload shape data into a per-context dynamic
buffer (append with `D3D11_MAP_WRITE_NO_OVERWRITE`, discard on wrap) instead of
creating buffers per shape; and keep Direct2D's device-context state swapped in
for a drawing session (restore the previous state at EndDraw/Flush, or when
another device context draws), as native Direct2D expects Flush before the
application uses D3D on the same context. Together these took Squash from ~107%
to ~57% of a core with pixel-identical output.
