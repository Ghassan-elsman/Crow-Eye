"""Build the committed hives for the crow_regf tests, and Windows' reading of them.

    python build_regf_hives.py            (Windows only; run from anywhere)

Writes, beside this script:
    regf-hives.tar.gz     the hives
    windows-hives.json    every key and value of every hive as WINDOWS reads it:
                          each hive is loaded (a throwaway copy) with
                          RegLoadAppKey and walked with winreg and
                          RegQueryInfoKeyW / RegEnumValueW for raw bytes, the
                          class name and the last-write FILETIME.

Two kinds of hive:

* Written by Windows (RegLoadAppKey on a new file, then winreg): nothing of
  ours in the bytes. `types.hve` (every value type and the string shapes,
  compressed and UTF-16 names, class names, a 40-level path, the default
  value, a value literally named "(default)"), `big.hve` (1,500 and 5,000
  subkeys, values around the 16,344-byte big-data boundary), and the dirty set:
  `dirty/app.hve` is the hive as it stood after a first session, with the
  base block's primary sequence number one ahead of the secondary - the state a
  crash leaves between writing the log and writing the hive - beside the
  .LOG1/.LOG2 Windows wrote during a SECOND session (a key added with a big
  value, a value changed, a key deleted). `dirty-after.hve` is the hive as
  Windows left it after that second session. The script proves the logs carry
  the second session: registry_transaction_log (byte-identical to yarp)
  replays them onto dirty/app.hve and must give dirty-after.hve's hbins byte
  for byte, or nothing is written.

* Written by regf_fixture.HiveBuilder, for what Windows 10/11 no longer
  writes: `lists.hve` (hive 1.5 with li, lf, lh leaves and ri over each) and
  `v13.hve` (hive 1.3: lf leaves, ri over lf, a 20,000-byte value in one cell,
  no db). Windows loads a copy of each and its reading must equal what the
  builder meant, key by key and value by value, or nothing is written.

Nothing here touches the machine's registry: an app hive loads under
\\REGISTRY\\A, private to this process, and unloads when its last handle
closes.
"""
import ctypes
import ctypes.wintypes as wt
import datetime
import io
import json
import os
import shutil
import struct
import sys
import tarfile
import tempfile
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
sys.path.insert(0, TESTS)
import regf_fixture as fx  # noqa: E402
from Artifacts_Collectors import registry_transaction_log as rtl  # noqa: E402

ADV = ctypes.WinDLL("advapi32")
ADV.RegLoadAppKeyW.argtypes = [wt.LPCWSTR, ctypes.POINTER(wt.HKEY), wt.DWORD, wt.DWORD, wt.DWORD]
ADV.RegLoadAppKeyW.restype = wt.LONG
ADV.RegCreateKeyExW.argtypes = [wt.HKEY, wt.LPCWSTR, wt.DWORD, wt.LPWSTR, wt.DWORD, wt.DWORD,
                                ctypes.c_void_p, ctypes.POINTER(wt.HKEY), ctypes.POINTER(wt.DWORD)]
ADV.RegCreateKeyExW.restype = wt.LONG
ADV.RegQueryInfoKeyW.argtypes = [wt.HKEY, wt.LPWSTR, ctypes.POINTER(wt.DWORD), ctypes.c_void_p,
                                 ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD),
                                 ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD),
                                 ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.FILETIME)]
ADV.RegQueryInfoKeyW.restype = wt.LONG
ADV.RegEnumValueW.argtypes = [wt.HKEY, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD), ctypes.c_void_p,
                              ctypes.POINTER(wt.DWORD), ctypes.c_void_p, ctypes.POINTER(wt.DWORD)]
ADV.RegEnumValueW.restype = wt.LONG
ADV.RegSetValueExW.argtypes = [wt.HKEY, wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_char_p, wt.DWORD]
ADV.RegSetValueExW.restype = wt.LONG
ADV.RegCloseKey.argtypes = [wt.HKEY]
ADV.RegSaveKeyExW.argtypes = [wt.HKEY, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD]
ADV.RegSaveKeyExW.restype = wt.LONG
REG_LATEST_FORMAT = 2


def save_latest(src, dst):
    """Windows' own copy of an app hive in the latest format (1.5+: lh leaves, db big data)."""
    root = load_app_hive(src, winreg.KEY_READ)
    try:
        rc = ADV.RegSaveKeyExW(root, dst, None, REG_LATEST_FORMAT)
        if rc:
            raise OSError(rc, "RegSaveKeyExW %s" % dst)
    finally:
        close(root)


