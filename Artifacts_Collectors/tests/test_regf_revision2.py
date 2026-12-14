"""Round LIC registry part, revision 2 (0.2.47): the review of regf 92cb91d.

The lead's rulings, each pinned here:

H1  Names fold exactly as Windows folds them: one UTF-16 code unit at a time,
    through Windows' own upcase table (embedded, standard library only), never
    str.upper(). Pinned through `crow_regf.fold(text)` against the table recorded
    on Windows with ntdll RtlUpcaseUnicodeChar for every code unit 0x0000-0xFFFF
    (regf_hives/windows-upcase.json), outside the BMP (surrogate halves are left
    alone, so a supplementary character is never folded) and through lookups on
    Windows-written hives (regf_hives/regf-fold.tar.gz, build_fold.py), against
    the answers winreg gave: the Winlogon decoy (`User\\u0131nit` written before
    `Userinit`: "Userinit" is the real one), the sibling keys `ix` and `\\u0131x`,
    and 39 sampled code units where the table and str.upper() disagree or agree.
M1  A key whose parent chain is broken or cycles never gets a path that reads as
    a real one: no root name in front, a marker in front instead ("[...]", e.g.
    "[orphan]\\" or "[path cycle]\\"): Hive.key_at(offset).path, and
    registry_hive_walk's class-name key paths.
M2  A big-data value with a segment before the last that is shorter than 16,344
    bytes is damaged.
L1  open_hive raises crow_regf.HiveError and nothing else, even when a temporary
    folder cannot be made, and leaves the hive file free.
L2  Closing a hive while its buffer is still exported (a held memoryview) either
    raises in words or not; either way the recovered copy of a replayed hive is
    gone once the view is released and close() is called again.
L3  A name with a lone surrogate stays exact for lookups; crow_regf.safe_text(text)
    gives the form that can be stored (each lone surrogate replaced by U+FFFD, a
    valid pair kept), and registry_hive_walk's rows use it: every string it gives
    encodes as UTF-8 and stores in SQLite.
L5  The adapter's exceptions have python-registry's hierarchy:
    RegistryParse.RegistryException > RegistryParse.RegistryStructureDoesNotExist >
    Registry.RegistryKeyNotFoundException / RegistryValueNotFoundException, and
    RegistryParse.ParseException under RegistryException but not over the two
    not-found exceptions.
L6  A FILETIME past the year 9999 is not read as 1601 by the adapter and is not
    the same reading as a zero FILETIME; the core gives None for both.
L7  A subkey list naming the same key twice gives it once from subkeys(), or the
    key is marked damaged.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_revision2.py
"""
import datetime
import gc
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402

HIVES = fx.HIVES
UPCASE = fx.load_json(os.path.join(HIVES, "windows-upcase.json"))
FOLD = fx.load_json(os.path.join(HIVES, "windows-fold.json"))
_WORK = None
_FILES = None
_FOLD_FILES = None


