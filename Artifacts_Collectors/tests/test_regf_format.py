"""Round LIC registry part (0.2.47): the hive format crow_regf covers.

  base block      signature, the checksum validated (a bad one is REPORTED, the hive
                  still read), sequence numbers, version; a file that is not a hive,
                  or is shorter than a base block, raises crow_regf.HiveError
  dirty hives     replay=True replays .LOG1/.LOG2 through registry_transaction_log
                  (byte-identical to yarp) and says so: Hive.dirty, Hive.replayed,
                  Hive.recovery (the RecoveryResult); replay=False reads the hive as
                  it is. The set is Windows' own: dirty/app.hve is the hive after a
                  first session with its sequence numbers one apart, the logs are the
                  ones Windows wrote in the second session, and replaying them gives
                  dirty-after.hve's bins byte for byte (build_regf_hives.py proves it)
  hbins and cells Hive.hbins() and Hive.cells() are the file's, as an independent
                  enumerator reads them
  cells           nk, vk, sk, lf, lh, li, ri, db: subkeys through every list kind
                  (and ri over each leaf kind), big data in db segments (> 16,344
                  bytes, hive 1.4+) and in one cell (hive 1.3)
  value types     SZ, EXPAND_SZ, MULTI_SZ, DWORD (LE, BE), QWORD, BINARY, NONE, LINK,
                  the three resource types, undefined types and device-property types
                  (0xFFFF00xx) kept raw with the full type; odd lengths, missing and
                  embedded terminators
  names           compressed (Latin-1, 0x80-0x9F included) and UTF-16 key and value names

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_format.py
"""
import os
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402

TRUTH = fx.load_truth()
_WORK = None
_FILES = None


def setUpModule():
    global _WORK, _FILES
    _WORK = tempfile.mkdtemp(prefix="regf_format_")
    _FILES = fx.materialise(_WORK)


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def copy_of(name, folder_name, with_logs=True):
    folder = os.path.join(_WORK, folder_name)
    os.makedirs(folder, exist_ok=True)
    src = _FILES[name]
    dst = os.path.join(folder, os.path.basename(src))
    shutil.copyfile(src, dst)
    if with_logs:
        for log in (name + ".LOG1", name + ".LOG2"):
            if log in _FILES:
                shutil.copyfile(_FILES[log], os.path.join(folder, os.path.basename(_FILES[log])))
    return dst


def keys_of(hive):
    out = {}
    for key in hive.walk():
        out[key.path] = (key.timestamp_raw, [s.name for s in key.subkeys()],
                         [(v.name, v.type & 0xFFFFFFFF, fx.sha1(bytes(v.raw))) for v in key.values()])
    return out


def truth_of(name):
    return {k["path"]: (k["timestamp_raw"], k["subkeys"], [(v["name"], v["type"], v["sha1"]) for v in k["values"]])
            for k in TRUTH["hives"][name]["keys"]}