def load_app_hive(path, access=winreg.KEY_ALL_ACCESS):
    handle = wt.HKEY()
    rc = ADV.RegLoadAppKeyW(path, ctypes.byref(handle), access, 0, 0)
    if rc:
        raise OSError(rc, "RegLoadAppKeyW failed for %s" % path)
    return handle.value


def close(handle):
    winreg.CloseKey(handle)


def create(parent, name, cls=None):
    out = wt.HKEY()
    disp = wt.DWORD()
    rc = ADV.RegCreateKeyExW(parent, name, 0, cls, 0, winreg.KEY_ALL_ACCESS, None,
                             ctypes.byref(out), ctypes.byref(disp))
    if rc:
        raise OSError(rc, "RegCreateKeyExW %s" % name)
    return out.value


def set_raw(key, name, vtype, raw):
    """RegSetValueExW with exactly these bytes and this type (no conversion)."""
    raw = bytes(raw)
    rc = ADV.RegSetValueExW(key, name, 0, vtype & 0xFFFFFFFF, raw, len(raw))
    if rc:
        raise OSError(rc, "RegSetValueExW %r type 0x%x" % (name, vtype))


def u16(text):
    return text.encode("utf-16-le")


# ---------------------------------------------------------------------------
# What Windows reads
# ---------------------------------------------------------------------------

def _query_info(key):
    key = int(key)
    cls_len = wt.DWORD(1024)
    cls = ctypes.create_unicode_buffer(1024)
    n_sub, max_sub, max_cls = wt.DWORD(), wt.DWORD(), wt.DWORD()
    n_val, max_vname, max_vdata, sd = wt.DWORD(), wt.DWORD(), wt.DWORD(), wt.DWORD()
    ft = wt.FILETIME()
    rc = ADV.RegQueryInfoKeyW(key, cls, ctypes.byref(cls_len), None, ctypes.byref(n_sub),
                              ctypes.byref(max_sub), ctypes.byref(max_cls), ctypes.byref(n_val),
                              ctypes.byref(max_vname), ctypes.byref(max_vdata), ctypes.byref(sd),
                              ctypes.byref(ft))
    if rc:
        raise OSError(rc, "RegQueryInfoKeyW")
    stamp = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    return {"class_name": cls.value[:cls_len.value] if cls_len.value else None,
            "subkeys": n_sub.value, "values": n_val.value,
            "max_vname": max_vname.value, "max_vdata": max_vdata.value, "timestamp_raw": stamp}


NTDLL = ctypes.WinDLL("ntdll")
NTDLL.NtEnumerateValueKey.argtypes = [wt.HANDLE, wt.ULONG, ctypes.c_int, ctypes.c_void_p, wt.ULONG,
                                      ctypes.POINTER(wt.ULONG)]
NTDLL.NtEnumerateValueKey.restype = ctypes.c_long
_KEY_VALUE_FULL_INFORMATION = 1
_STATUS_NO_MORE_ENTRIES = 0x8000001A


def _raw_values(key, info):
    """Every value as the KERNEL holds it (NtEnumerateValueKey): name, type, stored bytes.

    Not RegEnumValueW: advapi32 rewrites the last byte of an odd-length REG_SZ
    to 0 on the way out ("a\\0b" comes back "a\\0\\0"), so it is not the data
    in the hive. The kernel's KEY_VALUE_FULL_INFORMATION is.
    """
    key = int(key)
    out = []
    index = 0
    size = 64 + info["max_vname"] * 2 + info["max_vdata"] + 64
    while True:
        buf = ctypes.create_string_buffer(size)
        got = wt.ULONG()
        status = NTDLL.NtEnumerateValueKey(key, index, _KEY_VALUE_FULL_INFORMATION, buf, size, ctypes.byref(got))
        status &= 0xFFFFFFFF
        if status == _STATUS_NO_MORE_ENTRIES:
            break
        if status:
            raise OSError(status, "NtEnumerateValueKey %d" % index)
        raw = buf.raw[:got.value]
        _title, vtype, data_off, data_len, name_len = struct.unpack_from("<5I", raw, 0)
        name = raw[20:20 + name_len].decode("utf-16-le", "surrogatepass")
        out.append((name, vtype, raw[data_off:data_off + data_len]))
        index += 1
    return out


