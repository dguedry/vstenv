#!/bin/bash
# Build the Wine DLLs that vstenv patches, for the pinned Wine, and package them.
#
#   scripts/build-wine-fixes.sh <wine-version> [out-dir]
#
# Why: a few Wine DLLs need patches for the vendors' programs (see
# patches/wine/README.md): dcomp.dll (DirectComposition for Steinberg's
# products) and advapi32.dll (credential attributes, which Steinberg's
# License Engine needs to keep its sign-in), dxgi.dll (a WaitForVBlank that
# returns, for JUCE 8 GUIs) and ole32.dll (drag-drop teardown that survives a
# stale target, for WebView2 apps), and hidparse.sys (HID descriptors with
# hundreds of usages, for Komplete Kontrol S-series MK1 keyboards), and iphlpapi.dll
# with nsiproxy.so (listing the network adapters is cheap, and only lists the ones
# that exist, for KORG's TRITON), and WineASIO (ASIO drivers over JACK/PipeWire,
# for low-latency audio in Cubase; built from its upstream source). This applies every
# patches/wine/*-<version>.patch to the Wine sources (on top of the full
# wine-staging set, since the pinned build is a staging build), builds just
# those DLLs with the MinGW cross compiler, and produces
# wine-fixes-<version>.tar.gz: the DLLs plus a manifest. The app installs
# them into its Wine build (winefixes.py).
#
# Needs: x86_64-w64-mingw32-gcc, flex, bison, gcc, make, autoconf, perl, curl, tar, xz, python3.
set -euo pipefail
VERSION="${1:?wine version, e.g. 11.17}"
OUT="${2:-$PWD}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PATCHES=("$HERE"/patches/wine/*-"$VERSION".patch)
[ -f "${PATCHES[0]}" ] || { echo "no patches for Wine $VERSION under $HERE/patches/wine" >&2; exit 1; }
# PE modules to rebuild, by file name. Wine keeps a DLL in dlls/<name> and a
# driver in dlls/<name>.sys, so the source folder is the name minus a .dll suffix.
MODULES=(wbemprox.dll crypt32.dll d2d1.dll dwrite.dll sensapi.dll dcomp.dll advapi32.dll dxgi.dll ole32.dll wined3d.dll win32u.dll ntdll.dll user32.dll hidparse.sys iphlpapi.dll sechost.dll windows.globalization.dll msi.dll propsys.dll mshtml.dll winhttp.dll ws2_32.dll ntoskrnl.exe)
# Unix-side libraries to rebuild (lib/wine/x86_64-unix). winex11.so is the X11
# driver: a cursor set from another process (WebView2's browser) must show as
# an arrow rather than nothing. It is built in a second, X-enabled configure
# of the same patched tree, with the same optional X, OpenGL and Vulkan parts
# as the pinned build, so the rebuilt driver loses no feature.
# nsiproxy.so is the network driver's unix half: its interface table must drop
# interfaces that have gone, and read the statistics once per listing (KORG's
# TRITON lists the adapters a few thousand times as it starts).
# win32u.so is the unix half of win32u: the menu, window and GDI code that the patches change
# (menu icons are drawn there, see patches/wine/README.md). It must be built with FreeType
# and fontconfig, or the rebuilt library has no fonts.
# opengl32.so is opengl32's unix half: single-buffered OpenGL windows (FluxCenter) were black.
# ntdll.so is the core of Wine's unix side: a D16 plugin host reads real file creation dates from it (#53).
# winealsa.so is the ALSA driver's unix half: it lists MIDI ports, and must leave out ports that
# cannot be connected to (PipeWire's own), or programs show "the driver was not enabled".
UNIX_MODULES=(winex11.so nsiproxy.so win32u.so opengl32.so ntdll.so winealsa.so)
# Where each is built: a graphics driver in dlls/<name>.drv, a kernel driver's unix half in dlls/<name>.sys.
unix_module_path() { case "$1" in nsiproxy.so) echo "dlls/nsiproxy.sys/$1";; win32u.so) echo "dlls/win32u/$1";; opengl32.so) echo "dlls/opengl32/$1";; ntdll.so) echo "dlls/ntdll/$1";; *) echo "dlls/${1%.so}.drv/$1";; esac; }
# WINE_FIXES_WORK=<dir> keeps the patched tree (unstripped DLL for symbols).
if [ -n "${WINE_FIXES_WORK:-}" ]; then WORK="$WINE_FIXES_WORK"; mkdir -p "$WORK"; else WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT; fi
cd "$WORK"

