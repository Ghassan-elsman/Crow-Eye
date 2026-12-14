"""The python-registry side of the crow_regf parity tests.

    python regf_capture.py --write [--scan PATH ...]
                                        (re)write the corpus manifest, the parity
                                        expectations and the walk golden
    python regf_capture.py --check      capture again and say whether it still
                                        matches what is committed

Where the real hives are is never committed. Their locations live in a local,
untracked file (regf_fixture.local_corpus_path(): REGF_CORPUS, else
~/.crow_eye/regf_corpus.local.json), keyed by the hive's sha256. --scan adds
hives to it: each PATH is a hive file, or a folder searched for hives (files
that start "regf"; logs aside). The committed manifest (regf_corpus.json)
holds only a neutral id (kind + the sha256's first 8 hex digits), the sha256
and what was read; the committed expectations hold counts and sha256s of the
identities for the corpus hives, never the key paths themselves.

Run from anywhere with the Crow-Eye venv. It is the one file of the round
that imports python-registry, on purpose: it says what python-registry reads
from every hive, so the tests can hold crow_regf to the same content.

For every hive - the committed fixture hives and every real hive of the corpus
(the local corpus file: copies already on disk; nothing is exported from the live
registry) - it walks every key and value with python-registry, in python-
registry's order, and records per key:

    p  the path from the root (the root is ""), names joined with "\\"
    n  the key's name;  t  its last-write FILETIME, raw;  c  its class name
    k  its subkeys' names, in list order
    v  per value: [name, type, len(raw), sha1(raw), damaged]

These are the values crow_regf MUST give. Where python-registry's own answer
differs from them, the difference is put down to a named rule - one of
python-registry's known losses - and listed in regf_parity_expectations.json
per hive, per rule, by count, by the sha256 of the sorted identities and with
examples. A difference no rule explains stops the capture: nothing is written
until it is understood. The rules (RULES below) are the only place the
expected value is not python-registry's.

How the expected value is read where it differs: from the same record python-
registry located (its NKRecord / VKRecord offsets), by the format's rules -
the inline flag, the data cell, the big-data (db) segments - and the
contract's decoding (regf_fixture.contract_data). The fixture hives also carry
Windows' own reading (windows-hives.json), which the tests hold crow_regf to
directly, so the rules are checked against Windows there.

The capture is cached (gzip, outside the repository; regf_fixture.
capture_cache_dir) and its sha256 committed per hive in regf_corpus.json: a test
reads the cache, or captures again while python-registry is installed, and
refuses a capture whose digest is not the committed one.

Also written: regf_walk_golden.json, what registry_hive_walk gives TODAY (on
python-registry's cells) for walk_hive and value_index / key_times, with the
two corrections a reader of its own makes: a key time is the FILETIME floored
to the microsecond (utils/time_utils) where python-registry rounds half to
even, and a compressed name is Latin-1 where python-registry reads cp1252.
"""
import datetime
import gzip
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402

CAPTURE_VERSION = 1

# The fixture hives python-registry is also captured on (from regf-hives.tar.gz).
FIXTURES = ["types.hve", "types16.hve", "big.hve", "big16.hve", "dirty/app.hve",
            "dirty-after.hve", "lists.hve", "v13.hve"]

# Hives above this size get key_times instead of the full value_index in the
# walk golden (value_index on a 128 MB SOFTWARE holds 1.1 million values).
WALK_FULL_INDEX_LIMIT = 32 * 1024 * 1024

