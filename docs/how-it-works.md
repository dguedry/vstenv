# How vstenv works

The technical background behind [VST Environment](../README.md): what each
vendor's software does under Wine, what the app does about it, and how the
pieces fit together. You don't need any of this to use the app.

- [What needs help, and why](#what-needs-help-and-why)
- [Tested in detail](#tested-in-detail)
- [The app in detail](#the-app-in-detail)
- [Installing downloaded files in detail](#installing-downloaded-files-in-detail)
- [How it works](#how-it-works)
- [Why it is not on Flathub](#why-it-is-not-on-flathub)

See also [the command line](command-line.md), [development](development.md)
and [the Wine patches](../patches/wine/README.md).

## What needs help, and why

Wine runs most Windows programs as they are. A few of these vendors' programs
need extra handling under Wine, some of it patched Wine DLLs where the program
relies on parts of Windows that Wine has not finished. Each item below is what
the program does and what the app does about it.

- **Native Instruments (Native Access).** The storefront is an Electron app.
  It runs on the files NI ships, unedited, so it updates itself as it does on
  Windows. Around it the app does four things: it extracts the files from NI's
  installer, installs the NTK daemon from NI's own files (Native Access cannot
  do that itself under Wine) and again whenever an update brings a newer one,
  keeps Native Access off DirectComposition so its window is smooth with the GPU
  on, and registers the `native-access://` browser sign-in handler. Installs
  made by older versions of this app, which edited the bundle to switch
  self-updates off, get NI's files back at the next setup pass.
- **Kontakt, Absynth and other NI products.** Their InstallAware installers
  unpack the payload and then stop making progress, some idle, some spinning on
  a Wine stub. The app ends the stuck installer and copies the already-unpacked
  files into place, works out where they go from the payload itself when the
  installer never got far enough to say, and writes the registry and
  installed-products records Native Access and Kontakt look for. It does this
  while Native Access is still open.
- **IK Multimedia (IK Product Manager).** Also Electron. Its os-info module
  parses the output of `ver` and fails on Wine's format, and it needs GPU
  acceleration disabled; the app makes two edits to its bundle and launches it
  with `--disable-gpu`. Sign-in uses your IK username, not your email. When it
  downloads a product it launches the installer with a command line Wine's shell
  rejects, and each failed attempt opens a browser tab; the app runs the
  downloaded installer through its own installer path instead. Its UI is loaded
  live from ikmultimedia.com and calls out to the system browser for its own
  in-app links (the logo, My Products, the user area), so ordinary clicking opens
  a stream of tabs; the app patches the bundle to keep IK's own links in the
  window, and other links still open in the browser. Its own zip extraction can
  also stop partway under Wine, leaving a truncated installer that fails its
  integrity check ("the setup files are corrupted"); the app re-extracts the
  installer from the downloaded zip and checks its size before running it.
- **Steinberg.** The installer chain is Java/JavaFX and .NET: the Download
  Assistant runs a .NET Install Assistant whose PowerShell steps are signed for a
  Windows trust check that fails under Wine, so it declines to install
  Steinberg's own packages; the app installs Wine Mono and unpacks and runs the
  packages itself. The Activation Manager stores its sign-in token with a
  credential attribute Wine used to discard, so sign-in was lost on each restart;
  a patched advapi32.dll keeps it. HALion, Cubase and Dorico of the current
  generation draw with Direct2D and DirectWrite onto a DirectComposition surface.
  Wine has Direct2D and DirectWrite; DirectComposition is only partly implemented
  and the GUI does not fall back without it. The app ships a patched dcomp.dll,
  gives these programs Wine's own Direct3D, and installs a Segoe UI font family
  so their dialogs have text.
- **A program that runs but never shows a window (GNOME).** Not a Wine or
  vstenv problem: mutter can get a window stuck in `unmanaging` — its
  "Application is not responding" dialog throws on a window that has no surface
  yet — and from then on it answers every Wine map request with
  `WM_STATE=Iconic`, so Wine minimises the window off-screen. It lasts for the
  rest of the session and affects every Wine window, so the next program looks
  broken too. Nothing in the prefix can fix it; logging out and back in does.
  Health reports it (`journalctl --user -b | grep -c meta_window_can_ping` is
  the direct check), and an install started while the shell is wedged says so
  rather than appearing to hang.
- **A WebView2 window that never paints at all.** Distinct from the
  half-drawn flicker the presentation flags fix: the window downloads its page
  and then stays blank, white turning black, taking no input. Reported on
  Fedora 44 with the niri compositor (Wayland/XWayland) on an AMD RX 9070 XT,
  where software GL rendered it correctly. Switch on **Health ▸ Repair ▸ Store app
  windows stay blank on this computer** (or `vstenv webview2 software-gl on`)
  and start the app again: every WebView2 host gets
  `--use-gl=swiftshader --enable-unsafe-swiftshader --disable-gpu`, with no
  setup run needed. Off by default because it costs GPU rendering and these
  apps paint fine on hardware elsewhere; the app says so when it starts one of
  them, and Health shows the setting. `VSTENV_WEBVIEW2_SOFTWARE_GL=1`
  overrides it for a single run.
- **Roland (Roland Cloud Manager).** A Qt 6 application delivered by a Qt
  Installer Framework setup, and both halves need help. The setup answers every
  command with "Unknown exception caught." because Qt asks WinRT for network
  information that Wine stubs, so the app disables `netprofm` and drives the
  install from the command line, which is what the setup's own interface cannot
  do here. The installed Manager then dies at window creation unless Qt is told
  to use the windows platform theme — and Wine does not pass `QT_*` into the
  Windows environment at all, so the app sets `WINEQT_QPA_PLATFORMTHEME`, which
  arrives as `QT_QPA_PLATFORMTHEME`.
- **iZotope (Product Portal).** Its own installer launches the Portal and
  leaves it running; the Portal's Electron main crashes under Wine and a
  supervisor relaunches it every few seconds, and that churn starves the Wine
  session until unrelated plugins deadlock. The app ends that loop when the
  install finishes. The Portal's window is Chromium's, so it keeps DXVK rather
  than the DirectComposition patches.
- **Arturia (Arturia Software Center).** Runs as it is. Its installer refuses
  to replace a plugin a DAW has loaded ("Cannot start installation. Files are
  in use."), so it is started through the app rather than a desktop shortcut,
  and Health lists the plugins currently held open.
- **Jamstix 4's plugin editor (Rayzoon).** The editor is drawn by a FireMonkey core
  that the plugin starts. It needs a DPI-aware host, or it opens a warning in a form
  nobody can see and waits there, and the plugin stays on "Jamstix is loading...".
  It needs Wine's stub `rtscom` out of the way, or FireMonkey stops on an error and the
  plugin reports "Cannot communicate with core GUI ID=2". And it needs its GDI+ canvas,
  since nothing draws on the Direct3D path. The app gives Jamstix's host these three
  settings and no other plugin's.
- **JUCE 8.0.13 plugins that look for Wine (Minimal Audio's Squash, Morph EQ...).**
  JUCE 8.0.13 and later ask for Wine's `wine_get_version` export and change how
  they draw when they find it. Under that path Minimal Audio's plugins show an
  empty gray card with no way to sign in. A patched `ntdll` hides that one export
  from a process that sets `WINE_HIDE_WINE_VERSION=1`, and the app sets it only for
  the hosts of Minimal Audio's plugins. It cannot be set for every plugin: PACE/iLok
  fails to start without that export. For another plugin with the same symptom, try
  *Hide Wine from the plugin* in its Troubleshoot dialog. Plugins in a yabridge group
  and 32-bit plugins do not get it.
- **Readouts that smear when they change (Squash, Morph EQ).** JUCE 8 clears a
  cached image by filling it transparent in Direct2D's copy blend mode, which stock
  Wine ignores, so each repaint landed on the last. A patched `d2d1` honours copy
  mode. It applies to every program, but only changes a draw when the program asked
  for copy mode.
- **Minimal Audio (Minimal Hub).** Its Windows download is not an installer:
  `Minimal Hub.exe` is the program itself, a Tauri app whose whole window is a
  WebView2 control. The app recognises the file and installs it as a program
  (copied into Program Files, with a desktop menu entry as well as the app's
  manager row — it needs nothing at launch, unlike the other managers)
  instead of running it as a setup. Its window comes up solid black under
  Wine, even with the presentation flags every WebView2 host gets, on
  hardware where Audio Modeling's Center renders fine, so the app switches
  this one program to software rendering through the same policy key; the
  sign-in page then draws normally. The Hub installs its products through
  PowerShell: it writes a script of `Start-Process` lines (each product's
  Inno Setup installer, run silently) and asks PowerShell to run it elevated.
  Wine's PowerShell is a placeholder that reports success for everything, so
  the Hub believed every install had happened and deleted the download. The
  app's PowerShell replacement (see Softube below) now carries `Start-Process`
  out, on the command line and in a script, so the Hub's installs land.
- **Softube (Softube Central).** Wine's own `powershell.exe` is a placeholder
  that runs nothing and reports success for every command. Softube's installers
  ask PowerShell whether Softube Central is running, take that success as
  "yes", and stop at "Softube Central cannot be closed". Its Installer Helper
  uses PowerShell scripts to stop, replace and restart its background service,
  which the placeholder skipped, leaving "Installer Daemon is outdated". The app
  replaces Wine's placeholder with its own: questions about running programs
  get real answers, service scripts like Softube's are carried out, and
  anything else still gets the old success. Every call is logged to
  `%LOCALAPPDATA%\vstenv-powershell.log`; one it did not understand is listed
  under Health, where you can read it and send it to us. Central installs plugins through its
  daemon while it stays open; the app bridges them as they appear.
- **Waves (Waves Central).** Central asks PowerShell for its version as it
  starts and refused to open when Wine's placeholder gave no answer; the app's
  PowerShell replacement answers 5.1. Waves plugins are bundles that one
  WaveShell in the standard VST folders presents, so the products list is read
  from the bundles. Waves ties licences to a network card's address, and Wine
  also lists Docker's and VPNs' virtual ones, whose addresses change; the app
  shows Waves the real cards only. A WaveShell silently leaves out a plugin
  with no licence on this computer; the app says which ones when Central
  closes, and Health lists them. The plugins' preset browser is a web page in
  Internet Explorer's control, which needs Wine Gecko; the app installs it once
  Central is there (about 54 MB), and its Wine fixes add the WebSocket support
  that page relies on.
- **UJAM (UJAM App).** The app installs plugins through its Install Service,
  which it sets up with WinSW, a service wrapper that cannot register a service
  under Wine; the app then said "Could not connect to Installation Service".
  The app now registers such services itself, with a small stand-in that runs
  the same program as a real Windows service, after every install and while
  the program that set it up is open.
- **FireMonkey programs (Rayzoon's Jamstix 4 Manager).** Delphi's FireMonkey
  draws the whole window itself, through Direct3D 11 when it can create a
  device and its GDI+ software canvas otherwise. Under Wine with DXVK the
  Direct3D path comes up and controls vanish as the pointer moves over them,
  dialogs stay black. The app recognises a FireMonkey program by its unit
  names and disables `d3d11` and `dxgi` for that one exe before it starts (as
  an installer or an installed program), so FMX takes the GDI+ canvas, which
  draws every screen correctly.
- **JUCE 8 programs.** JUCE 8 defaults to the same Direct2D/DirectComposition
  path on Windows with no fallback, so programs built on it (for example the
  Spitfire Audio app) need the same handling. Its vblank thread also does not
  exit cleanly when the vertical-blank wait is unimplemented, which hangs the
  program at startup under stock Wine. The app detects any program or bridged
  plugin that uses DirectComposition and applies the patched DLLs and Wine's own
  Direct3D; a patched dxgi.dll makes the vblank wait return.

Many plugins need none of this. FabFilter's Total Bundle, Soundtoys 5.5 (with
its iLok licensing), and Valhalla DSP install as plain Windows programs and draw
through GDI or OpenGL, so they run untouched. Xfer's Serum 2 and iZotope's Ozone
install cleanly and draw through Direct2D, so they use the same Wine graphics
handling as the programs above. The Plugins tab labels every product that needed
work and states what it was.

### WebView2 apps (embedded Edge)

Some vendors build their app's window on Microsoft's WebView2 control (an
embedded Edge/Chromium): Orchestral Tools' SINE Player, Audio Modeling's
Software Center, Minimal Audio's Hub. The app makes four arrangements for
them, and with all four Audio Modeling's Software Center works fully, it
renders flicker-free and its login takes typing (the Hub needs a fifth,
software rendering, set for it alone — see "Minimal Audio" above):

- **The WebView2 runtime is installed on demand** when an app that needs it is
  detected; without one these apps crash at startup rather than failing politely
  (`vstenv webview2` installs it by hand; Health flags it). Some vendor
  installers bring a years-old runtime, which nothing updates under Wine: one
  older than ours is replaced, a newer one is kept.
- **A patched ole32.dll** survives the stale drag-drop target WebView2's
  embedded browser leaves behind at window teardown, which crashed these apps
  seconds after launch even with the runtime present.
- **DXVK's dummy composition swapchain is enabled** (`DXVK_CONFIG`, set for
  every launch unless you set your own): DXVK otherwise refuses the composition
  swapchain WebView2 renders through, leaving a blank white window. With it the
  embedded browser paints and takes input.
- **Full-frame presentation flags** (`--disable-direct-composition
  --ui-disable-partial-swap`) are set per app for every WebView2 host, through
  WebView2's policy registry key — the documented
  `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` variable is ignored under Wine, where
  every process counts as elevated. Chromium otherwise repaints only each
  frame's damaged region and trusts the swapchain to keep the rest, which does
  not hold here: half-drawn regions alternate and embedded video churns (the
  Center's catalog once flashed constantly; SINE's tips video was an empty
  flickering box).
- **A patched X11 driver (`winex11.so`) keeps the pointer visible.** The
  embedded browser is a separate process that sets the cursor for the host's
  window; Wine cannot resolve a cursor handle from another process, and its
  driver then left the window on the empty cursor it had set when the pointer
  entered, so the mouse vanished over the whole window (Wine bug 58922). The
  patched driver shows the theme's arrow instead — a link's hand or a text
  field's I-beam is not known on this side, so everything is an arrow, but the
  pointer is there.

Two Software Center quirks get their own fixes. Its product installs fail under
Wine: the Center passes the installer's `--mode unattended` as one mis-quoted
argument, so BitRock falls back to its GUI mode, which cannot start here (an
unknown-mode error, screen flicker, the pointer disappearing), and the Center
then deletes the download. While the Center runs, the app snapshots every
installer it downloads and finishes the install itself the moment the Center's
attempt fails — so expect the Center to report a failed install, a desktop
notification that the install went through anyway, and the product installed on
the next Refresh (leftovers: "Finish interrupted installs" or
`vstenv finish-installs`). Its once constantly-flashing window is covered by
the presentation flags above: with them it is pixel-stable and the TRY videos
play. Two first-run notes for the installed instruments: if one says
unlicensed, click **Authorize All** in the Center (its own flow would have
authorized after installing, but that flow is what fails under Wine); and a
silent SWAM instrument is usually by design — they need an expression signal
(CC11) to make sound, so raise the Expression slider in the plugin or map a
controller to it.

SINE Player's login card is native JUCE (not the embedded browser, as it long
looked). Its fields used to take every keystroke without drawing the text; the
Direct2D fixes since then (the copy blend mode among them) made editable JUCE
text fields draw, so the sign-in works as on Windows (re-checked 2026-12-02 with
SINE 1.4.3's search field). Once signed in, the bridged SINE Player plugin plays
in a Linux DAW as usual.

Two SINE rough edges remain after signing in. Close the "getting started"
video with its own ✕ before switching tabs — while it is open, tab clicks are
processed with a long delay. And a web tab (Store, My Licenses) leaves its
page stuck over the native views when you switch away: Wine does not hide the
embedded browser's window when SINE asks it to, so after visiting the Store,
restart SINE to get the Library view back. The Store itself browses fine.


## Tested in detail

Verified end to end on this setup: Ubuntu 24.04, Linux Mint 22.3 (Cinnamon) and
Fedora 43 hosts, the pinned Wine 11.17 build, plugins loaded in a Linux DAW
through yabridge, including [StageRig](https://github.com/dguedry/stagerig).

| Vendor | Manager | Verified |
|---|---|---|
| Native Instruments | Native Access 3.26 | Sign-in through the browser callback, product installs, library registration; Kontakt 8 standalone and VST3, with its libraries in a DAW |
| IK Multimedia | IK Product Manager 1.1.15 | Sign-in, product installs; IK plugin GUIs draw through DXVK |
| Steinberg | Download Assistant 1.40, Activation Manager 1.9, Library Manager 3.2 | Sign-in that survives restarts, downloads, installs through the Install Assistant, VST Sound library registration; HALion Sonic 7 standalone and VST3 in a DAW, playing and loading libraries, quitting cleanly |
| Arturia | Arturia Software Center 2.12 | Analog Lab V VST3 and VST2 bridged and playing; the Software Center's own record of what it installed is listed as products |
| Roland | Roland Cloud Manager 3.1.25 | Installs headless (its Qt Installer Framework setup cannot show its own interface under Wine) and the Manager opens and renders its sign-in page; signing in and installing Roland Cloud titles is not yet verified |
| FabFilter (no module: plain Windows installer) | Total Bundle installer, run from the Install tab | All 14 plugins bridged as VST3 and VST2, working out of the box; nothing needed patching |
| Soundtoys (no module: plain Windows installer) | Soundtoys 5.5 bundle installer, iLok License Manager | Every effect bridged as VST3 and VST2, working out of the box; iLok licensing (PACE License Support 5.10) activates and runs unchanged |
| Softube (no module: plain Windows installer) | Softube Central 3.0.0 installer, updated in place to 3.1.0; Installer Helper daemon 2.6.50 | Installs and updates itself; the Installer Helper service is installed and replaced on update; Heartbeat installed from Central, bridged as VST3 and VST2 and playing in StageRig |
| Valhalla DSP (no module: plain Windows installer) | ValhallaFreqEcho 1.2 installer | Bridged as VST3 and VST2, flawless out of the box |
| Xfer Records (no module: plain Windows installer) | Serum 2 (2.1.5) installer | Bridged as VST3 and playing out of the box |
| iZotope | Product Portal 1.4, Ozone 9 Advanced 9.13 installer | Every Ozone module bridged as VST3 and VST2, working out of the box. Installs cleanly: the app waits out the helper its installer hands off to, and ends the Electron Product Portal the installer leaves behind — under stock Wine that keeps crash-looping and starves loaded plugins until the Wine session is unusable |
| Spitfire Audio (no module: plain Windows installer) | Spitfire Audio app 3.4 | Reaches and holds its Sign In page and browses normally: the patched dxgi/wined3d/win32u give it real DXGI composition swapchains (ported from giang17/wine) that present straight into its window, where Wine's hidden-window emulation deadlocked. Draws through the same patched dcomp.dll + Wine Direct3D as any JUCE 8 program |
| Audio Modeling | Software Center 1.x (WebView2) | Signs in, downloads products, TRY videos play; its own install attempts fail under Wine (mis-quoted installer arguments), so the app rescues each download and finishes it unattended, announced by a desktop notification (nine SWAM products installed and bridged this way) |
| Minimal Audio | Minimal Hub 1.1.11 (Tauri + WebView2) | Installed as a program from its download; signs in and shows the account's library, drawn through software rendering (solid black without it); installs Squash 1.4 through its PowerShell-driven install script (carried out by the app's PowerShell replacement), bridged as VST3 and VST2. Squash 1.4 in Reaper shows its interface and its Get Started and Log In screens (it was an empty gray card before); signing in and using it not yet verified |
| Waves | Waves Central 17.1.8 | Installs, signs in, downloads and installs L2 (V11); its WaveShell is bridged and scans. A licensed plugin in a DAW not yet verified |
| KORG (no module: plain Windows program) | KORG Software Pass 1.3.16 (JUCE), TRITON 1.4.7 | Opened on "No Internet Connection" until the patched `sensapi.dll` (Wine's `IsNetworkAlive` left a stale last error); signs in through the browser, the `kchub://` callback reaching it through the handler made for any scheme a program registers; installs TRITON as VST3, VST2 and standalone. TRITON loads in StageRig (about 20 s to load) and its standalone plays |
| Rayzoon (no module: plain Windows program) | Jamstix 4 Manager 1.3.0, run from the Install tab | Opens and draws correctly through its GDI+ canvas (a 32-bit FireMonkey program: it needed the 32-bit DXVK DLLs to start and the FireMonkey override to draw); downloads and installs Jamstix 4 and audioM8 as 64-bit VST2, bridged when the Manager closes. The plugin's editor opens embedded in Reaper and takes clicks, in both of Jamstix's modes; playing a song and hearing audio not yet verified |
| Orchestral Tools (no module: plain Windows installer) | SINE Player (JUCE + WebView2) | Installs and bridges; sign-in works against Orchestral Tools' servers; the Store browses and the tips video plays; a web tab's page sticks over the native views until a restart |
| Gig Performer (no module: plain Windows installer) | Gig Performer 5 (5.3.3) installer, run from the Install tab | Installs and runs as a standalone host under Wine, OpenGL interface and all. Its window is maximized by the window manager on sight, which left Wine's idea of its position stale and the pointer landing off its targets; the app now resyncs the window as it appears, so clicks land where the pointer is |

Health lists every check behind these; when one fails it names the fix.

## The app in detail

- **Fast thread synchronization (ntsync).** Wine 11 hands NT waits (events,
  mutexes, semaphores) to the kernel's `/dev/ntsync` when the device exists.
  Otherwise every wait is a round trip through `wineserver`, which Kontakt's
  pool of worker threads pays for in CPU use and stutter. Distribution kernels
  ship the module but don't load it. A Flatpak app can't load modules, so the
  app runs `pkexec` on the host through `flatpak-spawn --host`. That single
  password prompt runs `modprobe ntsync` and writes
  `/etc/modules-load.d/ntsync.conf` (plus a udev rule for mode 0666 if the
  kernel didn't set it). The app offers this once (remembering a "no"), and
  it is also available from Health and from `vstenv ntsync enable`.
  `wineserver` opens the device only when it starts, so a session already
  running keeps the slow path until it restarts.
- **High-resolution screens.** The desktop tells X11 programs its scale through
  the X resource `Xft.dpi` (192 is 200%). Wine doesn't read it and draws at 100%,
  so plugins came out tiny. `vstenv` writes the same scale to Wine's `LogPixels`,
  in steps of 25%, and looks again whenever a program or plugin starts, so a copy
  moved to another computer or a laptop on another monitor is right too. Many DAWs
  ask every plugin for 100% whatever the desktop's scale is, and some plugins
  believe the DAW; the bundled yabridge gives those the desktop's scale instead.
  **Health → Display** or `vstenv size 150` sets a fixed size. A size already
  set with `winecfg` is kept. Some plugins ignore all this and have their own size setting.
- **Troubleshoot, per program and per plugin** — most of the fixes above are
  the same few settings turned one way or another, keyed by the program's
  exe name in Wine's registry: which Direct3D it gets (DXVK; Wine's own; none,
  so a framework that can falls back to plain Windows drawing), whether the
  window manager is kept away from its windows, and, for a program whose
  window is an embedded browser, whether that browser draws in software. The
  app detects what each program needs; when detection is wrong for something
  new, the *Troubleshoot* button on a program's row (and on a bridged
  plugin's) lets you try the other settings, with one line each on when to
  try it, and keep the one that works. Your choice sticks across setup runs;
  *Reset to detected* hands it back. Plugins have no exe of their own (they
  run inside yabridge's host), so their one setting, Direct3D, travels as a
  DLL override the host applies when it loads that plugin — reload the
  plugin in the DAW to see it. Health lists every setting in effect.
  One more setting, off by default, is `desktop_menu_colors=on`
  (`vstenv recipe set program NAME desktop_menu_colors=on`): Wine's native menu
  bar is white on a dark desktop theme (Plasma or GNOME), so at each start of that
  program the Menu, MenuBar and MenuText colours are copied from `kdeglobals`'
  window colours (Plasma) or set to GNOME's light or dark window colours (from
  `gsettings` color-scheme, else a `-dark` gtk-theme), and only written when
  they changed. `XDG_CURRENT_DESKTOP` decides which source is tried first.
  Three fixes that began as one vendor's are settings anyone can try. *Hide Wine
  from the program* (`hide_wine=on`) starts a standalone program with
  `WINE_HIDE_WINE_VERSION=1`, as *Hide Wine from the plugin* does for a plugin's
  host; never for iLok-protected programs. *Windows version it sees*
  (`winver=win7|win8|win10|win11`) writes the version for that exe alone
  (`AppDefaults\<exe>\Version`, with a marker so that only a version this
  setting wrote is removed again). For a plugin, *High-resolution screen support*
  (`dpi_aware=on`) runs its host with `WINE_DPI_AWARENESS=2`, which Jamstix 4
  needs to open its editor and gets on its own. A program has the same setting
  (`dpi_aware=on|off`, the variable set to 2 or 0 at launch), overruling what its
  manifest declares.
  The dialog also keeps *what you have tried* for each program and plugin
  (`vstenv-recipes-tried.json` in the prefix): every change with the value it
  replaced, the date, and whether it helped. *No, undo it* puts the last change
  back; `vstenv recipe show`, `helped` and `undo` do the same from a terminal. A
  shared recipe carries the list, so a maintainer sees what did not help.
  *Fix dropping files onto the plugin* is yabridge's own `editor_force_dnd`.
  yabridge already handles drag and drop in both directions (X11/XWayland),
  but REAPER's FX window registers itself as a drop target and catches files
  meant for the plugin. vstenv writes this option into a marked block at the
  end of `~/.vst/yabridge`, `~/.vst3/yabridge` or `~/.clap/yabridge`'s
  `yabridge.toml`. yabridge applies the first section that matches, so any
  section you write yourself above that block still takes precedence.
- **Recipes** — a setting that fixed something for you can fix it for the
  next person. *Share this recipe…* in the Troubleshoot dialog sends it to
  the community library (`library.stagerig.org`, the same service that keeps
  StageRig's shared sounds; `vstenv/library.py` is the client, and the API is
  described in stagerig.org's `library/SCHEMA.md`): the settings, your
  one-line description of the symptom and the facts the next person needs
  (vstenv, Wine and DXVK versions, GPU, session type, distribution). It is
  published the moment it is sent. The app fetches what the library has at
  setup and once a day (`~/.local/share/vstenv/recipes.json`, the most starred
  recipe per program, and `recipes-offered.json`, every recipe per program), so
  a recipe is offered to everyone within a day, without a release. Offered, not
  applied: the app applies by itself only what ships with it
  ([`vstenv/recipes.json`](../vstenv/recipes.json), the project's own). The
  Troubleshoot dialog lists the library's recipes for that program under *From
  other players*, the most starred first (a star is one person it worked for,
  less those who said it did not; one more people found wanting than helped by
  is not shown). *Use it* copies a recipe's settings into your own choices, so
  it goes on the list of what you tried and *No, undo it* takes it back; a
  recipe for an installer is the first option when that installer fails. *★ It
  worked* and *It did not* are your vote. From a terminal: `vstenv recipe show`
  lists the offer, `recipe use` takes it, `recipe vote` votes. Sharing and voting sign you in with
  Google once, in the browser (the same loopback flow StageRig uses: Google
  sends the browser back to a page the app serves on 127.0.0.1 for a moment,
  and the library trades the code for a session, since Google's desktop
  clients need a secret for that and the secret lives only there). Where the
  library can send mail, the sign-in dialog also offers a code by email, for
  people without a Google account: the library mails six digits, typed into
  the dialog (`library.email_start` / `email_finish`; `vstenv recipe signin
  --email you@example.org`). The address is sent to the library for that one
  mail and kept by neither side. A recipe
  can only set values from the fixed menu above — no commands, no paths —
  and the app cleans the fetched table against that menu again, so the worst
  a bad one can do is make one program draw wrong until it is reset. The
  built-in detection stays the default; a recipe narrows it for one named
  program or plugin. No recipe is needed for the vendor fixes in "What needs
  help": those are not settings.
- **A program's Wine output is kept.** Each program started from the app,
  its desktop entry or `vstenv run` writes Wine's output to
  `logs/program-<exe>.log`; the launch before is kept as `.log.1`, so reopening
  a program that crashed does not wipe what the crash said.
- **A failed install ends in things to try, not a toast.** The installer's
  output is kept (`logs/install-<file>.log`) and every attempt is journaled
  (`logs/installs.jsonl`). When one fails, the app says what the exit code and
  the output mean where it recognises them (a missing DLL by name, a Tauri
  program that is not a setup, a Qt setup's "Unknown exception caught", …)
  and lists the remedies — each a single change to how the *installer* is
  run, with one line on when it helps: run it unattended with the arguments
  its technology documents (Inno Setup, NSIS, InstallBuilder, MSI, Qt
  Installer Framework are known), tell it an older Windows, give it Wine's
  Direct3D or none, disable Wine's network-list service, or install the file
  as the program it is. The fitting ones come first. A remedy that works is
  kept for that file and offered for sharing exactly like a recipe; once
  merged, the app applies it by itself the next time anyone installs that
  file (`vstenv/recipes.json`, "installs", with `*` for a version in the
  name). *Share this failure…* files the rest — exit code, the app's reading,
  the output with your user name removed, the machine's facts — as an
  `install-failure` issue. From a terminal: `vstenv install FILE --remedy
  silent=on`, and the failure message lists the same remedies.
- **Plugins** — what each vendor's manager installed, and what is bridged for DAWs.
  Anything that only works because the app patched something carries a pill
  (*patched*, *limited*, *cannot run*) and expands to one sentence saying what
  the vendor did and what the app does about it; "What needs help, and why"
  above gathers them.
- **Opening an installer from the file manager** — the app lists itself as an
  option for `.exe` and `.msi`, so "Open With → VST Environment" installs a
  downloaded installer into the prefix with its vendor's fixes, rather than
  running it under whatever Wine the desktop would otherwise use. It is only an
  option: the app never claims the association, so whatever already opens those
  files on your machine keeps doing so, and you set the default yourself if you
  want one. The Install tab's file picker does the same thing.
- **Programs** — every Windows program in the prefix, run with the environment's
  own Wine (vendor launch fixes and per-program quirks applied); each also gets a
  desktop menu entry with its own icon (`vstenv menu`), except the vendor
  managers and installers (Native Access, the IK Product Manager, the Steinberg
  Download and Install Assistants, the iZotope Product Portal, the Arturia
  Software Center), which have no shortcut because they must be launched from the
  app so their fixes apply. While a program runs, from the app or its menu
  entry, plugins it installs are bridged as they appear (within about half a
  minute), not only after it closes. Opening a store app first shows a note to
  close it when done, which finishes its installs and bridges what is left;
  from a menu entry the note is a desktop notification.
- **Install** — per vendor: open the manager, get it from the vendor, install or
  update it from a downloaded installer, and (NI, IK) install a product from its
  own installer when the manager cannot. Plus "Install Windows software…" for
  any downloaded `.exe`/`.msi`/`.zip` (a plugin, a sound or content pack, or plugin
  files without an installer; see [Installing your plugins](../README.md#installing-your-plugins)), extra plugin folders, and finishing interrupted
  installs. When an installer
  leaves an Electron manager crash-looping under Wine (iZotope's Product Portal),
  the app stops it, so it cannot thrash the prefix and freeze loaded plugins.
- **Health** — every check with a fix, sign-in handler registration, and a
  scrubbed diagnostic report to attach to a bug.
- **The ☰ menu** — *Re-run setup / repair* (the whole setup again, safe to
  repeat; it is how fixes from an update reach an existing prefix), *Update the
  app menu* (desktop entries for the programs), *What works for other users* (the list on
  stagerig.org), and *About*. The switch for stacks where a WebView2 window
  never paints is under Health ▸ Repair (see "What needs help"): it switches
  those apps to software GL on the spot, no setup run needed; off by default
  because it costs GPU rendering.

Bridged plugins land in `~/.vst/yabridge`, `~/.vst3/yabridge` and
`~/.clap/yabridge`; point your DAW there if it does not scan them already. They
are ordinary bundles: nothing about how a DAW is started matters.

Each plugin is bridged once per format it ships: a plugin that has both a VST2
and a VST3 build appears as both, and a VST2-only plugin (some older ones, IK's
Sonik Synth) is bridged only as VST2. A host that scans only VST3 (StageRig
does; it hosts VST3, LV2 and LADSPA, not VST2) will not list a VST2-only plugin,
that is the host's format support, not a bridging failure. If a host shows a
plugin twice after an update, rescan its plugin folder so it drops stale entries.

For playing them live, check out the sister project
[StageRig](https://github.com/dguedry/stagerig): a live-performance plugin host for Linux that loads the
Windows VST3s vstenv bridges alongside native VST3, LV2 and LADSPA, a program
per sound changed from the keyboard, with each plugin in its own process.

## Installing downloaded files in detail

**Plugins without an installer.** Some developers ship a `.zip` holding the
plugin files themselves (`Plugin.vst3`, `Plugin.clap`, `Plugin.dll`). Pick the
zip (or a `.7z`, `.rar` or `.tar.*`, a loose `.vst3`, `.clap` or VST2 `.dll`, or
with "Install plugins from a folder…" an unpacked download or a `.vst3` bundle).
The app copies each 64-bit Windows plugin where Windows hosts keep them: VST3 to
`C:\Program Files\Common Files\VST3`, CLAP to `C:\Program Files\Common Files\CLAP`,
VST2 to `C:\Program Files\VstPlugins` (in a folder of its own when files it
loads sit beside it), and bridges them. Installing a newer zip replaces the old
copy. What the download carries for other systems is left out and named: macOS
bundles and `.component`s, AAX, and 32-bit builds, which the bundled yabridge
cannot bridge (it has no 32-bit host). A standalone `.exe` in the zip is not
installed.

**A zip holding an installer** (a sound or content pack, for example, with
`Install SampleTank 4 Sound Content.exe` next to its content folder) is unpacked
whole into `~/.cache/vstenv/downloads/unpacked/` and its installer is run from
there, beside its content. When the zip has several installers, you pick one.
That unpacked copy stays until you delete it, and a content pack can be large,
so delete it once the install is done.

**If an installer asks where to put the plugin**, choose
`C:\Program Files\VstPlugins` (a VST2 folder the app already scans; older IK
installers ask this). Setup pre-fills that as the default VST2 path, so most
installers propose it. VST3 plugins install to `C:\Program Files\Common
Files\VST3` on their own. Either way the app bridges the plugin to your DAW once
the installer finishes; nothing needs moving by hand.

## How it works

**One Wine for everything.** The prefix, the vendor managers, their installers
and the DAW-side plugin hosts all run the same pinned portable Wine build. Mixing
Wines is what breaks prefixes ("prefix updated by a newer Wine", installers
failing at once with mixed DLLs).

**DAWs run plugins with that Wine, with nothing on PATH.** yabridge starts its
Windows-side plugin host through `yabridge-host.exe`, a small launcher script
that runs `$WINELOADER` or else the `wine` on PATH, after setting `WINEPREFIX` to
the prefix it found the plugin in. vstenv installs that script and teaches it one
thing more: a prefix that records its wine in `<prefix>/wineloader` is run with
that wine. Setup writes the record. Every other prefix (`~/.wine`, Proton, a
Bottles bottle) has no record and behaves exactly as upstream; an explicit
`WINELOADER` still wins; uninstall the app and the launcher falls back to `wine`.
So no `wine` is placed in `~/.local/bin`, no session variable is set, and a Wine
you already have is never touched.

**Wine runs on the host, even from the Flatpak.** wineserver addresses its
clients by pid, and a DAW loads plugins on the host, so the prefix's wineserver
and every Wine process the app starts share the host's pid namespace
(`flatpak-spawn --host`, portal permission `org.freedesktop.Flatpak`). The
sandbox also needs to see every host path Wine reaches through the prefix
(Documents, sample libraries on other disks): Health reports what it cannot.

**DAWs that are Flatpaks themselves (experimental).** Such a DAW has a data
folder of its own, so it finds the bridged plugins but not yabridge; it has its
own `/dev/shm`, and it cannot start Wine on the host. Allowing one
(`flatpakdaws.py`; Health, or `vstenv flatpak-daw allow <id>`) adds to its
Flatpak override shared memory, the folder `$XDG_RUNTIME_DIR/vstenv` and the
right to contact `io.github.dguedry.vstenv.Bridge`, and links yabridge into its
data folder. Inside the DAW, yabridge's host launcher then runs a small static
helper (`tools/dawhelper`) instead of Wine. It asks that service
(`dawbridge.py`, started on demand by D-Bus in vstenv's sandbox) for a plugin
host. The service starts nothing but yabridge's launcher, for a plugin inside a
vstenv prefix, and ends the host when the helper's connection drops. The DAW
never gets `org.freedesktop.Flatpak`, which would let it run any command; the
plugins do run outside its sandbox, like every other Wine process here. yabridge's
plugin groups are refused. The narrow service is an idea from
[Cabinet](https://github.com/Mark12870/cabinet), which also runs its Wine inside
a sandbox. What was added is recorded and "undo" takes back exactly that. Log:
`logs/flatpak-daws.log`.

**Other Wines on the machine keep working.** Debian's and Ubuntu's Wine keep
their sockets in `/run/user/<uid>/wine` and refuse to start if that folder is
readable by others. Flatpaks before 0.1.99 created it that way (mode 0755) on
every launch, which broke plugins bridged with the distro Wine ("crashes on
scan"; the only message, `must not be accessible by other users`, goes to the
DAW's terminal). The app no longer touches that folder, and setup, Health and
app start make a leftover one private again (0700, as Wine itself creates it).

**Windows behave under your window manager.** Wine activates (raises) its
top-level windows when they receive focus, so with several Wine windows in one
session (a plugin editor in a DAW, a standalone manager) a click can pull a Wine
window to the front. There is no Wine setting for this; the window manager
decides. On Cinnamon, whose default `focus-new-windows = smart` focuses and
raises an activating window without being asked, setup switches it to `strict`
(only when it is still at the default), which stops the jump. Setup also sets
Wine's `UseTakeFocus = N`, which fixes the separate problem of a Wine window
losing keyboard input after Alt-Tab.

A related case needs a per-program setting. Some programs do not use Win32
menus for their dropdowns: they open a fullscreen transparent popup and draw
the menu inside it. Wine hands a fullscreen popup to the window manager, which
activates it as it would any fullscreen dialog; the program's main window
deactivates, and the program closes its own menu — the menu flashes and
vanishes. Komplete Kontrol 2.9.6 does this with every dropdown, including the
File menu. Setup gives such programs Wine's `Managed = N`
(`vstenv/unmanaged.py`), so the window manager never sees the menu layers.
Those programs then draw Wine's own title bar instead of the desktop's.

Any program can be switched by hand, because only the ones a vendor module
names are set up automatically: each row on the Programs tab has a switch for
it, and the CLI has `vstenv unmanaged "<program>" on|off` (with no `on`/`off`
it prints the current setting). Restart the program after changing it. Both
say the same thing first: most programs do not need this, and it is worth
trying only for the symptom it describes — a program's own menus flashing and
closing as soon as they open. Turned on where it is not needed, it costs the
desktop's window controls for nothing.

**Copying to another computer** (`vstenv/transfer.py`). A copy is the prefix,
the app's settings, and any outside sample libraries the person picks; the
app's Wine, logs and downloads stay behind, because the new computer
provisions its own. Outside libraries are found from drive letters that
point at a folder, links in `drive_c` that leave it, and folders named
through a drive letter in the registry or in settings files (`.xml`,
`.json`, `.ini` and similar). User folders, fonts, system paths and the
app's own folders don't count. A copy travels in one of two ways:

- As an uncompressed tar. The manifest comes first and an end marker last,
  so a cut-short copy is refused. A new part starts when the drive answers
  `EFBIG` (FAT32's 4 GB limit).
- With rsync over SSH into `~/.cache/vstenv/incoming` on the other
  computer. The manifest is sent last, which marks the copy complete. The
  password goes through a one-line `SSH_ASKPASS` script.

On import, the following are rewritten in the registry (doubled
backslashes), in settings files (one or two backslashes, or forward slashes,
UTF-8 or UTF-16) and in the app's own files:

- `drive_c/users/<user>`, renamed to `$USER` (the name Wine uses);
- `C:\users\<user>`;
- `Z:\<old home>` and `/<old home>`;
- the app's data folder;
- each library's old and new place.

Drive letters and absolute links are re-pointed. The old machine's disk
devices (`d::`) are dropped, and Wine's mount manager makes its own.
Binary registry values are left alone. The registry is otherwise kept
whole, MachineGuid included, so activations carry over. That is why the
source computer gets a marker (`copied-away.json`): it drives a banner and
a Health check saying the old copy must not be used. Dismiss on the banner
adds `dismissed` to the marker, which hides the banner and turns the check
into a plain note; a new copy writes a new marker, and bringing a copy in
removes it. An environment already
on the new computer is renamed to `prefix.before-copy-<time>`, not deleted,
and is put back if unpacking fails. Then setup and the after-install pass
run as on any start.

**Vendor modules.** `vstenv/vendors/__init__.py` defines the interface; the
core calls it and never names a vendor. A module says what its manager is and
how to install, fix and launch it; which products are installed; which plugin
directories, quirks, launch arguments, URL schemes and log files it has; how its
product installers are driven and rescued; and which health checks matter.
Installer *engines* (`vstenv/installers/`, InstallAware today) are shared by
whichever vendors use them. Built-in modules live under `vstenv/vendors/`; a
third-party package declares an entry point in the `vstenv.vendors` group whose
object is a `Vendor` instance.

### Native Instruments module

Native Access's app files are extracted from NI's installer and left as NI
ships them: no stack-reserve patch, no launch switches, self-updates on (NI's
installer, run the way NA's updater runs it, replaces an extracted install
cleanly on Wine 11.17; verified 2026-11-23 with 3.26.0 over itself, a real
version-to-version update is not yet observed). The NTK Daemon helper service
is installed from NA's own resources, at install and at launch whenever NA
carries a newer one. A per-program registry value
(`AppDefaults\Native Access.exe\DllOverrides`, `dcomp=disabled`) keeps NA off
this app's patched `dcomp.dll`: through DirectComposition its GPU process used
half a core at idle and the window jittered, without it 1% and smooth. Only
NA ≤ 3.25 still has its bundle edited, so an installed Kontakt Player satisfies
library dependencies; the
download location is pointed inside the prefix when the configured one is unset
or read-only; libraries the daemon forgot to register get their HKLM keys; the
`native-access://` sign-in callback is registered with the desktop. NI's
InstallAware product setups are run silently under an MSI trace and, when they
fail or stall (payload unpacked, then zero CPU forever), finished by hand from
the staged payload — including installs Native Access started and left half
done, which the app notices while NA is running.

### IK Multimedia module

The IK Product Manager installs as an ordinary Windows program. Two edits to its
Electron bundle make it work (accept Wine's `ver` output in its os-info module;
disable GPU acceleration in the app itself, since a plugin may start it), and it
launches with `--disable-gpu`. IK's JUCE plugin GUIs draw through Direct3D and
need DXVK to repaint; the app installs DXVK when the machine has a real Vulkan
driver and says so in Health when it does not. A driver alone is not enough:
DXVK refuses a GPU without descriptor indexing (Intel before Skylake) or Vulkan
1.3, and a plugin then gets no Direct3D at all (Kontakt 8 crashed as its window
opened). There the app leaves DXVK out, or takes it out again. Both the 64-bit and the 32-bit
DLLs go in: Wine's DLL override is per name, not per bitness, so with only the
64-bit set a 32-bit program that imports Direct3D (Rayzoon's Jamstix 4
Manager) could not start at all.

The app installs only what the Product Manager downloaded: pick products there
one by one, and the rest of your account's products stay out. When the Product
Manager closes, the app runs any installer it downloaded in that session but
could not launch under Wine. A download left from an earlier session (a product
started and then dropped) is not installed then. *Finish interrupted installs*
on the Install tab runs those on request.

### Steinberg module

The Download Assistant (JavaFX) gets its text back with the built-in Direct3D
for that program and `-Dprism.lcdtext=false`, and its `net-steinberg-sda://`
and `net-steinberg-activation-manager://` sign-in callbacks are registered with
the desktop. Its Install Assistant is .NET, so Wine Mono is installed on demand;
when the Install Assistant refuses a package (its signed PowerShell step cannot
be trusted under Wine), the app unpacks the package and runs its MSIs itself.
The Activation Manager keeps its sign-in only because the app's patched
advapi32.dll stores credential attributes, which Wine drops. HALion Sonic 7 and
that generation of Cubase and Dorico draw through DirectComposition, which Wine
does not implement: the app ships a patched dcomp.dll (wine-staging's work plus
what Steinberg's graphics library still needs) and installs it into its Wine
(`vstenv wine-fixes`), gives Steinberg programs and their bridged plugins Wine's
own Direct3D, and installs a "Segoe UI" font family (Microsoft's open-source
Selawik, renamed) so their dialogs have text. The patches are under
`patches/wine/` and are built by CI for the pinned Wine. The same treatment
is applied to any program or bridged plugin whose import table names
DirectComposition (JUCE 8 GUIs such as Spitfire Audio's). Patched dxgi.dll,
wined3d.dll and win32u.dll add real DXGI composition swapchains (ported from
the giang17/wine fork) so apps that render through them — the Spitfire Audio
app, and WebView2/Chromium hosts — present into their window instead of
deadlocking on Wine's hidden-window emulation.
WineASIO (an ASIO driver over JACK/PipeWire) ships in the same tarball but is off
until you ask for it: the switch under Health → Audio, or `vstenv wineasio enable`, registers it in the prefix,
`vstenv wineasio disable` takes it out again, `vstenv wineasio` shows the state.
ASIO-only programs do not need it to make sound: Cubase installs "Steinberg
built-in ASIO Driver", which plays through Wine's normal audio. WineASIO is for
lower latency and more channels. Once on, every ASIO program in the prefix lists
it; in Cubase pick it under Studio > Studio Setup > Audio System > ASIO Driver.
Its settings (channel counts, whether the program may change the buffer size
and which size to offer, connecting to the sound card) are in a small window:
the Control Panel button beside the driver in the program opens it, and so
does `vstenv wineasio settings`; `vstenv wineasio set <name> <value>` changes
one from a terminal and `vstenv wineasio` lists them. Unless you let the
program change it, the buffer size is the one PipeWire or JACK runs at. Where PipeWire is the sound server
but the system's `libjack.so.0` is still JACK's own (Debian, Ubuntu, Mint), vstenv
starts Wine with PipeWire's JACK library first, so `pw-jack` is not needed; the
package `pipewire-jack` has to be installed.


## Why it is not on Flathub

Not on Flathub: vstenv shares one Wine session with the DAWs on your machine,
which needs `--talk-name=org.freedesktop.Flatpak` — a permission Flathub treats
as leaving the sandbox altogether. That permission is exactly what lets a
plugin loaded by your DAW and this app reach the same `wineserver`; without it
the vendor managers crash and plugins hang.