echo "== sources"
# development releases live under source/<major>.x/, stable <major>.0 releases under source/<major>.0/
case "$VERSION" in *.0) SRCDIR="${VERSION%%.*}.0";; *) SRCDIR="${VERSION%%.*}.x";; esac
curl -fsSL -o wine.tar.xz "https://dl.winehq.org/wine/source/$SRCDIR/wine-$VERSION.tar.xz"
curl -fsSL -o staging.tar.gz "https://github.com/wine-staging/wine-staging/archive/refs/tags/v$VERSION.tar.gz"
tar -xJf wine.tar.xz && tar -xzf staging.tar.gz
SRC="$WORK/wine-$VERSION"

# The whole staging set, not just DirectComposition: the pinned build is
# wine-staging, and dcomp talks to its wineserver by request numbers that only
# match when the tree has every staging change to server/protocol.def. This
# also regenerates configure and the request headers.
echo "== wine-staging: every patch (the pinned build is a staging build)"
python3 "wine-staging-$VERSION/staging/patchinstall.py" DESTDIR="$SRC" --backend=patch --all >/dev/null
for PATCH in "${PATCHES[@]}"; do echo "== vstenv patch: $(basename "$PATCH")"; patch -d "$SRC" -p1 < "$PATCH"; done

# gecko.py installs the web engine this Wine's mshtml looks for
GECKO="$(python3 -c "import sys; sys.path.insert(0, sys.argv[1]); from vstenv import gecko; print(gecko.VERSION, gecko.SHA256)" "$HERE")"
grep -q "^#define GECKO_VERSION \"${GECKO% *}\"" "$SRC/dlls/appwiz.cpl/addons.c" && grep -q "\"${GECKO#* }\"" "$SRC/dlls/appwiz.cpl/addons.c" \
    || { echo "this Wine wants another Wine Gecko than vstenv/gecko.py ($GECKO)" >&2; exit 1; }

echo "== configure (tools + PE modules only)"
cd "$SRC"
./configure --enable-win64 --disable-tests --without-x --without-freetype --without-fontconfig --without-alsa --without-pulse \
    --without-vulkan --without-gstreamer --without-opengl --without-wayland --without-dbus --without-usb --without-udev \
    --without-gnutls --without-krb5 --without-sane --without-gphoto --without-cups --without-netapi \
    --without-opencl --without-pcap --without-pcsclite --without-capi --without-v4l2 --without-oss --without-ffmpeg \
    --without-inotify --without-sdl >/dev/null
for i in include/d2d1*.idl include/dwrite*.idl; do make "${i%.idl}.h" >/dev/null; done
for M in "${MODULES[@]}"; do echo "== build $M"; make -j"$(nproc)" "dlls/${M%.dll}/x86_64-windows/$M" >/dev/null; done

echo "== package"
PKG="$WORK/wine-fixes"; mkdir -p "$PKG"
for M in "${MODULES[@]}"; do
    x86_64-w64-mingw32-strip --strip-unneeded -o "$PKG/$M" "$SRC/dlls/${M%.dll}/x86_64-windows/$M" 2>/dev/null || cp "$SRC/dlls/${M%.dll}/x86_64-windows/$M" "$PKG/$M"
done

# The X11 driver needs the X, OpenGL and Vulkan headers the PE configure left
# out; reconfigure the same (already patched) tree with them and build only
# that library. Its import stubs for ntdll.so/win32u.so are made on the way.
echo "== configure again, with X/OpenGL/Vulkan, for the unix libraries"
# ntsync: the server waits on kernel objects through /dev/ntsync. Wine's configure drops it
# silently when the build machine's linux-libc-dev has no linux/ntsync.h (Ubuntu 24.04's 6.8
# has none), and every wait then costs a round trip through the server. The header is vendored.
# linux/userfaultfd.h: the pinned build was made without it. With it ntdll.so tracks written memory
# through the kernel (write watches), a change for every program that nobody asked for.
ac_cv_header_linux_userfaultfd_h=no CPPFLAGS="-I$HERE/patches/wine/include" ./configure --enable-win64 --disable-tests --without-pulse \
    --without-gstreamer --without-wayland --without-dbus --without-usb --without-udev \
    --without-gnutls --without-krb5 --without-sane --without-gphoto --without-cups --without-netapi \
    --without-opencl --without-pcap --without-pcsclite --without-capi --without-v4l2 --without-oss --without-ffmpeg \
    --without-sdl >/dev/null