RULES = {
    "value-name-default": "python-registry names the default value \"(default)\"; crow_regf names it \"\" "
                          "(winreg), with \"(default)\" accepted by Key.value() as an alias",
    "name-cp1252": "a compressed (one byte per character) name is Latin-1, as Windows writes it; "
                   "python-registry decodes it as cp1252, so 0x80-0x9F come out as other characters "
                   "(0x80 is the euro sign)",
    "name-cp1252-raises": "a compressed name holding a byte cp1252 does not define (0x81, 0x8D, 0x8F, "
                          "0x90, 0x9D): python-registry raises UnicodeDecodeError for the name",
    "type-masked": "python-registry's value_type() keeps only the low 12 bits (DEVPROP_MASK_TYPE); "
                   "crow_regf keeps the full 32-bit type (0xFFFF0012 stays 0xFFFF0012)",
    "raw-inline-sz-4": "an inline REG_SZ / REG_EXPAND_SZ (4 bytes or fewer) is returned by python-registry "
                       "as all 4 bytes of the offset field instead of its length",
    "raw-inline-multisz-empty": "an inline REG_MULTI_SZ is returned by python-registry as b'' whatever it holds",
    "raw-dword-width": "a REG_DWORD whose data is not 4 bytes: python-registry returns the 4 bytes of the "
                       "offset field whatever the length",
    "raw-fixed-width-through-offset": "an inline REG_QWORD / REG_DWORD_BIG_ENDIAN / type 0x10, or one whose "
                                      "data is not its width: python-registry reads a fixed 8 or 4 bytes "
                                      "through the offset field as if it were a cell",
    "raw-generic-inline-4": "an inline value of a type python-registry does not know is returned as all 4 "
                            "bytes of the offset field instead of its length",
    "raw-raises": "python-registry raises reading the value's raw data",
    "data-multisz-trailing-empty": "python-registry's REG_MULTI_SZ keeps the empty strings the terminator "
                                   "leaves (['a', 'b', '', '']); crow_regf gives winreg's list",
    "data-multisz-raises": "python-registry raises decoding a REG_MULTI_SZ of odd length",
    "data-sz-odd": "a REG_SZ / REG_EXPAND_SZ of odd length: python-registry keeps the odd byte as a character",
    "data-sz-nul": "a REG_SZ / REG_EXPAND_SZ holding text after its first NUL: python-registry's "
                   "decode_utf16le keeps some of it; winreg and crow_regf stop at the first NUL",
    "data-sz-raises": "python-registry raises decoding a REG_SZ / REG_EXPAND_SZ (invalid UTF-16)",
    "data-unknown-raises": "python-registry raises UnknownTypeException for a type it does not know; "
                           "crow_regf keeps the raw bytes",
    "data-unknown-int": "python-registry decodes a 4-byte-or-shorter value of a type it does not know as an "
                        "integer; crow_regf keeps the raw bytes",
    "data-filetime": "python-registry decodes type 0x10 as a FILETIME datetime; crow_regf keeps the raw bytes",
    "data-devprop-masked": "a type with high bits set (the device-property types, 0xFFFF00xx) is decoded by "
                           "python-registry as its low 12 bits (0xFFFF0010 as a FILETIME, 0xFFFF0012 as an "
                           "unknown type); crow_regf matches the full type, so it keeps the raw bytes",
    "data-settings-composite": "python-registry decodes settings.dat composite types (0x100-0x11F); "
                               "crow_regf keeps the raw bytes",
    "data-follows-raw": "the decoded data differs only because python-registry read the wrong raw data "
                        "(the raw rule for the same value says why)",
    "data-big-endian": "python-registry's REG_DWORD_BIG_ENDIAN is read through the offset field "
                       "(see raw-fixed-width-through-offset)",
    "class-empty": "a class-name offset with length 0: python-registry gives \"\", crow_regf gives None",
    "key-subkeys-raise": "python-registry raises listing the key's subkeys",
    "key-values-raise": "python-registry raises listing the key's values",
    "not-replayed": "python-registry does not apply the transaction logs; crow_regf (replay=True) reads the "
                    "hive as the logs leave it (compared against python-registry over the recovered copy)",
}


def _registry():
    from Registry import Registry, RegistryParse  # noqa: F401  (the oracle; see the docstring)
    return Registry, RegistryParse


def _names(raw_name, compressed):
    if compressed:
        return raw_name.decode("latin-1")
    if len(raw_name) % 2:
        raw_name = raw_name[:-1]
    return raw_name.decode("utf-16-le", "surrogatepass")


def _cell_payload(buf, rel):
    """(payload bytes, ok) of the cell at hbin-relative offset `rel`."""
    at = fx.PRIMARY_BASE_BLOCK_LEN + rel
    if rel in (0, 0xFFFFFFFF) or at + 4 > len(buf):
        return b"", False
    size = struct.unpack_from("<i", buf, at)[0]
    size = -size if size < 0 else size
    if size < 8 or at + size > len(buf):
        return b"", False
    return bytes(buf[at + 4:at + size]), True


def expected_raw(buf, vk, minor):
    """(raw, damaged) of a value by the format's rules, from python-registry's VKRecord."""
    size_field = vk.unpack_dword(0x4)
    data_field = vk.unpack_dword(0x8)
    length = size_field & 0x7FFFFFFF
    if size_field & 0x80000000:
        if length > 4:
            return struct.pack("<I", data_field), "inline data longer than 4 bytes"
        return struct.pack("<I", data_field)[:length], ""
    if length == 0:
        return b"", ""
    payload, ok = _cell_payload(buf, data_field)
    if not ok:
        return b"", "data cell out of bounds"
    if minor >= 4 and length > fx.BIG_DATA_THRESHOLD and payload[:2] == b"db":
        count, seglist = struct.unpack_from("<HI", payload, 2)
        listed, ok = _cell_payload(buf, seglist)
        if not ok or len(listed) < 4 * count:
            return b"", "big-data segment list out of bounds"
        out = bytearray()
        for i in range(count):
            seg, ok = _cell_payload(buf, struct.unpack_from("<I", listed, 4 * i)[0])
            if not ok:
                return bytes(out[:length]), "big-data segment out of bounds"
            out += seg[:min(fx.BIG_DATA_SEGMENT, length - len(out))]
            if len(out) >= length:
                break
        if len(out) < length:
            return bytes(out), "big data shorter than its length"
        return bytes(out[:length]), ""
    if length > len(payload):
        return payload, "data longer than its cell"
    return payload[:length], ""


