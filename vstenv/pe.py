"""Read what we need from Windows executables without running them: the file
version, and the application icon (for desktop menu entries)."""
import struct
from pathlib import Path

RT_ICON, RT_GROUP_ICON = 3, 14

# Native Access's exe is 170 MB and the Programs page asked for its version on
# every refresh: reading it whole took 0.6 s each time. The file is mapped, not
# read, and the answer is kept until the file's size or time changes.
_versions: dict[str, tuple[tuple[int, int], str | None]] = {}

def version(exe: Path) -> str | None:
    """FileVersion from the PE VS_FIXEDFILEINFO block (signature 0xFEEF04BD)."""
    import mmap
    try: st = Path(exe).stat()
    except OSError: return None
    stamp = (st.st_size, st.st_mtime_ns)
    hit = _versions.get(str(exe))
    if hit and hit[0] == stamp: return hit[1]
    try:
        with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            i = _fixed_info(d)
            if i < 0 or i + 24 > len(d): v = None
            else:
                ms, ls = struct.unpack_from("<II", d, i + 8)
                v = f"{ms >> 16}.{ms & 0xffff}.{ls >> 16}" + (f".{ls & 0xffff}" if ls & 0xffff else "")
    except (OSError, ValueError): return None          # ValueError: an empty file cannot be mapped
    _versions[str(exe)] = (stamp, v)
    return v

STRING_KEYS = ("CompanyName", "ProductName", "FileDescription", "OriginalFilename")

def _fixed_info(d: bytes) -> int:
    """Offset of VS_FIXEDFILEINFO's signature (0xFEEF04BD), or -1."""
    key = "VS_VERSION_INFO".encode("utf-16-le")
    k = d.find(key)
    while k >= 0:  # signature follows the key within a few padding bytes
        j = d.find(b"\xbd\x04\xef\xfe", k, k + 80)
        if j >= 0: return j
        k = d.find(key, k + 1)
    return -1

def strings(exe: Path) -> dict[str, str]:
    """The version resource's text fields (who made the file and what it calls
    itself); {} when there are none. Read from the String records that follow
    the fixed version block: each is wLength, wValueLength, wType=1, the key,
    padding, the value. Looking for the key names anywhere in the file finds a
    program's own tables of them instead (every Chromium exe has one)."""
    try: d = Path(exe).read_bytes()
    except OSError: return {}
    i = _fixed_info(d)
    if i < 0: return {}
    out = {}
    for name in STRING_KEYS:
        k = d.find((name + "\0").encode("utf-16-le"), i, i + 16384)
        if k < 6: continue
        _len, vlen, typ = struct.unpack_from("<HHH", d, k - 6)
        if typ != 1 or not 1 < vlen < 300: continue
        v0 = k + 2 * len(name) + 2
        if d[v0:v0 + 2] == b"\0\0": v0 += 2          # padding to a 32-bit boundary
        v = d[v0:v0 + 2 * (vlen - 1)].decode("utf-16-le", errors="replace").strip("\0 ").strip()
        if v and v.isprintable(): out[name] = v
    return out

def _resources(d: bytes):
    """(file offset of the resource directory, sections) or None."""
    if len(d) < 0x40 or d[:2] != b"MZ": return None
    pe = struct.unpack_from("<I", d, 0x3c)[0]
    if d[pe:pe + 4] != b"PE\0\0": return None
    nsec = struct.unpack_from("<H", d, pe + 6)[0]; opt_size = struct.unpack_from("<H", d, pe + 20)[0]
    opt = pe + 24; magic = struct.unpack_from("<H", d, opt)[0]
    dirs = opt + (112 if magic == 0x20B else 96)          # PE32+ / PE32 data directories
    res_rva = struct.unpack_from("<I", d, dirs + 2 * 8)[0]  # entry 2: resources
    secs = []
    for i in range(nsec):
        s = opt + opt_size + 40 * i
        vsize, vaddr, rsize, raw = struct.unpack_from("<IIII", d, s + 8)
        secs.append((vaddr, max(vsize, rsize), raw))
    off = _offset(secs, res_rva)
    return (off, secs) if res_rva and off is not None else None

def _offset(secs, rva):
    for vaddr, size, raw in secs:
        if vaddr <= rva < vaddr + size: return raw + (rva - vaddr)
    return None

def _entries(d, base, off):
    """[(id or None for a named entry, offset, is_directory)] of one resource directory."""
    n_named, n_id = struct.unpack_from("<HH", d, off + 12)
    out = []
    for i in range(n_named + n_id):
        name, data = struct.unpack_from("<II", d, off + 16 + 8 * i)
        out.append((None if name & 0x80000000 else name, base + (data & 0x7fffffff), bool(data & 0x80000000)))
    return out

def _leaves(d, base, secs, type_off):
    """(id, bytes) for every resource of one type (first language of each)."""
    for rid, noff, isdir in _entries(d, base, type_off):
        if not isdir: continue
        langs = _entries(d, base, noff)
        if not langs: continue
        rva, size = struct.unpack_from("<II", d, langs[0][1])
        o = _offset(secs, rva)
        if o is not None: yield rid, d[o:o + size]

