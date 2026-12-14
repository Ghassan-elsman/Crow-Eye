"""Round LIC part 3, revision 4 (0.2.47): re-review 2 of lic-engine
ee97e4f. The contract's "Revision 4" says why.

  R-M2b  the cache of corrupt chunks is a hint, not a verdict: restoring a
         segment with copy2 (or Explorer, robocopy) keeps its path, size AND
         modification time, as bit rot does. In one process: a corrupt E01
         whose files carry the good files' times is refused; the good files
         copied over it with copy2 read, byte for byte, and check_image no
         longer says corrupt; the corrupt bytes put back (the good times again)
         are refused naming the chunk, and refused again on a second reading
  LOW a  the image window's chain-of-custody record shows check_image's
         "chunks not checked" warning as a warning line, not only as data
  LOW b  a split raw missing its first pieces, its present pieces of unequal
         size and the run starting after .002: no size is guessed for what is
         missing (the stream is no longer than the pieces given) and the set
         is flagged, never read at a shifted offset

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_revision4.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()
TRUE = fx.expected(GOLDEN, current_chain=False)["images"]
SYSTEM = "/Windows/System32/config/SYSTEM"
WARN = ("WARNING", "ERROR", "CRITICAL")


def _run(test, what, extra=()):
    got = fx.run(True, what, timeout=900, extra=extra)
    test.assertFalse(got.get("timed_out") or got.get("crashed"), "%s: the run did not finish:\n%s"
                     % (what, fx.say(got.get("output_tail", "").splitlines()[-15:])))
    test.assertFalse(got.get("errors"), "%s: %s" % (what, got.get("errors")))
    return got


class RM2bTheCorruptChunkCacheIsAHint(unittest.TestCase):

    def test_a_segment_restored_with_copy2_reads_and_a_still_corrupt_one_is_refused(self):
        got = _run(self, ["recheck_same_key"])
        r = got["recheck_same_key"]
        self.assertTrue(r.get("same_key"), "the harness did not keep path, size and time the same")
        chunk = fx.hive_offset(fx.session()[1]["synth-raw"][0]) // fx.EWF_CHUNK
        marks = (str(chunk), str(chunk * fx.EWF_CHUNK), hex(chunk * fx.EWF_CHUNK))
        for step in ("corrupt", "corrupt_again", "corrupt_still"):
            copy = r[step]["copy"]
            err = (copy.get("error") or "").lower()
            self.assertFalse(copy.get("ok"), "%s: the corrupt image was read" % step)
            self.assertIn("chunk", err, "%s: %r" % (step, err))
            self.assertTrue(any(m in err for m in marks), "%s: the chunk is not named: %r" % (step, err))
            self.assertTrue(r[step]["integrity"].get("corrupt_chunks"), "%s: %s" % (step, r[step]["integrity"]))
        good = r["mended"]
        self.assertTrue(good["copy"].get("ok"), "restored with copy2 (same path, size and time), the "
                        "image is still refused: %s" % good["copy"].get("error"))
        sha = TRUE["synth-raw"]["volumes"]["1"]["entries"][SYSTEM]["content"]["sha1"]
        self.assertEqual(sha, good["copy"].get("sha1"))
        integ = good["integrity"]
        self.assertIs(True, integ.get("complete"), integ)
        self.assertFalse(integ.get("corrupt_chunks"), integ)
        self.assertNotIn("image_corrupted", integ.get("problems") or [], integ)
        states = dict((s, st) for s, st, _h in good["collected"]) \
            if isinstance(good["collected"], list) else {}
        self.assertEqual("success", states.get("image:" + SYSTEM), good["collected"])


class LowACustodyRecordWarnsChunksNotChecked(unittest.TestCase):

    def test_the_warning_is_a_line_of_the_record(self):
        got = _run(self, ["custody_record"], ["--verify-limit", str(1024 * 1024)])
        rec = got["custody_record"]
        self.assertEqual(1, rec.get("records"), "no custody record was written: %s" % rec)
        data = [w for w in rec.get("image_warnings") or [] if "not checked" in str(w).lower()]
        self.assertTrue(data, "harness: check_image gave no 'not checked' warning to show: %s" % rec)
        lines = [w for w in rec.get("warnings") or [] if "not checked" in str(w).lower()]
        self.assertTrue(lines, "the record's warning lines do not say the chunks were not checked: %s"
                        % rec.get("warnings"))


class LowBUnequalPiecesFromPiece3AreNotGuessed(unittest.TestCase):

    def test_no_size_is_guessed_and_the_set_is_flagged(self):
        got = _run(self, ["split_unequal"])
        rec = got["split_unequal"]
        said = [m for lv, _lg, m in got.get("log") or []
                if lv in WARN and "disk.003" in m.lower() and "missing" in m.lower()]
        for form in ("list", "piece"):
            r = rec[form]
            if r.get("opened"):
                self.assertLessEqual(r.get("size", 0), rec["present_bytes"],
                                     "%s: the stream is %s bytes from %s bytes of pieces: a size "
                                     "was guessed for the missing ones" % (form, r.get("size"),
                                                                           rec["present_bytes"]))
            parts = r.get("partitions")
            self.assertIsInstance(parts, list, "%s: list_partitions raised %s" % (form, parts))
            self.assertFalse([p for p in parts if p.get("verified") and p.get("has_windows")],
                             "%s: a Windows partition read from misplaced pieces" % form)
            flagged = parts and all(p.get("incomplete") for p in parts)
            self.assertTrue(flagged or said, "%s: nothing flags the missing pieces" % form)


if __name__ == "__main__":
    unittest.main()
