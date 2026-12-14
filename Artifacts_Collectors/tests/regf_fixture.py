"""Round LIC, registry part (release 0.2.47): the fixture for
crow_regf, Crow-Eye's own registry hive reader.

What is here, all standard library:

* the hives: the Windows-written ones (RegLoadAppKey + winreg, built by
  regf_hives/build_regf_hives.py, kept in regf_hives/regf-hives.tar.gz with
  winreg's own reading of every key in regf_hives/windows-hives.json), and a
  HiveBuilder that writes a hive cell by cell, so a test can make exactly the
  damage it wants and knows every offset it wrote;
* an independent cell enumerator (hbins and cells, nothing else) used to check
  the reader's own cell walk;
* the contract's value decoding (`contract_data`), written down once;
* `observe`: the canonical walk of crow_regf that the parity tests compare,
  run in a child process (regf_runner.py) with python-registry refused, so a
  reader that hangs or crashes cannot take the test run with it and a reader
  that leans on python-registry is caught;
* the corpus (regf_hives/regf_corpus.json): the real hives found on this PC,
  by path and sha256, with what python-registry read from each.

Nothing here writes to a hive it did not create: real hives are copied into a
temporary folder before anything opens them, and their sha256 is checked
before and after. Output stays ASCII.
"""
import base64
import gzip
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

TESTS = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(TESTS))
HIVES = os.path.join(TESTS, "regf_hives")
ARCHIVE = os.path.join(HIVES, "regf-hives.tar.gz")
TRUTH = os.path.join(HIVES, "windows-hives.json")
CORPUS = os.path.join(HIVES, "regf_corpus.json")
EXPECTATIONS = os.path.join(HIVES, "regf_parity_expectations.json")
WALK_GOLDEN = os.path.join(HIVES, "regf_walk_golden.json")
RUNNER = os.path.join(TESTS, "regf_runner.py")
PYTHON = sys.executable

PRIMARY_BASE_BLOCK_LEN = 4096
HBIN_HEADER_LEN = 32
BIG_DATA_SEGMENT = 16344          # bytes of data in one db segment
BIG_DATA_THRESHOLD = 16344        # a value longer than this is stored in a db (hive 1.4+)

REG_NONE, REG_SZ, REG_EXPAND_SZ, REG_BINARY = 0, 1, 2, 3
REG_DWORD, REG_DWORD_BIG_ENDIAN, REG_LINK, REG_MULTI_SZ = 4, 5, 6, 7
REG_RESOURCE_LIST, REG_FULL_RESOURCE_DESCRIPTOR = 8, 9
REG_RESOURCE_REQUIREMENTS_LIST, REG_QWORD = 10, 11

if CROW_EYE not in sys.path:
    sys.path.insert(0, CROW_EYE)


# ---------------------------------------------------------------------------
# The module under test
# ---------------------------------------------------------------------------

def crow_regf():
    """Import Artifacts_Collectors.crow_regf, or fail saying it is not there.

    A test that needs the reader fails here today, for the right reason: the
    package does not exist yet. It is an AssertionError (a test failure), not
    an ImportError (a collection error), so every test reports on its own.
    """
    try:
        from Artifacts_Collectors import crow_regf as mod
    except ImportError as exc:
        raise AssertionError("crow_regf is not there yet "
                             "(Artifacts_Collectors/crow_regf/): %s" % exc)
    return mod


def adapter():
    """The python-registry-shaped adapter: crow_regf.Registry."""
    mod = crow_regf()
    try:
        from Artifacts_Collectors.crow_regf import Registry as reg
    except ImportError as exc:
        raise AssertionError("crow_regf has no python-registry-shaped adapter "
                             "(Artifacts_Collectors/crow_regf/Registry.py): %s" % exc)
    return mod, reg


# ---------------------------------------------------------------------------
# Small format helpers (independent of the reader)
# ---------------------------------------------------------------------------

def base_block_checksum(block):
    """XOR of the first 127 dwords, with 0 and 0xFFFFFFFF moved off."""
    value = 0
    for (dword,) in struct.iter_unpack("<I", bytes(block[:508])):
        value ^= dword
    if value == 0xFFFFFFFF:
        return 0xFFFFFFFE
    if value == 0:
        return 1
    return value


