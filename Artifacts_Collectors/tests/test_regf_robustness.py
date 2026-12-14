"""Round LIC registry part (0.2.47): a damaged hive never stops the read.

The reliability rules, each with a test. Every damaged hive is written by
regf_fixture.HiveBuilder (so the test knows every offset it broke) from one
tree, and read in a child process (python-registry refused) with a time bound:

  * a bad cell never aborts the hive - the key or value is marked damaged
    (Key.damaged / Value.damaged: a non-empty reason; "" when sound) and the walk
    goes on; everything the damage did not touch reads exactly as written;
  * every offset is bounds-checked (subkey list entries, value lists and their
    entries, data cells, big-data segments, class names, the root);
  * a subkey-list loop (an ri holding itself, two ri holding each other) and a
    key cycle (a subkey entry pointing at the key itself or an ancestor) are
    detected: the key is damaged, no key is reported twice, the walk ends;
  * odd-length strings and missing terminators read (test_regf_format has the
    Windows-written ones); an odd-length UTF-16 name reads its whole characters;
  * an unknown data type is kept raw (test_regf_format: 0x1234, 0x77, 0xFFFF0012);
  * the input is never written: the file (and the logs of a dirty hive) has the
    same sha256 and modification time after, and is read-only while read;
  * truncated, bit-flipped and loop-linked hives (a fixed seed) never crash or
    hang: each is either read, or refused with crow_regf.HiveError, and each read
    reports every key once.

What a damaged value gives:
  data cell out of bounds        raw == b""
  data longer than its cell      raw == the cell's whole payload
  a big-data segment out of bounds   raw == the segments before it

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_robustness.py
"""
import json
import os
import random
import shutil
import stat
import struct
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402

V, K = fx.V, fx.K
OUT_OF_BOUNDS = 0x7FFFFFF0
FUZZ_SEED = 20261127
_WORK = None


def setUpModule():
    global _WORK
    _WORK = tempfile.mkdtemp(prefix="regf_robust_")


