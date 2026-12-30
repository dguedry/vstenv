# yabridge patches vstenv ships

`scripts/build-yabridge.sh` applies every `*.patch` here to yabridge master
before building it. Bump `BUILD_REV` in that script and in `vstenv/yabridge.py`
whenever a patch is added or changed, so installed builds get replaced.

- `plugin-wine-version-from-prefix.patch`: yabridge's log line `wine version:`
  ran plain `wine --version` unless `WINELOADER` was set, so it named the
  distribution's Wine even though vstenv's `yabridge-host.exe` launcher starts
  the host with the Wine recorded in `<prefix>/wineloader`. The patch reads that
  file too, so the log names the Wine the plugin really runs on.

- `clap-notify-callbacks-no-wait.patch`: a CLAP plugin's notifications to the
  host (`clap_host_params::rescan()`, `clap_host::request_restart()`,
  `clap_host_latency::changed()` and the other callbacks that return nothing)
  waited for the DAW's main thread to run them. When that thread was itself
  waiting for the plugin to answer a plain call, both sides waited forever:
  Bitwig asked WideFire `has_hard_realtime_requirement()` while WideFire's
  JUCE message loop called `params::rescan()`, and Bitwig said "Plug-in host
  is not responding". The patch hands these notifications to the host without
  waiting; inside a mutually recursive call (init, activate, ...) they still
  run at once on the host's main thread, as before.

- `host-exit-cannot-hang-the-daw.patch`: when a plugin is unloaded, the DAW side
  closes the sockets, sends the Wine host SIGINT and waited for it without a
  limit. Wine turns SIGINT into ExitProcess(), which ends every other thread
  first (also the one about to call TerminateProcess()) and then runs the
  plugin's DllMain(DLL_PROCESS_DETACH). A plugin that waits there for one of
  its own, now dead, threads never returned, and the DAW hung while closing
  (vstenv #59, Kontakt 8 while online). The host now ends at once on SIGINT,
  and the DAW side ends a host that has not gone after 3 seconds with SIGKILL.
  Reproduced with a small VST2 plugin that waits like this, not with Kontakt.

- `socket-message-in-one-write.patch`: a message between the DAW side and the
  Wine host is an 8-byte size and then the contents, sent with two `write()`
  calls. The size alone could wake up the reader, which then went back to sleep
  until the rest came, and this happens twice for every audio buffer. Both now
  go out in one call; the bytes on the socket are the same. Measured 2026-12-28
  with a small VST2 plugin: one plugin 19.1 to 15.7 us a buffer, ten plugins
  179 to 162 us, with less processor time; no difference once the plugins
  themselves do real work. Waiting in a busy loop for the answer was quicker
  still, but took up to twice the processor time, so it is not done.
  Dexed (VST3 and CLAP) renders the same audio in REAPER with and without it.

- `editor-scale-follows-the-desktop.patch`: most Linux DAWs don't scale their
  windows and ask every VST3 and CLAP editor for a factor of 1.0, also on a desktop
  at 200%. A plugin that follows the DAW rather than Windows (Dexed, Janggo,
  Serum 2) then stayed at half its size after vstenv had set Wine's DPI to
  the desktop's. When the DAW asks for no more than 1.0 and Wine's DPI is above 96,
  the plugin is given Wine's scale. A larger factor from the DAW is passed on as is.

These patches modify yabridge and are under its licence, GPL-3.0-or-later.