def _classify_raw(vtype, size_field, exp, got):
    inline = bool(size_field & 0x80000000)
    t = vtype & 0xFFF
    if isinstance(got, Exception):
        return "raw-raises"
    if inline and t in (fx.REG_SZ, fx.REG_EXPAND_SZ) and len(got) == 4 and got[:len(exp)] == exp:
        return "raw-inline-sz-4"
    if inline and t == fx.REG_MULTI_SZ and got == b"":
        return "raw-inline-multisz-empty"
    if t == fx.REG_DWORD and len(exp) != 4:
        return "raw-dword-width"
    if t in (fx.REG_QWORD, fx.REG_DWORD_BIG_ENDIAN, 0x10) and (inline or len(exp) != {fx.REG_QWORD: 8, 0x10: 8}.get(t, 4)):
        return "raw-fixed-width-through-offset"
    if inline and len(got) == 4 and got[:len(exp)] == exp:
        return "raw-generic-inline-4"
    return None


def _classify_data(vtype, exp_raw, raw_rule, got, want):
    t = vtype & 0xFFFFFFFF
    if raw_rule:
        return "data-follows-raw"
    if t != t & 0xFFF:
        return "data-devprop-masked"
    if t == fx.REG_MULTI_SZ:
        if isinstance(got, Exception):
            return "data-multisz-raises"
        if isinstance(got, list) and isinstance(want, list):
            trimmed = list(got)
            while trimmed and trimmed[-1] == "" and trimmed != want:
                trimmed.pop()
            if trimmed == want:
                return "data-multisz-trailing-empty"
        return None
    if t in (fx.REG_SZ, fx.REG_EXPAND_SZ):
        if isinstance(got, Exception):
            return "data-sz-raises"
        if len(exp_raw) % 2:
            return "data-sz-odd"
        if isinstance(got, str) and got.startswith(want):
            return "data-sz-nul"
        return None
    if t == 0x10:
        return "data-filetime"
    if t == fx.REG_DWORD_BIG_ENDIAN:
        return "data-big-endian"
    masked = t & 0xFFF
    if 0x100 <= masked <= 0x11F:
        return "data-settings-composite"
    if t not in (fx.REG_NONE, fx.REG_SZ, fx.REG_EXPAND_SZ, fx.REG_BINARY, fx.REG_DWORD,
                 fx.REG_DWORD_BIG_ENDIAN, fx.REG_LINK, fx.REG_MULTI_SZ, fx.REG_RESOURCE_LIST,
                 fx.REG_FULL_RESOURCE_DESCRIPTOR, fx.REG_RESOURCE_REQUIREMENTS_LIST, fx.REG_QWORD):
        if isinstance(got, Exception):
            return "data-unknown-raises"
        if isinstance(got, int):
            return "data-unknown-int"
    return None


class Unexplained(Exception):
    pass


def _canonical_data(data):
    if isinstance(data, Exception):
        return {"raises": type(data).__name__}
    if isinstance(data, datetime.datetime):
        return {"dt": data.isoformat()}
    try:
        return fx.encode_data(data)
    except TypeError:
        return {"repr": repr(data)}


