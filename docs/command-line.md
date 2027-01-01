# vstenv on the command line

Everything the app's window does is also a command: `vstenv <command>`. The
Flatpak's setup writes that command as `~/.local/bin/vstenv` (Flatpak itself only
exports a wrapper that opens the window). If `~/.local/bin` is not on your PATH,
or setup has not run yet, the long form always works:
`flatpak run --command=vstenv io.github.dguedry.vstenv <command>`. A file named
`vstenv` there that the app did not write is left alone. `vstenv --help` and `vstenv <command> --help`
list every option.

```
vstenv setup [--installer FILE]     vstenv vendors            vstenv manager <vendor> install|launch|repair|status
vstenv products [--vendor V]        vstenv install FILE|DIR   vstenv sync [DIR...]
vstenv programs | run NAME | uninstall NAME | menu [update|remove] | remove-environment [--downloads]
vstenv doctor | report | rescue-install | finish-installs | dxvk | wine-fixes | mono | webview2 | prefixes | url-handlers
vstenv manager <vendor> apply-pending-update   install an update the manager downloaded for itself but did not install
vstenv questions [show|answer <text>|decline|on|off]   questions about a problem you reported: read the first one, answer it, say no, or turn them off
vstenv scripts [show|send|on|off]   PowerShell scripts of Windows programs this app did not understand: see them, send them to us, or send new ones by itself
vstenv wedge [status|clear]        no Wine GUI can open a window: show it, or restart (and boot) the Wine session
vstenv webview2 software-gl [on|off]   software rendering for WebView2 apps (the switch under Health ▸ Repair); no value shows it
vstenv recipe list | show program|plugin NAME | set program|plugin NAME rendering=wine [wm_away=on] [browser_software_gl=on] [desktop_menu_colors=on] [hide_wine=on]
vstenv recipe set program NAME hide_wine=on | winver=win7|win8|win10|win11      | dpi_aware=on|off | audio_helpers=on      set plugin NAME dpi_aware=on
vstenv recipe show program|plugin NAME     its settings, and the list of what has been tried
vstenv recipe signin [--email ADDRESS [--as-name NAME]] | signout      sign in to the library: Google in the browser, or a code mailed to ADDRESS
vstenv recipe use program|plugin NAME      use the most starred recipe other people shared for it (nothing is used unasked)
vstenv recipe helped | undo program|plugin NAME     the last change helped; or it did not: put it back
vstenv recipe reset program|plugin NAME | share program|plugin NAME --symptom "..." | vote program|plugin NAME helped|failed | update
vstenv recipe share ... --failed     nothing helped: opens a report on GitHub instead     | signin | signout     (the community library)
vstenv wineasio [status|enable|disable] | set NAME VALUE | settings    an ASIO driver over PipeWire/JACK, off by default (Health → Audio)
vstenv changelog [-n N]                  what changed in each version, newest first (☰ → Change Log)
vstenv updates [on|off|check|install]   the once-a-day check for a newer version (Health → Check for updates); install: flatpak update for this app
```

Common tasks:

```sh
vstenv install ~/Downloads/Setup.exe         # an installer, a .zip of plugins, or a .vst3/.clap/.dll
vstenv install ~/Downloads/Setup.exe --remedy silent=on   # run it again with one of the remedies a failure lists
vstenv uninstall "Kontakt 8"                 # a program's own uninstaller, or an NI product without one
vstenv remove-environment [--downloads]      # delete the prefix and everything setup made
vstenv menu remove                           # take away the menu and file manager entries
vstenv webview2 software-gl on               # software rendering for WebView2 apps
vstenv recipe set plugin NAME hide_wine=on   # a Troubleshoot setting, from a terminal
vstenv ntsync [enable]                       # Wine's fast thread synchronization: show it, or turn it on (password prompt)
vstenv size [auto|150]                       # how large Windows programs and plugins are drawn: the desktop's scale, or a percentage
vstenv wineasio enable                       # the WineASIO driver, for ASIO-only programs that need less delay (Cubase)
vstenv wineasio set fixed-buffer 0 && vstenv wineasio set buffer 256   # let the program pick the buffer, and offer 256
vstenv recipe set plugin NAME force_dnd=on   # files dropped onto the plugin reach it (needed in REAPER)
vstenv doctor                                # every Health check, with its fix
```

## Running from source

From source (Python 3.10+, GTK4/libadwaita for the GUI; 7-Zip is fetched if the host's is older than 24):

```sh
pip install -e .
vstenv flatpak-daw [list|allow|undo] [id]              # let a DAW installed as a Flatpak use the plugins (experimental)
vstenv setup                                          # prefix, fonts, C runtime, patched Wine DLLs, DXVK, yabridge, vendor prerequisites
vstenv manager ni install ~/Downloads/Native-Access-latest.exe
vstenv manager ni launch                              # sign in, install products; plugins are bridged as they appear
vstenv doctor                                         # every fix and prerequisite, with repair hints
```