def _value_entry(name, vtype, raw, decoded):
    entry = {"name": name, "type": vtype & 0xFFFFFFFF, "len": len(raw), "sha1": fx.sha1(raw)}
    if len(raw) <= 4096:
        entry["raw"] = raw.hex()
    try:
        entry["winreg"] = fx.encode_data(decoded)
    except TypeError:
        entry["winreg"] = {"repr": repr(decoded)}
    # The contract's decoding (regf_fixture.contract_data) is winreg's, except
    # where winreg has no answer; each of those is named here, and anything
    # else stops the build.
    entry["contract"] = fx.encode_data(fx.contract_data(entry["type"], raw))
    if entry["contract"] != entry["winreg"]:
        t = entry["type"]
        if t == fx.REG_DWORD and len(raw) != 4 or t == fx.REG_QWORD and len(raw) != 8:
            why = "winreg reads a fixed-width integer past data of the wrong width; the contract keeps the raw bytes"
        elif t == fx.REG_DWORD_BIG_ENDIAN and len(raw) == 4:
            why = "winreg does not decode REG_DWORD_BIG_ENDIAN; the contract gives the integer"
        elif not raw and decoded is None:
            why = "winreg gives None for empty data; the contract gives b''"
        else:
            raise AssertionError("contract_data and winreg disagree on %r: %r vs %r"
                                 % (name, entry["contract"], entry["winreg"]))
        entry["contract_differs_from_winreg"] = why
    return entry


def read_windows(path):
    """Every key and value of the hive at `path`, as Windows reads it (a copy is loaded)."""
    work = tempfile.mkdtemp(prefix="regf_truth_")
    copy = os.path.join(work, os.path.basename(path))
    shutil.copyfile(path, copy)
    root = load_app_hive(copy, winreg.KEY_READ)
    keys = []

    def walk(handle, path_):
        info = _query_info(handle)
        raw_values = _raw_values(handle, info)
        decoded = []
        for i in range(len(raw_values)):
            decoded.append(winreg.EnumValue(handle, i))
        values = []
        for (name, vtype, raw), (dname, ddata, dtype) in zip(raw_values, decoded):
            if dname != name or (dtype & 0xFFFFFFFF) != vtype:
                raise AssertionError("RegEnumValueW and winreg.EnumValue disagree at %s %r" % (path_, name))
            values.append(_value_entry(name, vtype, raw, ddata))
        subs = []
        i = 0
        while True:
            try:
                subs.append(winreg.EnumKey(handle, i))
            except OSError:
                break
            i += 1
        keys.append({"path": path_, "name": path_.rsplit("\\", 1)[-1] if path_ else None,
                     "timestamp_raw": info["timestamp_raw"], "class_name": info["class_name"],
                     "subkeys": subs, "values": values})
        for name in subs:
            child = winreg.OpenKey(handle, name, 0, winreg.KEY_READ)
            try:
                walk(child, name if not path_ else path_ + "\\" + name)
            finally:
                close(child)

    try:
        walk(root, "")
    finally:
        close(root)
    shutil.rmtree(work, ignore_errors=True)
    return keys


def root_name(path):
    with open(path, "rb") as handle:
        raw = handle.read()
    off = fx.PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", raw, 0x24)[0] + 4
    flags = struct.unpack_from("<H", raw, off + 2)[0]
    n = struct.unpack_from("<H", raw, off + 0x48)[0]
    name = raw[off + 0x4C:off + 0x4C + n]
    return name.decode("latin-1") if flags & 0x20 else name.decode("utf-16-le")


# ---------------------------------------------------------------------------
# The Windows-written hives
# ---------------------------------------------------------------------------

