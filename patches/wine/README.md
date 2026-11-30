# Wine patches vstenv ships

Patched DLLs that go over the pinned Wine build (see `vstenv/winefixes.py`).
CI builds them with `scripts/build-wine-fixes.sh <wine version>`, which applies
every `*-<version>.patch` here on top of the full wine-staging set and builds
the DLLs it lists, and attaches `wine-fixes-<version>.tar.gz` to every
release; setup installs the DLLs into `lib/wine/x86_64-windows/` of the app's
Wine, keeping the originals as `.orig`.

**Licence.** These patches modify Wine and are derivative works of it, so they
and the DLLs built from them are under Wine's licence, LGPL-2.1-or-later, not the
GPL that covers the rest of vstenv.

## Upstream status (re-check before each Wine bump)

These are a bridge, not a fork to maintain forever. DirectComposition, the piece
most of this rides on, is being implemented upstream, and as it lands the custom
patches should shrink toward nothing:

- **Mainline Wine** has merged the stub `dcomp.dll` (the groundwork); a working
  implementation is in progress, not finished.
- **Wine-Staging** carries the real code today: a ~65-patch DirectComposition
  series from CodeWeavers (Zhiyi Zhang), first in staging 11.6, plus
  `DCompositionCreateDevice2` after it. `dcomp-steinberg-*.patch` here sits on
  top of that staging set, so it is already mostly upstream's work.
- **A dedicated audio fork**, https://github.com/giang17/wine (`d2d1-dcomp-11.*`
  branches), implements DirectComposition, Direct2D, DirectWrite and DXGI
  composition swap chains for the exact frameworks vstenv cares about (JUCE 8,
  VSTGUI, SynthEdit/GMPI), ~30k lines over 40+ DLLs, with several fixes already
  upstreamed. Worth watching as a reference and a possible base.
- **Still missing upstream** before the graphics patches become unnecessary: a
  `dwm.exe` compositor, some graphics-driver integration, and Direct2D 1.3
  (staging ships 1.2). `dxgi-waitforvblank-*.patch` below is small and general
  and is a good upstream candidate on its own.

At each Wine bump, rebuild against the new staging set and re-test HALion Sonic
and a JUCE 8 GUI (Spitfire Audio) *without* each patch; drop any patch the
staging set now covers.

## hidparse-large-descriptors-<version>.patch

Native Instruments' Komplete Kontrol S-series MK1 keyboards (S88: USB
17cc:1410) expose their buttons, knobs and light guide as one vendor HID
interface (usage page 0xff01). Its 1831-byte report descriptor declares 264
usages in a single main item (the light guide's output report: 88 keys x 3
colours). Wine's HID parser refused it twice, so winebus never created the
HID device and Komplete Kontrol saw no keyboard:

- `array_reserve` grew the value-caps array by half (or to 32) once per call
  and failed when one item needed more than that step:
  `err:hid:parse_new_value_caps HID parser values overflow!`
- the per-item usage list was a fixed 256-entry array:
  `err:hid:parse_local_usage HID parser usages stack overflow!`

Either one ends in `Failed to get device ... report descriptor, status
0xc0110008`. The patch grows the array until the index fits and raises the
usage cap to 1024 (Windows accepts the device). Verified on Wine 11.17 with an
S88 MK1, 2026-10-31: the device then enumerates and opens as
`hid#vid_17cc&pid_1410&mi_02` (input 49, output 265, feature 33 bytes). Not
upstream (checked master the same day); small and general, a good upstream
candidate. Only the 64-bit `hidparse.sys` is needed: winebus and hidclass run
in the 64-bit winedevice.

## iphlpapi-adapter-listing-<version>.patch

KORG's TRITON (1.4.7) took most of a minute to load, every time, and hosts
gave up on it: a scan that allows a plugin 30 seconds never listed it, and a
host that allows a window 15 seconds to open took it for hung. Its copy
protection reads the network adapters' addresses about 2800 times as the
plugin starts, each time loading `netapi32.dll`, calling `Netbios` and
`GetAdaptersAddresses` (twice), and freeing the library again. On Windows
that is nothing. In Wine each round cost 20 ms, for three reasons, all
general:

- **The interface table only grew** (`nsiproxy.sys`, `ndis.c`).
  `update_if_table` added interfaces it had not seen and never removed one, so
  every interface that had existed since the prefix's Wine started was still an
  adapter: a container's veth pair, a VPN, a USB adapter unplugged. On the
  machine this was found on, 26 interfaces existed and Wine listed 168, four
  days into a session with Docker running. Everything that lists adapters paid
  for all of them. The patch drops the ones that are gone at each update (their
  entries are kept aside, not freed: `convert_luid_to_unix_name` hands out a
  pointer into one).
- **A listing cost the square of the interface count** (same file).
  `ifinfo_fill_dynamic` opened a socket and read all of `/proc/net/dev` for
  each interface, to find its one line. A listing now opens one socket and
  reads the file once.
- **One driver request per adapter for a GUID it already had**
  (`iphlpapi_main.c`). `adapters_addresses_alloc` called
  `ConvertInterfaceLuidToGuid` for each adapter, a round trip to the driver,
  for a value that is in the table it had just fetched.

And one that is for programs like this one: `iphlpapi.dll` pins itself when
loaded, so loading and freeing it thousands of times is a reference count, not
three libraries (`iphlpapi`, `nsi`, `dnsapi`) mapped and unmapped each time.

Measured 2026-11-11 on Wine 11.17 with TRITON 1.4.7, time to scan the plugin
(load it, read its description, unload): 58 s in the live prefix (168 listed
adapters); 26.8 s in a fresh prefix with 26; **11-14 s** with the patch,
whatever the uptime. In a prefix of its own, in a network namespace: 44
adapters listed after 40 of them were deleted, 12.0 ms a round, without the
patch; 4 listed and 4.3 ms with it.

`nsiproxy.so` is the driver's unix half and is loaded by the prefix's
`winedevice`: it takes effect when the prefix's Wine next starts (every Wine
program closed), `iphlpapi.dll` in the next program started. Restarting Wine
alone also shrinks an unpatched table back to the interfaces that exist, until
it grows again. Not upstream (checked 11.17's sources); the first three are
general and good upstream candidates, the pin is not Windows' behaviour and
would stay here.

## powershell.exe (tools/psshim, not a patch)

Wine's `powershell.exe` is a stub: it runs nothing and exits 0 for any command,
`exit 1` included. Most callers are better off for it -- an installer's
"configure the service" script that does nothing and reports success beats one
that fails -- but one question it answers wrongly is "is this program
running?". electron-builder installers ask exactly that (Get-CimInstance
Win32_Process, filtered on the install folder) and read 0 as "yes", so Softube
Central 3.0.0 stopped at "Softube Central cannot be closed" with nothing
running (2026-10-30). Disabling PowerShell for those installers got them
through but broke the Softube Helper's own service scripts, which rely on the
stub's success.

