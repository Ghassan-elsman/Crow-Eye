"""Round LIC registry part (0.2.47): registry_hive_walk on crow_regf's cells.

registry_hive_walk (deleted keys and values, class names, security descriptors,
the value index the transaction-log diff names offsets with) leans on
python-registry in two places: `Registry.Registry(path)._buf` for the bytes and
`reg._regf.hbins()` -> cells -> `RegistryParse.NKRecord` for allocated keys, plus
python-registry's key walk for value_index / key_times. Those are the seams
crow_regf replaces. Pinned two ways:

1. Behaviour. With python-registry REFUSED (regf_runner.py, child process),
   walk_hive() and value_index() (key_times() on hives over 32 MB) give exactly
   what they give today with python-registry (regf_hives/regf_walk_golden.json,
   captured by regf_capture.py) - with two corrections a reader of our own
   makes: a class-name key's time is the FILETIME floored to the microsecond,
   naive UTC (python-registry rounds half to even), and a compressed name is
   Latin-1 (python-registry reads cp1252). The committed fixture hives are
   compared field by field; the corpus hives by sha256 of the canonical output.

2. The interface the walk is moved onto, minimal:
     Hive.buffer          bytes-like over what is read (the file, or the
                          recovered copy when replayed): len(), slicing,
                          struct.unpack_from; file offsets (the base block at 0)
     Hive.hbins()         each hbin: .offset (file offset), .size
     Hive.cells()         each cell of each hbin in file order: .offset (file
                          offset of the cell's size field), .size (whole cell,
                          positive), .allocated
     Hive.key_at(offset)  the Key of the allocated nk cell at that file offset
                          (its .path through the parent chain), None for any
                          other cell
     Key.cell_offset      file offset of the key's nk cell
     Key.security_offset  file offset of its sk cell (None if it has none)
     Value.cell_offset    file offset of the value's vk cell
   checked against the fixture's own cell enumerator.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_walk_seams.py
"""
import gzip
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402
import regf_capture as cap  # noqa: E402

GOLDEN = fx.load_json(fx.WALK_GOLDEN)
CORPUS = fx.corpus()
_WORK = None
_FIXTURES = None


def setUpModule():
    global _WORK, _FIXTURES
    _WORK = tempfile.mkdtemp(prefix="regf_seams_")
    _FIXTURES = fx.materialise(os.path.join(_WORK, "fixtures"))


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def run_walk(test, hive, full, label):
    out = os.path.join(_WORK, "walk-%s.json.gz" % re.sub(r"[^A-Za-z0-9]+", "_", label))
    code, text, _s = fx.run_child(["walk", hive, out] + (["--full-index"] if full else ["--key-times"]), timeout=900)
    test.assertNotEqual(code, "timeout", label)
    test.assertEqual(code, 0, text[-2000:])
    status = fx.load_json(out + ".status.json")
    test.assertNotIn("error", status, status.get("traceback"))
    test.assertEqual(fx.reader_attempts(status["registry_attempts"]), [],
                     "%s: the walk asked for python-registry" % label)
    with gzip.open(out, "rt", encoding="ascii") as handle:
        return json.load(handle), status


def diff_sections(got, want):
    out = []
    for section in sorted(set(got) | set(want)):
        g, w = got.get(section), want.get(section)
        if g == w:
            continue
        if isinstance(g, dict) and isinstance(w, dict):
            for k in sorted(set(g) | set(w)):
                if g.get(k) != w.get(k):
                    out.append("%s.%s: %s != %s" % (section, k, str(g.get(k))[:200], str(w.get(k))[:200]))
                    if len(out) > 12:
                        return out
        else:
            out.append("%s: %s != %s" % (section, str(g)[:200], str(w)[:200]))
    return out


class WalkWithoutPythonRegistry(unittest.TestCase):

    def check_fixture(self, member):
        fx.crow_regf()
        want = {k: v for k, v in GOLDEN["fixtures"][member].items() if k != "corrections"}
        got, status = run_walk(self, _FIXTURES[member], "value_index" in want, member)
        self.assertEqual(status["walk_error"], "", "%s: walk_hive reports an error" % member)
        self.assertEqual(diff_sections(got, want), [], "%s: registry_hive_walk differs from today" % member)

    def test_types16(self):
        self.check_fixture("types16.hve")

    def test_types(self):
        self.check_fixture("types.hve")

    def test_big16(self):
        self.check_fixture("big16.hve")

    def test_lists(self):
        self.check_fixture("lists.hve")

    def test_v13(self):
        self.check_fixture("v13.hve")

    def test_dirty_after(self):
        self.check_fixture("dirty-after.hve")

    def test_the_corpus(self):
        fx.crow_regf()
        compared, skipped = 0, []
        for entry in CORPUS["hives"]:
            want = GOLDEN["corpus"][entry["id"]]
            copy, why = fx.corpus_copy(entry, os.path.join(_WORK, "corpus-" + entry["id"]))
            if copy is None:
                skipped.append(why)
                continue
            got, status = run_walk(self, copy, want["full_index"], entry["id"])
            self.assertEqual(status["walk_error"], "", entry["id"])
            if cap.digest_json(got) != want["sha256"]:
                cached = os.path.join(fx.capture_cache_dir(), "%s-walk-v%d.json.gz" % (entry["sha256"], cap.CAPTURE_VERSION))
                detail = []
                if os.path.isfile(cached):
                    with gzip.open(cached, "rt", encoding="ascii") as handle:
                        full = json.load(handle)
                    detail = diff_sections(got, {k: v for k, v in full.items() if k != "corrections"})
                self.fail("%s: registry_hive_walk differs from today: %s" % (entry["id"], detail[:12]))
            os.remove(copy)
            compared += 1
        if not compared:
            self.skipTest("no corpus hive on this machine: %s" % skipped[:3])