def lh_hash(name):
    value = 0
    for ch in name.upper():
        value = (value * 37 + ord(ch)) & 0xFFFFFFFF
    return value


def name_bytes(name):
    """(bytes, compressed): Latin-1 when every character fits, UTF-16LE otherwise."""
    try:
        return name.encode("latin-1"), True
    except UnicodeEncodeError:
        return name.encode("utf-16-le", "surrogatepass"), False


def sha1(data):
    return hashlib.sha1(bytes(data)).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def filetime_floor_naive(raw):
    """A FILETIME as utils/time_utils reads it (integer microseconds, floor), naive UTC."""
    import datetime
    if not raw:
        return None
    try:
        return datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=raw // 10)
    except OverflowError:
        return None


def read_base_block(raw):
    return {
        "signature": bytes(raw[0:4]),
        "sequence_1": struct.unpack_from("<I", raw, 4)[0],
        "sequence_2": struct.unpack_from("<I", raw, 8)[0],
        "major": struct.unpack_from("<I", raw, 0x14)[0],
        "minor": struct.unpack_from("<I", raw, 0x18)[0],
        "root": struct.unpack_from("<I", raw, 0x24)[0],
        "hbins_size": struct.unpack_from("<I", raw, 0x28)[0],
        "checksum": struct.unpack_from("<I", raw, 508)[0],
        "checksum_ok": struct.unpack_from("<I", raw, 508)[0] == base_block_checksum(raw[:512]),
    }