`tools/psshim/powershell.c` replaces the stub in both bitnesses. A command that
queries Win32_Process for executables under a folder
(`$_.Path.StartsWith('<folder>'...)`) is answered from the real process list,
exit 0 if one runs and 1 if none; one that also stops them (Stop-Process,
`.Terminate()`, taskkill) ends them. A service script run with `-File` that
declares `$name = '<service>'` and switches on stop / start <exe> / restart /
remove / <dependency>-running (Softube's Installer Helper `service.ps1`) is
carried out through the service control manager -- the stub's success had
left the old daemon running and the service pointing at a deleted exe ("Installer
Daemon is outdated"). `Start-Process` is carried out too (Minimal Hub,
2026-11-04): the Hub installs its products by writing a script of
`Start-Process -FilePath '<Inno installer>' -ArgumentList '/VERYSILENT ...'
-PassThru` lines followed by `Wait-Process`, and runs it through
`powershell -Command "$p = Start-Process -FilePath '<Hub>' -ArgumentList
'--run-elevated-ps1 "<script>"' -Verb RunAs -Wait -PassThru; exit
$p.ExitCode"`, whereupon the Hub runs `powershell -File <script>`; the stub's
success at the first step meant "installed" with nothing run and the download
deleted. A `-Command` with Start-Process starts that program (waiting for its
exit code with `-Wait`); a `-File` script of Start-Process lines runs each in
turn, waiting, honouring its `New-Item -ItemType Directory` and `Remove-Item`
lines, and exits 1 if any failed. Verified with the Hub's exact chain: Squash
1.4 installed, bridged and loading. Anything else exits 0, as before. Every
call is logged to `%LOCALAPPDATA%\vstenv-powershell.log`. The build tags it
"Wine builtin DLL" at 0x40, as Wine's own modules are, or Wine will not load it
from `lib/wine` as its builtin; it ships in the wine-fixes tarball as
`powershell.exe` (x86_64-windows) and `i386-windows/powershell.exe`.

## advapi32-credential-attributes-<version>.patch

Credential Manager attributes. Wine's `CredWriteW` stored everything but
`Attributes` (a `FIXME`), and `CredReadW` / `CredEnumerateW` returned
`AttributeCount = 0`. Steinberg's License Engine writes its refresh token as a
generic credential with one attribute (its format marker); reading it back
without the attribute made it log "1.1 Format refresh token detecting --
resetting" at every restart, delete the token, and sign the user out, after
which every product start made the engine pop the Activation Manager up to ask
for a sign-in. The patch stores each attribute as a `Attribute<n>` binary
value (flags, value size, keyword, value) and reads them back into the
credential's buffer, pointer-aligned. Verified with a round-trip test
(2026-09-26); a candidate for upstreaming as is.

The same patch exports `CloseThreadWaitChainSession` (a no-op, as the
session `OpenThreadWaitChainSession` hands out is NULL). Wine left it as a
commented-out stub, so HALion Sonic, which closes its wait-chain session on
exit, raised a stub exception instead of quitting and showed its crash
reporter on every close.

## dcomp-swapchain-present-<version>.patch

Real DXGI composition swap chains, ported from the audio-focused Wine fork
github.com/giang17/wine (branch `d2d1-dcomp-11.17`). Wine's own
`CreateSwapChainForComposition` fakes a hidden window; presenting to it jams in
the GL layer and deadlocks the application's renderer (the Spitfire Audio app
froze on its sign-in screen — its JUCE 8 Direct2D peer waited forever on a
present that never completed).

Each composition swapchain gets a real backing window (`WineDCompSwapchain`).
The swapchain runs in the fork's GDI composition mode
(`WM_WINE_DCOMP_SET_CHILD_MODE`): every present renders into a DIB published as
window properties on the backing window, and the dcomp compositor blits that
buffer into the hosting window on every composite tick. Two designs were tried
and rejected: GL-presenting into the hosting window needs the fork's unix-side
win32u, which a PE-only DLL set cannot ship; and re-pointing the swapchain's
device window at the hosting window let wined3d's window hook run on the app's
message thread, where it blocked cross-thread on activation and wedged the
message loop (the app took no clicks or keys). Messages to the backing window
are posted, never sent — the composite thread holds dcomp_cs and a synchronous
send to the app thread deadlocks.

A visual whose content is a composition swapchain is drawn from that
swapchain's published composition buffer when there is one, and composited the
original way when there is not. Without that fallback such a visual stayed
blank for good: the Audio Modeling Software Center and SINE Player hand dcomp a
composition swapchain that never publishes a comp buffer, so the blit had
nothing to copy while the original path had been skipped, and their windows
rendered white.

Touches dxgi (backing window, child mode), wined3d and win32u (keep-back-
buffers swapchains, the dcomp leaf layer, the comp-buffer GDI present), and
dcomp (per-tick blit; `dcomp_layer.h` is new). It also replaces the earlier
`WaitForVBlank` pacing stub with the fork's. Layers on `dcomp-steinberg`.
The largest patch here by far — wined3d and win32u are central DLLs, so re-test
the full Tested table on every Wine bump.

## dcomp-swapchain-present-child-update-<version>.patch