TYPE_VALUES = [
    ("", fx.REG_SZ, u16("default text\x00")),
    ("sz", fx.REG_SZ, u16("hello\x00")),
    ("sz_empty", fx.REG_SZ, u16("\x00")),
    ("expand", fx.REG_EXPAND_SZ, u16("%SystemRoot%\\system32\x00")),
    ("multi", fx.REG_MULTI_SZ, u16("a\x00bb\x00ccc\x00\x00")),
    ("multi_empty", fx.REG_MULTI_SZ, u16("\x00")),
    ("multi_inner_empty", fx.REG_MULTI_SZ, u16("a\x00\x00b\x00\x00")),
    ("multi_noterm", fx.REG_MULTI_SZ, u16("x\x00y")),
    ("multi_odd", fx.REG_MULTI_SZ, u16("x\x00y\x00\x00") + b"!"),
    ("dword", fx.REG_DWORD, struct.pack("<I", 0x12345678)),
    ("dword_zero", fx.REG_DWORD, struct.pack("<I", 0)),
    ("dword_short", fx.REG_DWORD, b"\x01\x02"),
    ("dword_long", fx.REG_DWORD, b"\x01\x02\x03\x04\x05\x06"),
    ("dword_be", fx.REG_DWORD_BIG_ENDIAN, b"\x12\x34\x56\x78"),
    ("dword_be_short", fx.REG_DWORD_BIG_ENDIAN, b"\x01"),
    ("qword", fx.REG_QWORD, struct.pack("<Q", 0x1122334455667788)),
    ("qword_short", fx.REG_QWORD, b"\x01\x02\x03\x04"),
    ("binary", fx.REG_BINARY, bytes(range(40))),
    ("binary_small", fx.REG_BINARY, b"\x01\x02\x03"),
    ("binary_four", fx.REG_BINARY, b"\xde\xad\xbe\xef"),
    ("binary_five", fx.REG_BINARY, b"\xde\xad\xbe\xef\x05"),
    ("binary_empty", fx.REG_BINARY, b""),
    ("none", fx.REG_NONE, b"\x00\x01"),
    ("none_empty", fx.REG_NONE, b""),
    ("link", fx.REG_LINK, u16("\\Registry\\Machine\\Software\\Classes")),
    ("resource_list", fx.REG_RESOURCE_LIST, bytes(range(1, 41))),
    ("full_resource_descriptor", fx.REG_FULL_RESOURCE_DESCRIPTOR, bytes(range(2, 34))),
    ("resource_requirements_list", fx.REG_RESOURCE_REQUIREMENTS_LIST, bytes(range(3, 51))),
    ("unknown_type", 0x1234, b"abcdef"),
    ("unknown_small", 0x77, b"\x09"),
    ("devprop_type", 0xFFFF0012, b"\x01\x02\x03\x04\x05"),
    ("filetime_type", 0x10, struct.pack("<Q", 0x01DA0102030405F7)),
    ("sz_odd", fx.REG_SZ, b"a\x00b"),
    ("sz_odd_long", fx.REG_SZ, u16("hello") + b"!"),
    ("sz_noterm", fx.REG_SZ, u16("abc")),
    ("sz_embedded", fx.REG_SZ, u16("ab\x00cd\x00")),
    ("sz_two_bytes", fx.REG_SZ, u16("Z")),
    ("expand_noterm", fx.REG_EXPAND_SZ, u16("%TEMP%")),
    ("MiXeD_CaSe", fx.REG_SZ, u16("case\x00")),
    ("Wert_\u00e4\u00f6\u00fc", fx.REG_SZ, u16("latin\x00")),
    ("\u0417\u043d\u0430\u0447\u0435\u043d\u0438\u0435", fx.REG_SZ, u16("utf16 name\x00")),
    ("ctl_\u0080", fx.REG_SZ, u16("c1 euro\x00")),
    ("ctl_\u0081", fx.REG_SZ, u16("c1 undefined in cp1252\x00")),
    ("with space and.dot", fx.REG_DWORD, struct.pack("<I", 7)),
]


def build_types(path):
    root = load_app_hive(path)
    try:
        set_raw(root, "rootval", fx.REG_SZ, u16("at the root\x00"))
        k = create(root, "Types")
        for name, vtype, raw in TYPE_VALUES:
            set_raw(k, name, vtype, raw)
        close(k)
        k = create(root, "Aliased")
        set_raw(k, "", fx.REG_SZ, u16("the default\x00"))
        set_raw(k, "(default)", fx.REG_SZ, u16("a value literally named (default)\x00"))
        close(k)
        k = create(root, "NoDefault")
        set_raw(k, "only", fx.REG_DWORD, struct.pack("<I", 1))
        close(k)
        names = create(root, "Names")
        for n in ("Caf\u00e9", "\u041a\u043b\u044e\u0447", "with space", "dots.in.name",
                  "x\u0080y", "z\u0081", "UPPER", "lower"):
            close(create(names, n))
        mixed = create(names, "MixedCase")
        deeper = create(mixed, "Deeper")
        deepest = create(deeper, "Deepest")
        set_raw(deepest, "here", fx.REG_SZ, u16("found\x00"))
        for h in (deepest, deeper, mixed, names):
            close(h)
        classy = create(root, "Classy", "MyClassName")
        close(create(classy, "NoClass"))
        close(create(classy, "Unicode", "Kl\u00e4sse\u0416"))
        close(classy)
        h = create(root, "Deep")
        chain = [h]
        for i in range(1, 41):
            h = create(h, "d%02d" % i)
            chain.append(h)
        set_raw(h, "bottom", fx.REG_SZ, u16("forty levels down\x00"))
        for h in reversed(chain):
            close(h)
        close(create(root, "Empty"))
    finally:
        close(root)