# Every optional part the pinned winex11.so has; a missing -dev package would
# silently drop one (XInput2 is the mouse, Xcursor the pointer themes).
for FEATURE in SONAME_LIBXCURSOR SONAME_LIBXI SONAME_LIBXRANDR SONAME_LIBXRENDER SONAME_LIBXFIXES SONAME_LIBXINERAMA \
               SONAME_LIBXCOMPOSITE SONAME_LIBXXF86VM SONAME_LIBVULKAN SONAME_LIBGL SONAME_LIBEGL HAVE_X11_EXTENSIONS_XINPUT2_H \
               SONAME_LIBFREETYPE SONAME_LIBFONTCONFIG HAVE_LINUX_NTSYNC_H; do
    grep -q "^#define $FEATURE" include/config.h || { echo "winex11: $FEATURE not detected; install its -dev package" >&2; exit 1; }
done
mkdir -p "$PKG/x86_64-unix"
for U in "${UNIX_MODULES[@]}"; do
    echo "== build $U"
    make -j"$(nproc)" "$(unix_module_path "$U")" >/dev/null
    strip --strip-unneeded -o "$PKG/x86_64-unix/$U" "$SRC/$(unix_module_path "$U")" 2>/dev/null || cp "$SRC/$(unix_module_path "$U")" "$PKG/x86_64-unix/$U"
done
! grep -qa "kernel write watches" "$PKG/x86_64-unix/ntdll.so" || { echo "ntdll.so was built with kernel write watches, which the pinned build does not have" >&2; exit 1; }
# wineserver (bin/): a file opened by a name below a device interface ("\\.\usb#...#{guid}\PIPE00") opens the
# device and the driver is told the rest of the name, as on Windows (the eLicenser's USB driver picks its pipe by it,
# server-device-names-below-driver); a new thread that inherited a realtime policy from its creator starts at
# normal priority (server-new-thread-not-realtime); in a program that asks for it
# (WINE_RT_THREADS=1), time-critical threads (audio callbacks) get SCHED_FIFO where
# RLIMIT_RTPRIO allows (server-realtime-priority). Built from the second configure, which keeps inotify (the
# server's directory change notifications) as the pinned build has it.
echo "== build wineserver"
make -j"$(nproc)" server/wineserver >/dev/null
mkdir -p "$PKG/bin"
strip --strip-unneeded -o "$PKG/bin/wineserver" server/wineserver
grep -qa /dev/ntsync "$PKG/bin/wineserver" || { echo "wineserver was built without ntsync" >&2; exit 1; }
# The pinned build's ntdll talks to the server by request number, so the rebuilt server must list
# the same requests in the same order as the pinned build's own (a vanilla tree, or a staging
# set that differs, would fail every program with "version mismatch"). The names are in the
# binaries in request order (strings tail-merges a few, the same way in both).
# WINE_FIXES_PINNED=<the pinned build's bin/wineserver> skips the download of the build.
echo "== wineserver requests against the pinned build's"
sed -n 's/^    REQ_\([a-z0-9_]*\),$/\1/p' include/wine/server_protocol.h > "$WORK/requests"
requests() { strings -n 1 "$1" | awk -v f="$WORK/requests" 'BEGIN { while ((getline l < f) > 0) r[l] = 1 } /^new_process$/ { on = 1 } on && !($0 in r) { on = 0; done = 1 } on && !done { print }'; }   # reads to the end: no SIGPIPE under pipefail
PINNED="${WINE_FIXES_PINNED:-}"
if [ -z "$PINNED" ]; then
    read -r PIN_URL PIN_SHA < <(python3 -c "import sys; sys.path.insert(0, sys.argv[1]); from vstenv.wine import WINE_BUILD as b; print(b['url'], b['sha256'])" "$HERE")
    curl -fsSL -o "$WORK/pinned.tar.xz" "$PIN_URL"
    echo "$PIN_SHA  $WORK/pinned.tar.xz" | sha256sum -c - >/dev/null || { echo "pinned Wine build does not match its sha256" >&2; exit 1; }
    mkdir -p "$WORK/pinned"; tar -xJf "$WORK/pinned.tar.xz" -C "$WORK/pinned" --strip-components=2 --wildcards '*/bin/wineserver'
    PINNED="$WORK/pinned/wineserver"