On top of `dcomp-swapchain-present`: a child-mode composition swapchain kept
its first frame for good. A swapchain the dcomp compositor shows straight on
its target (`composite_blit_swapchain_window`, the plugin-editor case) is put
in child mode, and in that mode the GDI present wrote each frame's dirty
rectangles into the per-visual `surface_bits` and skipped the copy into
`comp_bits` -- the buffer behind `comp_dc`, which is what the compositor
blits from. Only the first present, before `surface_bits` existed, reached
`comp_bits`. Seen on Spitfire's BBC Symphony Orchestra (JUCE 8, VST3 under
yabridge in StageRig): the editor drew once and ignored every click, while
Wine's message trace showed the clicks delivered and the plugin presenting
twenty-odd frames a second; a resize, which rebuilds the swapchain, showed one
new frame. The patch copies `surface_bits` into `comp_bits` after a child-mode
present that updated it, so the compositor reads the current frame; a root
swapchain compositing the child reads `surface_bits` as before and is
unchanged. Verified 2026-10-26: articulation clicks, hover text and the
modified-preset marker all appear at once.

(The hunks of `dcomp-swapchain-present` under `dlls/win32u/` touch Wine's
Unix-side win32u, which the PE-only DLL set does not ship; see the note at
the top of that file before relying on any of them.)

## dxgi-composition-resize-<version>.patch

On top of `dcomp-swapchain-present`: a composition swapchain draws into a
hidden `WineDCompSwapchain` backing window, which is created at the
swapchain's size and was never resized again. wined3d's GDI present takes
the device window's client rect as its destination. So after the application
called `ResizeBuffers()` with a new size, every frame was stretched
into the old-sized composition buffer, and dcomp blitted that buffer at the
old size. Seen on IK Multimedia's TONEX 2.2.0 (standalone and VST3,
github.com/dguedry/vstenv/issues/21): after a window resize the interface was
pixelated, cropped, or showed a shrunken copy of itself in the corner. The
patch resizes the backing window to the new buffer size once `ResizeBuffers()`
succeeds (asynchronously when called from another thread). That is how a
composition swapchain behaves on Windows: it is as large as its buffers.
Verified 2026-11-15 by A/B on TONEX 2.2.0 at 1200x700 and 1600x900: the
shipped DLL draws the interface too large and clipped, the patched one fits
the window. Janggo (JUCE 8, relays out on resize) rendered correctly either way.
TONEX also logs `Something's still holding back buffer 0` from
`wined3d_swapchain_resize_buffers` on some resize steps, with and without the
patch. A later step succeeds, so it does no visible harm; it is not fixed here.
giang17's d2d1-dcomp-11.21 branch avoids this differently: its compositor reads the swapchain's buffers back at their own size.

## ole32-dragdrop-stale-target-<version>.patch

`RevokeDragDrop` crashed WebView2-based apps (Audio Modeling's Software Center,
a Rust/wry app) at startup. Wine stores the registered `IDropTarget` pointer in
the public `"OleDropTargetInterface"` window property "for compatibility with
Windows" and blindly `Release`s whatever is there at revoke time. WebView2's
embedded browser registers its own drop target (a Chromium-heap pointer), pokes
that public property, and can free its heap without revoking; the host's revoke
during window destruction then dereferenced a stale pointer (page fault in
ole32, `mov (%rax),%rdx` on the vtable read). Windows never dereferences that
property at revoke, so this never crashes there.

The patch keeps a Wine-private authoritative copy of the pointer in a
`"WineOleDropTargetInterface"` property (the public one stays write-only compat),
resolves the drag-time wrapper through it, removes the properties before the
paired release, and guards the release with `__TRY/__EXCEPT_PAGE_FAULT`, leaking
the object rather than crashing when it is already gone. Verified 2026-09-30:
the Software Center runs past the point it crashed; HALion Sonic (OLE-heavy)
unaffected. A candidate for upstreaming.

## user32-dpi-awareness-env-<version>.patch

`WINE_DPI_AWARENESS=0|1|2` sets one process's DPI awareness, with the same values
as Wine's `dpiAwareness` execution option. That option goes by executable name,
and every bridged plugin runs in a `yabridge-host.exe`, so it would change them
all. Jamstix 4 checks its host's awareness and will not embed its editor in an
unaware one (it opens "Your DAW plugin interface is not High-DPI aware" in a form
that is still hidden, and waits for OK). The variable is set for that plugin's
host only (`plugin-host-env`). Rebuilds the 64-bit `user32` only.

## d2d1-primitive-blend-copy-<version>.patch