def icon(exe: Path) -> bytes | None:
    """The program's first icon group as a .ico file (all its sizes), or None."""
    try: d = Path(exe).read_bytes()
    except OSError: return None
    try:
        res = _resources(d)
        if res is None: return None
        base, secs = res
        types = {tid: off for tid, off, isdir in _entries(d, base, base) if isdir}
        if RT_GROUP_ICON not in types or RT_ICON not in types: return None
        groups = list(_leaves(d, base, secs, types[RT_GROUP_ICON]))
        if not groups: return None
        icons = dict(_leaves(d, base, secs, types[RT_ICON]))
        grp = groups[0][1]
        count = struct.unpack_from("<H", grp, 4)[0]
        entries, images = [], []
        for i in range(count):
            w, h, colors, reserved, planes, bits, size, rid = struct.unpack_from("<BBBBHHIH", grp, 6 + 14 * i)
            img = icons.get(rid)
            if img is None: continue
            entries.append((w, h, colors, reserved, planes, bits, len(img))); images.append(img)
        if not images: return None
        out = bytearray(struct.pack("<HHH", 0, 1, len(images)))
        off = 6 + 16 * len(images)
        for (w, h, colors, reserved, planes, bits, size), img in zip(entries, images):
            out += struct.pack("<BBBBHHII", w, h, colors, reserved, planes, bits, size, off); off += size
        for img in images: out += img
        return bytes(out)
    except (struct.error, IndexError, ValueError):
        return None


def imports(exe: Path) -> list[str]:
    """Names of the DLLs a PE file imports (its static import table), lower-cased;
    [] for anything that is not a PE, has no imports, or is truncated or malformed
    (a half-copied DLL from an interrupted install)."""
    try: return _imports(exe)
    except (struct.error, IndexError, ValueError): return []

def _imports(exe: Path) -> list[str]:
    try: d = Path(exe).read_bytes()
    except OSError: return []
    if d[:2] != b"MZ" or len(d) < 0x40: return []
    pe = struct.unpack_from("<I", d, 0x3c)[0]
    if d[pe:pe + 4] != b"PE\0\0": return []
    nsec = struct.unpack_from("<H", d, pe + 6)[0]; opt_size = struct.unpack_from("<H", d, pe + 20)[0]
    opt = pe + 24; magic = struct.unpack_from("<H", d, opt)[0]
    dirs = opt + (112 if magic == 0x20B else 96)
    imp_rva, imp_size = struct.unpack_from("<II", d, dirs + 1 * 8)     # entry 1: import table
    if not imp_rva: return []
    secs = []
    for i in range(nsec):
        s_ = opt + opt_size + 40 * i
        vsize, vaddr, rsize, raw = struct.unpack_from("<IIII", d, s_ + 8); secs.append((vaddr, max(vsize, rsize), raw))
    out = []
    off = _offset(secs, imp_rva)
    while off is not None and off + 20 <= len(d):
        name_rva = struct.unpack_from("<I", d, off + 12)[0]
        if not name_rva: break
        noff = _offset(secs, name_rva)
        if noff is None: break
        end = d.find(b"\0", noff); out.append(d[noff:end].decode("latin1").lower()); off += 20
    return out

MACHINES = {0x14c: "x86", 0x8664: "x64", 0xaa64: "arm64"}

def machine(f: Path) -> str | None:
    """'x86', 'x64', 'arm64' (or a hex code) for a PE file, None for anything else."""
    try:
        with open(f, "rb") as h: head = h.read(4096)
        if head[:2] != b"MZ" or len(head) < 0x40: return None
        pe = struct.unpack_from("<I", head, 0x3c)[0]
        if pe + 6 > len(head):
            with open(f, "rb") as h: h.seek(pe); head = b"\0" * pe + h.read(6)
        if head[pe:pe + 4] != b"PE\0\0": return None
        m = struct.unpack_from("<H", head, pe + 4)[0]
        return MACHINES.get(m, hex(m))
    except (OSError, struct.error): return None

def exports(f: Path, limit: int = 4096) -> list[str]:
    """Names a PE file exports (the first `limit`); [] for anything that is not a PE or has none."""
    try: return _exports(f, limit)
    except (struct.error, IndexError, ValueError, OSError): return []

def _exports(f: Path, limit: int = 4096) -> list[str]:
    d = Path(f).read_bytes()
    if d[:2] != b"MZ" or len(d) < 0x40: return []
    pe = struct.unpack_from("<I", d, 0x3c)[0]
    if d[pe:pe + 4] != b"PE\0\0": return []
    nsec = struct.unpack_from("<H", d, pe + 6)[0]; opt_size = struct.unpack_from("<H", d, pe + 20)[0]
    opt = pe + 24; magic = struct.unpack_from("<H", d, opt)[0]
    dirs = opt + (112 if magic == 0x20B else 96)
    exp_rva = struct.unpack_from("<I", d, dirs)[0]          # entry 0: export table
    if not exp_rva: return []
    secs = []
    for i in range(nsec):
        s_ = opt + opt_size + 40 * i
        vsize, vaddr, rsize, raw = struct.unpack_from("<IIII", d, s_ + 8); secs.append((vaddr, max(vsize, rsize), raw))
    off = _offset(secs, exp_rva)
    if off is None: return []
    n_names, names_rva = struct.unpack_from("<I", d, off + 24)[0], struct.unpack_from("<I", d, off + 32)[0]
    noff = _offset(secs, names_rva)
    if noff is None: return []
    out = []
    for i in range(min(n_names, limit)):
        o = _offset(secs, struct.unpack_from("<I", d, noff + 4 * i)[0])
        if o is None: continue
        out.append(d[o:d.find(b"\0", o)].decode("latin1"))
    return out