fi
requests "$PINNED" > "$WORK/requests.pinned"; requests server/wineserver > "$WORK/requests.built"
[ "$(wc -l < "$WORK/requests.built")" -gt 200 ] || { echo "found no request names in the rebuilt wineserver" >&2; exit 1; }
diff -u "$WORK/requests.pinned" "$WORK/requests.built" >&2 || { echo "the rebuilt wineserver's requests differ from the pinned build's (see above)" >&2; exit 1; }
# WineASIO (ASIO over JACK/PipeWire): a Winelib library, so it is built with the patched
# tree's own winegcc/winebuild against the unix-side import libraries. Wine loads its
# unix half only under the name wineasio.dll.so (the AUR's wineasio64.dll.so is ignored);
# the PE half is a fake DLL that names it. It dlopens libjack at run time, so no JACK
# headers are needed here. 64-bit only.
WINEASIO_VERSION=1.3.0
echo "== build WineASIO $WINEASIO_VERSION"
WINEASIO_SHA256=91267e22f2684b27a1d656021c52e1ff05f7cc9241086ae526bff551410b9325   # v1.3.0 archive; bump with WINEASIO_VERSION
curl -fsSL -o wineasio.tar.gz "https://github.com/wineasio/wineasio/archive/refs/tags/v$WINEASIO_VERSION.tar.gz"
echo "$WINEASIO_SHA256  wineasio.tar.gz" | sha256sum -c - >/dev/null || { echo "wineasio.tar.gz does not match its pinned sha256 $WINEASIO_SHA256" >&2; exit 1; }
tar -xzf wineasio.tar.gz -C "$WORK"
ASIO="$WORK/wineasio-$WINEASIO_VERSION"
make -k -j"$(nproc)" $(for i in include/*.idl; do echo "${i%.idl}.h"; done) >/dev/null 2>&1 || true   # the headers that have a rule; -k goes on past those that have none
for H in unknwn wtypes objidl oaidl objbase; do   # what WineASIO's sources include; a failed generation must stop here, not at its compile
    [ -f "include/$H.h" ] || { echo "wine headers: include/$H.h was not generated" >&2; exit 1; }
done
make -j"$(nproc)" libs/winecrt0/libwinecrt0.a libs/uuid/libuuid.a dlls/odbc32/libodbc32.a dlls/ole32/libole32.a \
    dlls/winmm/libwinmm.a dlls/advapi32/libadvapi32.a dlls/kernel32/libkernel32.a dlls/ntdll/libntdll.a >/dev/null
mkdir -p "$ASIO/build"
for C in asio jackbridge main regsvr; do
    gcc -c -I"$ASIO" -I"$SRC/include" -m64 -D_REENTRANT -fPIC -O2 -DNDEBUG -fvisibility=hidden -fno-strict-aliasing \
        -o "$ASIO/build/$C.o" "$ASIO/$C.c"
done
LIBDIRS=(); for D in libs/winecrt0 libs/uuid dlls/odbc32 dlls/ole32 dlls/winmm dlls/advapi32 dlls/kernel32 dlls/ntdll; do LIBDIRS+=("-L$SRC/$D"); done
"$SRC/tools/winegcc/winegcc" --wine-objdir "$SRC" "$ASIO"/build/*.o -shared -m64 "$ASIO/wineasio.dll.spec" "${LIBDIRS[@]}" \
    -lodbc32 -lole32 -luuid -lwinmm -ladvapi32 -lkernel32 -lntdll "$SRC/libs/winecrt0/libwinecrt0.a" -o "$ASIO/build/wineasio.dll.so"
"$SRC/tools/winebuild/winebuild" -m64 --dll --fake-module -E "$ASIO/wineasio.dll.spec" "$ASIO"/build/*.o -o "$PKG/wineasio.dll"
strip --strip-unneeded -o "$PKG/x86_64-unix/wineasio.dll.so" "$ASIO/build/wineasio.dll.so"
# powershell.exe in place of Wine's stub (tools/psshim): it answers "is this program
# running?" honestly and exits 0 for anything else, as the stub did. Built for both
# bitnesses and tagged "Wine builtin DLL" at 0x40, as Wine's own builds are, or Wine
# will not load it from lib/wine as its builtin.
echo "== build powershell.exe (psshim)"
mkdir -p "$PKG/i386-windows"
x86_64-w64-mingw32-gcc -O2 -municode -mconsole -s -o "$PKG/powershell.exe" "$HERE/tools/psshim/powershell.c" -lcrypt32 -ladvapi32 -lshell32 -lwintrust
i686-w64-mingw32-gcc -O2 -municode -mconsole -s -o "$PKG/i386-windows/powershell.exe" "$HERE/tools/psshim/powershell.c" -lcrypt32 -ladvapi32 -lshell32 -lwintrust
python3 - "$PKG/powershell.exe" "$PKG/i386-windows/powershell.exe" <<'EOF'
import sys
for f in sys.argv[1:]:
    b = bytearray(open(f, "rb").read())
    assert b[:2] == b"MZ" and int.from_bytes(b[0x3c:0x40], "little") >= 0x60, f
    tag = b"Wine builtin DLL"; b[0x40:0x60] = tag + b"\0" * (0x20 - len(tag))
    open(f, "wb").write(bytes(b))
EOF
# 32-bit PE modules (lib/wine/i386-windows). A 32-bit installer step loads the
# 32-bit DLL: WiX's service configuration runs in a 32-bit helper (iLok License
# Support 6), so sechost has to be patched there too. The tree is configured a
# third time, now with the 32-bit PE compiler, and only these are built.
# msi: NI's InstallAware setups are 32-bit and commit their database before installing
# (patches/wine/README.md: msi-commit-reencodes-all-tables).
I386_MODULES=(sechost.dll msi.dll crypt32.dll)
echo "== configure again, with the 32-bit PE compiler, for the 32-bit modules"
./configure --enable-archs=i386,x86_64 --disable-tests --without-x --without-freetype --without-fontconfig --without-alsa --without-pulse \
    --without-vulkan --without-gstreamer --without-opengl --without-wayland --without-dbus --without-usb --without-udev \
    --without-gnutls --without-krb5 --without-sane --without-gphoto --without-cups --without-netapi \
    --without-opencl --without-pcap --without-pcsclite --without-capi --without-v4l2 --without-oss --without-ffmpeg \
    --without-inotify --without-sdl >/dev/null
for M in "${I386_MODULES[@]}"; do
    echo "== build $M (32-bit)"
    make -j"$(nproc)" "dlls/${M%.dll}/i386-windows/$M" >/dev/null
    i686-w64-mingw32-strip --strip-unneeded -o "$PKG/i386-windows/$M" "$SRC/dlls/${M%.dll}/i386-windows/$M" 2>/dev/null || cp "$SRC/dlls/${M%.dll}/i386-windows/$M" "$PKG/i386-windows/$M"
done
# nirescan.exe (tools/nirescan, from ni-wine): a service vendors/ni/rescan.py copies into
# the prefix. It restarts NI's hardware services when an NI controller arrives, as Wine
# never tells a service about new devices. Not a Wine module: no builtin tag.
echo "== build nirescan.exe"
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -Wno-unused-parameter -fno-builtin -ffreestanding \
    -fno-stack-protector -fno-asynchronous-unwind-tables -fno-lto -nostdlib -nostartfiles -s \
    -Wl,--subsystem,windows -Wl,--entry,entry -o "$PKG/nirescan.exe" "$HERE/tools/nirescan/nirescan.c" \
    -lkernel32 -ladvapi32 -luser32 -lcfgmgr32 -lshlwapi
# vstenv-winsw.exe (tools/winswhost): runs a WinSW service in WinSW's place, as WinSW
# registers itself through WMI, which Wine Mono lacks (UJAM's Install Service, #50).
# vstenv/winsw.py copies it into the prefix. Not a Wine module: no builtin tag.
echo "== build vstenv-winsw.exe"
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -Wno-unused-parameter -Wno-missing-field-initializers -municode -mconsole -s \
    -o "$PKG/vstenv-winsw.exe" "$HERE/tools/winswhost/winswhost.c" -ladvapi32
# vstenv-crashout.exe (tools/crashout): starts winedbg with the crashed program's output, as a
# windowed program's crash report is lost otherwise, and keeps each report in C:\windows\vstenv-crashes
# (a helper process's output reaches no log). vstenv/crashlog.py copies it into the prefix.
echo "== build vstenv-crashout.exe"
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -Wno-unused-parameter -Wno-missing-field-initializers -municode -mwindows -s \
    -o "$PKG/vstenv-crashout.exe" "$HERE/tools/crashout/crashout.c"
python3 - "$PKG" "$VERSION" "${PATCHES[@]}" <<'EOF'
import hashlib, json, os, sys
from pathlib import Path
pkg, version, patches = Path(sys.argv[1]), sys.argv[2], [os.path.basename(p) for p in sys.argv[3:]]
files = {f.relative_to(pkg).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
         for f in sorted(pkg.rglob("*")) if f.is_file() and (f.suffix in (".dll", ".exe", ".sys", ".so") or f.name == "wineserver")}
(pkg / "manifest.json").write_text(json.dumps({"wine_version": version, "files": files, "patches": patches,
    "note": "dcomp: DirectComposition for Steinberg's products; advapi32: credential attributes for Steinberg's License Engine sign-in"}, indent=2))
EOF
mkdir -p "$OUT"
tar -czf "$OUT/wine-fixes-$VERSION.tar.gz" -C "$WORK" wine-fixes
ls -la "$OUT/wine-fixes-$VERSION.tar.gz"