`SetPrimitiveBlend(D2D1_PRIMITIVE_BLEND_COPY)` was stored and then ignored: every
draw blended. JUCE 8 clears a cached component image with a transparent fill in
copy mode, and blending transparent paint changes nothing, so each repaint landed
on the previous one. Minimal Audio's Squash and Morph EQ showed it: a value turned
into a white smear as soon as it changed, and shadows darkened into black patches.
With the patch, a brush draw in copy mode runs without the blend state and replaces
the destination. The same line is in
[giang17/wine](https://github.com/giang17/wine) (`d2d1-dcomp-*`), inside a much larger
d2d1 rework that this does not take. Only the 64-bit `d2d1` is rebuilt. It applies to
every program, but only changes a draw when the program asked for copy mode.

## sensapi-isnetworkalive-last-error-<version>.patch

KORG Software Pass opened on "No Internet Connection" with the network working.
It calls `IsNetworkAlive` and then `GetLastError`, and counts itself online only
when the call returns TRUE *and* the last error is 0, as Microsoft's documentation
tells callers to check. Windows clears the last error on success; Wine's
`IsNetworkAlive` returned TRUE and left whatever error an earlier call had set, so
the app always saw itself offline and never made a request. The patch sets
`ERROR_SUCCESS` before returning. Only the 64-bit `sensapi` is rebuilt.

## ntdll-hide-wine-version-<version>.patch

JUCE 8.0.13 and later call `GetProcAddress(ntdll, "wine_get_version")` and take a
fallback when it succeeds. Under it Minimal Audio's Squash (JUCE 8.0.13) paints
the card of its activation panel and nothing else: no text, no buttons, no way to
sign in, and the main interface stays out of sight behind it. With
`WINE_HIDE_WINE_VERSION=1` in a process's environment, `LdrGetProcedureAddress`
reports that one export as missing, and the plugin draws everything. The variable
is set per plugin host (`plugin-host-env`, read by the yabridge launcher), never
globally: PACE/iLok needs to find the export ("Error 2000, iLok background
component not running"). The idea and that warning come from
[giang17/wine](https://github.com/giang17/wine), whose `HideWineVersion` registry
switch this reduces to the environment variable. Only the 64-bit `ntdll` is
rebuilt, so 32-bit plugins are not covered.

## winex11-cursor-from-other-process-<version>.patch

The pointer vanished over every WebView2 window (Minimal Audio's Hub, a Tauri
app; Wine bug 58922 reports the same for a plain WebView2 host and Adobe's
installer). WebView2's browser process (`msedgewebview2.exe`) calls
`SetCursor` for the window its host process owns. Wine forwards the handle to
the window's process, and win32u cannot resolve an icon object that lives in
another process (`get_icon_ptr icon handle ... from other process`), so
`create_cursor` fails and the X11 driver returned without touching the window
-- which left it on the cursor set when the pointer entered: the empty one,
because the host's own thread (tao) has no cursor of its own. Measured with
XFixes: a 1x1 fully transparent cursor for as long as the pointer was over
the window.

The patch defines the theme's arrow (Xcursor `left_ptr`, else the X font
arrow) when the cursor cannot be created, instead of leaving the window
alone. The real shape is not known on this side -- a link's hand and a text
field's I-beam show as an arrow -- but the pointer is visible. Same approach
as the workaround attached to the bug (unmerged). The library is the unix
side of the driver, `lib/wine/x86_64-unix/winex11.so`, built from a second,
X-enabled configure of the same patched tree with every optional part the
pinned build has (XInput2, Xcursor, XRandR, Xrender, Xfixes, Xinerama,
Xcomposite, XF86VidMode, OpenGL, Vulkan); the script refuses to package it if
one is missing.

## dcomp-steinberg-<version>.patch

DirectComposition for Steinberg's current products. Their GUI library
`graphics2d.dll` (HALion Sonic 7; Cubase and Dorico of the same generation)
creates a DirectComposition device from a **Direct2D** device, asks the device
itself for surfaces and virtual surfaces, and draws into them through
`ID2D1DeviceContext`. Stock Wine's dcomp is stubs; wine-staging's
`dcomp-DCompositionCreateDevice2` set implements devices, visuals, targets and
a surface factory for DXGI devices. This patch, on top of that set, adds:

- device-level `CreateSurface` / `CreateVirtualSurface` (via a factory on the
  device's rendering device),
- `IDCompositionVirtualSurface` (Resize, Trim, per-rectangle BeginDraw), and
  empty virtual surfaces: `CreateVirtualSurface(0, 0)` is legal on Windows (a
  virtual surface is sparse) and gets its backing on `Resize`; refusing it
  crashed HALion, which does not check the result (null deref, crash dump
  "HALion Sonic Standalone ... .dmp", 2026-09-26),
- a Direct2D device as rendering device (its DXGI device via
  `ID2D1Device2::GetDxgiDevice`), and `BeginDraw` for `IID_ID2D1DeviceContext`
  (a device context targeting a bitmap over the DXGI surface),
- `EndDraw` accepting every factory kind,
- property objects (`objects.c`): every transform, 3D transform, transform
  group, effect group, rectangle clip and animation is a real object whose
  setters return S_OK; the compositor applies visual offsets (`SetOffsetX/Y`)
  and a matrix transform's translation and scale, nothing else yet. Programs
  keep object pointers without checking HRESULTs, so stubs returning
  E_NOTIMPL were a crash waiting to happen,
- `GetFrameStatistics` (nominal 60 Hz from the performance counter) and
  `CheckDeviceState` (always valid) instead of E_NOTIMPL.

The patch applies to a Wine tree with the whole wine-staging set applied (the
build script does that; the pinned Wine is a staging build, and dcomp talks to
its wineserver by request numbers). Regenerate it for a new Wine version by
re-applying the hunks and renaming the file; `winefixes.wine_version()` picks
the asset by the pinned build's version. Written for Wine 11.17, verified with
HALion Sonic 7 on 2026-09-26; a candidate for upstreaming to wine-staging.

## dcomp-swapchain-present-offscreen-<version>.patch

Cubase 14's project cursor line (the line under the downward triangle in the
ruler, down the track area) flickered, with the project stopped. A 60 fps
recording of just that line showed it in one of two states, a bright line or
only the faint bar line, two frames each, repeating about every four frames.
The compositor of `dcomp-steinberg` drew every visual of a tick straight onto
the target window's DC, one after another, so the window could reach the screen
with the base visual drawn and the overlay visual (the cursor line) not yet on
top of it. The patch composes each tick into an off-screen bitmap (the window's
current content copied in first, so what no visual draws is kept), then copies
the result to the window once. The bitmap lives on the target while the window
size holds; if it cannot be made the old direct drawing is used. Tried and
ruled out first: skipping the reblit timer's `Present(0,0)` of
`dcomp-swapchain-present` did not change the flicker and left parts of the
window unpainted. With this patch the line no longer flickers (Cubase 14,
wine-staging 11.17) and idle CPU right after start was lower (about 6.3 cores
against 8.6 in a 10 s sample; both include start-up scanning). Layers on
`dcomp-steinberg`; a candidate for upstreaming with it.

## dcomp-zz-compose-thread-keeps-running-<version>.patch

Cubase 14, after minimize and restore, kept the window as it was when it
went away: no redraw until something else forced one. The compositor thread
of `dcomp-steinberg` ends the first time a tick draws nothing (a failed
tick, or a target with no root) and only `IDCompositionDevice::Commit()`
starts it again, which a program with nothing new to say never calls. The
patch counts a target for as long as its window exists, regardless of the
tick's result, so the thread ends only when all windows of the device are
gone; and it skips drawing while the target's top-level window is
minimized or destroyed (the first tick after the restore redraws every
visual). Run in Cubase 14 with `dcomp-zz-recompose-on-restore`: a minimized and
restored window is redrawn. Layers on `dcomp-swapchain-present-offscreen`.

## dcomp-zz-swapchain-alpha-blend-<version>.patch

Cubase 14's start-up splash showed a black strip, about 20 px tall, across
the bottom of the window (cutting the steinberg logo) where the progress bar
and the loading text belong. That overlay is a composition swapchain with
premultiplied alpha, transparent around the bar and text, and the compositor
copied its buffer with SRCCOPY, so transparent pixels came out black.
wined3d now sets the window property `__wine_dcomp_comp_alpha` when the
swapchain is premultiplied and the compositor then uses AlphaBlend. Checked
with a test program (a blue window, a premultiplied composition swapchain
cleared to 0,0,0,0 as an overlay visual, headless kwin Xwayland): the overlay
area was black (0,0,0) with the stock DLLs and blue (0,0,255) with the patched
dcomp.dll and wined3d.dll. Not yet seen in Cubase itself. A translucent overlay
is re-blended each tick over the window content if no base visual redraws it.
Layers on `dcomp-zz-compose-thread-keeps-running`.

## dcomp-zz-recompose-on-restore-<version>.patch

After a minimize and restore of Cubase 14's project window (with
`dcomp-zz-compose-thread-keeps-running` and `winex11-zz-wm-restore-follows`)
the transport row, the track area and the channel and inspector bodies were
black. X drops the window's content when it is unmapped, and the compositor
read the window into its off-screen frame at every tick, so a tick after the
restore began from black. A first version kept the frame only when a tick saw
the window minimized; in Cubase it worked for the first cycle only (the
cycles are fast, the size passes through odd values and the frame was thrown
away on every size change). Now the window is read once, for the first frame,
and the frame is carried over on resize. Test (MinGW program, headless KWin
Xwayland :3: a GDI-painted window painted once plus a composition-swapchain
visual, WM_CHANGE_STATE Iconic then _NET_ACTIVE_WINDOW after 0.05, 0.1, 0.3, 1
and 3 s, whole window compared to the first snapshot): 84111 pixels differ in
every cycle with the compose-thread dcomp, 0 with this patch. Limit: what a
program paints onto the top-level window itself after the first frame is
overwritten by the retained frame (child windows are not touched). Layers on
`dcomp-zz-swapchain-alpha-blend`.

The same patch carries the child-window fix for Cubase 14's splash. The
splash is a 750x407 window whose image is one dcomp target; the progress bar
and the loading text are a child ("Plugin View" with a 750x21 child of its
own) with a second device and target, a premultiplied virtual surface redrawn
every 33 ms. The parent's device context has WS_CLIPCHILDREN, so nothing ever
painted the image under the child, and the child's transparent pixels showed
the black window: a black strip over the lower edge of the image (the xwd of
the splash window itself showed it, so not a compositor or KWin issue). A
child's target now takes its base from the nearest composed ancestor's frame.
Test (MinGW program `sp.cpp`: a WS_CLIPCHILDREN popup with an image target, a
child with its own device, target and virtual surface redrawn every 33 ms by
another thread; headless KWin Xwayland :3): the strip row without the bar was
(0,0,0) with the live dcomp.dll and (42,46,51), the image, with this patch;
the bar stayed visible. In Cubase 14 (Xwayland, KDE Plasma) the splash's progress bar still does not show.

## dcomp-zzz-skip-unchanged-tick-<version>.patch

With the off-screen frame, every compositor tick copied the whole window to
the screen, also when nothing had changed: a JUCE 8 plugin editor (SINE
Player in REAPER) went from about 60% to 71-72% of a core, Squash from 121%
to 124-126% (maintainer's measurement). A target's tick is now skipped unless
the frame is new or resized, the window became visible, the visual tree was
committed or a surface was drawn into, a composition swapchain presented
(wined3d puts its present count in the high half of the
`__wine_dcomp_comp_size` window property; a swapchain without that window,
DXVK's windowless composition swapchain, is asked by `GetLastPresentCount()`),
the composed ancestor of a child target drew, or a visual has content that
gives no such sign. One tick in 60 draws anyway. Measured with SINE Player in
REAPER under a private kwin/Xwayland (% of one core, 3 runs each): with DXVK,
main 61.8/62.1/62.3, this patch 60.3/61.0/60.0 (before the
`GetLastPresentCount()` fallback every tick drew, about 72); with software GL,
main 17.5/17.8/17.5, this patch 17.4/17.4/17.7. A test program that presents
three colours to a DXVK composition swapchain without a Commit read each one
back from the window (a build that ignores the count showed 6 of 9 stale). What a
program paints onto its own window outside the visuals is replaced by the
retained frame only on a tick that draws (see the limit under
`dcomp-zz-recompose-on-restore`). Layers on `dcomp-zz-swapchain-alpha-blend`.