def capture(path, sink=None):
    """Walk `path` with python-registry. Returns (facts, rules) and writes records to `sink`.

    rules: {rule: sorted list of identities}; an identity is "<path>" for a key,
    "<path> : <value index> <value name>" for a value.
    """
    Registry, RegistryParse = _registry()
    reg = Registry.Registry(path)
    buf = reg._buf
    minor = struct.unpack_from("<I", buf, 0x18)[0]
    rules = {}
    digest = hashlib.sha256()
    facts = {"keys": 0, "values": 0, "deep_key": "", "deep_depth": -1, "root_name": "", "deep": {}}

    def note(rule, ident):
        rules.setdefault(rule, []).append(ident)

    def key_name(nk, parent):
        raw_name = nk.unpack_string(0x4C, nk.unpack_word(0x48))
        exp = _names(raw_name, nk.has_ascii_name())
        ident = exp if parent is None else (parent + "\\" + exp if parent else exp)
        if parent is None:
            ident = ""
        try:
            got = nk.name()
        except Exception:
            got = None
            note("name-cp1252-raises", ident)
        else:
            if got != exp:
                if nk.has_ascii_name():
                    note("name-cp1252", ident)
                else:
                    raise Unexplained("key name %r vs %r at %s" % (got, exp, ident))
        return exp

    def class_name(nk, ident):
        off = nk.unpack_dword(0x30)
        length = nk.unpack_word(0x4A)
        if off == 0xFFFFFFFF:
            return None
        payload, ok = _cell_payload(buf, off)
        exp = None
        if ok and length:
            exp = payload[:length]
            exp = exp[:len(exp) - len(exp) % 2].decode("utf-16-le", "surrogatepass").rstrip("\x00") or None
        try:
            got = nk.classname()
        except Exception as exc:
            raise Unexplained("class name raises at %s: %r" % (ident, exc))
        if (got or None) != exp:
            raise Unexplained("class name %r vs %r at %s" % (got, exp, ident))
        if got == "" and exp is None:
            note("class-empty", ident)
        return exp

    root = reg.root()
    root_nk = root._nkrecord
    facts["root_name"] = key_name(root_nk, None)
    stack = [(root, "", 0)]
    while stack:
        key, path_, depth = stack.pop()
        nk = key._nkrecord
        name = facts["root_name"] if not path_ else path_.rsplit("\\", 1)[-1]
        rec = {"p": path_, "n": name, "t": nk.unpack_qword(0x4), "c": class_name(nk, path_),
               "d": False, "k": [], "v": []}
        try:
            subs = key.subkeys()
        except Exception:
            subs = []
            note("key-subkeys-raise", path_)
        sub_entries = []
        for s in subs:
            sname = key_name(s._nkrecord, path_)
            rec["k"].append(sname)
            sub_entries.append((s, path_ + "\\" + sname if path_ else sname, depth + 1))
        try:
            values = key.values()
        except Exception:
            values = []
            note("key-values-raise", path_)
        for index, value in enumerate(values):
            vk = value._vkrecord
            has_name = vk.unpack_word(0x2) != 0
            exp_name = _names(vk.unpack_string(0x14, vk.unpack_word(0x2)), vk.unpack_word(0x10) & 1) if has_name else ""
            ident = "%s : %d %s" % (path_, index, exp_name)
            try:
                got_name = value.name()
            except Exception:
                got_name = None
                note("name-cp1252-raises", ident)
            if got_name is not None:
                if not has_name and got_name == "(default)":
                    note("value-name-default", ident)
                elif got_name != exp_name:
                    if vk.unpack_word(0x10) & 1:
                        note("name-cp1252", ident)
                    else:
                        raise Unexplained("value name %r vs %r at %s" % (got_name, exp_name, ident))
            vtype = vk.unpack_dword(0xC)
            if value.value_type() != vtype:
                note("type-masked", ident)
            exp_raw, damaged = expected_raw(buf, vk, minor)
            if damaged:
                raise Unexplained("damaged value in a real hive (%s) at %s - decide what crow_regf gives"
                                  % (damaged, ident))
            try:
                got_raw = bytes(value.raw_data())
            except Exception as exc:
                got_raw = exc
            raw_rule = None
            if got_raw != exp_raw:
                raw_rule = _classify_raw(vtype, vk.unpack_dword(0x4), exp_raw, got_raw)
                if raw_rule is None:
                    raise Unexplained("raw data %r vs %r (type 0x%x, size field 0x%x) at %s"
                                      % (got_raw[:40] if isinstance(got_raw, bytes) else got_raw,
                                         exp_raw[:40], vtype, vk.unpack_dword(0x4), ident))
                note(raw_rule, ident)
            want = fx.contract_data(vtype, exp_raw)
            try:
                got = value.value()
            except Exception as exc:
                got = exc
            if _canonical_data(got) != _canonical_data(want):
                rule = _classify_data(vtype, exp_raw, raw_rule, got, want)
                if rule is None:
                    raise Unexplained("data %r vs %r (type 0x%x) at %s"
                                      % (_canonical_data(got), _canonical_data(want), vtype, ident))
                note(rule, ident)
            rec["v"].append([exp_name, vtype, len(exp_raw), fx.sha1(exp_raw), False])
            facts["values"] += 1
        facts["keys"] += 1
        if depth > facts["deep_depth"]:
            facts["deep_depth"], facts["deep_key"] = depth, path_
            facts["deep"] = {"timestamp_raw": rec["t"], "values": len(rec["v"]), "subkeys": len(rec["k"])}
        line = json.dumps(rec, sort_keys=True, ensure_ascii=True)
        digest.update(line.encode("ascii") + b"\n")
        if sink is not None:
            sink.write(line + "\n")
        for entry in reversed(sub_entries):
            stack.append(entry)
    facts["capture_sha256"] = digest.hexdigest()
    facts["minor"] = minor
    for rule in rules:
        rules[rule] = sorted(set(rules[rule]))
    return facts, rules


def rules_summary(rules, examples=True):
    """Per rule: count, sha256 of the sorted identities and (fixture hives only) examples.

    A real hive's identities are key paths from somebody's registry; they are
    pinned by their sha256 and never written into a committed file.
    """
    out = {}
    for rule, idents in sorted(rules.items()):
        blob = "\n".join(idents).encode("utf-8", "surrogatepass")
        out[rule] = {"count": len(idents), "sha256": hashlib.sha256(blob).hexdigest()}
        if examples:
            out[rule]["examples"] = idents[:5]
    return out


