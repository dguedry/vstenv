# Wine patches vstenv ships

Patched DLLs that go over the pinned Wine build (see `vstenv/winefixes.py`).
CI builds them with `scripts/build-wine-fixes.sh <wine version>`, which applies
every `*-<version>.patch` here on top of the full wine-staging set and builds
the DLLs it lists, and attaches `wine-fixes-<version>.tar.gz` to every
release; setup installs the DLLs into `lib/wine/x86_64-windows/` of the app's
Wine, keeping the originals as `.orig`.

To build them from this checkout and install them into your runtime in one
command: `scripts/install-from-source.sh` (see `--help`; needs the MinGW
compiler, flex, bison, and the X, OpenGL, Vulkan, FreeType and fontconfig headers).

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

## iphlpapi-physical-adapters-<version>.patch

Waves binds a licence to a network adapter's address. Its licence engine keeps
the address it last used while an adapter with it is in the list, and picks
another when there is none. `GetAdaptersAddresses` in Wine lists every Linux
interface as an Ethernet adapter, so on a machine running Docker it picked a
container's veth pair or bridge: four different device ids in one afternoon
(2026-12-15), and a licence goes with the id.

With `WINE_PHYSICAL_ADAPTERS=1` in its environment a process is listed only the
interfaces that have hardware behind them (`/sys/class/net/<name>/device`
exists), and of those only the ones with a built-in address when there is one.
With none, the list is unchanged. It is opt-in because other vendors bind to
this list too, and activations already made depend on what they saw. vstenv sets
it for Waves Central, its sign-in link and the WaveShell plugin hosts.

Tested with Waves' own `wle.exe devices` in a scratch prefix, 26 interfaces: a
veth's or bridge's address without the variable; the wired card's with it,
also when a bridge's address was the remembered one, and the same on each run.
A listing takes as long as before (3.8 and 4.0 ms). 64-bit `iphlpapi.dll` only.

## ws2_32-keep-last-startup-<version>.patch

`WSAStartup` and `WSACleanup` are counted per process, and at zero every socket
of the process is closed and no new one can be made. UA Connect 1.11.2 runs a
component at each iLok step that calls `WSAStartup` three times and `WSACleanup`
four times. The second such step brought the count from 4 to 0 (`WINEDEBUG=+winsock`,
2026-12-16): after it every `WSASocketW` failed with "not initialised", the
connection to its helper dropped, and all requests ended in "Unknown Error". That
Windows gets away with it because other system DLLs hold references of their own is
an assumption, not something we checked.

With `WINE_KEEP_WINSOCK=1` in its environment a process keeps its last reference:
`WSACleanup` succeeds and leaves the count at one. It is opt-in because a program
may count on its last `WSACleanup` closing its sockets. vstenv sets it for Universal
Audio's programs, their links and the `uaudio_` plugin hosts.

Test: a program that starts once, then starts three times and cleans up four times.
Stock, and patched without the variable: the open socket is dead (10038) and a new
one fails (10093). With it: both work, twice over. 64-bit `ws2_32.dll` only.

## ntdll-zzz-unix-file-birth-time-<version>.patch

