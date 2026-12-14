"""Round LIC registry part (0.2.47): a 100+ MB hive is not read whole.

python-registry does `self._buf = f.read()` - a 128 MB SOFTWARE hive is 128 MB of
Python bytes before the first key, once per hive per parse. crow_regf reads
through mmap. Opening a 100+ MB hive and reading one deep key (its time, its
values with their data, its subkeys) is measured in a child process with the
hive's file reads, os.read and mmap watched and tracemalloc on:

  * mmap.mmap is called on the hive's file;
  * no read of the hive of 1 MiB or more (or a read-to-end) through open() or
    os.read with replay=False;
  * at most 64 MiB of Python allocations at the peak (the file is not copied);
  * open + the deep key in 5 s with replay=False, 30 s with replay=True (the
    replay check hashes the file for its custody record) - generous bounds, a
    regression guard rather than a benchmark;
  * the deep key is the one python-registry read (its time, value and subkey
    counts, from the corpus manifest).

On the largest real hive of the corpus present here (128 MB SOFTWARE) and, so
the test also runs where the corpus is not, on a 120 MB hive the builder writes.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_performance.py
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

MIB = 1 << 20
_WORK = None


def setUpModule():
    global _WORK
    _WORK = tempfile.mkdtemp(prefix="regf_perf_")


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def synthetic_big_hive(path):
    """A 120 MB hive: 120 values of 1 MiB (db big data) and a 30-level path."""
    T = 0x01DB111111111111
    deep = fx.K("level30", ts=T + 30, values=[fx.V("here", fx.REG_SZ, "bottom\x00".encode("utf-16-le")),
                                               fx.V("n", fx.REG_DWORD, struct.pack("<I", 30))])
    for level in range(29, 0, -1):
        deep = fx.K("level%02d" % level, ts=T + level, subkeys=[deep])
    blob = bytes(range(256)) * 4096
    bulk = fx.K("Bulk", ts=T, values=[fx.V("b%03d" % i, fx.REG_BINARY, blob) for i in range(120)])
    root = fx.K("ROOT", ts=T, subkeys=[bulk, deep])
    data = fx.HiveBuilder(minor=5).build_tree(root)
    with open(path, "wb") as handle:
        handle.write(data)
    key = "\\".join("level%02d" % i for i in range(1, 31))
    return key, {"timestamp_raw": T + 30, "values": 2, "subkeys": 0}


class BigHives(unittest.TestCase):

    def measure(self, hive, key, want, replay, label):
        out = os.path.join(_WORK, "perf-%s-%s.json" % (label, "replay" if replay else "noreplay"))
        args = ["perf", hive, key, out] + (["--replay"] if replay else [])
        code, text, _s = fx.run_child(args, timeout=180)
        self.assertNotEqual(code, "timeout", "%s: open + one key took over 180 s" % label)
        self.assertEqual(code, 0, text[-2000:])
        r = fx.load_json(out)
        self.assertNotIn("error", r, r.get("traceback"))
        self.assertEqual(fx.reader_attempts(r["registry_attempts"]), [])
        self.assertGreaterEqual(r["size"], 100 * MIB)
        self.assertEqual(r["found"]["timestamp_raw"], want["timestamp_raw"], label)
        self.assertEqual(r["found"]["values"], want["values"], label)
        self.assertEqual(r["found"]["subkeys"], want["subkeys"], label)
        self.assertGreaterEqual(r["mmap_on_hive"], 1, "%s: the hive is not mapped (mmap): %r" % (label, r))
        if not replay:
            self.assertEqual(r["big_reads"], [], "%s: the hive is read in big pieces: %r" % (label, r["big_reads"]))
            self.assertLessEqual(r["peak_python_bytes"], 64 * MIB,
                                 "%s: %d bytes of Python allocations" % (label, r["peak_python_bytes"]))
            self.assertLessEqual(r["seconds"], 5.0, "%s: %.1f s for open + one key" % (label, r["seconds"]))
        else:
            self.assertLessEqual(r["seconds"], 30.0, "%s: %.1f s for open + one key" % (label, r["seconds"]))
        return r

    def test_the_largest_real_hive(self):
        entries = sorted(fx.corpus()["hives"], key=lambda e: -e["size"])
        entries = [e for e in entries if e["size"] >= 100 * MIB]
        self.assertTrue(entries, "the corpus manifest has no 100+ MB hive")
        reasons = []
        for entry in entries:
            copy, why = fx.corpus_copy(entry, os.path.join(_WORK, entry["id"]))
            deep_key = fx.corpus_deep_key(entry)
            if copy is None or not deep_key:
                reasons.append(why or "%s: no deep key in the local corpus file" % entry["id"])
                continue
            for replay in (False, True):
                self.measure(copy, deep_key, entry["deep"], replay, entry["id"])
            return
        self.skipTest("no 100+ MB corpus hive on this machine: %s" % "; ".join(reasons))

    def test_a_120_mb_hive_the_builder_writes(self):
        path = os.path.join(_WORK, "big120.hve")
        key, want = synthetic_big_hive(path)
        for replay in (False, True):
            self.measure(path, key, want, replay, "synthetic-120MB")


if __name__ == "__main__":
    unittest.main()