def import_table(f: Path) -> list[tuple[str, list[str], bool]]:
    """What a PE file needs from other DLLs: (dll name lower-cased, the functions it imports by
    name, delay-loaded?) for its import table and its delay-load table. Functions imported by
    ordinal are left out (nothing to check them against). [] for anything that is not a PE."""
    try: return _import_table(Path(f).read_bytes())
    except (struct.error, IndexError, ValueError, OSError): return []

def _import_table(d: bytes) -> list[tuple[str, list[str], bool]]:
    if d[:2] != b"MZ" or len(d) < 0x40: return []
    pe = struct.unpack_from("<I", d, 0x3c)[0]
    if d[pe:pe + 4] != b"PE\0\0": return []
    nsec = struct.unpack_from("<H", d, pe + 6)[0]; opt_size = struct.unpack_from("<H", d, pe + 20)[0]
    opt = pe + 24; wide = struct.unpack_from("<H", d, opt)[0] == 0x20B
    dirs = opt + (112 if wide else 96)
    base = struct.unpack_from("<Q", d, opt + 24)[0] if wide else struct.unpack_from("<I", d, opt + 28)[0]
    secs = []
    for i in range(nsec):
        s_ = opt + opt_size + 40 * i
        vsize, vaddr, rsize, raw = struct.unpack_from("<IIII", d, s_ + 8); secs.append((vaddr, max(vsize, rsize), raw))
    size, flag = (8, 1 << 63) if wide else (4, 1 << 31)
    def cstr(rva):
        o = _offset(secs, rva)
        if o is None: return None
        return d[o:d.find(b"\0", o)].decode("latin1")
    def names(thunk_rva):
        out, o = [], _offset(secs, thunk_rva)
        while o is not None and o + size <= len(d) and len(out) < 20000:
            v = struct.unpack_from("<Q" if wide else "<I", d, o)[0]
            if not v: break
            if not v & flag:
                n = cstr((v & 0x7fffffff) + 2)            # IMAGE_IMPORT_BY_NAME: hint, then the name
                if n: out.append(n)
            o += size
        return out
    out = []
    rva = struct.unpack_from("<I", d, dirs + 1 * 8)[0]              # entry 1: the import table
    o = _offset(secs, rva) if rva else None
    while o is not None and o + 20 <= len(d) and len(out) < 2000:
        lookup, _, _, name_rva, iat = struct.unpack_from("<IIIII", d, o)
        if not name_rva: break
        name = cstr(name_rva)
        if name is None: break
        out.append((name.lower(), names(lookup or iat), False)); o += 20
    rva = struct.unpack_from("<I", d, dirs + 13 * 8)[0]             # entry 13: delay-load imports
    o = _offset(secs, rva) if rva else None
    while o is not None and o + 32 <= len(d) and len(out) < 4000:
        attrs, name_rva, _, _, int_rva = struct.unpack_from("<IIIII", d, o)
        if not name_rva: break
        if not attrs & 1:                                  # old style: addresses, not RVAs
            name_rva -= base & 0xffffffff; int_rva -= base & 0xffffffff
        name = cstr(name_rva)
        if name is None: break
        out.append((name.lower(), names(int_rva), True)); o += 32
    return out

def built(f: Path) -> int:
    """The link time a PE file records (seconds since 1970), 0 when it has none or it is not a PE."""
    try:
        with open(f, "rb") as h: head = h.read(4096)
        pe = struct.unpack_from("<I", head, 0x3c)[0]
        if head[pe:pe + 4] != b"PE\0\0": return 0
        return struct.unpack_from("<I", head, pe + 8)[0]
    except (OSError, struct.error): return 0


_finds_cache: dict[tuple, tuple] = {}

def file_finds(path, markers) -> tuple[bool, ...]:
    """Which of these byte strings occur in the file, without reading it into memory:
    installers run to gigabytes, and they were read whole (twice) to look for a marker.
    Remembered per file state, so a program's exe is searched once, not at every launch."""
    import mmap, os
    markers = tuple(markers)
    try: st = os.stat(path)
    except OSError: return tuple(False for _ in markers)
    key = (str(path), st.st_size, st.st_mtime_ns, markers)
    if key in _finds_cache: return _finds_cache[key]
    out = tuple(False for _ in markers)
    try:
        if st.st_size:
            with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                out = tuple(m.find(x) >= 0 for x in markers)
    except (OSError, ValueError): pass
    if len(_finds_cache) > 512: _finds_cache.clear()
    _finds_cache[key] = out
    return out