def enumerate_cells(raw):
    """Every cell of every hbin, in file order: (offset, size, allocated, signature).

    `offset` is the file offset of the cell (its size field); `size` the cell's
    whole size, positive; a negative size field is an allocated cell. The walk
    stops at the end of the hbins the base block declares or at the first bad
    hbin header, whichever comes first.
    """
    out = []
    end = min(len(raw), PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", raw, 0x28)[0])
    at = PRIMARY_BASE_BLOCK_LEN
    while at + HBIN_HEADER_LEN <= end and raw[at:at + 4] == b"hbin":
        size = struct.unpack_from("<I", raw, at + 8)[0]
        if size < 4096 or size % 4096 or at + size > end:
            break
        cell = at + HBIN_HEADER_LEN
        while cell + 4 <= at + size:
            field = struct.unpack_from("<i", raw, cell)[0]
            length = -field if field < 0 else field
            if length < 8 or cell + length > at + size:
                break
            out.append((cell, length, field < 0, bytes(raw[cell + 4:cell + 6])))
            cell += length
        at += size
    return out


def cell_kinds(raw):
    """Count of allocated cells by signature, for the kinds the contract names."""
    counts = {}
    for _offset, _size, allocated, sig in enumerate_cells(raw):
        if not allocated:
            continue
        key = sig.decode("latin-1") if sig in (b"nk", b"vk", b"sk", b"lf", b"lh", b"li", b"ri", b"db") else "data"
        counts[key] = counts.get(key, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# The contract's value decoding, in one place
# ---------------------------------------------------------------------------

def _utf16(raw):
    raw = bytes(raw)
    if len(raw) % 2:
        raw = raw[:-1]
    return raw.decode("utf-16-le", "surrogatepass")


def contract_data(value_type, raw):
    """What crow_regf's Value.data must be for a value of this type and raw data.

    REG_SZ / REG_EXPAND_SZ: the UTF-16LE text up to the first NUL (winreg's
        reading); an odd trailing byte is dropped; no terminator is fine.
    REG_MULTI_SZ: winreg's reading (CPython's fixupMultiSZ): one trailing NUL
        dropped, then the text split on NUL, without the empty string a final
        terminator would leave; empty strings INSIDE the list are kept
        ("a\\0\\0b\\0\\0" is ["a", "", "b"]); no terminator is fine; an odd
        trailing byte is dropped. A lone NUL is [].
    REG_DWORD (4) / REG_DWORD_BIG_ENDIAN (5) / REG_QWORD (11): the integer,
        when the data has exactly the width (4, 4, 8); otherwise the raw bytes.
    everything else (BINARY, NONE, LINK, the three resource types, types
        Windows does not define, types with high bits set): the raw bytes.
    The type is matched on its full 32-bit value: 0xFFFF0001 is not REG_SZ.
    """
    raw = bytes(raw)
    if value_type in (REG_SZ, REG_EXPAND_SZ):
        return _utf16(raw).split("\x00", 1)[0]
    if value_type == REG_MULTI_SZ:
        text = _utf16(raw)
        if text.endswith("\x00"):
            text = text[:-1]
        if not text:
            return []
        parts = text.split("\x00")
        if parts[-1] == "":
            parts.pop()
        return parts
    if value_type == REG_DWORD:
        return struct.unpack("<I", raw)[0] if len(raw) == 4 else raw
    if value_type == REG_DWORD_BIG_ENDIAN:
        return struct.unpack(">I", raw)[0] if len(raw) == 4 else raw
    if value_type == REG_QWORD:
        return struct.unpack("<Q", raw)[0] if len(raw) == 8 else raw
    return raw


def encode_data(data):
    """A JSON-able form of a decoded value."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        return {"b": bytes(data).hex()}
    if isinstance(data, str):
        return {"s": data}
    if isinstance(data, bool):
        raise TypeError("a value's data is never a bool")
    if isinstance(data, int):
        return {"i": data}
    if isinstance(data, list):
        return {"m": list(data)}
    raise TypeError("unexpected data %r" % (type(data),))


# ---------------------------------------------------------------------------
# A hive written cell by cell
# ---------------------------------------------------------------------------

def _round(n, to):
    return (n + to - 1) // to * to


class V(object):
    """A value for the builder: name, type, raw data; `db` forces/forbids big data."""

    def __init__(self, name, vtype, raw, db=None, compressed=None):
        self.name, self.type, self.raw, self.db, self.compressed = name, vtype, bytes(raw), db, compressed


class K(object):
    """A key for the builder.

    `lists` says how its subkey list is written: "lh", "lf", "li", or
    "ri:<leaf kind>:<entries per leaf>" for an index root over leaves.
    """

    def __init__(self, name, values=(), subkeys=(), cls=None, ts=0x01DA0102030405F7,
                 lists="lh", sort=True):
        self.name, self.values, self.subkeys = name, list(values), list(subkeys)
        self.cls, self.ts, self.lists, self.sort = cls, ts, lists, sort


SECURITY_DESCRIPTOR = bytes.fromhex(
    # self-relative, DACL present; owner and group S-1-1-0; DACL: allow
    # Everyone KEY_ALL_ACCESS, inherited by subkeys
    "01000480" "14000000" "20000000" "00000000" "2c000000"
    "010100000000000100000000"
    "010100000000000100000000"
    "02001c000100000000021400" "3f000f00" "010100000000000100000000")


class HiveBuilder(object):
    """Writes a primary hive: base block, hbins, cells.

    Offsets the builder returns are RELATIVE to the first hbin (the form every
    offset inside a hive takes); `abs_offset` turns one into a file offset.
    `layout` names what was written where, for tests that damage it:
    "nk:<path>", "list:<path>", "leaf:<path>:<n>", "values:<path>",
    "vk:<path>:<name>", "data:<path>:<name>", "db:<path>:<name>",
    "seglist:<path>:<name>", "class:<path>", "sk".
    """

    def __init__(self, minor=5, root_name="ROOT", file_name="\\??\\C:\\crow_regf_builder.hve"):
        self.minor = minor
        self.root_name = root_name
        self.file_name = file_name
        self.area = bytearray()
        self._bin = None
        self._fill = 0
        self.layout = {}
        self.root_offset = None
        self.sk_offset = None

    # -- cells -------------------------------------------------------------
    def _close_bin(self):
        if self._bin is None:
            return
        start, size = self._bin
        left = start + size - self._fill
        if left:
            struct.pack_into("<i", self.area, self._fill, left)        # free cell
        self._bin = None

    def alloc(self, payload_len):
        size = _round(4 + payload_len, 8)
        if self._bin is None or self._fill + size > self._bin[0] + self._bin[1]:
            self._close_bin()
            bsize = max(4096, _round(HBIN_HEADER_LEN + size, 4096))
            start = len(self.area)
            self.area += bytearray(bsize)
            self.area[start:start + 4] = b"hbin"
            struct.pack_into("<II", self.area, start + 4, start, bsize)
            struct.pack_into("<Q", self.area, start + 20, 0x01DA010203040506)
            self._bin = (start, bsize)
            self._fill = start + HBIN_HEADER_LEN
        off = self._fill
        struct.pack_into("<i", self.area, off, -size)
        self._fill += size
        return off

    def cell(self, payload):
        off = self.alloc(len(payload))
        self.put(off, payload)
        return off

    def put(self, off, payload, at=0):
        self.area[off + 4 + at:off + 4 + at + len(payload)] = payload

    @staticmethod
    def abs_offset(rel):
        return PRIMARY_BASE_BLOCK_LEN + rel

    # -- records -----------------------------------------------------------
    def _value(self, path, v):
        nb, compressed = name_bytes(v.name)
        if v.compressed is not None:
            compressed = v.compressed
            nb = v.name.encode("latin-1") if compressed else v.name.encode("utf-16-le", "surrogatepass")
        raw = v.raw
        flags = 1 if (compressed and v.name) else 0
        vk = self.alloc(0x14 + len(nb))
        self.layout["vk:%s:%s" % (path, v.name)] = vk
        if len(raw) <= 4:
            size_field = len(raw) | 0x80000000
            data_field = struct.unpack("<I", raw.ljust(4, b"\x00"))[0]
        else:
            size_field = len(raw)
            big = v.db if v.db is not None else (self.minor >= 4 and len(raw) > BIG_DATA_THRESHOLD)
            if big:
                # every segment is a full 16,344-byte cell, the last one padded, as Windows writes them
                segs = [raw[i:i + BIG_DATA_SEGMENT].ljust(BIG_DATA_SEGMENT, b"\x00")
                        for i in range(0, len(raw), BIG_DATA_SEGMENT)]
                seg_offs = [self.cell(s) for s in segs]
                seglist = self.cell(b"".join(struct.pack("<I", s) for s in seg_offs))
                db = self.cell(struct.pack("<2sHII", b"db", len(segs), seglist, 0))
                self.layout["db:%s:%s" % (path, v.name)] = db
                self.layout["seglist:%s:%s" % (path, v.name)] = seglist
                for i, s in enumerate(seg_offs):
                    self.layout["seg:%s:%s:%d" % (path, v.name, i)] = s
                data_field = db
            else:
                data_field = self.cell(raw)
                self.layout["data:%s:%s" % (path, v.name)] = data_field
        self.put(vk, struct.pack("<2sHIIIHH", b"vk", len(nb) if v.name else 0, size_field,
                                 data_field, v.type & 0xFFFFFFFF, flags, 0) + (nb if v.name else b""))
        return vk

    def _leaf(self, kind, entries):
        if kind == "li":
            body = b"".join(struct.pack("<I", off) for off, _n in entries)
        elif kind == "lf":
            body = b"".join(struct.pack("<I", off) + (n[:4].encode("latin-1", "replace").ljust(4, b"\x00"))
                            for off, n in entries)
        elif kind == "lh":
            body = b"".join(struct.pack("<II", off, lh_hash(n)) for off, n in entries)
        else:
            raise ValueError(kind)
        return self.cell(struct.pack("<2sH", kind.encode(), len(entries)) + body)

    def _subkey_list(self, path, kind, entries):
        if kind.startswith("ri:"):
            _ri, leaf_kind, per = kind.split(":")
            per = int(per)
            leaves = []
            for i in range(0, len(entries), per):
                leaf = self._leaf(leaf_kind, entries[i:i + per])
                self.layout["leaf:%s:%d" % (path, i // per)] = leaf
                leaves.append(leaf)
            return self.cell(struct.pack("<2sH", b"ri", len(leaves)) + b"".join(struct.pack("<I", o) for o in leaves))
        return self._leaf(kind, entries)

    def _key(self, k, parent, path):
        nb, compressed = name_bytes(k.name)
        nk = self.alloc(0x4C + len(nb))
        self.layout["nk:%s" % path] = nk
        subs = sorted(k.subkeys, key=lambda s: s.name.upper()) if k.sort else list(k.subkeys)
        child_entries = []
        for s in subs:
            child_path = s.name if not path else path + "\\" + s.name
            child_entries.append((self._key(s, nk, child_path), s.name))
        list_off = 0xFFFFFFFF
        if child_entries:
            list_off = self._subkey_list(path, k.lists, child_entries)
            self.layout["list:%s" % path] = list_off
        values_off = 0xFFFFFFFF
        if k.values:
            vks = [self._value(path, v) for v in k.values]
            values_off = self.cell(b"".join(struct.pack("<I", o) for o in vks))
            self.layout["values:%s" % path] = values_off
        class_off, class_len = 0xFFFFFFFF, 0
        if k.cls is not None:
            cb = k.cls.encode("utf-16-le", "surrogatepass")
            class_off, class_len = self.cell(cb), len(cb)
            self.layout["class:%s" % path] = class_off
        flags = (0x20 if compressed else 0) | (0x0C if parent is None else 0)
        max_name = max([len(s.name) * 2 for s in subs] or [0])
        max_class = max([len(s.cls or "") * 2 for s in subs] or [0])
        max_vname = max([len(v.name) * 2 for v in k.values] or [0])
        max_vdata = max([len(v.raw) for v in k.values] or [0])
        payload = struct.pack("<2sHQIIIIIIIIIIIIIIIHH", b"nk", flags, k.ts, 0,
                              parent if parent is not None else 0,
                              len(child_entries), 0, list_off, 0xFFFFFFFF,
                              len(k.values), values_off, 0, class_off,
                              max_name, max_class, max_vname, max_vdata, 0,
                              len(nb), class_len) + nb
        self.put(nk, payload)
        return nk

    def build_tree(self, root, seq=(7, 7), keys_ts=None):
        """Write `root` (a K) and everything under it; returns the hive's bytes."""
        sk_placeholder = self.alloc(0x14 + len(SECURITY_DESCRIPTOR))
        self.root_offset = self._key(root, None, "")
        count = sum(1 for name in self.layout if name.startswith("nk:"))
        payload = struct.pack("<2sHIIII", b"sk", 0, sk_placeholder, sk_placeholder, count,
                              len(SECURITY_DESCRIPTOR)) + SECURITY_DESCRIPTOR
        self.put(sk_placeholder, payload)
        self.sk_offset = sk_placeholder
        self.layout["sk"] = sk_placeholder
        for name, off in list(self.layout.items()):
            if name.startswith("nk:"):
                struct.pack_into("<I", self.area, off + 4 + 0x2C, sk_placeholder)
        return self.finish(seq=seq)

    def finish(self, seq=(7, 7)):
        self._close_bin()
        block = bytearray(PRIMARY_BASE_BLOCK_LEN)
        block[0:4] = b"regf"
        struct.pack_into("<IIQIIIIIII", block, 4, seq[0], seq[1], 0x01DA010203040506,
                         1, self.minor, 0, 1, self.root_offset, len(self.area), 1)
        fname = self.file_name.encode("utf-16-le")[:64]
        block[0x30:0x30 + len(fname)] = fname
        struct.pack_into("<I", block, 508, base_block_checksum(block[:512]))
        return bytes(block) + bytes(self.area)


def set_sequences(raw, seq1, seq2):
    """The hive's bytes with new sequence numbers and a checksum to match."""
    out = bytearray(raw)
    struct.pack_into("<II", out, 4, seq1, seq2)
    struct.pack_into("<I", out, 508, base_block_checksum(out[:512]))
    return bytes(out)


# ---------------------------------------------------------------------------
# The committed hives
# ---------------------------------------------------------------------------

def load_truth():
    with open(TRUTH, "r", encoding="ascii") as handle:
        return json.load(handle)


def materialise(into):
    """Unpack regf-hives.tar.gz into `into`; returns {member: path}. Checks sha256s."""
    truth = load_truth()
    out = {}
    with tarfile.open(ARCHIVE, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            name = member.name.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise AssertionError("unsafe member %r in %s" % (name, ARCHIVE))
            target = os.path.join(into, *name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with tar.extractfile(member) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            out[name] = target
    for name, want in truth["files"].items():
        got = sha256_file(out[name])
        if got != want:
            raise AssertionError("%s in the archive is not the file the truth was read from" % name)
    return out


def truth_keys(truth, hive):
    """{path: key record} for one hive of windows-hives.json."""
    return {k["path"]: k for k in truth["hives"][hive]["keys"]}


# ---------------------------------------------------------------------------
# The canonical walk of crow_regf (run in a child; see regf_runner.py)
# ---------------------------------------------------------------------------

class RegistryRefused(object):
    """A sys.meta_path finder that refuses python-registry, recording who asked.

    Each attempt is [module, the file of the first frame outside the import
    machinery]. Callers outside crow_regf and registry_hive_walk (offline_RegClaw,
    imported by the Artifacts_Collectors package) are moved in part 2 of the
    round; reader_attempts() keeps the ones this part answers for.
    """

    def __init__(self):
        self.attempts = []

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "Registry" or fullname.startswith("Registry."):
            frame, who = sys._getframe(1), "?"
            while frame is not None:
                name = frame.f_code.co_filename
                if "importlib" not in name and not name.startswith("<"):
                    who = name
                    break
                frame = frame.f_back
            self.attempts.append([fullname, who])
            raise ImportError("python-registry is refused in this run (%s)" % fullname)
        return None

    def install(self):
        for name in list(sys.modules):
            if name == "Registry" or name.startswith("Registry."):
                del sys.modules[name]
        sys.meta_path.insert(0, self)
        return self


def reader_attempts(attempts):
    """The refused python-registry imports asked for by crow_regf or registry_hive_walk."""
    out = []
    for module, who in attempts:
        where = who.replace("\\", "/")
        if "/crow_regf/" in where or where.endswith("/registry_hive_walk.py"):
            out.append([module, who])
    return out


def _value_record(value):
    raw = bytes(value.raw)
    rec = [value.name, value.type & 0xFFFFFFFF, len(raw), sha1(raw), bool(value.damaged)]
    return rec


def observe(path, replay, out_path, with_data=False):
    """Walk every key and value crow_regf reaches; write JSON lines to out_path.

    First line: the hive's own facts. Then one line per key, in walk order:
    {"p": path, "n": name, "t": timestamp_raw, "c": class_name,
     "d": damaged, "k": [subkey names in order],
     "v": [[name, type, len(raw), sha1(raw), damaged], ...],
     "x": [contract_data agreement per value]}  (and "data" with with_data)
    """
    rg = crow_regf()
    t0 = time.time()
    hive = rg.open_hive(path, replay=replay)
    opened = time.time() - t0
    head = {
        "dirty": bool(hive.dirty), "replayed": bool(hive.replayed),
        "checksum_ok": bool(hive.checksum_ok), "sequence": list(hive.sequence),
        "version": list(hive.version), "root_name": hive.root.name,
        "open_seconds": opened,
    }
    keys = 0
    with gzip.open(out_path, "wt", encoding="ascii") as out:
        out.write(json.dumps(head) + "\n")
        for key in hive.walk():
            keys += 1
            # Damage is read last: a reader may only find it while it reads the
            # key's lists, and that is allowed.
            values = list(key.values())
            subkeys = [s.name for s in key.subkeys()]
            value_records = [_value_record(v) for v in values]
            rec = {"p": key.path, "n": key.name, "t": key.timestamp_raw,
                   "c": key.class_name, "k": subkeys, "v": value_records,
                   "d": bool(key.damaged)}
            bad = []
            for v in values:
                try:
                    want = contract_data(v.type & 0xFFFFFFFF, bytes(v.raw))
                    if encode_data(v.data) != encode_data(want):
                        bad.append(v.name)
                except Exception as exc:          # recorded, compared by the test
                    bad.append("%s: %s" % (v.name, exc))
            if bad:
                rec["x"] = bad
            if with_data:
                rec["data"] = [encode_data(v.data) for v in values]
            out.write(json.dumps(rec, ensure_ascii=True) + "\n")
        out.write(json.dumps({"end": True, "keys": keys, "seconds": time.time() - t0}) + "\n")
    hive.close()


def read_observation(path):
    head, keys, end = None, [], None
    with gzip.open(path, "rt", encoding="ascii") as handle:
        for line in handle:
            rec = json.loads(line)
            if head is None:
                head = rec
            elif rec.get("end"):
                end = rec
            else:
                keys.append(rec)
    return head, keys, end


def run_child(args, timeout):
    """Run regf_runner.py in a child; returns (returncode, stdout+stderr, seconds).

    A hang is a failure, not a wait: the child is killed at `timeout`.
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "ascii:backslashreplace"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    t0 = time.time()
    proc = subprocess.Popen([PYTHON, "-X", "utf8", RUNNER] + list(args), cwd=CROW_EYE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        code = "timeout"
    return code, out.decode("ascii", "backslashreplace"), time.time() - t0


# ---------------------------------------------------------------------------
# The corpus of real hives
# ---------------------------------------------------------------------------

def load_json(path):
    with open(path, "r", encoding="ascii") as handle:
        return json.load(handle)


def corpus():
    """The committed corpus manifest: neutral ids, sha256s and facts - never a path."""
    return load_json(CORPUS)


# Where the corpus hives are on THIS machine is local knowledge and is never
# committed (no account, machine, case or host path in a tracked file): a JSON
# file outside the repository, named by REGF_CORPUS, else the default below.
#   {"hives": {"<sha256>": {"path": "...", "logs": ["...", ...], "deep_key": "..."}}}
# regf_capture.py --write --scan PATH... writes it. Without it every corpus test
# skips, saying so; the committed Windows-written hives are tested regardless.
LOCAL_CORPUS_DEFAULT = os.path.join(os.path.expanduser("~"), ".crow_eye", "regf_corpus.local.json")


def local_corpus_path():
    return os.environ.get("REGF_CORPUS") or LOCAL_CORPUS_DEFAULT


def local_corpus():
    path = local_corpus_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle).get("hives", {})
    except (OSError, ValueError):
        return {}


def corpus_deep_key(entry):
    """The corpus hive's deepest key path (kept in the local file, not committed), or None."""
    return (local_corpus().get(entry["sha256"]) or {}).get("deep_key")


def corpus_copy(entry, into):
    """Copy one corpus hive (and its logs) into `into`; None and a reason when absent.

    Found through the local corpus file by its sha256. Copied before anything
    opens it, so nothing - not the reader, not the replay, not Windows - can
    touch the evidence; its sha256 is checked first, so a changed file is never
    compared as if it were the one the capture read.
    """
    local = local_corpus().get(entry["sha256"])
    if not local:
        return None, ("the corpus is not on this machine: no local entry for %s (REGF_CORPUS, or %s)"
                      % (entry["id"], LOCAL_CORPUS_DEFAULT.replace(os.path.expanduser("~"), "~")))
    src = local["path"]
    if not os.path.isfile(src):
        return None, "%s: the local corpus file names a hive that is not there" % entry["id"]
    if os.path.getsize(src) != entry["size"] or sha256_file(src) != entry["sha256"]:
        return None, "%s: changed since the capture (sha256)" % entry["id"]
    os.makedirs(into, exist_ok=True)
    dst = os.path.join(into, os.path.basename(src))
    shutil.copyfile(src, dst)
    want = {log["name"]: log["sha256"] for log in entry.get("logs", [])}
    for log in local.get("logs", []):
        name = os.path.basename(log)
        if name in want and os.path.isfile(log) and sha256_file(log) == want[name]:
            shutil.copyfile(log, os.path.join(into, name))
    return dst, ""


def capture_cache_dir():
    return os.environ.get("CROW_EYE_REGF_CAPTURE_CACHE") or os.path.join(
        tempfile.gettempdir(), "crow_eye_regf_capture")


def workdir(prefix):
    return tempfile.mkdtemp(prefix=prefix)


def b64(data):
    return base64.b64encode(bytes(data)).decode("ascii")


def observe_in_child(hive, out, replay=True, timeout=600, with_data=False):
    """Run observe() in a child with python-registry refused: (exit code, output, status dict)."""
    args = ["observe", hive, out] + ([] if replay else ["--no-replay"]) + (["--with-data"] if with_data else [])
    code, text, _seconds = run_child(args, timeout)
    status = {}
    if os.path.isfile(out + ".status.json"):
        status = load_json(out + ".status.json")
    return code, text, status