def hbins_of(raw):
    out, at = [], fx.PRIMARY_BASE_BLOCK_LEN
    end = min(len(raw), fx.PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", raw, 0x28)[0])
    while at + 32 <= end and raw[at:at + 4] == b"hbin":
        size = struct.unpack_from("<I", raw, at + 8)[0]
        out.append([at, size])
        at += size
    return out


class TheCellInterface(unittest.TestCase):

    def check(self, path, replay, label, expect_bytes):
        fx.crow_regf()
        out = os.path.join(_WORK, "seams-%s.json" % re.sub(r"[^A-Za-z0-9]+", "_", label))
        code, text, _s = fx.run_child(["seams", path, out] + ([] if replay else ["--no-replay"]), timeout=300)
        self.assertEqual(code, 0, text[-2000:])
        r = fx.load_json(out)
        self.assertNotIn("error", r, r.get("traceback"))
        self.assertEqual(fx.reader_attempts(r["registry_attempts"]), [])
        self.assertEqual((r["buffer_len"], r["buffer_sha1"]), (len(expect_bytes), fx.sha1(expect_bytes)),
                         "%s: Hive.buffer is not the bytes read" % label)
        self.assertEqual([list(c) for c in r["theirs"]], [list(c) for c in r["cells"]],
                         "%s: Hive.cells() is not the file's cells" % label)
        self.assertEqual([list(h) for h in r["hbins"]], hbins_of(expect_bytes), "%s: Hive.hbins()" % label)
        nk = {c[0] for c in fx.enumerate_cells(expect_bytes) if c[2] and c[3] == b"nk"}
        sk, vk = set(r["sk_cells"]), set(r["vk_cells"])
        for off, key in r["walked"].items():
            self.assertIn(int(off), nk, "%s: Key.cell_offset %s is not an allocated nk cell" % (label, off))
            self.assertIn(key["sk"], sk, "%s: Key.security_offset of %r" % (label, key["path"]))
            for v in key["values"]:
                self.assertIn(v, vk, "%s: Value.cell_offset in %r" % (label, key["path"]))
            got = r["key_at"].get(off)
            self.assertIsNotNone(got, "%s: key_at(%s) is None for %r" % (label, off, key["path"]))
            self.assertEqual({f: got[f] for f in ("name", "path", "t", "c", "sk")},
                             {f: key[f] for f in ("name", "path", "t", "c", "sk")}, label)
            self.assertEqual(got["cell_offset"], int(off))
        self.assertTrue(r["key_at_other_is_none"] and all(r["key_at_other_is_none"]),
                        "%s: key_at() of a cell that is not an nk" % label)

    def test_committed_hives(self):
        for member in ("types16.hve", "big16.hve", "lists.hve", "v13.hve", "types.hve"):
            with open(_FIXTURES[member], "rb") as handle:
                raw = handle.read()
            self.check(_FIXTURES[member], False, member, raw)

    def test_a_replayed_hive_is_the_recovered_bytes(self):
        from Artifacts_Collectors import registry_transaction_log as rtl
        work = os.path.join(_WORK, "seams-dirty")
        os.makedirs(work)
        for name in ("dirty/app.hve", "dirty/app.hve.LOG1", "dirty/app.hve.LOG2"):
            shutil.copyfile(_FIXTURES[name], os.path.join(work, os.path.basename(name)))
        oracle = os.path.join(_WORK, "seams-dirty-oracle")
        shutil.copytree(work, oracle)
        rec = rtl.recover_hive(os.path.join(oracle, "app.hve"), os.path.join(oracle, "recovered.hve"))
        self.assertTrue(rec.recovered)
        with open(os.path.join(oracle, "recovered.hve"), "rb") as handle:
            recovered = handle.read()
        with open(os.path.join(work, "app.hve"), "rb") as handle:
            original = handle.read()
        self.check(os.path.join(work, "app.hve"), True, "dirty-replayed", recovered)
        self.check(os.path.join(work, "app.hve"), False, "dirty-as-is", original)


if __name__ == "__main__":
    unittest.main()