def cache_path(sha256, replayed=False):
    return os.path.join(fx.capture_cache_dir(), "%s%s-v%d.jsonl.gz"
                        % (sha256, "-replayed" if replayed else "", CAPTURE_VERSION))


def capture_to_cache(path, sha256, replayed=False):
    os.makedirs(fx.capture_cache_dir(), exist_ok=True)
    target = cache_path(sha256, replayed)
    tmp = target + ".part"
    with gzip.open(tmp, "wt", encoding="ascii") as sink:
        facts, rules = capture(path, sink)
    os.replace(tmp, target)
    return facts, rules


def read_capture(sha256, replayed=False):
    """[records] from the cache, or None."""
    target = cache_path(sha256, replayed)
    if not os.path.isfile(target):
        return None
    out = []
    digest = hashlib.sha256()
    with gzip.open(target, "rt", encoding="ascii") as handle:
        for line in handle:
            digest.update(line.encode("ascii"))
            out.append(json.loads(line))
    return out, digest.hexdigest()


# ---------------------------------------------------------------------------
# registry_hive_walk today
# ---------------------------------------------------------------------------

def _ts_floor(raw):
    value = fx.filetime_floor_naive(raw)
    return value.isoformat() if value else None


def canonical_walk(walk, raw_buf):
    """HiveWalk -> JSON-able dict, with python-registry's two readings corrected.

    class_names[].timestamp: python-registry's datetime is replaced by the FILETIME
    floored to the microsecond (naive UTC), read from the key's own nk record.
    """
    def hexb(b):
        return bytes(b).hex() if b is not None else None

    out = {"bins": walk.bins, "cells_free": walk.cells_free, "free_bytes": walk.free_bytes,
           "cells_allocated": walk.cells_allocated, "error": walk.error,
           "reorganized_raw": walk.reorganized_raw}
    out["class_names"] = sorted(
        [{"key_path": c["key_path"], "key_name": c["key_name"], "class_name": c["class_name"],
          "class_length": c["class_length"],
          "timestamp": c["timestamp"].isoformat() if c["timestamp"] else None} for c in walk.class_names],
        key=lambda c: (c["key_path"], c["key_name"]))
    out["security"] = sorted([{"sk_offset": s["sk_offset"], "reference_count": s["reference_count"],
                               "descriptor": hexb(s["descriptor"]), "sample_key_path": s["sample_key_path"]}
                              for s in walk.security], key=lambda s: s["sk_offset"])

    def value(v):
        return {k: (hexb(x) if isinstance(x, (bytes, bytearray, memoryview)) else x) for k, x in sorted(v.items())}

    out["carved_keys"] = sorted([dict(value({k: x for k, x in c.items() if k != "values"}),
                                      values=[value(v) for v in c.get("values", [])])
                                 for c in walk.carved_keys], key=lambda c: c["cell_offset"])
    out["carved_values"] = sorted([value(v) for v in walk.carved_values], key=lambda v: v["cell_offset"])
    return out


def canonical_index(index, keys):
    out_index = {}
    for offset, rec in sorted(index.items()):
        out_index[str(offset)] = [rec.get("cell_offset"), rec.get("value_name"), rec.get("value_type"),
                                  rec.get("data_size"), rec.get("inline"),
                                  bytes(rec.get("data")).hex() if rec.get("data") is not None else None,
                                  rec.get("key_path"), rec.get("key_offset")]
    out_keys = {str(o): [m.get("key_path"), m.get("timestamp_raw")] for o, m in sorted(keys.items())}
    return {"index": out_index, "keys": out_keys}