def setUpModule():
    global _WORK, _FILES, _FOLD_FILES
    _WORK = tempfile.mkdtemp(prefix="regf_rev2_")
    _FILES = fx.materialise(os.path.join(_WORK, "fixtures"))
    _FOLD_FILES = {}
    folder = os.path.join(_WORK, "fold")
    os.makedirs(folder)
    with tarfile.open(os.path.join(HIVES, "regf-fold.tar.gz"), "r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile() and "/" not in member.name and ".." not in member.name:
                target = os.path.join(folder, member.name)
                with tar.extractfile(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                _FOLD_FILES[member.name] = target
    for name, want in FOLD["files"].items():
        if fx.sha256_file(_FOLD_FILES[name]) != want:
            raise AssertionError("%s is not the hive winreg's answers were recorded on" % name)


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def windows_table():
    table = list(range(0x10000))
    for unit, upcased in UPCASE["changes"]:
        table[unit] = upcased
    blob = b"".join(struct.pack("<H", t) for t in table)
    if hashlib.sha256(blob).hexdigest() != UPCASE["table_sha256"]:
        raise AssertionError("windows-upcase.json does not rebuild the table it recorded")
    return table


def copy_of(name, folder):
    os.makedirs(os.path.join(_WORK, folder), exist_ok=True)
    dst = os.path.join(_WORK, folder, os.path.basename(_FILES[name]))
    shutil.copyfile(_FILES[name], dst)
    for log in (name + ".LOG1", name + ".LOG2"):
        if log in _FILES:
            shutil.copyfile(_FILES[log], os.path.join(_WORK, folder, os.path.basename(_FILES[log])))
    return dst


# ---------------------------------------------------------------------------
# H1
# ---------------------------------------------------------------------------

class H1WindowsFold(unittest.TestCase):

    def test_every_bmp_code_unit_folds_as_windows(self):
        rg = fx.crow_regf()
        table = windows_table()
        wrong = [(u, ord(rg.fold(chr(u))) if len(rg.fold(chr(u))) == 1 else rg.fold(chr(u)), table[u])
                 for u in range(0x10000) if rg.fold(chr(u)) != chr(table[u])]
        self.assertEqual(wrong[:20], [], "%d code units fold unlike Windows' RtlUpcaseUnicodeChar "
                                         "(unit, crow_regf, Windows)" % len(wrong))

    def test_whole_names_one_code_unit_at_a_time(self):
        rg = fx.crow_regf()
        table = windows_table()
        for text in ("User\u0131nit", "\u0131x", "Stra\u00dfe", "\u00b5s", "\u1f80\u1f88", "\u03c2\u03c3",
                     "\u10d0\u10d5", "a\U00010428b", "\U00010400", "x\ud800y", "\udc00", "\ud801\udc28"):
            raw = text.encode("utf-16-le", "surrogatepass")
            units = struct.unpack("<%dH" % (len(raw) // 2), raw)
            want = b"".join(struct.pack("<H", table[u]) for u in units).decode("utf-16-le", "surrogatepass")
            self.assertEqual(rg.fold(text), want, "fold(%r)" % text)
        self.assertEqual(rg.fold("a\U00010428b"), "A\U00010428B", "a supplementary character is not folded")

    def check_fold_hive(self, name):
        rg = fx.crow_regf()
        truth = FOLD["hives"][name]
        problems = []
        with rg.open_hive(_FOLD_FILES[name], replay=False) as hive:
            for query, want in truth["key_lookups"]:
                try:
                    got = hive.key(query).value("id").data
                except rg.KeyNotFound:
                    got = None
                if got != want:
                    problems.append("key(%r): %r, winreg %r" % (query, got, want))
            for key, query, want in truth["value_lookups"]:
                try:
                    got = hive.key(key).value(query).data
                except rg.ValueNotFound:
                    got = None
                if got != want:
                    problems.append("%s value(%r): %r, winreg %r" % (key, query, got, want))
            for want in truth["keys"]:
                key = hive.key(want["path"]) if want["path"] else hive.root
                got = ([s.name for s in key.subkeys()], [(v.name, fx.sha1(bytes(v.raw))) for v in key.values()])
                exp = (want["subkeys"], [(v["name"], v["sha1"]) for v in want["values"]])
                if key.path != want["path"] or got != exp:
                    problems.append("%r: %r, Windows %r" % (want["path"], (key.path, got), exp))
        self.assertEqual(problems[:15], [], "%s: %d answers unlike winreg's" % (name, len(problems)))

    def test_lookups_as_winreg_answered_fold(self):
        self.check_fold_hive("fold.hve")

    def test_lookups_as_winreg_answered_fold16(self):
        self.check_fold_hive("fold16.hve")

    def test_the_winlogon_decoy(self):
        rg, Registry = fx.adapter()
        for name in ("fold.hve", "fold16.hve"):
            with rg.open_hive(_FOLD_FILES[name], replay=False) as hive:
                self.assertEqual(hive.key("Winlogon").value("Userinit").data, "real", name)
                self.assertEqual(hive.key("Winlogon").value("USERINIT").data, "real", name)
                self.assertEqual(hive.key("Winlogon").value("User\u0131nit").data, "decoy", name)
                self.assertEqual(hive.key("\u0131x").value("id").data, "\u0131x", name)
                self.assertEqual(hive.key("IX").value("id").data, "ix", name)
            self.assertEqual(Registry.Registry(_FOLD_FILES[name]).open("Winlogon").value("Userinit").value(), "real")


# ---------------------------------------------------------------------------
# M1
# ---------------------------------------------------------------------------

def _broken_chain_copy(folder, how):
    """types16.hve with Classy's parent pointer broken: out of the file, or at its own child."""
    rg = fx.crow_regf()
    path = copy_of("types16.hve", folder)
    with rg.open_hive(path, replay=False) as hive:
        classy = hive.key("Classy").cell_offset
        unicode_ = hive.key("Classy\\Unicode").cell_offset
        root_name = hive.root.name
    target = 0x7FFFFFF0 if how == "orphan" else unicode_ - fx.PRIMARY_BASE_BLOCK_LEN
    with open(path, "r+b") as handle:
        handle.seek(classy + 4 + 0x10)
        handle.write(struct.pack("<I", target))
    return path, classy, unicode_, root_name


class M1BrokenParentChain(unittest.TestCase):

    def check_marker(self, path, root_name, tail, label):
        self.assertFalse(path.startswith(root_name), "%s: %r reads as a real path" % (label, path))
        self.assertTrue(path.startswith("["), "%s: %r has no marker in front" % (label, path))
        self.assertTrue(path.endswith(tail), "%s: %r" % (label, path))

    def test_key_at_marks_a_broken_chain(self):
        rg = fx.crow_regf()
        for how in ("orphan", "cycle"):
            path, classy, unicode_, root_name = _broken_chain_copy("m1-keyat-" + how, how)
            with rg.open_hive(path, replay=False) as hive:
                got = hive.key_at(unicode_)
                self.assertIsNotNone(got)
                self.check_marker(got.path, root_name, "Unicode", "key_at, " + how)
                self.assertEqual(hive.key("Classy\\Unicode").path, "Classy\\Unicode", "the tree path is untouched")

    def test_the_walk_marks_a_broken_chain(self):
        fx.crow_regf()
        for how in ("orphan", "cycle"):
            path, _c, _u, root_name = _broken_chain_copy("m1-walk-" + how, how)
            out = path + ".walk.json.gz"
            code, text, _s = fx.run_child(["walk", path, out, "--full-index"], timeout=300)
            self.assertEqual(code, 0, text[-2000:])
            status = fx.load_json(out + ".status.json")
            self.assertNotIn("error", status, status.get("traceback"))
            with gzip.open(out, "rt", encoding="ascii") as handle:
                walk = json.load(handle)
            rows = {c["key_name"]: c["key_path"] for c in walk["walk"]["class_names"]}
            self.assertIn("Unicode", rows)
            self.check_marker(rows["Unicode"], root_name, "Unicode", "walk_hive class_names, " + how)


# ---------------------------------------------------------------------------
# M2
# ---------------------------------------------------------------------------

class M2ShortSegment(unittest.TestCase):

    def test_a_short_segment_before_the_last_is_damage(self):
        rg = fx.crow_regf()
        path = copy_of("big16.hve", "m2")
        with rg.open_hive(path, replay=False) as hive:
            vk = hive.key("Big").value("b100000").cell_offset
        with open(path, "r+b") as handle:
            raw = bytearray(handle.read())
            size_field, data_field = struct.unpack_from("<II", raw, vk + 4 + 0x04)
            self.assertEqual(size_field, 100000)
            db = fx.PRIMARY_BASE_BLOCK_LEN + data_field
            self.assertEqual(raw[db + 4:db + 6], b"db")
            seglist = fx.PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", raw, db + 4 + 4)[0]
            seg1 = fx.PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", raw, seglist + 4 + 4)[0]
            cell = -struct.unpack_from("<i", raw, seg1)[0]
            self.assertGreaterEqual(cell - 4, fx.BIG_DATA_SEGMENT)
            # Segment 1 of 7 shrunk by 8 bytes; the 8 become a free cell, so the hbin still walks.
            struct.pack_into("<i", raw, seg1, -(cell - 8))
            struct.pack_into("<i", raw, seg1 + cell - 8, 8)
            handle.seek(0)
            handle.write(raw)
        self.assertLess(cell - 8 - 4, fx.BIG_DATA_SEGMENT)
        with rg.open_hive(path, replay=False) as hive:
            values = {v.name: v for v in hive.key("Big").values()}
            self.assertTrue(values["b100000"].damaged, "a short segment before the last is not marked")
            for other in ("b16344", "b16345", "b20000", "sz_big"):
                self.assertFalse(values[other].damaged, other)


# ---------------------------------------------------------------------------
# L1, L2
# ---------------------------------------------------------------------------

class L1L2Lifetime(unittest.TestCase):

    def test_no_temporary_folder_raises_hive_error_or_reads(self):
        rg = fx.crow_regf()
        from Artifacts_Collectors import registry_transaction_log as rtl
        path = copy_of("dirty/app.hve", "l1")
        rtl.reset_replay_cache()
        failure = OSError(28, "No space left on device")
        with mock.patch("tempfile.mkdtemp", side_effect=failure), \
                mock.patch("tempfile.mkstemp", side_effect=failure):
            try:
                hive = rg.open_hive(path)
            except rg.HiveError:
                hive = None
            except Exception as exc:
                self.fail("open_hive raised %s, not HiveError: %s" % (type(exc).__name__, exc))
        if hive is not None:
            hive.close()
        rtl.reset_replay_cache()
        moved = path + ".moved"
        os.rename(path, moved)          # the hive is not held open
        os.rename(moved, path)

    def test_a_held_buffer_never_leaves_the_recovered_copy(self):
        rg = fx.crow_regf()
        from Artifacts_Collectors import registry_transaction_log as rtl
        rtl.reset_replay_cache()
        path = copy_of("dirty/app.hve", "l2")
        hive = rg.open_hive(path)
        self.assertTrue(hive.replayed)
        recovered = hive.recovery.recovered_path
        self.assertTrue(recovered and os.path.isfile(recovered))
        view = memoryview(hive.buffer)
        try:
            hive.close()
        except Exception as exc:
            self.assertTrue(str(exc).strip(), "close() raised without words")
        view.release()
        hive.close()
        gc.collect()
        self.assertFalse(os.path.exists(recovered), "the recovered copy is left behind")


# ---------------------------------------------------------------------------
# L3
# ---------------------------------------------------------------------------

LONE_KEY = "bad\ud800key"
LONE_CLASS = "cls\udc00x"
LONE_VALUE = "val\udfffue"


def _lone_surrogate_hive(path):
    tree = fx.K("ROOT", subkeys=[
        fx.K(LONE_KEY, cls=LONE_CLASS, values=[fx.V(LONE_VALUE, fx.REG_SZ, "x\x00".encode("utf-16-le"))],
             subkeys=[fx.K("child")]),
        fx.K("plain", values=[fx.V("v", fx.REG_DWORD, struct.pack("<I", 1))])])
    with open(path, "wb") as handle:
        handle.write(fx.HiveBuilder(minor=5).build_tree(tree))


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


class L3LoneSurrogates(unittest.TestCase):

    def test_exact_for_lookups_safe_for_storage(self):
        rg = fx.crow_regf()
        path = os.path.join(_WORK, "lone.hve")
        _lone_surrogate_hive(path)
        with rg.open_hive(path, replay=False) as hive:
            key = hive.key(LONE_KEY)
            self.assertEqual((key.name, key.path, key.class_name), (LONE_KEY, LONE_KEY, LONE_CLASS))
            self.assertEqual(key.value(LONE_VALUE).name, LONE_VALUE)
            self.assertEqual(hive.key(LONE_KEY + "\\child").path, LONE_KEY + "\\child")
        self.assertEqual(rg.safe_text(LONE_KEY), "bad\ufffdkey")
        self.assertEqual(rg.safe_text("\udc00\ud800"), "\ufffd\ufffd")
        self.assertEqual(rg.safe_text("plain \u00e9\U00010428"), "plain \u00e9\U00010428")
        self.assertEqual(rg.safe_text("\ud801\udc28"), "\U00010428", "a valid pair is one character")

    def test_the_walk_stores_without_error(self):
        fx.crow_regf()
        path = os.path.join(_WORK, "lone-walk.hve")
        _lone_surrogate_hive(path)
        out = path + ".walk.json.gz"
        code, text, _s = fx.run_child(["walk", path, out, "--full-index"], timeout=300)
        self.assertEqual(code, 0, text[-2000:])
        status = fx.load_json(out + ".status.json")
        self.assertNotIn("error", status, status.get("traceback"))
        with gzip.open(out, "rt", encoding="ascii") as handle:
            walk = json.load(handle)
        bad = []
        for s in _strings(walk):
            try:
                s.encode("utf-8")
            except UnicodeEncodeError:
                bad.append(s)
        self.assertEqual(bad, [], "registry_hive_walk gives strings that cannot be stored")
        rows = {c["key_name"]: c for c in walk["walk"]["class_names"]}
        self.assertIn("bad\ufffdkey", rows)
        self.assertEqual(rows["bad\ufffdkey"]["class_name"], "cls\ufffdx")
        paths = {rec[6] for rec in walk["value_index"]["index"].values()}
        self.assertTrue(any(p and p.endswith("\\bad\ufffdkey") for p in paths), paths)
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE r (key_path TEXT, key_name TEXT, class_name TEXT)")
        db.executemany("INSERT INTO r VALUES (?, ?, ?)",
                       [(c["key_path"], c["key_name"], c["class_name"]) for c in walk["walk"]["class_names"]] +
                       [(rec[6], rec[1], None) for rec in walk["value_index"]["index"].values()])
        db.close()


# ---------------------------------------------------------------------------
# L5, L6, L7
# ---------------------------------------------------------------------------

class L5L6L7Adapter(unittest.TestCase):

    def test_python_registry_exception_hierarchy(self):
        rg, Registry = fx.adapter()
        P = Registry.RegistryParse
        self.assertTrue(issubclass(P.RegistryStructureDoesNotExist, P.RegistryException))
        self.assertTrue(issubclass(P.ParseException, P.RegistryException))
        for exc in (Registry.RegistryKeyNotFoundException, Registry.RegistryValueNotFoundException):
            self.assertTrue(issubclass(exc, P.RegistryStructureDoesNotExist), exc.__name__)
            self.assertTrue(issubclass(exc, P.RegistryException), exc.__name__)
            self.assertFalse(issubclass(exc, P.ParseException),
                             "%s is not a ParseException in python-registry" % exc.__name__)
        self.assertTrue(issubclass(Registry.RegistryKeyNotFoundException, rg.KeyNotFound))
        self.assertTrue(issubclass(Registry.RegistryValueNotFoundException, rg.ValueNotFound))

    def test_a_filetime_past_9999_is_not_1601(self):
        rg, Registry = fx.adapter()
        path = os.path.join(_WORK, "far-future.hve")
        tree = fx.K("ROOT", subkeys=[fx.K("Far", ts=0xFFFFFFFFFFFFFFF0), fx.K("Zero", ts=0),
                                     fx.K("Max", ts=2650467743999999999)])
        with open(path, "wb") as handle:
            handle.write(fx.HiveBuilder(minor=5).build_tree(tree))
        with rg.open_hive(path, replay=False) as hive:
            self.assertIsNone(hive.key("Far").timestamp)
            self.assertEqual(hive.key("Far").timestamp_raw, 0xFFFFFFFFFFFFFFF0)
            self.assertIsNone(hive.key("Zero").timestamp)
            self.assertEqual(hive.key("Max").timestamp.year, 9999)
        reg = Registry.Registry(path)
        far, zero = reg.open("Far").timestamp(), reg.open("Zero").timestamp()
        self.assertNotEqual(far, datetime.datetime(1601, 1, 1), "a FILETIME past 9999 reads as 1601")
        self.assertNotEqual(far, zero, "a FILETIME past 9999 reads like a zero FILETIME")
        self.assertTrue(far is None or (isinstance(far, datetime.datetime) and far.tzinfo is None), repr(far))

    def test_a_subkey_listed_twice(self):
        rg = fx.crow_regf()
        tree = fx.K("ROOT", subkeys=[fx.K("Dup", subkeys=[fx.K("a"), fx.K("b"), fx.K("c")])])
        builder = fx.HiveBuilder(minor=5)
        raw = bytearray(builder.build_tree(tree))
        leaf = fx.PRIMARY_BASE_BLOCK_LEN + builder.layout["list:Dup"] + 4
        first = struct.unpack_from("<I", raw, leaf + 4)[0]
        struct.pack_into("<II", raw, leaf + 4 + 8, first, fx.lh_hash("a"))
        path = os.path.join(_WORK, "dup.hve")
        with open(path, "wb") as handle:
            handle.write(raw)
        with rg.open_hive(path, replay=False) as hive:
            key = hive.key("Dup")
            subs = key.subkeys()
            offsets = [s.cell_offset for s in subs]
            self.assertTrue(len(offsets) == len(set(offsets)) or key.damaged,
                            "a key listed twice is returned twice, unmarked: %r" % [s.name for s in subs])
            self.assertTrue({s.name for s in subs} <= {"a", "b", "c"})
            self.assertEqual(sorted(k.path for k in hive.walk()), ["", "Dup", "Dup\\a", "Dup\\c"])


if __name__ == "__main__":
    unittest.main()