class BaseBlock(unittest.TestCase):

    def test_the_fields(self):
        rg = fx.crow_regf()
        for name in ("types16.hve", "types.hve", "lists.hve"):
            with open(_FILES[name], "rb") as handle:
                bb = fx.read_base_block(handle.read(4096))
            with rg.open_hive(_FILES[name], replay=False) as hive:
                self.assertEqual(tuple(hive.sequence), (bb["sequence_1"], bb["sequence_2"]), name)
                self.assertEqual(tuple(hive.version), (1, bb["minor"]), name)
                self.assertTrue(hive.checksum_ok, name)
                self.assertFalse(hive.dirty, name)
                self.assertFalse(hive.replayed, name)

    def test_a_bad_checksum_is_reported_and_the_hive_still_read(self):
        rg = fx.crow_regf()
        path = copy_of("types16.hve", "badsum")
        with open(path, "r+b") as handle:
            handle.seek(508)
            stored = struct.unpack("<I", handle.read(4))[0]
            handle.seek(508)
            handle.write(struct.pack("<I", stored ^ 0x5A5A5A5A))
        with rg.open_hive(path, replay=False) as hive:
            self.assertFalse(hive.checksum_ok)
            self.assertEqual(keys_of(hive), truth_of("types16.hve"))

    def test_not_a_hive(self):
        rg = fx.crow_regf()
        cases = {"empty": b"", "short": b"regf" + b"\x00" * 100, "base-block-only": None,
                 "wrong-signature": b"FGER" + open(_FILES["types16.hve"], "rb").read()[4:]}
        with open(_FILES["types16.hve"], "rb") as handle:
            cases["base-block-only"] = handle.read(4096)
        for case, data in cases.items():
            path = os.path.join(_WORK, "nothive-" + case)
            with open(path, "wb") as handle:
                handle.write(data)
            with self.assertRaises(rg.HiveError, msg=case):
                rg.open_hive(path, replay=False)
        self.assertTrue(issubclass(rg.HiveError, Exception))


class DirtyHives(unittest.TestCase):

    def test_replayed_by_default_and_said_so(self):
        rg = fx.crow_regf()
        path = copy_of("dirty/app.hve", "dirty-replay")
        before = {n: fx.sha256_file(os.path.join(os.path.dirname(path), n))
                  for n in os.listdir(os.path.dirname(path))}
        with rg.open_hive(path) as hive:
            self.assertTrue(hive.dirty)
            self.assertTrue(hive.replayed)
            self.assertTrue(hive.recovery.recovered, hive.recovery.reason)
            self.assertEqual(hive.recovery.entries_applied,
                             TRUTH["hives"]["dirty/app.hve"]["replayed"]["entries_applied"])
            got = keys_of(hive)
            self.assertIn("After", got)
            self.assertNotIn("Gone", got)
            self.assertEqual(hive.key("Before").value("v").data, "changed")
        self.assertEqual(got, truth_of("dirty-after.hve"), "replayed: not the hive Windows left")
        after = {n: fx.sha256_file(os.path.join(os.path.dirname(path), n))
                 for n in os.listdir(os.path.dirname(path))}
        self.assertEqual(after, before, "the hive or its logs were written to, or a file was left beside them")

    def test_not_replayed_when_asked(self):
        rg = fx.crow_regf()
        path = copy_of("dirty/app.hve", "dirty-noreplay")
        with rg.open_hive(path, replay=False) as hive:
            self.assertTrue(hive.dirty)
            self.assertFalse(hive.replayed)
            self.assertIsNone(hive.recovery)
            got = keys_of(hive)
            self.assertEqual(hive.key("Before").value("v").data, "one")
        self.assertEqual(got, truth_of("dirty/app.hve"))

    def test_dirty_without_its_logs(self):
        rg = fx.crow_regf()
        path = copy_of("dirty/app.hve", "dirty-nologs", with_logs=False)
        with rg.open_hive(path) as hive:
            self.assertTrue(hive.dirty)
            self.assertFalse(hive.replayed)
            self.assertFalse(hive.recovery.recovered)
            self.assertTrue(hive.recovery.reason)
            got = keys_of(hive)
        self.assertEqual(got, truth_of("dirty/app.hve"))

    def test_the_replay_is_registry_transaction_log(self):
        """Hive.recovery is registry_transaction_log's own RecoveryResult for this hive:
        the replay is the yarp-identical one, not a second implementation."""
        rg = fx.crow_regf()
        from Artifacts_Collectors import registry_transaction_log as rtl
        path = copy_of("dirty/app.hve", "dirty-through-rtl")
        with rg.open_hive(path) as hive:
            self.assertIsInstance(hive.recovery, rtl.RecoveryResult)
            self.assertEqual(os.path.normcase(os.path.abspath(hive.recovery.hive_path)),
                             os.path.normcase(os.path.abspath(path)))
            self.assertTrue(hive.recovery.recovered)
            self.assertEqual(hive.recovery.source_sha256, fx.sha256_file(path))
        with rg.open_hive(_FILES["types16.hve"]) as clean:
            self.assertFalse(clean.dirty)
            self.assertFalse(clean.replayed)
            self.assertIsInstance(clean.recovery, rtl.RecoveryResult)
            self.assertFalse(clean.recovery.recovered)