def walk_golden_one(path):
    """What registry_hive_walk gives today for `path`, corrected (see canonical_walk)."""
    from Artifacts_Collectors import registry_hive_walk as rhw
    rhw.reset_index_cache()
    with open(path, "rb") as handle:
        raw = handle.read()
    walk = rhw.walk_hive(path)
    out = {"walk": canonical_walk(walk, raw)}
    Registry, _ = _registry()
    reg = Registry.Registry(path)
    raw = reg._buf
    corrections = []
    # class_names: the time floored, the path read through the parent chain
    # with the contract's names (python-registry's NKRecord.path() reads cp1252).
    by_path = _pr_paths(reg)
    for c in out["walk"]["class_names"]:
        found = by_path.get(c["key_path"]) or []
        if len(found) != 1:
            raise Unexplained("class-name key %r is not one key" % c["key_path"])
        nk = found[0]
        latin_path = _parent_chain_path(nk)
        want = _ts_floor(nk.unpack_qword(0x4))
        if c["timestamp"] != want:
            corrections.append(["class_names.timestamp", c["key_path"], c["timestamp"], want])
            c["timestamp"] = want
        if latin_path != c["key_path"]:
            corrections.append(["class_names.key_path", c["key_path"], latin_path])
            c["key_path"] = latin_path
    for s in out["walk"]["security"]:
        if any(0x80 <= ord(ch) <= 0x9F or ch == "\u20ac" for ch in s["sample_key_path"]):
            raise Unexplained("a security sample path with a cp1252 name: %r" % s["sample_key_path"])
    full = os.path.getsize(path) <= WALK_FULL_INDEX_LIMIT
    rhw.reset_index_cache()
    today = rhw.value_index(path, with_values=full)
    rhw.reset_index_cache()
    want = expected_index(reg, raw, with_values=full)
    a, b = canonical_index(*today), canonical_index(*want)
    for part in ("index", "keys"):
        for offset in sorted(set(a[part]) | set(b[part])):
            if a[part].get(offset) != b[part].get(offset):
                where = (b[part].get(offset) or a[part].get(offset))[6 if part == "index" else 0] or ""
                if not _has_cp1252_trouble(where):
                    raise Unexplained("value_index %s differs at %s: %r vs %r"
                                      % (part, offset, a[part].get(offset), b[part].get(offset)))
                corrections.append(["value_index.%s" % part, offset, a[part].get(offset), b[part].get(offset)])
    if full:
        out["value_index"] = b
    else:
        out["key_times"] = sorted([[int(o), k[0], k[1]] for o, k in b["keys"].items()])
    out["corrections"] = corrections
    return out


def _has_cp1252_trouble(text):
    return any(0x80 <= ord(ch) <= 0x9F or ch == "\u20ac" for ch in text)


def _contract_name(nk):
    return _names(nk.unpack_string(0x4C, nk.unpack_word(0x48)), nk.has_ascii_name())


def _pr_paths(reg):
    """{python-registry's path of a key: [NKRecord]}, for every key whose name it can read."""
    out = {}
    stack = [(reg.root(), None)]
    while stack:
        key, parent = stack.pop()
        nk = key._nkrecord
        try:
            name = nk.name()
        except Exception:
            continue
        p = name if parent is None else parent + "\\" + name
        out.setdefault(p, []).append(nk)
        try:
            subs = key.subkeys()
        except Exception:
            subs = []
        for s in subs:
            stack.append((s, p))
    return out


def _parent_chain_path(nk):
    """The key's path through its parent chain (as NKRecord.path() walks it), contract names."""
    parts, p, seen = [_contract_name(nk)], nk, {nk.offset()}
    while p.has_parent_key():
        p = p.parent_key()
        if p.offset() in seen:
            parts.append("[path cycle]")
            break
        seen.add(p.offset())
        parts.append(_contract_name(p))
    return "\\".join(reversed(parts))


def expected_index(reg, raw, with_values=True):
    """registry_hive_walk.value_index's traversal and records, with the contract's names.

    The same walk value_index makes today (python-registry's lists, in its
    order, the walk's own _read_value for each value), so that the only
    difference from today is the name of a key python-registry misreads.
    """
    from Artifacts_Collectors import registry_hive_walk as rhw
    index, keys = {}, {}

    def walk(key, p):
        try:
            offset = key._nkrecord.offset() - 4
        except Exception:
            offset = None
        if offset is not None:
            keys[offset] = {"key_path": p, "timestamp_raw": None}
            try:
                keys[offset]["timestamp_raw"] = rhw._sane_timestamp(
                    struct.unpack_from("<Q", raw, offset + 4 + 0x04)[0])
            except Exception:
                pass
        try:
            values = list(key.values()) if with_values else []
        except Exception:
            values = []
        for value in values:
            try:
                vk_offset = value._vkrecord.offset() - 4
            except Exception:
                continue
            record = rhw._read_value(raw, vk_offset)
            if not record:
                continue
            data = record.get("data")
            if data is not None and len(data) > rhw._PREVIEW_BYTES + 1:
                record["data"] = bytes(data[:rhw._PREVIEW_BYTES + 1])
            record["key_path"] = p
            record["key_offset"] = offset
            index[vk_offset] = record
            try:
                at = vk_offset + 4
                size_field = struct.unpack_from("<I", raw, at + 0x04)[0]
                if not (size_field & 0x80000000):
                    data_offset = struct.unpack_from("<I", raw, at + 0x08)[0]
                    cell = fx.PRIMARY_BASE_BLOCK_LEN + data_offset
                    if fx.PRIMARY_BASE_BLOCK_LEN < cell < len(raw):
                        index[cell] = record
            except Exception:
                pass
        try:
            subkeys = list(key.subkeys())
        except Exception:
            subkeys = []
        for sub in subkeys:
            walk(sub, p + "\\" + _contract_name(sub._nkrecord))

    root = reg.root()
    walk(root, _contract_name(root._nkrecord))
    return index, keys