def build_big(path):
    root = load_app_hive(path)
    try:
        many = create(root, "Many")
        for i in range(1500):
            close(create(many, "sub%04d" % i))
        close(many)
        more = create(root, "Many5000")
        for i in range(5000):
            close(create(more, "k%05d" % i))
        close(more)
        big = create(root, "Big")
        set_raw(big, "b16344", fx.REG_BINARY, bytes((i * 7) & 0xFF for i in range(16344)))
        set_raw(big, "b16345", fx.REG_BINARY, bytes((i * 11) & 0xFF for i in range(16345)))
        set_raw(big, "b20000", fx.REG_BINARY, bytes((i * 13) & 0xFF for i in range(20000)))
        set_raw(big, "b100000", fx.REG_BINARY, bytes((i * 17) & 0xFF for i in range(100000)))
        set_raw(big, "sz_big", fx.REG_SZ, u16("".join(chr(0x41 + i % 26) for i in range(30000)) + "\x00"))
        set_raw(big, "multi_big", fx.REG_MULTI_SZ,
                u16("".join("s%04d\x00" % i for i in range(3000)) + "\x00"))
        set_raw(big, "none_big", fx.REG_NONE, bytes((i * 19) & 0xFF for i in range(17000)))
        close(big)
    finally:
        close(root)


def build_dirty(folder):
    """dirty/app.hve (+ logs) and dirty-after.hve; see the module docstring."""
    live = os.path.join(folder, "live")
    os.makedirs(live)
    hive = os.path.join(live, "app.hve")
    root = load_app_hive(hive)
    try:
        k = create(root, "Before")
        set_raw(k, "v", fx.REG_SZ, u16("one\x00"))
        set_raw(k, "keep", fx.REG_DWORD, struct.pack("<I", 41))
        close(k)
        k = create(root, "Gone")
        set_raw(k, "soon", fx.REG_SZ, u16("deleted in the second session\x00"))
        close(k)
        k = create(root, "Stable")
        for i in range(20):
            set_raw(k, "s%02d" % i, fx.REG_DWORD, struct.pack("<I", i))
        close(k)
    finally:
        close(root)
    before = os.path.join(folder, "before.hve")
    shutil.copyfile(hive, before)

    root = load_app_hive(hive)
    try:
        k = create(root, "After")
        set_raw(k, "w", fx.REG_SZ, u16("two" * 3000 + "\x00"))
        set_raw(k, "n", fx.REG_QWORD, struct.pack("<Q", 2))
        close(k)
        k = create(root, "Before")
        set_raw(k, "v", fx.REG_SZ, u16("changed\x00"))
        close(k)
        winreg.DeleteKey(root, "Gone")
    finally:
        close(root)

    with open(before, "rb") as handle:
        a = handle.read()
    seq2 = struct.unpack_from("<I", a, 8)[0]
    dirty_dir = os.path.join(folder, "dirty")
    os.makedirs(dirty_dir)
    dirty = os.path.join(dirty_dir, "app.hve")
    with open(dirty, "wb") as handle:
        handle.write(fx.set_sequences(a, seq2 + 1, seq2))
    for log in ("app.hve.LOG1", "app.hve.LOG2"):
        shutil.copyfile(os.path.join(live, log), os.path.join(dirty_dir, log))
    after = os.path.join(folder, "dirty-after.hve")
    shutil.copyfile(hive, after)

    check = tempfile.mkdtemp(prefix="regf_dirty_check_")
    for name in os.listdir(dirty_dir):
        shutil.copyfile(os.path.join(dirty_dir, name), os.path.join(check, name))
    result = rtl.recover_hive(os.path.join(check, "app.hve"), os.path.join(check, "recovered.hve"))
    if not result.recovered:
        raise AssertionError("the logs did not replay onto dirty/app.hve: %s" % result.reason)
    with open(os.path.join(check, "recovered.hve"), "rb") as handle:
        rec = handle.read()
    with open(after, "rb") as handle:
        b = handle.read()
    n = fx.PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", b, 0x28)[0]
    if rec[fx.PRIMARY_BASE_BLOCK_LEN:n] != b[fx.PRIMARY_BASE_BLOCK_LEN:n]:
        raise AssertionError("replaying the logs does not give the hive Windows left")
    shutil.rmtree(check, ignore_errors=True)
    return dirty, before, after, result


