# VST Environment for Linux

**Use your Windows plugins and instruments in Linux music software.**

VST Environment (vstenv) installs Windows plugins and makes them show up in your
Linux DAW or plugin host (REAPER, Bitwig, Ardour,
[StageRig](https://github.com/dguedry/stagerig) and others) like any other plugin. It can
install them from a vendor's own app, like Native Access, or from a plain
installer you downloaded. It sets up and repairs the Windows compatibility layer
([Wine](https://www.winehq.org/)) for you, along with the many fixes plugins need under it, so you never
have to deal with it yourself.

It works with Native Instruments, IK Multimedia, Steinberg, KORG, Arturia,
iZotope, Softube, Audio Modeling, Minimal Audio, Orchestral Tools, Spitfire
Audio, Roland, XLN Audio, UVI, Waves, FabFilter, Soundtoys, Valhalla, Xfer and more.
See [What works](#what-works).

**[Which plugins work →](https://stagerig.org/works.html)** Plugin by plugin,
what people using VST Environment report, with their star ratings and the fixes
for known problems. It's updated as answers come in.

VST Environment is an independent, unofficial project. It isn't associated
with, endorsed by or supported by any of the companies whose software it
installs; it just helps their customers use the products they've bought on
Linux. If something doesn't work here, please [tell us](https://github.com/dguedry/vstenv/issues),
not the vendor's support. Product names and trademarks belong to their owners.

| Your plugins and what was installed | Windows programs: run, uninstall, troubleshoot |
|---|---|
| ![Plugins tab](data/screenshots/plugins.png) | ![Programs tab](data/screenshots/programs.png) |

| Install: vendor stores and any installer | Health: every check, with its fix |
|---|---|
| ![Install tab](data/screenshots/install.png) | ![Health tab](data/screenshots/health.png) |

**Contents:** [Install](#install) ·
[First start](#first-start) ·
[Installing your plugins](#installing-your-plugins) ·
[Using plugins in your DAW](#using-plugins-in-your-daw) ·
[When something doesn't work](#when-something-doesnt-work) ·
[What works](#what-works) ·
[Removing things and starting over](#removing-things-and-starting-over) ·
[Moving to a new computer](#moving-to-a-new-computer) ·
[Your files and disk space](#your-files-and-disk-space) ·
[Linux versions and desktops](#linux-versions-and-desktops) ·
[Questions](#questions)

## Install

You need Flatpak, which most Linux systems already have. If yours doesn't, see
[flatpak.org/setup](https://flatpak.org/setup/).

Open a terminal and paste these two lines:

```sh
flatpak remote-add --if-not-exists --user vstenv https://dguedry.github.io/vstenv/vstenv.flatpakrepo
flatpak install --user vstenv io.github.dguedry.vstenv
```

Then open **VST Environment** from your app menu (you'll find it under Audio or
Sound & Video). Updates arrive with your other Flatpak updates, or when you run
`flatpak update`.

<details>
<summary>Prefer a single file?</summary>

Download `vstenv.flatpak` from the
[latest release](https://github.com/dguedry/vstenv/releases/latest) and run
`flatpak install --user vstenv.flatpak` where you saved it. This copy does not
update itself; install the newer file again to update. The app needs the
Flathub remote for its runtime, which most systems already have.
</details>

## First start

The first time you open the app, it sets everything up by itself. This takes a
few minutes, once, and you can watch the progress on screen. It downloads its
own copy of Wine and creates the app's Windows folder: its own `C:` drive,
where your Windows programs and plugins will live. It also adds the fonts,
Windows runtimes and fixes plugins need. You don't need to install Wine or
anything else first, and nothing outside your home folder is changed.

The app has four tabs:

- **Plugins:** what you have installed, and the plugins your DAW can load.
- **Programs:** Windows programs, such as Kontakt's standalone version or a
  vendor's store app. Start them here; most also appear in your app menu.
- **Install:** vendor store apps, and **Install Windows software…** for anything
  you downloaded.
- **Health:** checks that everything is in order, and tells you how to fix what
  isn't.

## Installing your plugins

### Through a vendor's store app

Many companies install their products through their own app, such as Native
Access, IK Product Manager, Steinberg Download Assistant or Arturia Software
Center. On the **Install** tab:

1. Click **Get … from …** to open the vendor's download page, and download the
   app's Windows installer.
2. Click **Install Windows software…** and pick the file you downloaded. The app
   recognises it and installs it with the fixes it needs.
3. Click **Open …** and sign in. Install the products you want there, exactly as
   you would on Windows.

New plugins are made available to your DAW as they appear.

### From a file you downloaded

Click **Install Windows software…** on the **Install** tab and pick the file. You
can also right-click the file in your file manager and choose **Install with VST
Environment**. Any of these work:

- **An installer** (`.exe` or `.msi`). Its window opens, and you click through
  it as on Windows. If it asks where to put the plugin, keep the folder it
  suggests.
- **A `.zip` as you downloaded it**, with no need to unzip it first. If it holds
  an installer, that installer runs. If it holds the plugin files themselves
  (`.vst3`, `.clap` or `.dll`), the app copies them into place. Mac and 32-bit
  versions in the zip are skipped, and the app tells you which. A zip holding a
  large sound or content pack is unpacked into `~/.cache/vstenv` first; delete
  that copy once the install is done.
- **A single plugin file** (`.vst3`, `.clap` or `.dll`), or a folder holding
  plugins: use **Install plugins from a folder…** in the same menu.

When it's done, the plugins are ready for your DAW.

Where the right-click entry appears depends on your file manager:

| File manager | Where to find "Install with VST Environment" |
|---|---|
| Dolphin (KDE) or Nemo (Cinnamon) | right-click menu |
| Files (GNOME) | right-click → Scripts |
| Others | right-click → Open With → VST Environment |

## Using plugins in your DAW

Every Windows plugin you install is made available to your DAW automatically,
in these folders:

- `~/.vst3/yabridge` (VST3)
- `~/.clap/yabridge` (CLAP)
- `~/.vst/yabridge` (VST2)

Most Linux DAWs and hosts (REAPER, Bitwig, Ardour, Carla,
[StageRig](https://github.com/dguedry/stagerig)) already look in `~/.vst3` and
`~/.clap`. If yours doesn't list your plugins, add those folders in its plugin
settings and rescan. After installing something new while your DAW is open,
rescan its plugins.

VST Environment brings its own yabridge. If you also installed yabridge from
your distribution's packages, uninstall that package: your DAW may otherwise
load the other copy, which runs plugins with your system's Wine instead.
**Health** warns you when it finds one.

A DAW installed as a **Flatpak** runs closed off from the rest of your system, and cannot
start Windows plugins until you allow it. The sign of it is a message such as "Could not
find 'libyabridge-vst2.so'". VST Environment asks when it finds such a DAW; you can also
allow it, or undo that, under **Health**. Afterwards restart the DAW and rescan its plugins.
This is new and **experimental**: it works with REAPER, and a user confirmed Bitwig. The DAW does not get to run
programs on your computer, only to ask for the plugins you installed here. The plugins
themselves run outside the DAW's closed-off area, as they do for every other DAW. If it
does not work for you, install the DAW as a normal package (.deb, .rpm, your
distribution's own, or the maker's installer), and please
[tell us](https://github.com/dguedry/vstenv/issues).

**Studio One and Studio Pro** on Linux load the plugins but show a panel of plain knobs in
place of their windows, however they are installed. PreSonus
[lists this](https://support.presonus.com/hc/en-us/articles/19214558269581-Linux-Getting-Started)
as a known issue of its Linux version, and VST Environment cannot change it.

A DAW installed as a **Snap** is closed off too and is not supported: use a normal package.

A plugin appears once for each format it comes in, so one with both VST2 and
VST3 versions shows up twice. If your DAW only loads VST3, plugins that only
come as VST2 won't appear in it.

The bridge between your DAW and Windows plugins is
[yabridge](https://github.com/robbert-vdh/yabridge), and the app installs and
manages it for you. For playing live, the sister project
[StageRig](https://github.com/dguedry/stagerig) is a performance host that
loads these plugins too.

StageRig on video:
[Getting started](https://youtu.be/dHlwBTGVBUM) (7 min) ·
[Songs Deep Dive](https://youtu.be/ciZ_Tz5RQE0) ·
[Backing Tracks and Vamps](https://youtu.be/DOSmnfzg6eM) ·
[Program Changes: a Sound, the Part, or the Song](https://youtu.be/sGqH6mEmuDo) ·
[More Inputs, Footswitches, Knobs and MIDI Out](https://youtu.be/NYWVRT6iJPI) ·
[One Kontakt, Many Sounds](https://youtu.be/MXAOd-bzDJw)

## When something doesn't work

1. **Look at the Health tab.** It checks everything the app depends on and tells
   you how to fix what's wrong. ☰ → **Re-run setup / repair** fixes most
   problems and is always safe to run.
2. **A program or plugin that draws wrong, flickers or misbehaves:** click the
   gear button beside it (on the Programs tab, or beside a plugin on the Plugins
   tab). **Troubleshoot** offers a few settings to try, each with a line on when
   it helps. Change one at a time, press **Apply**, then start the program (or
   reload the plugin) and look. The dialog keeps a list of **what you have
   tried**: say **It helped** to keep a change, or **No, undo it** to put it
   back. **Share this recipe…** sends your fix to the
   [community library](https://stagerig.org/library.html#recipes). Recipes
   other people shared for the same program or plugin are listed there too,
   the most starred first. None is used unless you press **Use it**; if it
   works for you, give it a star so the next person knows which to trust. Sharing and starring sign you in once: with Google in your browser, or,
   without a Google account, with a six-digit code the library mails to your
   address. Nothing about you goes with a recipe but your first name.
3. **An installer that fails:** the app explains what went wrong where it can,
   and offers ways to run it again, with the most likely one first. A way that
   worked can be shared like a recipe; **Share this failure…** reports one that
   did not, as an issue on GitHub.
4. **An update that says a file is in use, or "access denied":** a vendor's
   plugin loaded in your DAW, or its background helper, still has the file open.
   The app tells you when such an update starts, names the plugins to remove
   from your project, and offers **Close helpers**. Then press **Retry** in the
   installer. **Health → Close vendor helpers** does the same at any time.
5. **Still stuck?** Click **Save a diagnostic report** on the Health tab, and
   [open an issue](https://github.com/dguedry/vstenv/issues) with it attached.
   The report leaves out your serial numbers, licence tokens and home folder path.

Known problems and what to do:

- **A store app's window stays white or black** (on some graphics drivers):
  press **Troubleshoot** beside it on the Programs page and set **Software
  rendering for its browser window** to On, then start it again. If several
  store apps do it, switch on **Health ▸ Repair ▸ Store app windows stay blank
  on this computer** instead.
- **A program starts but its window never appears**, and then no other
  Windows window appears either: press **Health ▸ Repair ▸ Restart Wine**. It
  closes every Windows program and plugin, so save your work in the DAW first.
- **A controller or USB key isn't found** (a Native Instruments keyboard or
  Maschine, Steinberg's eLicenser key): many Linux systems don't let programs
  open these devices. The app asks once whether to allow them, which needs your
  password, or use **Allow** on the Health tab. Then start the program again.
- **32-bit plugins aren't supported.** Use the 64-bit version, which almost
  every current plugin has.

## What works

Support goes by vendor, not by plugin: once a vendor's store app and one of its
products work here, its other products almost always do too, because they share
the same installer, licensing and plugin technology. So this list names vendors,
not every plugin.

For single plugins, see **[which plugins work](https://stagerig.org/works.html)**
on stagerig.org. It lists every plugin people have told us about through the
**Works?** button, with what works, the star ratings and the fix for each known
problem.

**Vendors with a store app.** Sign in, install and play in a DAW, as you would
on Windows:

| Vendor | Store app | Notes |
|---|---|---|
| Native Instruments | Native Access | Kontakt and its libraries, Komplete Kontrol, synths and effects |
| IK Multimedia | IK Product Manager | Plugin windows need a graphics driver with Vulkan, which most have |
| Steinberg | Steinberg Download Assistant | Cubase 14 and newer, instruments and their sound libraries. Cubase uses ASIO: see [Programs that only use ASIO](#programs-that-only-use-asio-cubase). Older products licensed on a USB-eLicenser key don't work yet: eLicenser Control Center now sees the key, but then closes itself. Steinberg is moving those licences to Steinberg Licensing, which works here |
| Arturia | Arturia Software Center | |
| iZotope | Product Portal | |
| Softube | Softube Central | |
| KORG | KORG Software Pass | |
| Audio Modeling | Software Center | The Center reports its installs as failed; the app finishes them and tells you |
| Minimal Audio | Minimal Hub | |
| Mercurial Tones | Mercurial Tones Hub | |
| Orchestral Tools | SINE Player | |
| Spitfire Audio | Spitfire Audio app | |
| Roland | Roland Cloud Manager | |
| Rayzoon | Jamstix 4 Manager | |
| Waves | Waves Central | Signs in and installs. Plugins with no licence on this computer are left out by Waves; Health says which |
| XLN Audio | XLN Online Installer | Addictive Drums, Addictive Keys, XO |
| UVI | UVI Portal | Falcon and UVI sound banks |

**Vendors with plain installers.** Download the Windows installer and install
it from the **Install** tab. FabFilter, Soundtoys, Valhalla DSP, Xfer Records,
Spectrasonics, Tokyo Dawn Labs, LennarDigital, Voxengo, D16 Group and Steven
Slate work as they are, and so do most plugins that install this way. Plugins
protected by iLok work too.

**ARA plugins.** Melodyne works inside DAWs that support ARA, as it does on
Windows.

**Standalone programs.** Gig Performer 5 works as a program of its own.

A vendor or plugin you use isn't listed? It may well work: try it, and answer
**Works?** beside it once it has loaded a few times. That puts it on the
[which plugins work](https://stagerig.org/works.html) page for the next person.
For a longer story, [open an issue](https://github.com/dguedry/vstenv/issues).

## Removing things and starting over

- **Uninstall a program or plugin:** click the trash button beside it on the
  **Programs** tab. For Native Instruments products (Kontakt, Kontakt Player,
  libraries), use the trash button on the **Plugins** tab. Native Access then
  offers a clean **Install** again instead of **Repair**. Your licences stay on
  your account.
- **Start completely fresh:** ☰ → **Remove the environment…** deletes the app's
  Windows folder with everything installed in it. It also removes the plugins
  from your DAW's folders, and the app's menu and file manager entries. The next
  start sets everything up again.

Uninstalling the Flatpak alone does **not** remove the Windows folder, and
neither does deleting the app's data with `--delete-data`. Use **Remove the
environment…** first.

## Moving to a new computer

☰ → **Copy to another computer…** takes everything along: programs,
plugins, the libraries inside the environment, sign-ins and activations. It
also lists any sample libraries the environment uses from elsewhere on the
computer (another drive, a folder in your home), and you choose which of
those come too. Close your DAW and Windows programs first, then pick one:

- **Save to a file**, on a USB disk or another drive. On a drive that can't
  hold files over 4 GB, the copy is saved in numbered parts; bring all of
  them. On the new computer, install the app, then ☰ → **Copy from another
  computer…** and open the file.
- **Send over the network (SSH)**: type the new computer's user and name
  (`alex@studio-pc.local`) and that user's password. The new computer needs
  SSH turned on (the `openssh-server` package) and `rsync`. If the transfer
  stops, send again and it picks up where it left off. When the app next
  opens on the new computer, it offers to finish.

On the new computer the app fits the copy to that machine: your user name,
home folder, drive letters, and where each library went (you can choose a
place for each one). Then it sets up Wine and puts the plugins in your DAW
folders. If the new computer already had an environment, it is renamed and
kept, not deleted.

**Licences:** the copy keeps the old computer's Windows identity, so your
activations come along. That also means **you can no longer use the
environment on the old computer**: two computers presenting the same identity
can get licences deactivated or flagged. Afterwards the old computer shows a
reminder with a button to remove the environment there. A vendor that also
checks the hardware may ask you to sign in once on the new computer.

From a terminal: `vstenv copy libraries`, `vstenv copy file <folder>`,
`vstenv copy ssh <user@computer> --ask-password`, and on the new computer
`vstenv import [file]`.

## Your files and disk space

| Folder | What is in it |
|---|---|
| `~/.local/share/vstenv/prefix` | The app's Windows folder (its `C:` drive): every program, plugin, library and sign-in. This is the big one, often tens of GB with sample libraries |
| `~/.local/share/vstenv` (the rest) | The app's Wine (about 1 GB), settings and logs |
| `~/.cache/vstenv` | Downloads. Safe to delete |
| `~/.vst3/yabridge`, `~/.clap/yabridge`, `~/.vst/yabridge` | Small links your DAW loads. Leave these where they are |
| `~/.local/share/yabridge`, `~/.config/yabridgectl` | The bridge (yabridge) and its settings |

Inside the Windows folder, the big parts are usually `drive_c/Program Files`
(programs and plugins), `drive_c/ProgramData` and
`drive_c/users/Public/Documents` (where Native Access puts libraries).

### Plugin windows too small or too large

Windows programs and plugins are drawn at the same scale as the rest of your
desktop. To pick a size yourself, use **Health → Display**. Close and reopen the
program or plugin to see the change. A few plugins ignore this and have a size or
zoom setting of their own.

### Making plugins run faster

Linux 6.14 and later include a driver called ntsync that lets Wine run plugin
threads much more efficiently. Plugins with many threads, like Kontakt, use less
CPU and stutter less with it. Most distributions include the driver but don't turn
it on. If yours is off, the app asks once whether to turn it on, which needs your
password. You can also do it later from **Health → Speed up plugins**. Once it's
on, close your DAW and open it again so Wine starts using the driver.

### Programs that only use ASIO (Cubase)

Some Windows programs only talk to sound cards through ASIO. They still make
sound here: Cubase, for example, installs its own "Steinberg built-in ASIO
Driver", which plays through your normal Linux audio. If you record or play live
and need less delay or more channels, turn on **Health → Audio → WineASIO
driver** and pick WineASIO as the ASIO driver in the program. Its settings are
under **WineASIO settings** on the same page, and behind the driver's Control
Panel button in the program. It needs PipeWire (with the `pipewire-jack` package)
or JACK.

### Drag and drop

You can drag samples and loops from your Linux file manager onto a Windows plugin,
and drag sounds or MIDI out of a plugin (Kontakt, sample players, drum machines)
into your DAW or a folder. This works in DAWs running under X11 or XWayland, which
covers nearly all of them.

If files you drop onto a plugin never arrive, the DAW's own window is catching
them. **REAPER** is the one DAW known to do this. Click the gear button beside
the plugin on the Plugins tab and set **Fix dropping files onto the plugin** to
On. Then remove the plugin and add it again in your DAW.

### Keeping sample libraries on another drive

**For new installs**, set the library or content location in the vendor's own
app (Native Access, IK Product Manager, Steinberg Library Manager, the Spitfire
app) to a folder on the other drive. Windows programs see your whole Linux
system as drive `Z:`, so the folder `/mnt/samples` is `Z:\mnt\samples`.

**To move what's already installed**, move the folder and leave a link in its
place:

1. Close your DAW and the app, then stop the app's Windows programs:

   ```sh
   WINEPREFIX=~/.local/share/vstenv/prefix ~/.local/share/vstenv/wine/*/bin/wineserver -k
   ```

2. Move the folder and link it back. For example, for one library:

   ```sh
   mv "$HOME/.local/share/vstenv/prefix/drive_c/users/Public/Documents/Alicias Keys Library" /mnt/samples/
   ln -s "/mnt/samples/Alicias Keys Library" "$HOME/.local/share/vstenv/prefix/drive_c/users/Public/Documents/"
   ```

   Or for the whole Windows folder:

   ```sh
   mv ~/.local/share/vstenv/prefix /mnt/big/vstenv-prefix
   ln -s /mnt/big/vstenv-prefix ~/.local/share/vstenv/prefix
   ```

3. Open the app and check the **Health** tab.

Good to know:

- **Moving the whole Windows folder:** put it on a Linux-formatted drive (ext4,
  btrfs or xfs), not an exFAT or NTFS drive. Libraries on their own are fine on
  any drive.
- **Where the drive should be mounted:** somewhere like `/mnt`, `/media`,
  `/run/media` or your home folder. The app can't see system folders such as
  `/usr` or `/tmp`.
- **Before you start:** the drive has to be connected and mounted before you
  start the app or your DAW.
- **Removing the environment:** **Remove the environment…** deletes the link,
  not the moved folder.
- **Untested:** moving a library or the whole folder this way hasn't been
  tested yet, so please report how it goes.

## Linux versions and desktops

The app comes with everything it needs, so it runs on any Linux system with
Flatpak.

- **Tested:** Linux Mint 22.3 and Ubuntu 24.04 have been tested end to end, and
  Fedora 43 for setup. People use it on CachyOS, Arch, Fedora, Debian, Ubuntu
  (including Ubuntu Studio and 26.04) and Linux Mint.
- **Desktops:** it's developed on Cinnamon, and people use it on KDE Plasma,
  GNOME, niri and Mango. That includes Wayland sessions: Windows programs run
  there through XWayland, which every major desktop includes.
- **Your own Wine:** if you have Wine installed already, it's left alone.

## Questions

**Do I need Windows, or a Windows licence?** No.

**Do I need to install Wine?** No. The app brings its own copy and keeps it
separate from any Wine you already have.

**Will my plugin licences work?** Yes. Sign in with the vendor's app as you would
on Windows. iLok licensing works too (tested with Soundtoys).

**My plugin has a Linux version. Should I use that instead?** Yes. A native Linux
plugin doesn't need this app at all, and runs better.

**Why isn't it on Flathub?** The app has to share Windows programs with your DAW,
which needs a permission Flathub doesn't allow. It's distributed from this
project's own signed repository instead.

**Does it change my system?** It only writes inside your home folder.

**How does it update?** With your other Flatpak updates, or `flatpak update`.
The app also looks once a day for a newer version. When one is out, a bar at
the top says so: **Install…** installs it with Flatpak, and **Restart…** starts
the app again on the new version. Your DAW, plugins and programs keep running
meanwhile.

**Does it send anything about me?** The daily update check sends the app's
version, your distribution's name (such as `ubuntu`) and a random number made
on your computer, which also tells the project how many people use it. Nothing
about your plugins, programs, files or you is sent. Only totals are kept. To
turn it off, use **Health → Check for updates**, or run
`flatpak run --command=vstenv io.github.dguedry.vstenv updates off`.

**Can I help make more plugins work?** Yes, if you want to. The first time you
open the app, one screen asks, and waits for **Share all**, **Only which plugins
work** or **No thanks**. Nothing about your plugins is sent before you answer, and
it isn't asked again. What the app then sends:

- **Which plugins work:** once a day, each Windows plugin's name, maker and
  version, and whether it loads in your DAW; and the same for the vendors' store
  apps (such as Native Access). This is what the
  [which plugins work](https://stagerig.org/works.html) page counts.
- **The log when something fails**, only with **Share all**: when a plugin or program crashes or won't
  open, what Wine and the program wrote, with the versions of Linux, Wine and
  your graphics. Your user name, your computer's name, home folders, email
  addresses, serial numbers and sign-in tokens are taken out first, as far as
  the app can recognise them. Only the project's maintainers can read a log. It
  is never published, and it is deleted after 90 days.

**See what is sent** on that screen shows the details. Each has its own switch
under **Health → Privacy**, and both stop if you turn the update check off.

Once a plugin has loaded a few times, a small **Works?** button appears beside
it on the Plugins page, and beside a store app on the Install page. Tell it
whether the plugin works for you, or what goes wrong, and give it one to five
stars if you like. No sign-in is needed, and your name isn't attached.
Everyone's answers are on the
[which plugins work](https://stagerig.org/works.html) page, and the Plugins page
can sort by them.

When you say something is wrong, the app asks one more thing, such as what the
error message says. You can skip it, but it's often what we need to find the
cause. If we still need to know more, we can ask in the app: a line at the top
of the window says there's a question, and you can answer it, say no, or leave it
for later. Your report and the answer carry a random number, not your name, and
the app looks for questions only if a problem was reported from your computer.
When a fix comes out for something you reported and you have that version, the app
asks once whether it works now: yes or no is enough.
Questions and answers are deleted after 180 days. **Health → Ask me about
problems I reported** turns this off.

You can also leave your email address. It's
optional: we write once, when there is a fix to try, then delete the address. A
problem report is only taken from the newest version. If yours is behind, the
button offers the update first, since the problem may already be fixed.

After a good answer, **Tell others…** (also in the main menu) prepares a short
text you can change and opens Reddit, Bluesky, Mastodon, X or Facebook in your
browser. The app posts nothing itself: you do, on the site.

If you didn't turn on sending logs, the Plugins page may ask whether the plugins
you have used all work, at most every two weeks; **Not now** twice and it never
asks again. And when something closes without a window or doesn't finish
loading, the app offers to send us its log.

## For the technically curious

- [How it works](docs/how-it-works.md): what each vendor's software needs under
  Wine and what the app does about it, plus the detailed test results.
- [The command line](docs/command-line.md): every feature as a command, and
  running from source.
- [Development](docs/development.md): building, tests, releases, reviewing
  recipes.
- [The Wine patches](patches/wine/README.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). The patches under
[`patches/wine/`](patches/wine/) modify Wine and are covered by Wine's own licence
(LGPL-2.1-or-later), as are the files built from them; see
[`patches/wine/README.md`](patches/wine/README.md).