class CellsAndLists(unittest.TestCase):

    def test_every_cell_kind_is_in_the_fixture(self):
        kinds = {}
        for name, hive in TRUTH["hives"].items():
            for kind, count in hive["cells"].items():
                kinds[kind] = kinds.get(kind, 0) + count
        for kind in ("nk", "vk", "sk", "lf", "lh", "li", "ri", "db"):
            self.assertGreater(kinds.get(kind, 0), 0, "no %s cell in the committed hives" % kind)

    def test_subkeys_through_every_list_kind(self):
        rg = fx.crow_regf()
        cases = [("lists.hve", "LI", "li"), ("lists.hve", "LF", "lf"), ("lists.hve", "LH", "lh"),
                 ("lists.hve", "RI_LI", "ri"), ("lists.hve", "RI_LH", "ri"), ("lists.hve", "RI_LF", "ri"),
                 ("v13.hve", "Software", "ri"), ("v13.hve", "Leaf", "li"),
                 ("big.hve", "Many", "ri"), ("big.hve", "Many5000", "ri"),
                 ("big16.hve", "Many", "ri"), ("big16.hve", "Many5000", "ri"), ("types.hve", "Names", "lf"),
                 ("types16.hve", "Names", "lh")]
        for name, path, kind in cases:
            truth = fx.truth_keys(TRUTH, name)[path]
            with open(_FILES[name], "rb") as handle:
                raw = handle.read()
            with rg.open_hive(_FILES[name], replay=False) as hive:
                key = hive.key(path)
                self.assertEqual([s.name for s in key.subkeys()], truth["subkeys"], "%s %s" % (name, path))
                nk = key.cell_offset + 4
                list_rel = struct.unpack_from("<I", raw, nk + 0x1C)[0]
                self.assertEqual(raw[4096 + list_rel + 4:4096 + list_rel + 6], kind.encode(),
                                 "%s %s: the fixture does not hold the list kind it claims" % (name, path))

    def test_big_data(self):
        rg = fx.crow_regf()
        for name, path, value, length in (("big16.hve", "Big", "b16344", 16344), ("big16.hve", "Big", "b16345", 16345),
                                          ("big16.hve", "Big", "b100000", 100000), ("big16.hve", "Big", "sz_big", 60002),
                                          ("big16.hve", "Big", "multi_big", None), ("big.hve", "Big", "b100000", 100000),
                                          ("lists.hve", "Vals", "big", 40000), ("v13.hve", "Data", "big_in_one_cell", 20000)):
            want = [v for v in fx.truth_keys(TRUTH, name)[path]["values"] if v["name"] == value][0]
            with rg.open_hive(_FILES[name], replay=False) as hive:
                got = hive.key(path).value(value)
                raw = bytes(got.raw)
                self.assertEqual((len(raw), fx.sha1(raw)), (want["len"], want["sha1"]), "%s %s" % (name, value))
                if length:
                    self.assertEqual(len(raw), length)
                self.assertEqual(fx.encode_data(got.data), want["contract"])
        self.assertGreater(TRUTH["hives"]["big16.hve"]["cells"].get("db", 0), 0)


