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

These patches modify yabridge and are under its licence, GPL-3.0-or-later.