# Lookups Windows answers case-insensitively (its upcase table, not ASCII
# only), checked against winreg on the hive itself: (key query, the key's
# stored path) and (key path, value query, the value's stored name).
KEY_LOOKUPS = [
    ("tYpEs", "Types"),
    ("Types\\", "Types"),
    ("NAMES\\mixedcase\\DEEPER\\deepest", "Names\\MixedCase\\Deeper\\Deepest"),
    ("names\\CAF\u00c9", "Names\\Caf\u00e9"),
    ("NAMES\\\u043a\u043b\u044e\u0447", "Names\\\u041a\u043b\u044e\u0447"),
    ("classy\\UNICODE", "Classy\\Unicode"),
    ("deep\\D01\\d02\\D03", "Deep\\d01\\d02\\d03"),
    ("names\\upper", "Names\\UPPER"),
]
KEY_MISSES = ["Typesx", "Names\\MixedCase\\Nope", "Types\\sz"]
VALUE_LOOKUPS = [
    ("Types", "SZ", "sz"),
    ("Types", "mixed_case", "MiXeD_CaSe"),
    ("Types", "WERT_\u00c4\u00d6\u00dc", "Wert_\u00e4\u00f6\u00fc"),
    ("Types", "\u0417\u041d\u0410\u0427\u0415\u041d\u0418\u0415", "\u0417\u043d\u0430\u0447\u0435\u043d\u0438\u0435"),
    ("Types", "", ""),
    ("Aliased", "", ""),
    ("Aliased", "(DEFAULT)", "(default)"),
]
VALUE_MISSES = [("NoDefault", ""), ("Types", "nope")]


def check_lookups(path, keys):
    """Every lookup above, answered by Windows on a loaded copy of `path`."""
    by_path = {k["path"]: k for k in keys}
    work = tempfile.mkdtemp(prefix="regf_lookup_")
    copy = os.path.join(work, "lookup.hve")
    shutil.copyfile(path, copy)
    root = load_app_hive(copy, winreg.KEY_READ)
    try:
        for query, stored in KEY_LOOKUPS:
            handle = winreg.OpenKey(root, query, 0, winreg.KEY_READ)
            try:
                info = _query_info(handle)
            finally:
                close(handle)
            if info["timestamp_raw"] != by_path[stored]["timestamp_raw"] or \
                    info["values"] != len(by_path[stored]["values"]):
                raise AssertionError("winreg opened %r, but not as %r" % (query, stored))
        for query in KEY_MISSES:
            try:
                close(winreg.OpenKey(root, query, 0, winreg.KEY_READ))
            except OSError:
                continue
            raise AssertionError("winreg opened %r" % query)
        for key, query, stored in VALUE_LOOKUPS:
            handle = winreg.OpenKey(root, key, 0, winreg.KEY_READ)
            try:
                data, _vtype = winreg.QueryValueEx(handle, query)
            finally:
                close(handle)
            entry = [v for v in by_path[key]["values"] if v["name"] == stored][0]
            if fx.encode_data(data) != entry["winreg"]:
                raise AssertionError("winreg read %r\\%r, but not as %r" % (key, query, stored))
        for key, query in VALUE_MISSES:
            handle = winreg.OpenKey(root, key, 0, winreg.KEY_READ)
            try:
                winreg.QueryValueEx(handle, query)
            except OSError:
                continue
            finally:
                close(handle)
            raise AssertionError("winreg read %r\\%r" % (key, query))
    finally:
        close(root)
    shutil.rmtree(work, ignore_errors=True)
    return {"keys": KEY_LOOKUPS, "key_misses": KEY_MISSES, "values": VALUE_LOOKUPS,
            "value_misses": VALUE_MISSES}


# ---------------------------------------------------------------------------
# The builder hives
# ---------------------------------------------------------------------------

def _children(prefix, n, ts0):
    return [fx.K("%s%02d" % (prefix, i), ts=ts0 + i * 10000019,
                 values=[fx.V("i", fx.REG_DWORD, struct.pack("<I", i))]) for i in range(n)]