def tearDownModule():
    for dirpath, _dirs, names in os.walk(_WORK):
        for name in names:
            try:
                os.chmod(os.path.join(dirpath, name), stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
    shutil.rmtree(_WORK, ignore_errors=True)


BIG = bytes((i * 7 + 3) & 0xFF for i in range(40000))


def robust_tree():
    T = 0x01DB000000000000
    return K("ROOT", ts=T, subkeys=[
        K("A", ts=T + 1, values=[V("a1", fx.REG_SZ, "alpha\x00".encode("utf-16-le")),
                                 V("a2", fx.REG_DWORD, struct.pack("<I", 1)),
                                 V("a3", fx.REG_BINARY, bytes(range(40)))],
          subkeys=[K("A1", ts=T + 2, values=[V("x", fx.REG_DWORD, struct.pack("<I", 7))]), K("A2", ts=T + 3)]),
        K("B", ts=T + 4, lists="ri:lh:2",
          subkeys=[K("B%d" % i, ts=T + 10 + i, values=[V("i", fx.REG_DWORD, struct.pack("<I", i))]) for i in range(5)]),
        K("C", ts=T + 5, cls="ClassC", values=[V("big", fx.REG_BINARY, BIG),
                                               V("small", fx.REG_SZ, "small\x00".encode("utf-16-le"))]),
        K("D", ts=T + 6, values=[V("v%d" % i, fx.REG_DWORD, struct.pack("<I", i)) for i in range(5)]),
        K("E", ts=T + 7, subkeys=[K("E1", ts=T + 20, subkeys=[K("E2", ts=T + 21, subkeys=[
            K("E3", ts=T + 22, values=[V("leaf", fx.REG_SZ, "deep\x00".encode("utf-16-le"))])])])]),
        K("F", ts=T + 8, lists="ri:li:2", subkeys=[K("F%d" % i, ts=T + 30 + i) for i in range(4)]),
        K("G", ts=T + 9, values=[V("OddNm", fx.REG_SZ, "odd\x00".encode("utf-16-le"), compressed=False)]),
    ])


def expected_tree(tree):
    out = {}

    def walk(k, path):
        subs = sorted(k.subkeys, key=lambda s: s.name.upper())
        out[path] = {"n": k.name, "t": k.ts, "c": k.cls, "k": [s.name for s in subs],
                     "v": [[v.name, v.type, len(v.raw), fx.sha1(v.raw), False] for v in k.values]}
        for s in subs:
            walk(s, s.name if not path else path + "\\" + s.name)
    walk(tree, "")
    return out


EXPECTED = expected_tree(robust_tree())


def build():
    b = fx.HiveBuilder(minor=5)
    raw = bytearray(b.build_tree(robust_tree()))
    return raw, b.layout


def at(layout, name, field=0):
    """File offset of a record field: the cell named `name`, `field` bytes into its payload."""
    return fx.PRIMARY_BASE_BLOCK_LEN + layout[name] + 4 + field


def put32(raw, offset, value):
    struct.pack_into("<I", raw, offset, value & 0xFFFFFFFF)


def entry(layout, list_name, index, width):
    """File offset of entry `index` of a list cell (lh/lf: 8 bytes, li/ri/value list: 4)."""
    base = at(layout, list_name) + (0 if list_name.startswith("values:") or list_name.startswith("seglist:") else 4)
    return base + width * index


# Each case: (damage(raw, layout), expectations)
#   missing:        paths not reported at all
#   damaged_keys:   paths whose Key.damaged must be truthy
#   damaged_values: (path, value name) whose Value.damaged must be truthy
#   changed:        paths whose record differs from the tree (checked by `check`)
#   check:          extra assertions on {path: record}
CASES = {}


def case(name, **expect):
    def wrap(fn):
        CASES[name] = (fn, expect)
        return fn
    return wrap


@case("bad-nk-signature", missing=["A\\A1"], damaged_keys=["A"], changed=["A"],
      check=lambda t, o: t.assertEqual(o["A"]["k"], ["A2"]))
def _bad_nk(raw, layout):
    raw[at(layout, "nk:A\\A1"):at(layout, "nk:A\\A1") + 2] = b"zz"


@case("subkey-offset-out-of-bounds", missing=["A\\A1"], damaged_keys=["A"], changed=["A"],
      check=lambda t, o: t.assertEqual(o["A"]["k"], ["A2"]))
def _sub_oob(raw, layout):
    put32(raw, entry(layout, "list:A", 0, 8), OUT_OF_BOUNDS)


@case("value-list-out-of-bounds", damaged_keys=["D"], changed=["D"],
      check=lambda t, o: t.assertEqual(o["D"]["v"], []))
def _vlist_oob(raw, layout):
    put32(raw, at(layout, "nk:D", 0x28), OUT_OF_BOUNDS)


@case("value-entry-out-of-bounds", damaged_keys=["D"], changed=["D"],
      check=lambda t, o: t.assertEqual([v[0] for v in o["D"]["v"]], ["v0", "v1", "v3", "v4"]))
def _ventry_oob(raw, layout):
    put32(raw, entry(layout, "values:D", 2, 4), OUT_OF_BOUNDS)


@case("value-entry-not-a-vk", damaged_keys=["D"], changed=["D"],
      check=lambda t, o: t.assertEqual([v[0] for v in o["D"]["v"]], ["v0", "v1", "v3", "v4"]))
def _ventry_nk(raw, layout):
    put32(raw, entry(layout, "values:D", 2, 4), layout["nk:A"])


@case("data-out-of-bounds", damaged_values=[("A", "a3")], changed=["A"],
      check=lambda t, o: t.assertEqual(o["A"]["v"][2][2:4], [0, fx.sha1(b"")]))
def _data_oob(raw, layout):
    put32(raw, at(layout, "vk:A:a3", 0x08), OUT_OF_BOUNDS)


def _check_overrun(t, o):
    payload = bytes(range(40)) + b"\x00" * 4           # the 48-byte cell's 44-byte payload
    t.assertEqual(o["A"]["v"][2][2:4], [len(payload), fx.sha1(payload)])


@case("data-longer-than-its-cell", damaged_values=[("A", "a3")], changed=["A"], check=_check_overrun)
def _data_long(raw, layout):
    put32(raw, at(layout, "vk:A:a3", 0x04), 5000)


@case("big-data-segment-out-of-bounds", damaged_values=[("C", "big")], changed=["C"],
      check=lambda t, o: t.assertEqual(o["C"]["v"][0][2:4], [fx.BIG_DATA_SEGMENT, fx.sha1(BIG[:fx.BIG_DATA_SEGMENT])]))
def _seg_oob(raw, layout):
    put32(raw, entry(layout, "seglist:C:big", 1, 4), OUT_OF_BOUNDS)


@case("class-name-out-of-bounds", damaged_keys=["C"], changed=["C"],
      check=lambda t, o: t.assertIsNone(o["C"]["c"]))
def _class_oob(raw, layout):
    put32(raw, at(layout, "nk:C", 0x30), OUT_OF_BOUNDS)


def _check_name_long(t, o):
    # The key whose name runs past its cell is either left out (and its parent
    # marked) or reported marked damaged, under whatever name could be read.
    others = [p for p in o if p.startswith("A\\") and p != "A\\A1"]
    if others:
        t.assertEqual(len(others), 1, others)
        t.assertTrue(o[others[0]]["d"], "the key with the broken name is not marked damaged")
    else:
        t.assertTrue(o["A"]["d"], "the key with the broken name is left out without a mark")
    t.assertIn("A1", o["A"]["k"])


@case("name-length-past-the-cell", missing=["A\\A2"], optional=["A\\A2"], changed=["A"], extra_under="A\\",
      check=_check_name_long)
def _name_long(raw, layout):
    struct.pack_into("<H", raw, at(layout, "nk:A\\A2", 0x48), 0x7FFF)


@case("ri-holds-itself", missing=["B\\B0", "B\\B1"], damaged_keys=["B"], changed=["B"],
      check=lambda t, o: t.assertEqual(o["B"]["k"], ["B2", "B3", "B4"]))
def _ri_self(raw, layout):
    put32(raw, entry(layout, "list:B", 0, 4), layout["list:B"])


# An ri entry must point at a leaf (li, lf, lh); an ri inside an ri is damage,
# skipped - so two ri that hold each other give each key its other leaves only.
@case("two-ri-hold-each-other", missing=["B\\B0", "B\\B1", "F\\F0", "F\\F1"],
      damaged_keys=["B", "F"], changed=["B", "F"],
      check=lambda t, o: (t.assertEqual(o["B"]["k"], ["B2", "B3", "B4"]), t.assertEqual(o["F"]["k"], ["F2", "F3"])))
def _ri_mutual(raw, layout):
    put32(raw, entry(layout, "list:B", 0, 4), layout["list:F"])
    put32(raw, entry(layout, "list:F", 0, 4), layout["list:B"])


@case("subkey-points-at-the-root", missing=["E\\E1\\E2\\E3"], damaged_keys=["E\\E1\\E2"], changed=["E\\E1\\E2"],
      check=lambda t, o: t.assertEqual(o["E\\E1\\E2"]["k"], []))
def _cycle_root(raw, layout):
    put32(raw, entry(layout, "list:E\\E1\\E2", 0, 8), layout["nk:"])


@case("subkey-points-at-its-parent", missing=["E\\E1\\E2\\E3"], damaged_keys=["E\\E1\\E2"],
      changed=["E\\E1\\E2"], check=lambda t, o: t.assertEqual(o["E\\E1\\E2"]["k"], []))
def _cycle_parent(raw, layout):
    put32(raw, entry(layout, "list:E\\E1\\E2", 0, 8), layout["nk:E\\E1"])


@case("subkey-points-at-itself", missing=["E\\E1\\E2", "E\\E1\\E2\\E3"], damaged_keys=["E\\E1"],
      changed=["E\\E1"], check=lambda t, o: t.assertEqual(o["E\\E1"]["k"], []))
def _cycle_self(raw, layout):
    put32(raw, entry(layout, "list:E\\E1", 0, 8), layout["nk:E\\E1"])


@case("value-count-past-the-list", damaged_keys=["D"], changed=["D"],
      check=lambda t, o: t.assertEqual([v[0] for v in o["D"]["v"]][:5], ["v%d" % i for i in range(5)]))
def _vcount(raw, layout):
    put32(raw, at(layout, "nk:D", 0x24), 1000)


@case("subkey-count-without-a-list", damaged_keys=["D"], changed=["D"],
      check=lambda t, o: t.assertEqual(o["D"]["k"], []))
def _scount(raw, layout):
    put32(raw, at(layout, "nk:D", 0x14), 50)


def _check_odd(t, o):
    t.assertEqual(o["G"]["v"][0][0], "Od", "an odd-length UTF-16 name reads its whole characters")


@case("odd-length-utf16-name", changed=["G"], check=_check_odd)
def _odd_name(raw, layout):
    struct.pack_into("<H", raw, at(layout, "vk:G:OddNm", 0x02), 5)


@case("root-out-of-bounds", hive_error=True)
def _root_oob(raw, layout):
    put32(raw, 0x24, OUT_OF_BOUNDS)
    put32(raw, 508, fx.base_block_checksum(raw[:512]))


@case("root-is-not-a-key", hive_error=True)
def _root_sk(raw, layout):
    put32(raw, 0x24, layout["sk"])
    put32(raw, 508, fx.base_block_checksum(raw[:512]))


def observe(path, timeout=60):
    out = path + ".jsonl.gz"
    code, text, status = fx.observe_in_child(path, out, replay=False, timeout=timeout)
    return code, text, status, out


class DamagedCells(unittest.TestCase):

    def run_case(self, name):
        damage, expect = CASES[name]
        raw, layout = build()
        damage(raw, layout)
        path = os.path.join(_WORK, name + ".hve")
        with open(path, "wb") as handle:
            handle.write(raw)
        code, text, status, out = observe(path)
        self.assertNotEqual(code, "timeout", "%s: the read hung" % name)
        self.assertEqual(code, 0, "%s: the child crashed: %s" % (name, text[-2000:]))
        if expect.get("hive_error"):
            self.assertTrue(status.get("hive_error"), "%s: not refused with HiveError: %s" % (name, status))
            return
        self.assertTrue(status.get("ok"), "%s: %s" % (name, status.get("traceback") or status))
        _head, keys, end = fx.read_observation(out)
        self.assertIsNotNone(end, "%s: the walk did not finish" % name)
        paths = [k["p"] for k in keys]
        self.assertEqual(len(paths), len(set(paths)), "%s: a key reported twice" % name)
        got = {k["p"]: k for k in keys}
        missing = set(expect.get("missing", []))
        optional = set(expect.get("optional", []))
        for p in missing - optional:
            self.assertNotIn(p, got, "%s: %r is read though its cell is broken" % (name, p))
        extra = [p for p in got if p not in EXPECTED]
        allowed = expect.get("extra_under")
        self.assertEqual([p for p in extra if not (allowed and p.startswith(allowed))], [],
                         "%s: keys reported that were never written" % name)
        changed = set(expect.get("changed", []))
        for p, want in EXPECTED.items():
            if p in missing or p in optional:
                continue
            self.assertIn(p, got, "%s: %r is lost, though the damage does not touch it" % (name, p))
            if p in changed:
                continue
            rec = {f: got[p][f] for f in ("n", "t", "c", "k", "v")}
            self.assertEqual(rec, want, "%s: %r is not what was written" % (name, p))
            self.assertFalse(got[p]["d"], "%s: %r marked damaged" % (name, p))
        for p in expect.get("damaged_keys", []):
            self.assertTrue(got[p]["d"], "%s: %r not marked damaged" % (name, p))
        for p, value in expect.get("damaged_values", []):
            flags = [v[4] for v in got[p]["v"] if v[0] == value]
            self.assertEqual(flags, [True], "%s: %r value %r not marked damaged" % (name, p, value))
        for p in optional:
            if p in got and p in missing:
                self.assertTrue(got[p]["d"], "%s: %r is read from a broken cell without being marked" % (name, p))
        if expect.get("check"):
            expect["check"](self, got)

    def test_bad_nk_signature(self):
        self.run_case("bad-nk-signature")

    def test_subkey_offset_out_of_bounds(self):
        self.run_case("subkey-offset-out-of-bounds")

    def test_value_list_out_of_bounds(self):
        self.run_case("value-list-out-of-bounds")

    def test_value_entry_out_of_bounds(self):
        self.run_case("value-entry-out-of-bounds")

    def test_value_entry_not_a_vk(self):
        self.run_case("value-entry-not-a-vk")

    def test_data_out_of_bounds(self):
        self.run_case("data-out-of-bounds")

    def test_data_longer_than_its_cell(self):
        self.run_case("data-longer-than-its-cell")

    def test_big_data_segment_out_of_bounds(self):
        self.run_case("big-data-segment-out-of-bounds")

    def test_class_name_out_of_bounds(self):
        self.run_case("class-name-out-of-bounds")

    def test_name_length_past_the_cell(self):
        self.run_case("name-length-past-the-cell")

    def test_ri_holds_itself(self):
        self.run_case("ri-holds-itself")

    def test_two_ri_hold_each_other(self):
        self.run_case("two-ri-hold-each-other")

    def test_subkey_points_at_the_root(self):
        self.run_case("subkey-points-at-the-root")

    def test_subkey_points_at_its_parent(self):
        self.run_case("subkey-points-at-its-parent")

    def test_subkey_points_at_itself(self):
        self.run_case("subkey-points-at-itself")

    def test_value_count_past_the_list(self):
        self.run_case("value-count-past-the-list")

    def test_subkey_count_without_a_list(self):
        self.run_case("subkey-count-without-a-list")

    def test_odd_length_utf16_name(self):
        self.run_case("odd-length-utf16-name")

    def test_root_out_of_bounds(self):
        self.run_case("root-out-of-bounds")

    def test_root_is_not_a_key(self):
        self.run_case("root-is-not-a-key")

    def test_the_intact_tree_reads_whole(self):
        """The control: the undamaged builder hive reads exactly as written, nothing damaged."""
        raw, _layout = build()
        path = os.path.join(_WORK, "intact.hve")
        with open(path, "wb") as handle:
            handle.write(raw)
        code, text, status, out = observe(path)
        self.assertEqual(code, 0, text)
        self.assertTrue(status.get("ok"), status.get("traceback") or status)
        _head, keys, _end = fx.read_observation(out)
        got = {k["p"]: {f: k[f] for f in ("n", "t", "c", "k", "v")} for k in keys}
        self.assertEqual(got, EXPECTED)
        self.assertFalse(any(k["d"] for k in keys))


class NeverWritten(unittest.TestCase):

    def test_the_input_is_never_written(self):
        """Read-only while read, and the same sha256 and mtime after: a clean hive, the dirty
        set (hive and both logs, replayed), and a damaged hive."""
        rg = fx.crow_regf()
        work = os.path.join(_WORK, "nowrite")
        os.makedirs(work)
        files = fx.materialise(work)
        raw, layout = build()
        _bad_nk(raw, layout)
        damaged = os.path.join(work, "damaged.hve")
        with open(damaged, "wb") as handle:
            handle.write(raw)
        watched = [files["types16.hve"], files["dirty/app.hve"], files["dirty/app.hve.LOG1"],
                   files["dirty/app.hve.LOG2"], damaged, files["big16.hve"]]
        before = {}
        for path in watched:
            os.chmod(path, stat.S_IREAD)
            before[path] = (fx.sha256_file(path), os.stat(path).st_mtime_ns)
        listing = {d: sorted(os.listdir(d)) for d in {os.path.dirname(p) for p in watched}}
        try:
            for path, replay in ((files["types16.hve"], True), (files["dirty/app.hve"], True),
                                 (files["dirty/app.hve"], False), (damaged, False), (files["big16.hve"], True)):
                with rg.open_hive(path, replay=replay) as hive:
                    for key in hive.walk():
                        for value in key.values():
                            bytes(value.raw)
                            value.data
        finally:
            after = {p: (fx.sha256_file(p), os.stat(p).st_mtime_ns) for p in watched}
            for path in watched:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        self.assertEqual(after, before, "an input was written to")
        self.assertEqual({d: sorted(os.listdir(d)) for d in listing}, listing,
                         "a file was created beside an input")


def fuzz_cases(folder):
    """Truncated, bit-flipped and loop-linked copies of the committed hives (fixed seed)."""
    rng = random.Random(FUZZ_SEED)
    files = fx.materialise(os.path.join(folder, "src"))
    cases = []

    def add(name, data):
        path = os.path.join(folder, name + ".hve")
        with open(path, "wb") as handle:
            handle.write(data)
        cases.append({"name": name, "path": path})

    for base in ("types16.hve", "types.hve", "lists.hve", "v13.hve", "dirty-after.hve"):
        with open(files[base], "rb") as handle:
            raw = handle.read()
        cells = fx.enumerate_cells(raw)
        lists = [c for c in cells if c[2] and c[3] in (b"lf", b"lh", b"li", b"ri")]
        nks = [c for c in cells if c[2] and c[3] == b"nk"]
        anything = [c[0] - fx.PRIMARY_BASE_BLOCK_LEN for c in cells]
        stem = base.replace(".hve", "")
        for cut in sorted({0, 3, 100, 511, 4095, 4096, 4100, 4128, 8191} |
                          {rng.randrange(4096, len(raw)) for _ in range(10)}):
            add("%s-cut-%d" % (stem, cut), raw[:cut])
        for i in range(30):
            data = bytearray(raw)
            for _ in range(rng.randint(1, 16)):
                bit = rng.randrange(4096 * 8, len(raw) * 8)
                data[bit // 8] ^= 1 << (bit % 8)
            add("%s-flip-%02d" % (stem, i), bytes(data))
        for i in range(4):
            data = bytearray(raw)
            bit = rng.randrange(0, 512 * 8)
            data[bit // 8] ^= 1 << (bit % 8)
            add("%s-baseflip-%d" % (stem, i), bytes(data))
        for i in range(12):
            data = bytearray(raw)
            for _ in range(rng.randint(1, 3)):
                kind = rng.choice(("list-entry", "nk-field", "anything"))
                if kind == "list-entry" and lists:
                    off, _size, _a, sig = rng.choice(lists)
                    count = struct.unpack_from("<H", data, off + 6)[0]
                    if not count:
                        continue
                    width = 8 if sig in (b"lf", b"lh") else 4
                    target = rng.choice(lists + nks)[0] - fx.PRIMARY_BASE_BLOCK_LEN
                    struct.pack_into("<I", data, off + 8 + width * rng.randrange(count), target)
                elif kind == "nk-field" and nks:
                    off = rng.choice(nks)[0]
                    field = rng.choice((0x10, 0x1C, 0x28, 0x2C, 0x30, 0x14, 0x24))
                    target = rng.choice(lists + nks)[0] - fx.PRIMARY_BASE_BLOCK_LEN
                    struct.pack_into("<I", data, off + 4 + field, target)
                else:
                    off = rng.choice(nks)[0]
                    struct.pack_into("<I", data, off + 4 + 0x1C, rng.choice(anything))
            add("%s-loop-%02d" % (stem, i), bytes(data))
    return cases


class Fuzz(unittest.TestCase):

    BOUND = 300           # seconds for the whole batch, in one child
    PER_CASE = 15         # seconds for any one case

    def test_damaged_hives_never_crash_or_hang(self):
        folder = os.path.join(_WORK, "fuzz")
        os.makedirs(folder)
        cases = fuzz_cases(folder)
        self.assertGreater(len(cases), 250)
        manifest = os.path.join(folder, "cases.json")
        with open(manifest, "w", encoding="ascii") as handle:
            json.dump(cases, handle)
        out = os.path.join(folder, "result.json")
        t0 = time.time()
        code, text, _s = fx.run_child(["fuzz", manifest, out], timeout=self.BOUND)
        if code == "timeout":
            current = open(out + ".current").read() if os.path.isfile(out + ".current") else "?"
            self.fail("the fuzz batch hung (over %d s); the case it was in: %s" % (self.BOUND, current))
        self.assertEqual(code, 0, text[-3000:])
        result = fx.load_json(out)
        self.assertNotIn("error", result, result.get("traceback"))
        self.assertEqual(fx.reader_attempts(result["registry_attempts"]), [])
        results = result["cases"]
        self.assertEqual([r["name"] for r in results], [c["name"] for c in cases])
        bad = [r for r in results if r["outcome"] not in ("read", "HiveError")]
        self.assertEqual(bad, [], "cases that crashed (an exception other than HiveError)")
        slow = [(r["name"], round(r["seconds"], 1)) for r in results if r["seconds"] > self.PER_CASE]
        self.assertEqual(slow, [], "cases over %d s" % self.PER_CASE)
        for r in results:
            if r["outcome"] != "read":
                continue
            path = [c["path"] for c in cases if c["name"] == r["name"]][0]
            with open(path, "rb") as handle:
                raw = handle.read()
            nk_cells = raw.count(b"nk")
            self.assertEqual(r["keys"], r["distinct_key_cells"], "%s: a key read twice" % r["name"])
            self.assertLessEqual(r["keys"], nk_cells, "%s: more keys than nk records in the file" % r["name"])
        refused = [r["name"] for r in results if r["outcome"] == "HiveError"]
        self.assertIn("types16-cut-0", refused)
        self.assertIn("types16-cut-4095", refused)
        read = [r["name"] for r in results if r["outcome"] == "read"]
        self.assertGreater(len(read), len(results) // 2, "most damaged hives should still be read")
        del t0


if __name__ == "__main__":
    unittest.main()