class ValueTypes(unittest.TestCase):

    EXPECT = {
        "": "default text", "sz": "hello", "sz_empty": "", "expand": "%SystemRoot%\\system32",
        "multi": ["a", "bb", "ccc"], "multi_empty": [], "multi_inner_empty": ["a", "", "b"],
        "multi_noterm": ["x", "y"], "multi_odd": ["x", "y"],
        "dword": 0x12345678, "dword_zero": 0, "dword_short": b"\x01\x02",
        "dword_long": b"\x01\x02\x03\x04\x05\x06", "dword_be": 0x12345678, "dword_be_short": b"\x01",
        "qword": 0x1122334455667788, "qword_short": b"\x01\x02\x03\x04",
        "binary": bytes(range(40)), "binary_small": b"\x01\x02\x03", "binary_empty": b"",
        "none": b"\x00\x01", "none_empty": b"",
        "link": "\\Registry\\Machine\\Software\\Classes".encode("utf-16-le"),
        "resource_list": bytes(range(1, 41)), "full_resource_descriptor": bytes(range(2, 34)),
        "resource_requirements_list": bytes(range(3, 51)),
        "unknown_type": b"abcdef", "unknown_small": b"\x09", "devprop_type": b"\x01\x02\x03\x04\x05",
        "filetime_type": struct.pack("<Q", 0x01DA0102030405F7),
        "sz_odd": "a", "sz_odd_long": "hello", "sz_noterm": "abc", "sz_embedded": "ab",
        "sz_two_bytes": "Z", "expand_noterm": "%TEMP%",
    }
    TYPES = {"devprop_type": 0xFFFF0012, "unknown_type": 0x1234, "unknown_small": 0x77, "filetime_type": 0x10,
             "dword_be": 5, "link": 6, "resource_list": 8, "full_resource_descriptor": 9,
             "resource_requirements_list": 10, "qword": 11, "none": 0}

    def test_every_type_and_string_shape(self):
        rg = fx.crow_regf()
        for name in ("types16.hve", "types.hve"):
            with rg.open_hive(_FILES[name], replay=False) as hive:
                key = hive.key("Types")
                for value_name, want in self.EXPECT.items():
                    got = key.value(value_name)
                    self.assertEqual(fx.encode_data(got.data), fx.encode_data(want), "%s %r" % (name, value_name))
                    self.assertFalse(got.damaged, value_name)
                    if value_name in self.TYPES:
                        self.assertEqual(got.type & 0xFFFFFFFF, self.TYPES[value_name], value_name)
                for value in key.values():
                    self.assertIsInstance(value.raw, (bytes, bytearray, memoryview))
                    self.assertEqual(fx.encode_data(value.data),
                                     fx.encode_data(fx.contract_data(value.type & 0xFFFFFFFF, bytes(value.raw))),
                                     value.name)


class Names(unittest.TestCase):

    def test_compressed_and_utf16_names(self):
        rg = fx.crow_regf()
        for name in ("types16.hve", "types.hve"):
            with open(_FILES[name], "rb") as handle:
                raw = handle.read()
            with rg.open_hive(_FILES[name], replay=False) as hive:
                subs = {s.name: s for s in hive.key("Names").subkeys()}
                for key_name, compressed in (("Caf\u00e9", True), ("x\u0080y", True), ("z\u0081", True),
                                             ("\u041a\u043b\u044e\u0447", False), ("UPPER", True)):
                    self.assertIn(key_name, subs, "%s: %r" % (name, key_name))
                    flags = struct.unpack_from("<H", raw, subs[key_name].cell_offset + 4 + 2)[0]
                    self.assertEqual(bool(flags & 0x20), compressed,
                                     "%s %r: the fixture does not store the name as claimed" % (name, key_name))
                values = [v.name for v in hive.key("Types").values()]
                for value_name in ("ctl_\u0080", "ctl_\u0081", "Wert_\u00e4\u00f6\u00fc",
                                   "\u0417\u043d\u0430\u0447\u0435\u043d\u0438\u0435"):
                    self.assertIn(value_name, values, "%s: value %r" % (name, value_name))
                self.assertEqual(hive.key("Classy\\Unicode").class_name, "Kl\u00e4sse\u0416")


if __name__ == "__main__":
    unittest.main()