def digest_json(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


# ---------------------------------------------------------------------------

def _hive_kind(path):
    base = os.path.basename(path).upper()
    for kind in ("NTUSER", "USRCLASS", "AMCACHE", "SOFTWARE", "SYSTEM", "SAM", "SECURITY"):
        if base.startswith(kind):
            return kind
    return "OTHER"


def _looks_like_hive(path):
    name = os.path.basename(path).upper()
    if name.endswith((".LOG", ".LOG1", ".LOG2")) or ".LOG" in name.rsplit(".", 1)[-1]:
        return False
    try:
        if os.path.getsize(path) < 8192:
            return False
        with open(path, "rb") as handle:
            return handle.read(4) == b"regf"
    except OSError:
        return False


def _candidates(scan):
    """Local corpus paths already known, then every hive under each --scan PATH."""
    out = [h["path"] for h in fx.local_corpus().values()]
    for target in scan:
        if os.path.isfile(target):
            if _looks_like_hive(target):
                out.append(target)
            continue
        for dirpath, dirs, names in os.walk(target):
            dirs.sort()
            for name in sorted(names):
                full = os.path.join(dirpath, name)
                if _looks_like_hive(full):
                    out.append(full)
    return out


def scan_corpus(scan):
    """(committed entries, local map): the real hives, deduplicated by sha256."""
    from Artifacts_Collectors import registry_transaction_log as rtl
    seen, out, local = set(), [], {}
    for path in _candidates(scan):
        if not os.path.isfile(path):
            continue
        sha = fx.sha256_file(path)
        if sha in seen:
            continue
        seen.add(sha)
        with open(path, "rb") as handle:
            raw = handle.read()
        bb = fx.read_base_block(raw)
        log_paths = rtl.find_logs_for(path)
        work = tempfile.mkdtemp(prefix="regf_corpus_")
        copy = os.path.join(work, os.path.basename(path))
        shutil.copyfile(path, copy)
        for log in log_paths:
            shutil.copyfile(log, os.path.join(work, os.path.basename(log)))
        rec = rtl.recover_hive(copy, os.path.join(work, "recovered"))
        out.append({"id": "%s-%s" % (_hive_kind(path).lower(), sha[:8]),
                    "size": len(raw), "sha256": sha, "kind": _hive_kind(path),
                    "minor": bb["minor"], "dirty": bb["sequence_1"] != bb["sequence_2"],
                    "sequence": [bb["sequence_1"], bb["sequence_2"]], "checksum_ok": bb["checksum_ok"],
                    "logs": [{"name": os.path.basename(p), "sha256": fx.sha256_file(p)} for p in log_paths],
                    "replay": {"recovered": rec.recovered, "reason": rec.reason},
                    "cells": fx.cell_kinds(raw)})
        local[sha] = {"path": os.path.abspath(path), "logs": [os.path.abspath(p) for p in log_paths]}
        shutil.rmtree(work, ignore_errors=True)
    out.sort(key=lambda e: e["id"])
    return out, local


def write_local_corpus(local):
    path = fx.local_corpus_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"note": "local only: where this machine keeps the crow_regf corpus hives; never commit",
                   "hives": local}, handle, indent=1, sort_keys=True)