def lists_tree():
    T = 0x01D9F00000000000
    return fx.K("ROOT", ts=T, subkeys=[
        fx.K("LI", lists="li", ts=T + 1, subkeys=_children("li", 5, T + 100)),
        fx.K("LF", lists="lf", ts=T + 2, subkeys=_children("lf", 5, T + 200)),
        fx.K("LH", lists="lh", ts=T + 3, subkeys=_children("lh", 5, T + 300)),
        fx.K("RI_LI", lists="ri:li:5", ts=T + 4, subkeys=_children("rili", 12, T + 400)),
        fx.K("RI_LH", lists="ri:lh:4", ts=T + 5, subkeys=_children("rilh", 12, T + 500)),
        fx.K("RI_LF", lists="ri:lf:5", ts=T + 6, subkeys=_children("rilf", 12, T + 600)),
        fx.K("ZeroTime", ts=0),
        fx.K("Vals", ts=T + 7, cls="BuilderClass", values=[
            fx.V("", fx.REG_SZ, u16("builder default\x00")),
            fx.V("big", fx.REG_BINARY, bytes((i * 3) & 0xFF for i in range(40000))),
            fx.V("be", fx.REG_DWORD_BIG_ENDIAN, b"\x00\x00\x01\x00"),
            fx.V("q", fx.REG_QWORD, struct.pack("<Q", 1 << 40)),
            fx.V("Utf16Name\u0416", fx.REG_SZ, u16("named in UTF-16\x00")),
        ]),
    ])


def v13_tree():
    T = 0x01C0000000000000
    return fx.K("$$$PROTO.HIV", ts=T, lists="lf", subkeys=[
        fx.K("Software", lists="ri:lf:3", ts=T + 1, subkeys=_children("app", 7, T + 1000)),
        fx.K("Leaf", lists="li", ts=T + 2, subkeys=_children("li", 4, T + 2000)),
        fx.K("Data", ts=T + 3, values=[
            fx.V("big_in_one_cell", fx.REG_BINARY, bytes((i * 5) & 0xFF for i in range(20000))),
            fx.V("sz", fx.REG_SZ, u16("old hive\x00")),
            fx.V("dw", fx.REG_DWORD, struct.pack("<I", 1999)),
        ]),
    ])


def tree_truth(tree):
    """The builder's intent in windows-hives.json's shape (subkeys in Windows' order)."""
    out = []

    def walk(k, path):
        subs = sorted(k.subkeys, key=lambda s: s.name.upper())
        out.append({"path": path, "timestamp_raw": k.ts, "class_name": k.cls,
                    "subkeys": [s.name for s in subs],
                    "values": [(v.name, v.type, fx.sha1(v.raw), len(v.raw)) for v in k.values]})
        for s in subs:
            walk(s, s.name if not path else path + "\\" + s.name)

    walk(tree, "")
    return out


def compare_intent(name, intent, windows):
    got = {k["path"]: k for k in windows}
    want = {k["path"]: k for k in intent}
    if set(got) != set(want):
        raise AssertionError("%s: Windows sees keys %r, the builder wrote %r"
                             % (name, sorted(set(got) ^ set(want)), None))
    for path, w in want.items():
        g = got[path]
        if g["timestamp_raw"] != w["timestamp_raw"] or g["class_name"] != w["class_name"] \
                or g["subkeys"] != w["subkeys"]:
            raise AssertionError("%s %r: Windows %r, builder %r" % (name, path, g, w))
        gv = [(v["name"], v["type"], v["sha1"], v["len"]) for v in g["values"]]
        if gv != w["values"]:
            raise AssertionError("%s %r values: Windows %r, builder %r" % (name, path, gv, w["values"]))


# ---------------------------------------------------------------------------

def main():
    work = tempfile.mkdtemp(prefix="regf_build_")
    files = {}

    types = os.path.join(work, "types.hve")
    build_types(types)
    big = os.path.join(work, "big.hve")
    build_big(big)
    types16 = os.path.join(work, "types16.hve")
    save_latest(types, types16)
    big16 = os.path.join(work, "big16.hve")
    save_latest(big, big16)
    dirty, before, after, recovery = build_dirty(os.path.join(work, "dirtyset"))

    lists = os.path.join(work, "lists.hve")
    with open(lists, "wb") as handle:
        handle.write(fx.HiveBuilder(minor=5).build_tree(lists_tree()))
    v13 = os.path.join(work, "v13.hve")
    with open(v13, "wb") as handle:
        handle.write(fx.HiveBuilder(minor=3, file_name="\\??\\C:\\v13.hve").build_tree(v13_tree()))

    members = {
        "types.hve": types,
        "big.hve": big,
        "types16.hve": types16,
        "big16.hve": big16,
        "dirty/app.hve": dirty,
        "dirty/app.hve.LOG1": os.path.join(os.path.dirname(dirty), "app.hve.LOG1"),
        "dirty/app.hve.LOG2": os.path.join(os.path.dirname(dirty), "app.hve.LOG2"),
        "dirty-after.hve": after,
        "lists.hve": lists,
        "v13.hve": v13,
    }
    for name, path in members.items():
        files[name] = fx.sha256_file(path)

    archive = os.path.join(HERE, "regf-hives.tar.gz")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(members):
            info = tar.gettarinfo(members[name], arcname=name)
            info.mtime, info.uid, info.gid, info.uname, info.gname, info.mode = 0, 0, 0, "", "", 0o644
            with open(members[name], "rb") as handle:
                tar.addfile(info, handle)
    with open(archive, "wb") as handle:
        handle.write(buf.getvalue())
    shutil.rmtree(work, ignore_errors=True)
    del before, after, recovery
    return files