On Linux, Wine reports a file's last change as its creation date: `stat()` has no
creation date, although the file system keeps one (`statx()` returns it). A folder
then looks newly created each time a file is added to it. D16's plugins save a key
file in `AppData\Roaming\D16 Group\<product>`, and their support says the
protection looks at the dates of these folders and files: the plugin asked to be
activated again at every start (#53, Wine bugs 51870 and 36958).

With `WINE_FILE_BIRTH_TIME=1` in its environment a process gets the real date, where
the file system has one. It is opt-in because other plugins may recognise a computer
by such dates. vstenv sets it for D16's plugin hosts and programs.

Test (2026-12-17, Echolite 1.0.2, a normal activation): the same key file, reopened with
the variable: activated; without: asks again; with: activated. This is `ntdll.so`, the
unix half. It is built without `linux/userfaultfd.h`, as the pinned build was, and the
app puts the stock file back when Wine does not start with it.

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
1.4 installed, bridged and loading. A command with no `-Command` in front of
it (`powershell.exe Start-Process ... -Verb runAs -Wait`, as PowerShell itself
reads it: the first argument that is not one of its switches starts the
command) is carried out the same way; the UJAM App sets up its Install Service
with one (#50).

`Get-AuthenticodeSignature '<file>' | ConvertTo-Json` is how electron-updater asks, before
an app updates itself, who signed the download (Softube Central, UA Connect, the UJAM App
and Slate's do; the stub's empty answer made them refuse every update). It gets a real
answer. Wine's WinVerifyTrust alone will not do: on 11.17 it called two forgeries valid
(2026-12-28), a file signed with a made-up certificate, and an unsigned file carrying another
file's genuine signature with the file hash inside it rewritten. So "valid" also needs the
signer's chain to end at a trusted root and allow code signing, and the hash in the signed
attributes to be the content's own. Linux's root list is for web sites and lacks the roots
that only sign code (Softube's, Universal Audio's); those are in the source by fingerprint,
from the list of Microsoft's root program. Checked with genuine files from Softube, Universal
Audio, UJAM and Splice (none from Slate), 15 forgeries, and electron-updater 6.8.9's own
code reading the answers; a whole update inside one of the apps was not seen. Not looked at:
revocation, and time stamps, so a file whose certificate has since run out is refused.

Anything else exits 0, as before. Every
call is logged to `%LOCALAPPDATA%\vstenv-powershell.log`, and one that was not
understood also to `vstenv-powershell-unknown.log`, with the program that asked and
the text of a `-File` script (`vstenv/psscripts.py` shows them in Health and sends
them when the person says so). The build tags it
"Wine builtin DLL" at 0x40, as Wine's own modules are, or Wine will not load it
from `lib/wine` as its builtin; it ships in the wine-fixes tarball as
`powershell.exe` (x86_64-windows) and `i386-windows/powershell.exe`.

## vstenv-winsw.exe (tools/winswhost, not a patch)

WinSW is the .NET service wrapper node-windows and many installers use: a copy
of winsw.exe renamed after the service, beside an XML file naming the program
to keep running. `winsw install` registers the service through WMI
(System.Management), which Wine Mono does not have
(`PlatformNotSupportedException` in `SetSecurity`), so the service never
exists. The UJAM App's Install Service is one (#50: "Could not connect to
Installation Service"). `tools/winswhost/winswhost.c` reads the same XML
(`<executable>`, `<argument>`s or `<arguments>`, `<workingdirectory>`, `<env>`,
`%BASE%`) and runs the program as a real service, its output appended to
`<name>.out.log` / `<name>.err.log` beside the XML, the program and its children
in a job that ends with the service. `vstenv/winsw.py` finds WinSW XMLs under
Program Files and ProgramData that have no service and registers
`C:\windows\system32\vstenv-winsw.exe "<xml>"` under the XML's own id (so the
vendor's `net start <id>` works), after every install and every 10 seconds of
a program's first half hour. Verified with the UJAM App's exact chain: the
service is set up, listens on 127.0.0.1:50013, starts again with Wine, and
stops and starts with `net`. Not a Wine module: no builtin tag.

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

## user32-foreign-children-dce-<version>.patch

SINE Player (JUCE 8 with a bundled WebView2) shows its Store and My Licenses
pages in a browser window: `Chrome_WidgetWin_0` (SINE's process) >
`Chrome_WidgetWin_1` (the browser process) > "Intermediate D3D Window" (the
browser's GPU process). Going back to Library hides the first two, and the page
stayed painted over the Library until SINE was restarted (issue #37).

The GPU process presents through a cached window DC (`client_surface_present()`
in win32u, `DCX_CACHE | DCX_USESTYLE`). A cached DC keeps its visible region
until `invalidate_dce()` marks it, and that runs only in the process that showed,
hid or resized a window ("cross-process invalidation is not supported yet" in
win32u/dce.c). The hide happened in two other processes, so the GPU process kept
its old region and painted the last page into the host's window. No browser flag
changes this (software rendering, no partial swap, no DirectComposition were all
tried).

The patch gives `ShowWindow` and `SetWindowPos` real bodies in `user32` (they
were forwards to win32u). When a call changes a window's visibility or size, the
descendants that other processes own get
`SetWindowPos(SWP_FRAMECHANGED | SWP_ASYNCWINDOWPOS | no move/size/z-order)`,
which runs in the owner's thread and invalidates its DCEs. For a visibility
change it then waits for those threads (a `WM_NULL` with a 100 ms timeout, queued
behind the request) and invalidates the area, so whatever the other process drew
in between is painted over. A window without descendants in another process
costs one child enumeration and nothing else.

Verified on SINE Player 1.4.3 (Library back after My Licenses and after Store,
the page shown again on the next visit) and, for regressions, on Minimal Hub
(Tauri + WebView2) and Softube Central (Electron). The real fix belongs in
win32u's unix side (invalidate across processes); drop this when Wine has it.
Rebuilds the 64-bit `user32` only: `EndDeferWindowPos`, `SetParent` and
`ShowWindowAsync` still go straight to win32u.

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

## propsys-bluetooth-le-properties-<version>.patch

Waves' Nx plugins start a helper, WavesHeadTracker, which looks for the Nx sensor
over Bluetooth LE with `DeviceInformation.CreateWatcher`, asking for the property
`System.Devices.Aep.Bluetooth.Le.IsConnectable`. Wine has the watcher, but
`propsys` has a short list of property names and that one was not on it, so the
whole call failed. The helper carried on without a watcher and crashed on it
when it was closed ("Program Error"). The patch adds the documented Bluetooth and
association-endpoint names that were missing, with the keys Wine's own
`propkey.h` already has. Nothing more is found than before; the search just starts.
Only the 64-bit `propsys` is rebuilt. Wine master (2026-12-15) lacks them too.

## mshtml-websocket-and-browser-emulation-<version>.patch

Waves' plugins (V12 and newer) show their preset browser as a local web page in
Internet Explorer's WebBrowser control, inside the plugin's window. The page is
written for IE 11 and gets its presets from Waves' local server over a WebSocket.
With Wine Gecko installed and `mshtml` registered (`vstenv/gecko.py`) it drew, and
stayed on its spinner. The patch adds what it needs:

- `FEATURE_BROWSER_EMULATION` is read (HKCU, then HKLM, by program name). Waves
  sets it to 11000 for its host itself; Wine ignored it, ran the page as IE 7 and
  its script did not parse. 8888, 9999, 10001 and 11001 force the mode, the
  others choose what a standards-mode page gets. Without the value nothing changes.
- A `WebSocket` object from IE 10 mode on (`websocket.c`), over `winhttp`: text
  both ways, binary messages received as `ArrayBuffer`, close codes, sub-protocols.
  Sending binary data is not implemented and says so (`E_NOTIMPL`).
- `getComputedStyle()` of nothing is an error instead of a crash (Zepto relies on it).
- `KeyboardEvent.char`, for typing a search without clicking the search box.

Network callbacks come from other threads, and `winhttp` uses the value of a closed
handle again, so a late callback may name a newer request. The callback therefore
never uses the handle it is given, only the connection it belongs to, under its lock.

Tested with Waves' own page against a stand-in server with 900 presets (list,
groups, load, search, wheel) and with a page of WebSocket cases (200,000
characters, 3 MB, fragments, 2,000 echoes in 0.2 s, refused, dropped, 30 at once,
unload with 31 open). Waves' real server kept a connection open for the whole 75 s
tested. IE's own scroll bar shows beside the page's: Gecko has no
`-ms-overflow-style`. Only the 64-bit `mshtml` is rebuilt.

## winhttp-websocket-pings-<version>.patch

A WebSocket server may put data in a ping and expects it back in the pong. Waves'
server does, every 20 seconds. Wine's `winhttp` left the data unread, took it for
the next message, and answered with an empty pong; the connection closed with 1006.
The patch reads it and sends it back. A WebSocket receive also held its
thread-pool thread for as long as the server was silent, so other requests queued
behind it could wait; the task now says it may run long. Only the 64-bit `winhttp`
is rebuilt.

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

`WINE_HIDE_WINE_VERSION_FOR` does the same for a process *named* in it: a
`;`-separated list of file names (`Current.exe`) or folders given with a
trailing backslash (`C:\Program Files\Minimal\`), any case, matched against
the process's own image path. A program that starts others passes the list on
without being named in it itself: Minimal Audio's Hub (a WebView2 program that
should keep seeing Wine) gets the company's app folder, so the standalone apps
its Open button starts (Current) draw their interface instead of the same grey
card. Tested 2026-12-24 with `cmd /c start /wait` as the parent: named by file
or by folder, Current drew in full; named neither, or under the Hub's own
`Minimal Audio\` folder, it kept the grey card.

## ntdll-zz-hide-timer-resolution-<version>.patch

With its editor open and nothing moving, SINE Player's plugin host used 58% of
one core in REAPER and IK's Hammond B-3X 68%. One thread did it, and sampling
its program counter put it in DXVK's `dxgi.dll`, in a loop around
`NtQueryPerformanceCounter`.

DXVK's waits (`Sleep::sleep()` in `src/util/util_sleep.cpp`) sleep for most of
the time and spin for the rest, because sleeping on Windows overshoots. How long
it spins comes from `NtQueryTimerResolution`, which DXVK looks up with
`GetProcAddress`: four times the resolution (Wine reports 1 ms) plus a sixth of
the wait. `IDXGIOutput::WaitForVBlank` is such a wait, and JUCE calls it in a
loop from a thread of its own (`juce_VBlank_windows.cpp`) for as long as a
plugin has a window. At 60 Hz that is 6.8 ms of spinning in every 16.7 ms. When
the lookup fails DXVK keeps a granularity of zero and sleeps the whole wait,
which is right under Wine: `NtDelayExecution` is a `select()`. That was the
behaviour while Wine's function was a stub that failed; DXVK 3.2 is the same.

When `WINE_HIDE_TIMER_RESOLUTION` is set, the patch makes `LdrGetProcedureAddress`
answer a lookup of `NtQueryTimerResolution` with a function that fills in the
same numbers but returns an informational status (0x40000025, a success code
that is not 0). DXVK accepts only 0, so it treats that as a failed call.

Until 0.1.350 the lookup failed instead. That crashed Kontakt 8 now and then
(two Fedora computers, a jump to address 0): its Boost.Interprocess looks the
function up as soon as two threads or processes want the same lock, and calls
the result without a check. Komplete Kontrol, NTKDaemon, SINE Player and the
Waves shells contain the same name. Tested 2027-01-02 with a small program on a
60 Hz display, DXVK 3.1, `WaitForVBlank` in a loop: function found, 0.5% of a
core (0.5% while the lookup failed, 40% with the variable at 0).

vstenv sets it for every program and plugin host; `WINE_HIDE_TIMER_RESOLUTION=0`
in the environment, or a line in `plugin-host-env`, turns it off.

Percent of one core, REAPER with one plugin and its editor open, off / on:
SINE Player 58 / 17, Hammond B-3X 68 / 28, Analog Lab V 29 / 28, Serum 2
16 / 16, Kontakt 8 16 / 16, Squash 119 / 119 (on Wine's own Direct3D, which
does not go through DXVK). Not tested: a plugin protected by iLok, and any
program other than these plugins in REAPER.

A second idea was measured and left out: letting dcomp's compositor skip a
target whose swapchain has presented nothing new. It changed SINE Player by two
points and Squash by none.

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
visual). Candidate fix from reading the source; built, not yet run in Cubase.
Layers on `dcomp-swapchain-present-offscreen`.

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

## d2d1-zzz-multithread-protect-<version>.patch

Cubase 14 hung when it opened a project with DXVK as `d3d11`. The hung process had one
worker thread inside `d2d_device_context_draw` (`SwapDeviceContextState`) that had raised an
access violation in DXVK's `d3d11.dll`, and Cubase's exception handler then blocked in `dbghelp`
while holding d2d1's factory lock, so the 12 other image-generator threads queued behind it. The
faulting instruction appends a command to DXVK's command-stream chunk (`mov 0x8(%rdx),%r8` with
`rdx` = the context's current chunk = NULL): two threads were inside the same immediate context at
once. Cubase's threads use a multi-threaded D2D factory, whose lock covers drawing only: bitmap
`Map`, `Unmap` and copies, and the DirectComposition compositor thread, reach the context without it.
Wine's own `d3d11` tolerates that, DXVK does not unless multithread protection is on. A device
context of a multi-threaded factory now turns `ID3D11Multithread` protection on, and
`d2d_device_context_draw` also holds the device lock, so the swap of the context state is atomic.
Test: with this patch Cubase opens its Hub and project window and the hang signature (a thread in
`dbghelp`, threads queued in `d2d_device_context_draw`) is gone, in three runs; without it the hang
happened in every run.

## d2d1-zz-layer-opacity-mask-<version>.patch

Cubase 14's context-menu icons drew as solid near-black squares. It builds each
icon with Direct2D: PushLayer with an opacity brush (the icon's alpha as a
bitmap brush), a solid-colour FillRectangle, PopLayer. Wine's PushLayer and
PopLayer are stubs, so the fill covered the whole 13x13 icon (colour
0xff010200). The icon bitmaps were already wrong on arrival in the menu code;
the black is not a D3D readback or `dxgi_surface_GetDC` problem (GetDC returns
the real UI pixels). A debug print in `d2d_wic_render_target_present` gave 36 of
36 uniform ff010200 icons before and 0 after the patch (alpha shapes instead).
The device context now keeps the opacity brush of a layer (non-command-list
targets only) until PopLayer, and `FillGeometry` (so `FillRectangle`) uses it
when the caller passes no opacity brush. Geometric masks and other layer
parameters are still ignored; layers are counted, so only the outermost
layer's brush applies and an inner PopLayer leaves it. The brush is released in
PopLayer, in EndDraw (a layer left open) and when the context is destroyed. An
earlier version released it inside `SetTextRenderingParams` without clearing it,
which crashed a test that set text rendering params inside a layer (checked:
the old build crashes in that scenario, the new one passes it, together with a
nested layer, a layer left open and a layer that is released with the context;
the icon mask renders the same 88 transparent / 81 painted pixels). Named `zz` so it sorts after
`d2d1-primitive-blend-copy` (same file). Not fixed here: the slow context menu
(about 55 ms per item, spent creating a Direct2D device and WIC render target
per icon).

## d2d1-zz-shader-cache-<version>.patch

Cubase 14 opens a context menu with ~20 icons in ~1 s because every 13x13 icon
gets its own Direct2D device (about 55 ms each). `d2d_device_init` ran
`D3DCompile` on the shape vertex shaders and the pixel shader for every device,
and `CreateWicBitmapRenderTarget` makes a device too. A mingw micro-benchmark
of the icon sequence (WIC 13x13 target or D2D device + context, draw,
CopyFromBitmap/Map, GetDC, ReleaseDC; under the host runtime on a private Xvfb)
measured 20.0 ms per icon steady state, 16 ms of it device creation. The
patch compiles once per process (critical section, blobs shared by reference),
giving 3.4 ms per icon. Left: a new D3D11 device per icon costs another ~32 ms
(wined3d device/context creation), only if Cubase does that. Named `zz` to sort
after `d2d1-zz-layer-opacity-mask` (same file).

## d2d1-zzzz-device-d3d-objects-<version>.patch

Squash (Minimal Audio, JUCE 8) used 120% of a core in REAPER and still drew
only 13 frames a second. Sampling the two busy threads showed wined3d parsing
shader bytecode and the GL driver compiling it, every frame.
`d2d_device_context_init()` creates five vertex shaders with their input
layouts, the pixel shader, the quad's index and vertex buffers and a rasteriser
state for every device context, and Squash makes about 190 contexts a second
on one Direct2D device (JUCE draws cached images through contexts of their
own). `d2d1-zz-shader-cache` had removed the compile; the D3D objects were
still new each time.

The patch makes those objects once per Direct2D device; each context takes a
reference. Squash: 13-14 frames a second before, 20 after, at the same CPU (it
stays CPU-bound: what is left is its "Get started" panel's dotted bar, drawn as
dozens of ellipses per frame, each a geometry with new vertex buffers). SINE
Player, Janggo and Squash draw the same as before. Not tested: Cubase, HALion
Sonic, and a program that uses one Direct2D device from several threads at
once (the objects are made under a lock; the contexts only read them).

## dxgi-zz-shared-wined3d-<version>.patch

`D3D11CreateDevice` makes a new DXGI factory, and every factory made its own
wined3d object, which probes the GL adapter again (a throw-away GL context,
capability tables, format probing). Cubase 14 creates a D3D11 device per
context-menu icon. In a traced creation 30 of 32 ms were
`wined3d_adapter_gl_create`; `D3D11CreateDevice` went from 29 ms to 8.5 ms with
the patch (host runtime, Xvfb, so llvmpipe; the probing is driver work, the
number on NVIDIA will differ). One wined3d object is now kept per process
(created on first use, never released, one reference per factory) and replaced
when the virtual screen rectangle changes, since the outputs are read at
creation. The first device in a process still pays about 220 ms (driver load
and GL context, about 140 ms of it the first GL context; software-GL
specific in size). What is left per device (about 8 ms create, 8 ms release, 20 ms
first draw, 12 ms first readback on a fresh device) is the GL context and
wined3d's per-device GLSL program cache.

## winex11-zz-close-ends-menu-<version>.patch

With a context menu open in Cubase 14 (right-click in the track area), clicking
the window manager's close button showed "Do you want to save this project?"
while the menu was still open, and the dialog could not be clicked: the menu
kept the capture (Esc freed it). The driver turns `WM_DELETE_WINDOW` into a
posted `WM_SYSCOMMAND`/`SC_CLOSE`; the menu's modal loop dispatches it and the
dialog runs nested inside the loop. On Windows the click on the close button
ends the menu first. The driver now calls `NtUserEndMenu` when the thread is in
menu mode, before posting `SC_CLOSE`; its `WM_CANCELMODE` is queued first, so
the menu ends before the close is handled. Only `winex11.so` is rebuilt. Named
`zz` so it sorts after `winex11-xdnd-deferred-drop` (same file, later hunk is
independent). Tested in Cubase 14 under Xwayland on KDE Plasma.

## winex11-zz-wm-restore-follows-<version>.patch

Restoring the minimized Cubase 14 window from the taskbar took many clicks.
A restore by the window manager arrives as an unexpected WM_STATE
NormalState; the Win32 window only loses WS_MINIMIZE later, when the posted
WM_WINE_WINDOW_STATE_CHANGED is handled. Any SetWindowPos in between makes
`X11DRV_WindowPosChanged` derive IconicState from the still-minimized style
and `XIconifyWindow` the window again. The patch sets `wm_restored` on such a
restore and derives NormalState while the style still has WS_MINIMIZE. It
also activates after the maximized restore (SC_MAXIMIZE branch, via the
foreground out-parameter) and restores a disabled window directly with
`ShowWindow(SW_RESTORE)`, since WM_SYSCOMMAND is ignored by disabled windows
and the window stayed WS_MINIMIZE with X showing it Normal. Upstream master
has no change here. Test (MinGW program, headless KWin): the disabled-while-
minimized case reproduces and is fixed; the re-iconify race did not reproduce
in a plain run, so that part is from reading the source. Tested in Cubase 14 under Xwayland on KDE Plasma.

Fix to the above: the first build removed WS_MINIMIZE from the style it passed to `get_desired_wm_state`. The minimized window's rectangle is unmapped, so a SetWindowPos landing in the race window made the driver request WithdrawnState and the window vanished from the taskbar. It now takes IconicState from the unmodified style and turns that into NormalState, and drops the flag when X is no longer Normal.

## winex11-xdnd-deferred-drop-<version>.patch

Dragging a file from a file manager onto Cubase 14 opened its "Import Options"
dialog, and then nothing in the desktop could be clicked: Cubase had to be
killed. The dialog is shown from inside `IDropTarget::Drop`, and the X11 driver
called the drop target from its X event handler. `X11DRV_ProcessEvents` does not
process nested events (`current_event` is set, so `mask = 0`), so the dialog's
own message loop got no pointer or keyboard input for as long as `Drop` ran.
The `XdndDrop` handler now only posts a driver message
(`WM_X11DRV_XDND_DROP`); the message loop runs the drop after the handler has
returned. A copy or link drop is also finished early (`XdndFinished` with the
effect accepted at the last `XdndPosition`; the data was imported when the drag
entered), because a Wayland file manager behind XWayland holds its drag until it
gets the answer. A move still waits for the drop's result, since the source
deletes what it moved when it sees `XdndFinished`. Only `winex11.so` is rebuilt.
Verified with an mp3 dragged from Dolphin onto a Cubase 14 audio track on
wine-staging 11.17; a candidate for upstreaming to Wine.

## winex11-zzz-focus-raw-events-6aba44f1-<version>.patch (upstream backport)

Clicks in another program landed in the Wine program underneath: Cubase 16's
Hub jumped in front on every click in a browser above it and opened the
manual whose link lay under the pointer, tab after tab; the Steinberg
Download Assistant jumped in front the same way. Wine selects XInput2 raw
button events on the root window while it has the focus and then takes clicks
only from those; 11.17 counted that selection in FocusIn/FocusOut after early
returns, so the count could stay up after the focus left, and every click on
the screen became a hardware click for the Wine window at that spot. Upstream
fixed the counting in commit 6aba44f1 (Rémi Bernon, Wine bug 60290, first in
wine-11.18); this is that commit unchanged. Drop it when the pinned Wine is
11.18 or newer. (Our own first fix, a filter on raw clicks, shipped in
v0.1.186–0.1.188 and was replaced by this backport.)

## winex11-zzzz-activating-click-<version>.patch

With the counting fixed, the click that brings a background Wine window
forward was lost: it is pressed while the raw selection is off, and the window
manager hands the core press over only after moving the focus, when FocusIn
has turned the selection on and the core handler steps aside. The core
handlers now step aside only when the raw twin (same server time) was taken,
and the raw handler skips an event whose core twin came first, so each click
is delivered once. Upstream master has the same gap, so this is a bug-report
candidate (as evidence, not as code: Wine accepts no LLM-written code).
Tested on Cubase 16 / Cinnamon with XTest clicks: clicks on an xmessage over
the background Cubase take no raw clicks; the first click on a Hub page button
activates Cubase and switches the page, delivered once; focused clicks come
raw only; Notepad's File menu stays open after release. Not tested: a plugin
editor embedded in a Linux DAW.

## winex11-zzzzz-toolwindow-sysmenu-unmanaged-<version>.patch

Arturia's V Collection plugins (issue #44; SQ80 V, Analog Lab V, CZ V, ARP 2600
V3, standalone and in a DAW) built their ≡ menu and closed it within ~100 ms, so
no menu ever appeared. JUCE makes its popup menus and their drop-shadow
windows `WS_POPUP|WS_SYSMENU` with `WS_EX_TOOLWINDOW`, and Wine manages every
popup with `WS_SYSMENU` ("popup with sysmenu == caption"). Through the window
manager, a just-recreated shadow window got a `ConfigureNotify` at (0,0) with a
serial newer than Wine's own move, Wine synced the Win32 window there
(`SetWindowPos(SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE)`), and JUCE's hook that
dismisses menus when an owned window moves closed the menu. Only on a real
desktop: on Xvfb the timing never lined up.

How it was found, for the next one like it: Wine 9.7 works and 9.8 fails
(Kron4ek builds), a commit bisect with three launches per step pointed at
17c6ac1f (fewer server round trips in `update_display_cache`, a timing change
only); `winedbg` on the menu's `DestroyWindow`, then on JUCE's
`inputAttemptWhenModal`, showed the dismissal came from a `WH_CALLWNDPROC` hook
seeing `WM_WINDOWPOSCHANGING`; the `WINDOWPOS` and `+x11drv` showed Wine's own
config sync moving the shadow window.

The patch leaves a caption-less, frameless tool popup unmanaged even with
`WS_SYSMENU` (activated windows, `WS_EX_APPWINDOW`, owners of popups and
full-screen windows are still managed by their own rules). Tested with SQ80 V
1.6.5 on Cinnamon/NVIDIA: the menu opened 18 of 18 times (3 launches × 6
clicks), 0 of 18 without it; submenus and shadows draw in place. Upstream
master has the same rule, so this is a bug-report candidate (evidence only).

## win32u.so (rebuilt unix library, no patch of its own)

`dcomp-swapchain-present-<version>.patch` changes `dlls/win32u/menu.c` so that a
32-bit menu bitmap is drawn with `NtGdiAlphaBlend` (per-pixel alpha); a plain
BitBlt turns the transparent, premultiplied pixels of Cubase's context-menu
icons into black squares. But the menu, window and GDI code lives in the unix
half of win32u, `win32u.so`; the PE `win32u.dll` is only syscall thunks. The
build script rebuilt only the PE half, so the hunk never reached the runtime
and every icon stayed a black square even with the Direct2D layer fix
(`d2d1-zz-layer-opacity-mask`). `scripts/build-wine-fixes.sh` now also builds
`win32u.so` (in the same X-enabled second configure as `winex11.so`). That
configure no longer passes `--without-freetype --without-fontconfig`: without
them the rebuilt `win32u.so` has no font support (it came out 2.3 MB against the
stock 2.9 MB). The script checks for both
SONAME defines. Tested in Cubase 14 under Xwayland on KDE Plasma.

This switches on more than the menu hunk: every `dlls/win32u` unix-side change
in `dcomp-swapchain-present` was dormant until now (cursoricon, font.c, dce.c
with its cross-process `has_foreign_ancestor()` handling, window.c, OpenGL,
input, sysparams, the SC_MAXIMIZE geometry), about 1,100 lines, and they now
run in every program. Checked on Cinnamon (X11) with the rebuilt library
against the stock one: notepad draws pixel-identical (fonts), menus, minimize
and restore, a file drop; SINE Player's tabs and Store page, Minimal Hub and
Softube Central; and in REAPER the editors of Squash, SINE Player, Serum 2 and
Kontakt 8 at unchanged CPU (121, 60, 17 and 16 percent of a core). If something
in window, cursor or font behaviour changes after this release, restoring
`win32u.so.orig` is the first thing to try.

## win32u-post-move-no-erase-<version>.patch

`dcomp-swapchain-present` invalidates a whole window, with an erase, after
every move or resize (`set_window_pos()` in `dlls/win32u/window.c`). That code
is in the unix half of win32u, so it did nothing until `win32u.so` was shipped
(v0.1.162, above). Once live, the erase painted the class background over
windows that do not draw again when asked: Minimal Hub's WebView2 browser
window renders through OpenGL into its window surface and presents only when
the page changes, so shrinking the window left it black until the next resize.

The patch drops `RDW_ERASE` and keeps the invalidation. Tested with Minimal Hub
in a copy of the prefix (shrink, capture after 10 s): black 6 of 6 with the
shipped `win32u.so`, drawn 3 of 3 with the stock one, drawn 4 of 4 with the
patch; Softube Central unchanged. Not tested: SynthEdit, which the invalidation
was written for in the fork it came from.

## dcomp-zzz-direct-single-visual-<version>.patch

Follow-up to the four Cubase 14 dcomp patches (`dcomp-swapchain-present-offscreen`
and the three `dcomp-zz-*` after it), for what they cost programs that do not
need them. As submitted, the series raised SINE Player (a JUCE 8 plugin in
REAPER, editor open) from 60 % to 71-72 % of a core.

- A visual tree with one drawing visual and no composed window above it is
  drawn straight onto the window, as before the series. The off-screen frame
  exists to hide a partly composed frame and to put a child target over its
  parent's frame; such a tree has neither, and a JUCE 8 editor is exactly that.
- wined3d sets the `__wine_dcomp_comp_alpha` property when the composition
  buffer is created, not on every present (a server call per frame).
- The composed-window property holds a target pointer; the ancestor walk stops
  at the first window of another process, whose pointer would mean nothing here.
- "Target has no root" is a TRACE (it printed a FIXME on every tick).

Percent of one core in REAPER, stock / series as submitted / with this patch:
SINE Player 60 / 71-72 / 60-61, Squash 121 / 124-126 / 119-122, Kontakt 8
16 / 16 / 16. Not tested here: the off-screen path itself (several visuals,
child targets), which is what Cubase uses; there is no Cubase on the test
machine.

## dwrite-text-source-single-chunk-<version>.patch

SINE Player 1.4.5 crashed at start with a page fault at `dwrite+0x2b0f7`
(issue #37): a read at address 0 in `fallback_font_get_supported_length()`,
reached from `IDWriteFontFallback::MapCharacters`.

Wine's reader (`text_source_get_u32_char()` in `dlls/dwrite/analyzer.c`) asks
the app's `IDWriteTextAnalysisSource` for more text whenever one UTF-16 unit is
left in the chunk it has, in case that unit is half of a surrogate pair. So for
the last character of any text of two or more units it calls
`GetTextAtPosition()` with a position other than 0, and then reads the answer
without checking it. JUCE's source has its text at position 0 only and answers
anything else with no text ("We don't expect this to be hit" in
`juce_DirectWriteTypeface_windows.cpp`), so the read was of a null pointer.
Whether an app hits it depends on the text it shows: a single character is
fine, two are not.

The patch asks for more only when the last unit of the chunk is a high
surrogate and the range goes on, and ends the text when the source has none.
Tested with a small program that calls `MapCharacters` with a source like
JUCE's ("A", "AB", a letter with a variation selector, an emoji, "Hello"): the
shipped DLL crashes on the second case at the address from the report, the
patched one maps all of them and never asks at a position other than 0. Not
tested: SINE Player 1.4.5 itself (1.4.3 is installed here).

## dwrite-zz-gdi-font-in-system-collection-<version>.patch

ZTEKNO MIDI Mutator (JUCE 8, issue #50) drew its whole window without any text,
and, when it saw Wine, a black window.

It asks for Verdana and Consolas, which are not installed. For such a font the
program lets GDI pick a replacement, turns that into a font face with
`IDWriteGdiInterop::CreateFontFaceFromHdc()`, and asks the system collection
which font it is with `IDWriteFontCollection::GetFontFromFontFace()`. Wine
compares the two font files by path, and that never matched, for any font:

- win32u reports the file by its NT path (`\??\C:\windows\fonts\x.ttf`), the
  collection has `C:\windows\fonts\x.ttf`. The patch drops the prefix.
- A font that is both one of the host's and in the Fonts directory (vstenv puts
  DejaVu and Liberation there) can be `Z:\usr\share\...` for one and
  `C:\windows\fonts\...` for the other. When no path matches, the patch looks for
  an installed font with the same family name, face name, weight, style and
  stretch. Only for font files on disk, so an embedded font is never mistaken for
  an installed one.

So any program that takes this route for a font that is not installed drew no text.

Test: a mingw program that selects fonts into a DC and runs the two calls.
Before: `DWRITE_E_NOFONT` (88985002) for every font, Arial and Tahoma included.
After: each gives the right family, bold and italic too, and a font added with
`AddFontResourceEx(FR_PRIVATE)` still gives `DWRITE_E_NOFONT`. MIDI Mutator
2.15.0's standalone program shows all its text on Xvfb and on Xwayland with an
NVIDIA card, with Wine hidden or (on Xvfb) not. Not tested: its VST3 in a DAW.

## WineASIO (no patch: built from upstream)

The tarball also carries WineASIO 1.3.0 (github.com/wineasio/wineasio), an ASIO
driver over JACK, for low-latency audio in Cubase and other ASIO hosts. It is
built from upstream source with the patched tree's own `winegcc`/`winebuild`
(64-bit only) and installed as `x86_64-unix/wineasio.dll.so` (the only unix name
Wine 11 loads; the AUR's `wineasio64.dll.so` is ignored) and the PE stub
`wineasio.dll`. It is opt-in: `vstenv wineasio enable` (`vstenv/wineasio.py`)
copies the stub into the prefix's system32 as `wineasio64.dll` and runs
`regsvr32 /s` through the app's Wine runner, which creates
`HKLM\Software\ASIO\WineASIO`; setup and `vstenv wine-fixes install` only keep
an existing registration's copy current. Opt-in because every ASIO program in
the prefix then lists it, and Cubase already has Steinberg's built-in ASIO
driver over Wine's normal audio (it opened here at 2 in / 2 out, 480 samples,
48 kHz).

Wine runs on the host, so the driver dlopens the host's `libjack.so.0`. On
Debian, Ubuntu and Mint that is JACK2's library even with PipeWire as the sound
server (PipeWire's sits in `/usr/lib/x86_64-linux-gnu/pipewire-0.3/jack`, which
only `pw-jack` adds), and WineASIO's `init` fails with "Unable to open a JACK
client". While the driver is registered, `Prefix.wine_env` puts PipeWire's JACK
directory first on Wine's `LD_LIBRARY_PATH` when PipeWire's socket exists and
no `jackd` runs. Measured with a small ASIO client on Linux Mint (PipeWire
1.0.5): system libjack, init fails; PipeWire's, 16 in / 16 out, 1024 samples,
48 kHz. In Cubase: Studio > Studio Setup > Audio System > ASIO Driver =
WineASIO.

The driver's Control Panel button runs a host program named `wineasio-settings`
(`execvp`, so from PATH). Upstream's is a PyQt tool under the GPL that edits
`~/.wine` unless `WINEPREFIX` says otherwise and calls whatever `regedit` is on
PATH; it is not shipped. Instead `vstenv wineasio enable` writes a two-line
launcher of that name into `~/.local/share/vstenv/wineasio-bin`, which is put
first on Wine's PATH while the driver is registered, and it opens vstenv's own
settings window (`vstenv/wineasio_gui.py`, also `vstenv wineasio settings`) for
this prefix. The window and `vstenv wineasio set` write the six REG_DWORD values
the driver reads from `HKCU\Software\Wine\WineASIO` when a program opens it.
Checked with the ASIO client: after `inputs 4`, `fixed-buffer 0`, `buffer 256`
the driver reports 4 inputs and a 16 to 8192 range with 256 preferred, and
`ControlPanel()` runs the launcher.

## sechost-query-failure-actions (iLok License Support 6, issue #38)

`sechost-query-failure-actions-11.17.patch` makes
`QueryServiceConfig2(SERVICE_CONFIG_FAILURE_ACTIONS)` answer. Wine's service
manager accepts failure actions and drops them, and its client side refused to
read them (`ERROR_INVALID_LEVEL`). WiX's `util:ServiceConfig` reads a service's
current actions before it sets its own, so every setup that uses it on an
existing service stopped:

    ExecServiceConfig:  Error 0x8007007c: Failed to get current service config info.

The query now reports an empty `SERVICE_FAILURE_ACTIONS`, with the usual
`ERROR_INSUFFICIENT_BUFFER` first when the buffer is too small.

That step runs in a 32-bit helper (`Wix4UtilCA_X86`), so the DLL is built for
both bitnesses: `scripts/build-wine-fixes.sh` configures the tree a third time
with `--enable-archs=i386,x86_64` and builds `I386_MODULES` into
`i386-windows/`.

PACE's installer (`LicenseSupport.exe`, 6.0.2.6879, a WiX v5 Burn bundle) needs
two more things, both outside Wine's source:

- **A .NET runtime.** Its custom actions are managed code (WiX DTF, `SfxCA`);
  with `mscoree` disabled, as it is in a prefix without Wine Mono, they fail
  with "Failed to get requested CLR info" and the property the launch condition
  reads is never set. `programs.install` installs Wine Mono before it runs a
  Burn bundle.
- **rundll32 knowing Windows 10.** `SetCompatibleOSVersion` asks .NET for
  `Environment.OSVersion.Major >= 10`. SfxCA runs managed actions in
  `rundll32.exe`; Wine's has no manifest, so `GetVersionEx` gives it 6.2 as
  Windows does for a program that does not declare Windows 10. Wine reads
  `<exe>.manifest` beside a program that has none built in, so setup writes
  `rundll32.exe.manifest` with the supportedOS ids into `system32` and
  `syswow64` (`runtime.rundll32_manifest`).

Measured in a scratch prefix on 11.17: `msiexec /i LicenseSupport.msi /qn`
failed at LaunchConditions; with Mono it logged `OSVersion=6 >= 10 == False`;
with the manifest `OSVersion=10 >= 10 == True` and it failed at
`Wix4ExecServiceConfig_X86`; with the 32-bit sechost it installed, and so did
the unmodified bundle (`LicenseSupport.exe /quiet`: "Apply complete, result:
0x0"). The bundle's Bonjour and VC++ 14.24 packages are not vital; the VC++
ones exited 0x583 there. Not tested: the bundle's own window, iLok License
Manager 6 signing in, a USB iLok.

## msi-commit-reencodes-all-tables (Native Instruments setups stop half-way)

`msi-commit-reencodes-all-tables-11.17.patch` fixes `MSI_CommitTables`. An MSI
table stream stores each string as an index into the string pool, 2 bytes wide,
or 3 once the pool holds more than 0xffff strings; the pool's header carries
the width for every table. Wine saved a new width with the pool but saved
only the tables loaded in that session, so the others kept 2-byte indexes
under a pool that now said 3.

NI's InstallAware setups (Kontakt 8 8.13.1 and 8.15.2, Absynth 5 5.3.4) open
their MSI, update every Component row (16,743 in Kontakt 8), commit, and open
the committed copy as the package. The updates take the pool from 57,155 to
85,733 strings; FeatureComponents was never loaded, and its 16,743 4-byte rows
(66,972 bytes) happen to divide into 6-byte ones too, so `load_table`'s check
for a mismatched width did not catch it. Its rows read back as indexes like
15205608, `msi_string_lookup` returned NULL, and
`iterate_load_featurecomponents` passed NULL to `wcscmp`. The setup catches the
access violation in its worker thread, which ends; the main thread then polls
for a result that never comes, at full CPU, for ever. Native Access sees exit
code 1 when vstenv's stall watcher kills it.

When a commit changes the width, every table named in `_Tables` is now loaded
first, so each one is saved again in the new width, and the database remembers
the width it last wrote. Measured in an overlay copy of a real prefix with the
Kontakt 8 8.15.2 setup: stock msi.dll crashed at the same query every run (the
same feature, F875FC1FD) and spun; with the patch the setup finished in 140 s
with exit code 100, which Native Access records as success (as it did for
Super 8 and FM8). The setups are 32-bit, so msi.dll is built for both
bitnesses (`I386_MODULES`). Not upstream in Wine as of 2026-12-14.

## server-new-thread-not-realtime-<version>.patch (ships bin/wineserver)

Issue #41: with twelve SINE Player instances, bursts of xruns and the whole
desktop frozen for about a second. A Linux thread starts with its creator's
scheduling policy; Wine creates Windows threads with a plain `pthread_create`,
and yabridge runs a plugin's setup and control threads at `SCHED_FIFO 5`, so
every worker the plugin started came out `SCHED_FIFO` (57 in an isolated REAPER
with 12 SINE Players). Busy `SCHED_FIFO` threads keep their CPU until they yield.

The server puts a new thread that arrives `SCHED_FIFO`/`SCHED_RR` back to
`SCHED_OTHER`, then applies its Windows priority as usual: a time-critical
thread gets the strongest nice value allowed (time-shared, as on Windows).
Giving time-critical threads their inherited `SCHED_FIFO` back was tried and
dropped, because SINE's busy workers ask for time-critical. yabridge's own
`audio-N` threads (`SCHED_FIFO 80`, set after they start), JACK's and anything
set with `chrt` are untouched. `WINE_KEEP_INHERITED_RT=1` in a program's
environment keeps the old inheritance for it.

This is the first patch that ships a rebuilt `wineserver`. The build makes it
from the second configure with ntsync (header vendored in
`patches/wine/include`, since Ubuntu 24.04's kernel headers lack it) and
inotify, and fails unless its request list matches the pinned build's exactly.
Setup checks that it starts (`--version`) and puts the stock one back if not.
That plumbing and the first, opt-in version of the reset are Adam Delman's
(fork branch `inherit-reset-optin`).

Measured: 12 SINE Players, 57 generic threads `SCHED_FIFO 5` before and 0
after, audio threads still `SCHED_FIFO 80`. Not measured: the xruns and the
desktop freeze themselves (no JACK load test here), and multi-threaded plugins
whose audio workers relied on the inherited policy.

## d2d1-zzzzz-upload-buffers-<version>.patch

Direct2D created and released a vertex and an index buffer for every shape it
filled or stroked. JUCE 8 interfaces draw many small shapes per frame (Squash's
dotted bar: dozens of ellipses), and each pair meant a GPU allocation and a wait
on wined3d's command stream. Shapes now go into two per-context dynamic buffers
(`WRITE_NO_OVERWRITE`, `WRITE_DISCARD` on wrap). Squash on the real display:
107/106% of a core before, 93/91% after, screenshots byte-identical. Most of
Squash's remaining cost is elsewhere (not yet profiled). On Xvfb (software GL)
there was no measurable difference.

## d2d1-zzzzzz-hold-device-state-<version>.patch

After the upload buffers, Squash still used ~94% of a core. Sampling its plugin
host with ptrace showed the time in wined3d's command queue: every Direct2D draw
swapped the whole D3D state in and back out, and each swap re-emits all pipeline
state. Direct2D's state now stays swapped in for a drawing session (until
EndDraw, Flush or release, or until another device context on the device draws).
Squash: 94/95% → 54/60% of a core; Squash's and SINE's editors pixel-identical.
Risk to watch: a program that draws with D3D11 on the same immediate context in
the middle of a Direct2D session without calling Flush would now see Direct2D's
state there (Windows' own Direct2D also expects Flush before D3D use).

## server-realtime-priority-<version>.patch

Wine's server maps a thread's Windows priority to a nice value only ("FIXME:
handle realtime priorities"). The threads a DAW marks time-critical for audio
(Cubase's "Audio Realtime" workers) therefore ran `SCHED_OTHER` at nice -11 and
lost the CPU to ordinary work. At a 64-sample WineASIO buffer (1.33 ms), Cubase
14, 15 and 16 dropped whole periods.

**Policy.** A thread of Windows priority 15 or more runs `SCHED_FIFO`. That
covers time-critical, highest in the high class (Cubase runs in
`HIGH_PRIORITY_CLASS`) and every thread of a `REALTIME_PRIORITY_CLASS` process.
The priority is 70 (Windows 15) to 80 (Windows 31), below the data loops of
PipeWire (88 by default) and JACK. The cap is the program's own `RLIMIT_RTPRIO`;
the kernel checks the limit of the thread being changed, not the server's. A
soft limit below the hard one is raised first. `SCHED_RESET_ON_FORK` stops child
processes inheriting the policy, and a thread returns to `SCHED_OTHER` when its
priority drops.

**Only programs that ask.** The policy applies to a process started with
`WINE_RT_THREADS=1` in its environment (the server reads `/proc/<pid>/environ`
once per process; a child inherits the variable). vstenv sets it for a program
whose `audio_helpers` setting is on: off by default, set per program in
Troubleshoot (where a recipe someone shared for the program is offered), or with `vstenv recipe set program NAME audio_helpers=on`
(`recipes.program_env`, `programs.run`). Why not everywhere: with no gate, SINE
Player standalone (`REALTIME_PRIORITY_CLASS`) had all 24 of its threads at `FF`
75 to 80, the window thread, `wined3d_cs` and wininet's among them; 70 to 80 is
above the kernel's interrupt threads (50) and above yabridge's audio threads (5);
and a plugin bridged into a Linux DAW gains nothing, since the threads Kontakt 8
creates in a yabridge host inherit its `FF` 5 already. With the gate, SINE on the
patched server has no realtime thread.

**Threads left alone.** A thread that is already realtime and that the server did
not make so stays as it is. WineASIO's callback is one: it runs in
pipewire-jack's data loop. So does a thread that someone else changed after the
server did; the server checks the policy and priority it gave a thread before
changing it again.

**Guard.** With realtime throttling off (`sched_rt_runtime_us` -1 or equal to the
period), a spinning `SCHED_FIFO` thread keeps its CPU, and spinners on every CPU
would starve the server itself. The server therefore starts a guard thread on
`SCHED_FIFO` above every thread it makes realtime (81, or the server's
`RLIMIT_RTPRIO`). Without rights for the guard, no thread is made realtime.
Every 250 ms the guard reads each thread's CPU time (`schedstat`). A thread that
used more than 80% of the time since the last look (at least 200 ms) returns to
`SCHED_OTHER` for a second. The guard works from a table of unix ids that the
main loop fills under a priority-inheriting lock, and never touches the server's
objects. A thread that sleeps between periods is never held back.

**Fallback.** With `RLIMIT_RTPRIO` 0, or when the kernel refuses, the nice
mapping applies as before. Wine-Staging carried an opt-in version
(`server-Realtime_Priority`, `STAGING_RT_PRIORITY_BASE`) until February 2025.

**Build.** Only `bin/wineserver` is rebuilt, from the second configure (it keeps
inotify, as the pinned build has it). The build script checks that the server
lists the same requests, in the same order, as the pinned build's. The app puts
the stock server back if the rebuilt one does not start, and does not try the
same server again until a release carries a different one.

**ntsync.** The server waits on kernel objects through `/dev/ntsync`. Wine's
configure drops it without a message when `linux/ntsync.h` is missing; Ubuntu
24.04's 6.8 headers lack it. Without ntsync every wait is a round trip through
the server, and the audio threads then wait on it. `patches/wine/include/linux/ntsync.h`
is vendored and passed to the second configure. The build requires
`HAVE_LINUX_NTSYNC_H` and fails if the finished server has no `/dev/ntsync`
string.

### Tests

`tests/test_wine_rt.py` runs on a real Wine (`VSTENV_RT_WINE=<build root>
VSTENV_RT_SERVER=<wineserver>`), under a limit of 98 or the user's own hard
`RLIMIT_RTPRIO` when that is lower. With a test program calling `SetThreadPriority`:

- stock: time-critical runs `TS` nice -11; patched: `FF` 70, then `TS` nice 0
  again; in the realtime class `FF` 75 to 80
- a thread set to `FF` 83 from outside stays `FF` 83
- a time-critical spinner alternates 0.25 s at `FF` 70 with 1 s at `TS`; a thread
  that works 1 ms in 3 stays `FF` 70, also with two spinners and the server
  pinned to the same two CPUs
- a program without `WINE_RT_THREADS=1` keeps `TS` nice -11
- `RLIMIT_RTPRIO` 50 with a server of 98 gives `FF` 50; soft 0 with hard 98 gives
  `FF` 70; `prlimit --rtprio=0` leaves `TS` nice -11

### Measurements

WineASIO on PipeWire, quantum 64, private null sinks, 30 s each. ERR is
PipeWire's xrun count for Cubase's node.

Cubase 15 and 16, stock server and an earlier build of the patch:

| Cubase | Server | Sine: ERR, clicks | HALion pad: ERR, clicks |
|---|---|---|---|
| 16 | stock | +6, 7 | +13, 13 |
| 16 | patched | +4, 4 / +0, 1 | +0, 0 / +1, 1 |
| 15 | stock | +4, 4 | +8, 4 |
| 15 | patched | +1, 1 | +0, 1 |

With the final server, Cubase 15 and 16 are clean at 64 samples: 0 dropouts in 4
runs each, against 15 to 132 per 30 s stock.

Cubase 14 at 64 samples, one run per row at load 3.6 to 5.4:

| Row | Without ntsync | With ntsync |
|---|---|---|
| sine | 3 clicks, ERR +6 | 0 clicks, ERR 0 |
| HALion pad | 3 clicks, ERR +4 | 0 clicks, ERR 0 |
| Vital | 0 clicks, ERR +40 | 0 clicks, ERR 0 |
| pad, project window hidden | 2 clicks, ERR +2 | 0 clicks, ERR 0 |

Without ntsync the dropouts grew with load (about 200 per 30 s at load 18). With
ntsync, 128 samples is clean as well, and the audio threads wait in
`ntsync_schedule` instead of `anon_pipe_read`. A native JACK client on the same
graph also drops 2 to 8 periods a minute at 64 samples, so part of any
remaining dropout is the host's and PipeWire's scheduling.

## dcomp-zzzz-surface-scroll-<version>.patch

Cubase 14's project window scrolled by moving stale pixels: after a horizontal
or vertical scroll only the strip that came into view was redrawn, and the rest
of the event display and the track list kept the previous position's events,
grid lines and ruler, piling up copies until something repainted the whole
area (moving the locators, or a scroll wider than the view). An `xwd` capture
of the X window showed the same content, so it was Wine's output, not the
compositor.

`IDCompositionSurface::Scroll` (and `IDCompositionVirtualSurface::Scroll`,
which forwards to it) was still the staging stub returning `E_NOTIMPL`. The
patch implements it as documented: the pixels of the scroll rectangle (the
whole surface when NULL) move by the offset, and only those landing inside the
clip rectangle (the whole surface when NULL) and the surface are written. The
move goes through a temporary texture, since `CopySubresourceRegion` cannot
copy between overlapping regions of one subresource, and is applied to the
physical surface the compositor reads and to the draw surface, so later
partial `EndDraw` copies stay consistent. It holds the device's
`ID3D11Multithread` lock as the compositor does, and fails with
`DCOMPOSITION_ERROR_SURFACE_BEING_RENDERED` between `BeginDraw` and `EndDraw`.

Tested in Cubase 14.0.41 (wine-staging 11.17, built with
`scripts/install-from-source.sh`) on niri with xwayland-satellite, AMD RX 9070
XT, Mesa 26.2: horizontal (Shift+wheel) and vertical scrolling of the event
display and the track list now redraw correctly. Layers on the `dcomp-zzz-*`
patches.

## dcomp-zzzzz-surface-resize-keeps-content-<version>.patch

After a change of window height in Cubase 14 (maximized to fullscreen and back,
or a desktop bar shown or hidden), the project window's ruler showed stale or
missing bar numbers as soon as it scrolled, for example `34 35` followed by
`40 41`, until every part of it had been scrolled into view once. Width changes
did not do it.

Cubase resizes its window surface on such a change and then repaints only what
its layout changed, because on Windows a resize keeps the pixels that fit in
both the old and the new size. `IDCompositionVirtualSurface::Resize` (and the
undocumented resize in the surface vtable) created an empty backing surface
instead. The ruler was not repainted, the window kept showing the last frame,
and each `Scroll()` then moved the empty pixels into view while only the
exposed strip was drawn.

The patch copies the pixels inside both sizes from the old backing surface to
the new one, under the device's `ID3D11Multithread` lock. A draw surface that
is created later, after a resize or on first use, now starts as a copy of the
physical surface, so it stays consistent with what `Scroll()` moved.

Tested in Cubase 14.0.41 (wine-staging 11.17, dcomp.dll rebuilt from the
patched tree) on niri with xwayland-satellite, AMD RX 9070 XT, Mesa 26.2:
maximize-to-edges, fullscreen on and off, then horizontal scrolling showed the
stale ruler with the previous dcomp.dll and a correct ruler with this one.
Layers on `dcomp-zzzz-surface-scroll`.

## windows.globalization-calendar-<version>.patch

Cubase Pro and Artist stopped at start in their Safe-Start dialog, with
`kernelbase.dll` as the place of the crash (#48). Steinberg's
`Components/headtracking.dll` (Dolby Atmos head tracking; Cubase Elements does
not load it) has a Windows Mixed Reality provider that makes a
`Windows.Globalization.Calendar` when it is constructed. Wine has no such class
(not upstream either, as of 11.23), so `RoGetActivationFactory` failed with
`REGDB_E_CLASSNOTREG`, C++/WinRT threw, and nothing caught it.

The patch adds a calendar that holds one point in time. It is made at "now",
and `SetToNow`, `GetDateTime`, `SetDateTime` and `Clone` work, which is all
the provider calls. Fields, eras, formatting and time zones are stubs. The
class is registered by wineboot in a new prefix; `winefixes.register_classes`
adds the `ActivatableClassId` key to an older one.

Tested by calling the provider's constructor from headtracking.dll (Cubase
16.0) in a scratch prefix: stock 11.17 ends on the same unhandled exception
0xe06d7363 as the report, the patched DLL constructs it. Starting head
tracking goes on to `Windows.Perception.Spatial.SpatialLocator` and
`Windows.Perception.PerceptionTimestampHelper`, which Wine also lacks; whether
Cubase does that at start or only when head tracking is turned on is not
known yet.

## winex11-zzzzzz-raw-motion-while-pressed-<version>.patch

Sweet Audio's Scintillate (issue #50, CLAP/VST3, a web UI in WebView2): its
knobs could be turned with the mouse wheel but not dragged. On the press the
plugin registers raw mouse input (`RIDEV_INPUTSINK`, target its own window),
clips the cursor to one point, hides it, and turns the knob by the `WM_INPUT`
deltas; on release it restores the cursor with `SetCursorPos`.

winex11 selects `XI_RawMotion` on the root window only while the X focus is on
one of the thread's windows (`x11drv_xinput2_enable` from `X11DRV_FocusIn`). A
plugin editor that yabridge embeds in a DAW's X window never has the focus (the
DAW keeps it), so no raw motion reached the process at all: one `WM_INPUT` per
drag (the release), and the knob did not move. `ClipCursor` is refused there too
(`grab_clipping_window`: "the X input focus is on another process window"), which
the plugin does not need.

The patch selects raw motion only, not the raw buttons that once made Wine
windows pop up on clicks elsewhere (see the focus-raw-events backport above), from
a core press of buttons 1-3 on such a window until the last of them is released.
With the focus nothing changes: the full root selection is already on, and a
FocusIn replaces this one.

Tested in REAPER (scratch prefix, private display with metacity, scripted drag):
Length 1.00 s → 4.09 s and 33 `WM_INPUT` for a 40-pixel drag; without the patch
1.00 s and one `WM_INPUT`. How to see it: `WINEDEBUG=+rawinput,+relay` with
`RelayInclude` = `user32.RegisterRawInputDevices;user32.ClipCursor;user32.SetCursorPos`
in the prefix, then count `msg=WM_INPUT` in the host log during a drag.
Upstream: not filed; same check as every patch at a Wine bump.


## winex11-zzzzzzz-stale-clip-window-<version>.patch

A cursor clipping window that has gone no longer ends the program. The window
is made by the desktop process and published on the desktop window
(`__wine_x11_clip_window`); every thread keeps its id. After a partial Wine
restart a second desktop process had set the property and exited, while the
first kept running, so the property named a window that no longer existed.
The first `XUnmapWindow`, `XMapWindow` or `XGrabPointer` on it raised
`BadWindow`, which winex11 hands to Xlib's default handler, and the process
exited: the UJAM App did, as it started an installer, and took the installer
with it ("X Error of failed request: BadWindow ... X_UnmapWindow" in
`logs/program-UJAM.log`, 2026-12-13). A `BadWindow` for this thread's clip
window is now ignored: clipping does nothing until Wine restarts. Upstream
master has the same code. Reproduce with a small program that sets the
property to the id of no window while another Wine program keeps the session
up, then calls `ClipCursor(rect)` and `ClipCursor(NULL)` from a new process.
## win32u-zz-egl-srgb-formats-<version>.patch (also changes winex11.so)

Nyasynth (issue #50) crashed the DAW when it was added: `thread 'unnamed'
panicked at 'Could not create OpenGL context: CreationFailed(())'` from
baseview's `src/win/window.rs`, then `virtual_setup_exception stack overflow`.

Wine 11.17 uses EGL for OpenGL on X11 by default, and its EGL pixel-format list
marks every format as not sRGB-capable. `wglChoosePixelFormatARB` matches
`WGL_FRAMEBUFFER_SRGB_CAPABLE_ARB` exactly, so asking for an sRGB-capable
format returns no format, and the context cannot be made. baseview asks for
one by default (`GlConfig::srgb = true`), so this is every Rust plugin whose
window comes from baseview with OpenGL and the default settings (nih-plug with
egui, iced, vizia), on every graphics card. The old GLX backend
(`UseEGL=N`) has the opposite gap on NVIDIA, where every on-screen format is
sRGB-capable and a request for sRGB = 0 matches nothing, so switching backends
is not the fix.

The patch is upstream's later change, cut down to 11.17: one more alias per EGL
config that is double-buffered and sRGB-capable, and winex11 makes the window
surface of such a format with `EGL_GL_COLORSPACE_SRGB` (without it, if the
display refuses the attribute). The alias sits before the offscreen one, so
existing format numbers stay.

Tested with a small program that follows baseview's steps (temporary context,
`wglChoosePixelFormatARB` with sRGB = 1, a 3.2 core context), on NVIDIA 580 and
on Mesa llvmpipe (forced with `__EGL_VENDOR_LIBRARY_FILENAMES`), and on a bare
Xvfb: 0 formats and no context before; a format, a context and a working
conversion (a 0.5 clear reads back 188 with `GL_FRAMEBUFFER_SRGB` on) after.
Requests with sRGB = 0 pick the same format as before. Not tested with Nyasynth
itself. Upstream has this (master, `pixel_format_flags` with `.srgb`): drop the
patch at the next Wine bump.

The `libEGL warning: pci id for fd N: 10de:…, driver (null)` and `failed to
create dri2 screen` lines in a host log are not this bug and not a fault: Wine
lists every EGL device at start, and Mesa prints them for an NVIDIA card even
when NVIDIA's own EGL is the one in use.

## winex11-zzzzzzzz-egl-argb-window-formats-<version>.patch

Nyasynth (issue #50) still crashed the DAW after the sRGB fix above, with the
same `Could not create OpenGL context: CreationFailed(())` panic, on Ubuntu
Studio 26.04 (KDE Plasma, so a Wayland session) with an RTX 3060.

On Xwayland, NVIDIA's EGL gives every config with alpha bits a 32-bit visual
and none the screen's 24-bit one (`eglinfo -p x11` on the Xwayland display:
alpha-8 configs have visual 0x65, depth 32). winex11 lets only screen-depth
visuals draw to windows, so no window format had alpha at all. baseview asks
for 8 alpha bits by default, gets no format and panics; wined3d's backbuffer
search logs `Trying to locate a compatible pixel format because an exact match
failed` and draws without alpha (MIDI Mutator's missing text came with that
line). NVIDIA refuses a 32-bit config on a 24-bit window (`EGL_BAD_CONFIG`),
so the window has to be 32-bit.

The patch lets 32-bit visuals draw to windows only when the display has no
alpha format at screen depth (decided once from the EGL configs). On Xorg
(NVIDIA or Mesa) there are such formats and nothing changes: same list, same
choices. The 32-bit GL window is a child of the toplevel, which keeps the screen
depth, so a program that leaves alpha at 0 is still shown opaque.

Reproduce without a Wayland session: `weston --backend=headless --renderer=gl
--xwayland --socket=<name>` with a private `XDG_RUNTIME_DIR` gives an Xwayland
display on NVIDIA. Tested there with a program that follows baseview's steps
(0 formats before; a format, a 3.2 core context and sRGB conversion after), a
window cleared with alpha 0 (shown solid), and a d3d9 device on wined3d with an
A8R8G8B8 backbuffer (the failed-match line is gone). Upstream (master,
2026-12-13) still has the depth check; check again at the next Wine bump.

That test used a toplevel window, and that was the mistake: see the next patch.

## winex11-zzzzzzzzz-argb-client-copy-<version>.patch

After 0.1.254 the same computer (RTX 3060, KDE Plasma on Wayland) sent Works?
reports for Arturia's Analog Lab, ARP 2600 V3, Acid V and Emulator II V and
for Audio Damage's Grind: all closed at once, every log ending in
`X Error of failed request: BadMatch (invalid parameter attributes)`, `Major
opcode of failed request: 62 (X_CopyArea)`. Nyasynth's next log on #50 ended
the same way.

A GL *child* window is always drawn off-screen (`needs_offscreen_rendering`)
and `X11DRV_client_surface_present` copies it into the toplevel with a GDI
blit, which is an `XCopyArea` between the two X drawables. `XCopyArea` needs
the same depth on both sides; the depth check the previous patch relaxes was
there for exactly this ("so that we can copy child windows on-screen using
XCopyArea()"). A 32-bit child in a 24-bit toplevel fails on every present.

The patch keeps the 32-bit formats and makes the copy work: when the client
window's visual depth is not the screen's, present first copies the window
into a screen-depth pixmap with XRender (`PictOpSrc`, alpha dropped, so the
window stays opaque) and blits from that pixmap as before. Windows at the
screen depth, which is every window everywhere except NVIDIA on Xwayland, take
the old path unchanged.

Reproduce: the headless weston above, and a mingw program that picks an 8-bit
alpha format with `wglChoosePixelFormatARB` for a `WS_CHILD` window and swaps a
few frames. Before: BadMatch on X_CopyArea, exit 1 (a toplevel runs fine).
After: it runs, and `xwd -id <toplevel>` shows the child's colour solid over
its whole area, also on frames cleared with alpha 0. Mesa (Xvfb) same as before.

## wbemprox-msft-netadapter-<version>.patch

Mastering The Mix's Installer Manager (a Works? vote, 2026-12-13) would not
activate: error 28, "enable the network adapters". Its `TurboActivate.dll`
(wyDay) asks WMI for the hardware network adapters in `root\StandardCimv2`:

    SELECT DeviceID, PermanentAddress, PNPDeviceID FROM MSFT_NetAdapter WHERE
    (InterfaceType = 6 OR InterfaceType = 71) AND NOT NdisPhysicalMedium = 10
    AND NOT PNPDeviceID LIKE "ROOT\\%"

Wine has the namespace and no class in it, so the query returns nothing. (Wine
bug 50256 was the older TurboActivate query on `Win32_NetworkAdapter`, fixed in
Wine 6.1; the strings of the current DLL show both, and the two `MSNdis_*`
queries in `root\wmi`.)

The patch adds the class from `GetAdaptersAddresses`. Interfaces the host made
in software (Docker and other bridges, veth, libvirt, LXD, VPN tunnels: told
by name) are listed the way Windows lists virtual adapters, `Virtual` and with
a `ROOT\` device id, so the query returns only the machine's own adapters and a
fingerprint built from it does not change when a container starts.

Tested with the query from a small COM client (`IWbemServices::ExecQuery`): 0
rows on stock 11.17, the Ethernet and Wi-Fi adapters with the patch. Not
upstream (checked master 2026-12-13); file the evidence, not the patch. 64-bit
only: the programs that asked are 64-bit.

## winex11-zzzzzzzzzz-owned-fullscreen-popup-unmanaged-<version>.patch

Komplete Kontrol's menus flashed and closed again, this time with the VST3 in
StageRig (2026-12-15). The standalone program was fixed in November with the
per-program `Managed=N` setting (`vstenv/unmanaged.py`), but Wine's per-program
settings go by executable and the plugin runs in `yabridge-host.exe`.

Watching `_NET_ACTIVE_WINDOW` and new top-level windows on the desktop while
the user clicked showed the same thing as in November, twelve times in a row: a
1920x1080 `PopupMenuWindow` (`_NET_WM_WINDOW_TYPE_DIALOG`,
`_NET_WM_STATE_FULLSCREEN`, transient for the plugin's Wine window) appears,
the window manager activates it, activation snaps back to the host 60 ms later
and the window is gone.

`is_window_managed()` manages a full-screen `WS_POPUP`. The patch leaves one
unmanaged when it has an owner and no caption or thick frame, before the
"activated windows are managed" rule, so every program that draws menus this
way is covered, as a plugin or not. A full-screen window with no owner (a game)
is managed as before.

Test: a mingw program that shows a full-screen `WS_POPUP` owned by its main
window (or with no owner, "game"), on Xvfb with metacity. Before: the owned
popup is managed and becomes `_NET_ACTIVE_WINDOW`. After: it is
override-redirect and not activated; the unowned one is unchanged.

## opengl32-single-buffer-no-front-copy-<version>.patch and winex11-zzzzzzzzzzz-egl-single-buffer-preserved-<version>.patch

FluxCenter (Flux::'s product manager; a Works? report, 2026-12-15: "licence",
its log ending right after "initialized") showed its menu bar and a black
window. It draws with OpenGL into a **single-buffered** pixel format and calls
glFlush, then SwapBuffers, every frame. A second start quits at once: its
single-instance check finds the first, which explains the short log.

Wine 11 emulates the front buffer with the EGL surface's back buffer:
`flush_context` swaps, then blits `GL_FRONT_LEFT` back into the back buffer.
On Mesa an EGL window has no readable front buffer after a swap, so the blit
brings back an undefined (black) buffer and the next swap shows it. Wine 11.17's
own files do the same; upstream master still blits unconditionally.

winex11 now creates single-buffered EGL window surfaces with
`EGL_SWAP_BEHAVIOR = EGL_BUFFER_PRESERVED`, and opengl32 skips the blit when
`eglQuerySurface` says the surface preserves. NVIDIA refuses preserved swaps
(`EGL_BAD_MATCH`) and reads the front buffer back correctly, so it keeps the
blit; double-buffered drawables and GLX are unchanged. `opengl32.so` (the unix
half) is shipped for this.

Test: a mingw program with a single-buffered format (`ChoosePixelFormat`
without `PFD_DOUBLEBUFFER`) on a toplevel window with a menu, glClear, glFlush,
SwapBuffers in a loop; `xwd -id` the window. Mesa (Xvfb): black before, its
colour after. NVIDIA (headless weston Xwayland): its colour before and after.
Double-buffered: unchanged on both. FluxCenter 25.11 (installed from its
extracted MSI with `SETUPEXEDIR` set; the bootstrapper's `/exenoui /qn` still
shows Bonjour's wizard) draws its licence screen after the fix.

## winex11-zzzzzzzzzzzz-override-redirect-utility-type-<version>.patch

Valhalla Supermassive's Mode menu closed the moment it opened in REAPER on Mango,
a wlroots compositor (#54, 2026-12-21). The reporter's `_NET_ACTIVE_WINDOW` spy
showed REAPER's window, then on the click `0x200005`: 1x1, override-redirect, no
name, owned by the first X client. That is wlroots' `no_focus_window`
(`xwayland/xwm.c`, `xwm_create_no_focus_window`), which wlroots makes the active
window when keyboard focus goes to no X window. So the compositor took focus from
REAPER as the menu mapped, and JUCE closed the menu it had lost focus for.

`set_style_hints()` types every window, override-redirect ones too, `NORMAL`, or
`DIALOG` when owned. `wlr_xwayland_surface_override_redirect_wants_focus()` is
false only for COMBO, DND, DROPDOWN_MENU, MENU, NOTIFICATION, POPUP_MENU, SPLASH,
DESKTOP, TOOLTIP and UTILITY, so a compositor that asks it (Mango does on map)
focuses Wine's menus. The patch types unmanaged windows `UTILITY`. mutter maps an
override-redirect UTILITY to OVERRIDE_OTHER, as it did NORMAL and DIALOG; KWin
and other X window managers do not manage override-redirect windows at all.
Not upstream (checked master, 12.0-rc3).

Test: `scratchpad sw/t/pop.c` (an owned `WS_POPUP|WS_SYSMENU`, `WS_EX_TOOLWINDOW`
popup shown `SW_SHOWNA`, as JUCE makes its menus) on Xvfb, `xprop
_NET_WM_WINDOW_TYPE` of its X window: DIALOG before, UTILITY after, override
redirect both times, owner keeps focus both times. Mango itself was not run here;
the reporter confirms.

## winex11-zzzzzzzzzzzzz-xinput-vanished-device-<version>.patch

The Spitfire Audio app closed after an hour, just after it finished installing
Kepler Orchestra (auto log 2026-12-22, CachyOS, KDE Wayland, exit code 1). The
log ended with three identical `X Error of failed request: XI_BadDevice`,
`X_OpenDevice`, device `0x13d`: three Wine processes died on the same request.

`X11DRV_RawButtonEvent()` and `X11DRV_DeviceChanged()` call
`update_device_mapping()` for the event's source device, which opens it with
`XOpenDevice` to read its button map, with no error expected. When the device is
gone by the time Wine reads the event (Xwayland adds and removes devices as the
compositor's seat changes; id 0x13d shows a lot of that), the server answers
BadDevice, Wine's handler passes it to Xlib's default one, and that exits. Raw
button events are selected on the root window by every thread whose window has
the X focus, and device-changed events by every thread, so each Wine process of
the program sees the same click. The patch expects errors around the open, the
button-map query and the close, and keeps the previous mapping. wintab's
`set_button_state()` had the same unguarded `XOpenDevice` and then passed the NULL
device on; it is guarded the same way (the device is still not closed there:
`XCloseDevice` would drop the tablet event selection). Not upstream (checked
master 2026-12-22: same code).

Test: `scratchpad xvan/vanish.c` on Xvfb creates a master pointer, sets it as its
client pointer, clicks through its XTEST slave and removes the master at once.
With the focus on notepad (`xdotool windowfocus`), the shipped winex11.so (v0.1.292):
notepad exits with the same XI_BadDevice / X_OpenDevice message. Patched: notepad
stays after three such clicks, and an ordinary click still opens its File menu.

## winex11-zzzzzzzzzzzzzz-xwayland-drag-warp-offset-<version>.patch

WideFire's knobs "turn far too fast" (auto report 2026-12-23, Bitwig, KDE
Wayland). Its knobs drag endlessly: after every move the plugin puts the pointer
back where the drag started (`SetCursorPos`) and turns the knob by the distance
from there. On Xwayland the compositor owns the pointer and does not move a
visible one; Xwayland still reports it at the warp target (`XQueryPointer`, and a
motion event Wine drops as older than the warp) until the next real move, which
comes from where the pointer really is. Each move is then the whole distance
from the start again and the knob speeds up with the distance: on real Xwayland
(Mango in docker, relative moves through the virtual-pointer protocol) a
20-pixel drag took WideFire's Harmonics from 100% to 188%, steps of 0.008, 0.016,
... 0.080 instead of 0.008 each. WideFire shows a visible up/down arrow during the
drag; Xwayland only emulates a warp for a hidden pointer (by locking it).

On Xwayland (`XWAYLAND` extension), while button 1-3 is held and the last cursor
set on a window is not the empty one, `X11DRV_SetCursorPos` does not warp. It
keeps `target - real pointer position` as an offset that motion, enter and
release events and `GetCursorPos` add, and drops it after the last button is
released (or when a new drag starts). A hidden pointer and plain X servers are
not affected. Not upstream (same code in master, 2026-12-23).

Test: `m54/t2/ab.sh <winex11.so> <tag>` (REAPER + WideFire VST3 on Mango's
Xwayland, five 2-pixel relative moves): shipped driver `0.508 0.524 0.548 0.58
0.62`, patched `0.508 0.516 0.524 0.532 0.54`; the offset is dropped on release
and a second knob then drags from where it is. A winex11.so built on the dev
machine (GCC 15) drew WideFire black with or without this patch, so the drag was
re-checked with the CI build.

## server-device-names-below-driver-<version>.patch and ntoskrnl-device-file-name-and-partial-mdl-<version>.patch

Steinberg's eLicenser Control Center could not read the USB-eLicenser key
(2026-12-13). Its driver (SYNSOPOS, loaded into winedevice) and the program talk
over named pipes below the key's device interface: the program opens
`\\.\usb#vid_0819&pid_0101#...#{guid}\PIPE00`, and on Windows the I/O manager
opens the device and puts `\PIPE00` in `FileObject->FileName` for the driver,
which picks the pipe by it. Wine's object lookup stopped at the device with a
name left over and failed the open (`STATUS_OBJECT_NAME_NOT_FOUND`).

server: when `open_file_object` fails that way for a name of the form
`\??\<something with a '#'>...{guid}\<more>` (a device interface name with more
after it), the interface is looked up alone, and if it is a device a driver
serves (not a unix device), that device is opened and the create request carries
the rest of the name as its data. Only interface names: a first version took any
name below any driver's device (a `lookup_name` on the device), which made
`\\?\Volume{...}\path` "open" mountmgr's volume device instead of failing
(kernel32 file.c:1572) and changed `CreateNamedPipe` with a relative name
(pipe.c:193, through `\??\C:`). In 11.17, opening a device does not wait for the
driver's create to finish, so this cannot be filtered on the driver's side.
NtQueryObject still names the device alone (Windows asks the driver; Wine does
not).

ntoskrnl: `dispatch_create` copies that data into `FileObject->FileName` (pool
memory, freed with the file object in `dispatch_free`), and `IoBuildPartialMdl`
is implemented (the driver splits a transfer into parts with it; it was a stub
that crashed). The first version freed the name from a release callback on the
file type, which kept `ObDereferenceObject` from releasing the server's object:
file objects leaked on every open.

Not upstream (checked master 2026-12-22: nothing opens a name below a device,
and `IoBuildPartialMdl` is still a stub). Master now waits for the driver's
create (an `fd_ops->create` async in `open_file_object`), so at the next Wine bump
the server part needs rebasing onto that. Test: Wine's conformance tests (ntoskrnl, ntdll om/file/pipe,
kernel32 file/pipe, hid, dinput hid/joystick8/hotplug) in fresh prefixes give
the same failures with and without the two patches; counts differ only where
they differ between two runs of stock Wine. A local addition to the PnP test
(driver_pnp.c records `FileName` at create, an ioctl returns it) opens
`<interface path>\PIPE00` and `\a\b`: stock Wine fails both with error 2;
patched, the driver gets `\PIPE00` and `\a\b`, and the device itself an empty
name. 30,000 opens and closes of a subname leave winedevice's and wineserver's
memory flat. The eLicenser Control Center itself still stops later, inside its
copy protection (a POSException in SYNSOACC), which is not Wine's to fix.

## dcomp-zzzzzz-rgba-render-target-copy-<version>.patch

Komplete Kontrol 3.5.5 (standalone) started but showed no window, and its log
repeated, once a frame:

```
err:dcomp:create_bgra_surface_from_rgba Failed to create a SRV, hr 0x80070057.
err:dcomp:do_composite_dxgi_surface Failed to convert DXGI_FORMAT_R8G8B8A8_UNORM surface to DXGI_FORMAT_B8G8R8A8_UNORM, hr 0x80070057.
```

It draws into a composition swap chain in `DXGI_FORMAT_R8G8B8A8_UNORM`. The
swap chain's buffers are created with `DXGI_USAGE_RENDER_TARGET_OUTPUT` only,
that is `D3D11_BIND_RENDER_TARGET` without `D3D11_BIND_SHADER_RESOURCE`, so the
shader resource view that the RGBA-to-BGRA conversion reads through could not
be created, and nothing was ever composited. BGRA content does not go through
the conversion, which is why the other DirectComposition programs were fine.

When the source texture cannot be bound as a shader resource (or is
multisampled), the patch first copies it (or resolves it) into a texture that
can, and converts that.

Tested with a small program that does the same thing (an RGBA composition swap
chain with render-target-only buffers, cleared red, as the content of a visual
on a window target), Wine's d3d11 and the patched dxgi, as vstenv runs programs
that import dcomp.dll: before, the window stayed black with exactly the two
errors above; after, it is red with no errors. The BGRA control drew in both.
dcomp.dll was built from a tree made the way CI makes it (wine-staging, then
every patch here in order).

## crypt32-auth-attr-order-a358d7ec-<version>.patch

Upstream Wine commit a358d7ecf13b ("crypt32: Preserve authenticated attribute
order when verifying signatures", Wine bug 60231), carried unchanged until
vstenv moves to Wine 12, which has it. Drop it then.

FL Studio 2026 stopped at start with "The validity of the program could not be
verified. Please reinstall it and try again." It checks its own files with
`WinVerifyTrust`, and Wine answered `TRUST_E_CERT_SIGNATURE` (0x80096004) for
FLEngine_x64.dll. The signature is valid: checked on Linux with the signer's
certificate, over the signed attributes as they are stored. Wine re-encoded the
decoded attributes before hashing them, and its encoder sorts a SET OF into DER
order; Image-Line's signing tool stores the four attributes in another order, so
Wine hashed different bytes than were signed. The commit keeps the stored order
when verifying.

Tested in a scratch setup with FL Studio 2026.2.3: before, the error above;
with this crypt32.dll, both of its checks (FL64.exe, FLEngine_x64.dll) return 0
and FL Studio opens. Also built for 32-bit, as 32-bit installers check
signatures the same way.

## winealsa-subscribable-midi-ports-<version>.patch

FL Studio 2026 showed "The driver was not enabled" for two MIDI inputs,
"PipeWire-System - input" and "PipeWire-RT-Event - input". PipeWire's own ALSA
sequencer ports have the READ and WRITE capabilities but not SUBS_READ or
SUBS_WRITE: nobody else may connect to them. Wine's `port_add` lists any port
with READ as an input and any with WRITE as an output, so `midi_in_open` then
failed in `snd_seq_connect_from` (MMSYSERR_NOTENABLED). An output to such a port
opened, but Wine sends only to subscribers, so it never delivered anything. The
same is true of JUCE programs' own receive ports (StageRig's), which have WRITE
without SUBS_WRITE.

The patch lists an input only with READ and SUBS_READ, an output only with
WRITE and SUBS_WRITE (what `aconnect -i` / `aconnect -o` show). It also undoes
a failed input open: Wine left `midiDesc` set, so every later open of that
input said MMSYSERR_ALLOCATED, until the program was restarted.

Hardware MIDI ports (kernel clients) and Midi Through have all four bits and
are listed as before. Checked with a winmm test program in a scratch setup on
PipeWire: before, inputs PipeWire-System and PipeWire-RT-Event failed to open
(3, then 4 on the second try) and five outputs were listed; after, Midi Through
is the one input and output, and it opens and reopens.

The unix half (winealsa.so) is the part rebuilt, so the second configure in the
build script no longer passes `--without-alsa` and needs libasound2-dev.
Upstream master lists ports the same way as 11.17 (checked 2026-12-25).

## dcomp-zzzzzzz-layered-window-alpha-<version>.patch, win32u-zzz-composed-layered-window-<version>.patch

Komplete Kontrol 3 (Qt 6.8): choosing another plugin covered the screen with a
black window, only the menu showing. Its menus are Qt Quick popups in a layered
window the size of the screen (WS_POPUP, WS_EX_LAYERED | WS_EX_TOPMOST |
WS_EX_TOOLWINDOW) with a premultiplied composition swapchain. On Windows the
desktop shows wherever that picture is clear. Our compositor blended the picture
onto the window with GDI; the window has no alpha of its own then, so the clear
part came out black.

dcomp: such a window (layered, top-level, no frame, first drawing visual a
premultiplied swapchain, no colour key) gets its frame composed over nothing and
handed over with UpdateLayeredWindowIndirect. Only a changed frame is sent, and
one in fifteen ticks in any case. While hidden it is given a clear frame once, so
it does not come up with an old picture. Other windows take the old path. Also: a
display that reports a refresh rate of 0 or 1 ("default") counts as 60 Hz; 1 made
the compositor draw once a second (Xvfb).

win32u: Wine refuses UpdateLayeredWindow while SetLayeredWindowAttributes is in
force, as Windows does for a program's own call; Qt sets an opacity with it, so
dcomp passes a private flag (0x80000000) that skips the refusal. A window that
took such a frame keeps its surface when the opacity changes: the driver replaced
it with an opaque one, black until the next frame. The two patches belong
together; dcomp falls back to the old path if win32u refuses.

Tested in a scratch setup with Komplete Kontrol 3.5.5, with and without a
compositing window manager: before, the "+" menu blacked out the screen; after, the
menu, its submenus and the Preferences drop-downs show over the window, a click
outside closes them, Dexed loads from the menu, and reopening eight times, filmed
at 60 frames a second, showed no black frame. Upstream's dcomp is a stub.

## d2d1-zzzzzzz-triangulation-ends-<version>.patch

Serum 2's wavetable editor froze the DAW (issue #57): "virtual_setup_exception
stack overflow 1920 bytes". Known upstream as bug 60115, unfixed on 2026-12-26.
Serum fills a shape without area whose points mix 0.0 and -0.0. d2d1 sorts and
looks up points by value, where the two are equal, but removed duplicates with
memcmp(), where they are not. A point left in twice sends `d2d_cdt_insert_segment`
round in circles, by recursion, until the thread's stack is used up. Wine then
ends the thread and the DAW waits for it.

Points are now compared by value everywhere. `d2d_cdt_insert_segment`,
`d2d_cdt_cut_edges` and `d2d_cdt_fixup` are loops instead of recursion, each with
a limit that a valid triangulation cannot reach; past it the one shape fails. A
point that is not found (not a number) fails the shape instead of being read
from NULL. Splitting overlapping curves also ends: a curve that leaves its chord
by less than 1/65536 of its coordinates counts as a line (512 curves on one spot
never returned).

Tested with 6000 generated shapes, with and without curves. Before: 211 crashes
with the message above, one hang, 304 refused. After: none of these; the 5471
shapes that worked before give the same triangles bit for bit, two more the same
number and area, and eleven whose triangles could not be read out now can be.

## d2d1-zzzzzzzz-gradient-alpha-<version>.patch

Serum 2's envelope fills were solid white and bright cyan where they should fade
(issue #57). Gradient stops have straight alpha, but the pixel shader handed
their colour to the blender as if premultiplied, so a white gradient at 25 % drew
pure white. Solid brushes were right. The colour is multiplied by its alpha after
interpolation. Pixel test on a dark grey ground: white at 25 % as a gradient was
ffffff, now 585858, the same as the solid brush; opaque gradients are unchanged.
Upstream master had the same code on 2026-12-26.

## d2d1-zzzzzzzzz-layers-and-smooth-fills-<version>.patch

A Works? report on Baby Audio's BA-1 FX Strip (JUCE 8): odd marks when the mouse
moves over a slider, and oddly drawn oscillator shapes. Both reproduced with the
trial, and both are gaps in Direct2D.

Layers. Over a slider its name fades out and its value fades in, each in a layer
with an opacity. PushLayer and PopLayer were stubs but for one opacity brush, so
both were drawn in full, on top of each other. A layer now has a surface of its
own, limited to what it can touch, and PopLayer puts it on the target through the
layer's shape, opacity and opacity brush. This replaces the code of
`d2d1-zz-layer-opacity-mask` (Cubase's menu icon, drawn to a WIC bitmap as Cubase
does: 0 of 169 pixels wrong). Layer options are still ignored.

Fills. A pixel was either in a shape or not, so letters and symbols with lines
thinner than a pixel had pieces missing. The part of each pixel that a fill covers
is worked out exactly from its triangles and curves, on the CPU, and drawn as
rectangles that carry their coverage. A first version used an opacity mask texture
per shape; Squash draws some 20,000 small ellipses a second and went from 132 % to
593 % of a core. This one is at 103 %. Aliased mode, the copy blend, whole-pixel
rectangles and upright ones over 65536 pixels are filled as before.

Outlines (DrawGeometry) are not smoothed. Cubic curves are still approximated by
too few quadratic ones: a crescent of 405 square pixels came out at 292 before and
300 now.

Checked: 46 pixel tests of layers (nested, empty, left open, a collapsed transform,
192 dpi, alpha-only and opaque targets) and of coverage; the areas of an ellipse and
a rounded rectangle to 0.2 %; memory level over 79200 fills and layers. BA-1 and
BA-1 FX Strip as programs, and the FX Strip, Squash, Serum 2 and Janggo in REAPER
(the last three look as before). CPU, all on Xvfb without a GPU: BA-1 at rest 38 %
before and after, 156 % and 190 % with the mouse racing over its sliders. An ellipse
400 pixels wide takes 440 us against 73 there; not measured on a GPU. Not tested:
Serum's own editor pages (no content here) and Cubase.

## dcomp-zzzzzzzz-foreign-window-surface-<version>.patch

Splice INSTRUMENT flickered between its interface and its loading picture, as a
program and as a plugin. The interface is a WebView2 page: the browser's GPU process
composes it into a window inside the program's. The program's window surface covers
its whole top-level window and still held the loading picture under the page, so
every repaint of the program (a JUCE 8 window is composed sixty times a second)
copied that over the page until the browser's next frame.

Wine's server leaves a child out of the surface when it is known to be drawn by
other means (an OpenGL or Vulkan window), but adds a child of such a window again
unless it is one too. The compositor now says it about every window from its target
up to the top-level one when that belongs to another process, then has the program
compute its surface's region again. It looks about once a second, because the
browser moves its window into the program's after making it.

Measured on Xvfb, frames changed at rest: 89 to 154 of 240 before, none after; the
plugin in REAPER 31 of 180 before, none after. Hover, resize, minimize and restore
checked; CPU the same.