def main(argv):
    write = "--write" in argv
    scan = argv[argv.index("--scan") + 1:] if "--scan" in argv else []
    import time
    started = time.time()
    entries, local = scan_corpus(scan)
    expectations = {"rules": RULES, "hives": {}}
    golden = {"fixtures": {}, "corpus": {}}
    work = tempfile.mkdtemp(prefix="regf_capture_")
    fixtures = fx.materialise(work)
    from Artifacts_Collectors import registry_transaction_log as rtl
    fixture_entries = []
    for member in FIXTURES:
        path = fixtures[member]
        sha = fx.sha256_file(path)
        with open(path, "rb") as handle:
            bb = fx.read_base_block(handle.read())
        fixture_entries.append({"id": "fixture:" + member, "member": member, "sha256": sha,
                                "size": os.path.getsize(path), "minor": bb["minor"],
                                "dirty": bb["sequence_1"] != bb["sequence_2"]})
    for entry in fixture_entries + entries:
        real = "member" not in entry
        path = local[entry["sha256"]]["path"] if real else fixtures[entry["member"]]
        t0 = time.time()
        facts, rules = capture_to_cache(path, entry["sha256"])
        entry.update({"keys": facts["keys"], "values": facts["values"], "deep": facts["deep"],
                      "deep_depth": facts["deep_depth"],
                      "root_name": facts["root_name"], "capture_sha256": facts["capture_sha256"]})
        if real:
            local[entry["sha256"]]["deep_key"] = facts["deep_key"]
            # A real hive's root name can be its owner's SID (UsrClass.dat:
            # "S-1-5-21-..._Classes"): committed by sha256 only.
            entry["root_name_sha256"] = hashlib.sha256(entry.pop("root_name").encode("utf-8")).hexdigest()
        else:
            entry["deep_key"] = facts["deep_key"]
        expectations["hives"][entry["id"]] = rules_summary(rules, examples=not real)
        # A hive whose logs replay is also captured as the logs leave it.
        logs_dir = os.path.dirname(path)
        rwork = tempfile.mkdtemp(prefix="regf_replay_")
        rcopy = os.path.join(rwork, os.path.basename(path))
        shutil.copyfile(path, rcopy)
        for log in rtl.find_logs_for(path):
            shutil.copyfile(log, os.path.join(rwork, os.path.basename(log)))
        rec = rtl.recover_hive(rcopy, os.path.join(rwork, "recovered.hve"))
        if rec.recovered:
            rfacts, rrules = capture_to_cache(os.path.join(rwork, "recovered.hve"), entry["sha256"], replayed=True)
            entry["replayed"] = {"keys": rfacts["keys"], "values": rfacts["values"],
                                 "capture_sha256": rfacts["capture_sha256"],
                                 "entries_applied": rec.entries_applied}
            expectations["hives"][entry["id"] + "+replay"] = rules_summary(rrules, examples=not real)
            a = {r["p"]: r for r in read_capture(entry["sha256"])[0]}
            b = {r["p"]: r for r in read_capture(entry["sha256"], replayed=True)[0]}
            differ = sorted(p for p in set(a) | set(b) if a.get(p) != b.get(p))
            expectations["hives"][entry["id"]]["not-replayed"] = rules_summary({"x": differ}, examples=not real)["x"]
        shutil.rmtree(rwork, ignore_errors=True)
        del logs_dir
        g = walk_golden_one(path)
        if "member" in entry:
            golden["fixtures"][entry["member"]] = g
        else:
            golden["corpus"][entry["id"]] = {"sha256": digest_json({k: v for k, v in g.items() if k != "corrections"}),
                                            "class_names": len(g["walk"]["class_names"]),
                                            "security": len(g["walk"]["security"]),
                                            "carved_keys": len(g["walk"]["carved_keys"]),
                                            "carved_values": len(g["walk"]["carved_values"]),
                                            "corrections": len(g["corrections"]),
                                            "full_index": "value_index" in g}
            os.makedirs(fx.capture_cache_dir(), exist_ok=True)
            with gzip.open(os.path.join(fx.capture_cache_dir(), "%s-walk-v%d.json.gz"
                                        % (entry["sha256"], CAPTURE_VERSION)), "wt", encoding="ascii") as h:
                json.dump(g, h, sort_keys=True, ensure_ascii=True)
        print("%-28s %8d keys %8d values  %5.1fs  rules=%s" % (
            entry["id"], entry["keys"], entry["values"], time.time() - t0,
            ",".join("%s:%d" % (r, len(i)) for r, i in sorted(rules.items()))))
    shutil.rmtree(work, ignore_errors=True)
    manifest = {"capture_version": CAPTURE_VERSION,
                "python_registry": _pr_version(),
                "fixtures": fixture_entries, "hives": entries,
                "not_obtainable": NOT_OBTAINABLE}
    if write:
        write_local_corpus(local)
        for path, obj in ((fx.CORPUS, manifest), (fx.EXPECTATIONS, expectations), (fx.WALK_GOLDEN, golden)):
            with open(path, "w", encoding="ascii") as handle:
                json.dump(obj, handle, indent=1, sort_keys=True, ensure_ascii=True)
                handle.write("\n")
        print("written in %.0fs" % (time.time() - started))
    else:
        committed = (fx.load_json(fx.CORPUS), fx.load_json(fx.EXPECTATIONS), fx.load_json(fx.WALK_GOLDEN))
        same = [json.loads(json.dumps(x, sort_keys=True)) == y
                for x, y in zip((manifest, expectations, golden), committed)]
        print("manifest, expectations, walk golden match what is committed:", same)
        return 0 if all(same) else 1
    return 0


NOT_OBTAINABLE = [
    "a real dirty hive WITH the logs Windows wrote beside it (the seven hives registry_transaction_log was "
    "checked against yarp on came from one VSS snapshot that is no longer on disk; every real dirty hive here "
    "was collected without its logs) - covered by the Windows-written dirty set in the fixture",
    "the hives of the Sentinel field machines (they live on the Sentinel server, not on this PC)",
    "hives in Sentinel's fixtures/oracle (it holds parser goldens, no hive files)",
    "an XP-era hive written by Windows itself at version 1.3 with li leaves directly under a key "
    "(Windows' own 1.3 app hives use li only under ri) - covered by HiveBuilder's v13.hve, which Windows reads",
    "a hive with a transaction (TxR) or a volatile key - not written to a hive file",
]


def _pr_version():
    try:
        from importlib.metadata import version
        return version("python-registry")
    except Exception:
        return "unknown"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