def write_truth(built=None):
    """windows-hives.json from the hives IN THE ARCHIVE, as Windows reads them.

    `--truth-only` runs this alone over the committed archive (the hives stay
    byte for byte what they were). dirty/app.hve is read by Windows as the hive
    it was before the second session: the same bytes with the sequence numbers
    equal again, and no logs beside it.
    """
    work = tempfile.mkdtemp(prefix="regf_truth_src_")
    with tarfile.open(os.path.join(HERE, "regf-hives.tar.gz"), "r:gz") as tar:
        names = [m.name for m in tar.getmembers() if m.isfile()]
        for member in tar.getmembers():
            target = os.path.join(work, *member.name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with tar.extractfile(member) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    members = {n: os.path.join(work, *n.split("/")) for n in names}
    files = {n: fx.sha256_file(p) for n, p in members.items()}
    if built is not None and built != files:
        raise AssertionError("the archive is not the hives just built")
    hives = {}
    for name in ("types.hve", "big.hve", "types16.hve", "big16.hve", "dirty-after.hve",
                 "lists.hve", "v13.hve"):
        path = members[name]
        with open(path, "rb") as handle:
            raw = handle.read()
        bb = fx.read_base_block(raw)
        hives[name] = {"root_name": root_name(path), "minor": bb["minor"],
                       "sequence": [bb["sequence_1"], bb["sequence_2"]],
                       "cells": fx.cell_kinds(raw), "written_by": "windows",
                       "keys": read_windows(path)}
    hives["lists.hve"]["written_by"] = "HiveBuilder"
    hives["v13.hve"]["written_by"] = "HiveBuilder"
    compare_intent("lists.hve", tree_truth(lists_tree()), hives["lists.hve"]["keys"])
    compare_intent("v13.hve", tree_truth(v13_tree()), hives["v13.hve"]["keys"])

    dirty = members["dirty/app.hve"]
    with open(dirty, "rb") as handle:
        raw = handle.read()
    bb = fx.read_base_block(raw)
    before = os.path.join(work, "before.hve")
    with open(before, "wb") as handle:
        handle.write(fx.set_sequences(raw, bb["sequence_2"], bb["sequence_2"]))
    check = tempfile.mkdtemp(prefix="regf_truth_replay_")
    for name in ("app.hve", "app.hve.LOG1", "app.hve.LOG2"):
        shutil.copyfile(os.path.join(os.path.dirname(dirty), name), os.path.join(check, name))
    recovery = rtl.recover_hive(os.path.join(check, "app.hve"), os.path.join(check, "recovered.hve"))
    if not recovery.recovered:
        raise AssertionError("the committed logs do not replay: %s" % recovery.reason)
    shutil.rmtree(check, ignore_errors=True)
    hives["dirty/app.hve"] = {
        "root_name": root_name(dirty), "minor": bb["minor"],
        "sequence": [bb["sequence_1"], bb["sequence_2"]], "cells": fx.cell_kinds(raw),
        "written_by": "windows (sequence numbers set one apart by the builder)",
        "keys": read_windows(before),
        "replayed": {"entries_applied": recovery.entries_applied, "pages_applied": recovery.pages_applied,
                     "keys_from": "dirty-after.hve"},
    }
    truth = {"read": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "windows": "%s %s" % (sys.getwindowsversion().major, sys.getwindowsversion().build),
             "files": files, "hives": hives,
             "lookups": {"types16.hve": check_lookups(members["types16.hve"], hives["types16.hve"]["keys"]),
                         "types.hve": check_lookups(members["types.hve"], hives["types.hve"]["keys"])}}
    with open(os.path.join(HERE, "windows-hives.json"), "w", encoding="ascii") as handle:
        json.dump(truth, handle, sort_keys=True, ensure_ascii=True)
    shutil.rmtree(work, ignore_errors=True)
    for name, h in sorted(hives.items()):
        print("%-16s minor=%s keys=%d cells=%s" % (name, h["minor"], len(h["keys"]), h["cells"]))


if __name__ == "__main__":
    write_truth(None if "--truth-only" in sys.argv else main())
