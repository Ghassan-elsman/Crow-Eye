"""Round LIC part 3, revision 3 (0.2.47): the re-review of
lic-engine c22439a (APPROVE WITH LOWS), the lows the lead takes before 0.2.47
ships, each pinned through the chain in the blocked run. The contract's
"Revision 3" says why.

  R-M1  an E01 whose chunks were not all verified is not a clean bill: an
        image larger than the verify-everything limit (the chain's
        VERIFY_ALL_LIMIT, lowered by the runner so the 8 MiB E01 stands for a
        large one), and an EWF the in-house chunk map cannot read (the map made
        unavailable, as for an Ex01, which the round could not build):
        check_image is not complete=True, or says chunks_verified False with a
        problem or warning worded "not checked", and the note reaches the
        collector's session_issues; the image is still read
  R-M2  a changed image is checked afresh: a corrupt E01 mended in place (the
        intact segment copied over it, in the same process) reads, and
        check_image no longer says corrupt; corrupted again, it is refused
        again
  LOW   a split raw whose FIRST piece is missing, opened as raw by hand, is
        flagged or refused in words; never joined from the wrong offset in
        silence

The compressed-chunk case asked for is pinned since revision 2 (e01z-intact,
e01z-bad-chunk in test_lic_revision2.py).

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_lic_revision3.py
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lic_fixture as fx  # noqa: E402

GOLDEN = fx.load_golden()
TRUE = fx.expected(GOLDEN, current_chain=False)["images"]
SYSTEM = "/Windows/System32/config/SYSTEM"
LIMIT = ["--verify-limit", str(1024 * 1024)]
WARN = ("WARNING", "ERROR", "CRITICAL")


def _run(test, what, extra=()):
    got = fx.run(True, what, timeout=900, extra=extra)
    test.assertFalse(got.get("timed_out") or got.get("crashed"), "%s: the run did not finish:\n%s"
                     % (what, fx.say(got.get("output_tail", "").splitlines()[-15:])))
    test.assertFalse(got.get("errors"), "%s: %s" % (what, got.get("errors")))
    return got


def _texts(record):
    """Every string in a record, lower-cased, as one text."""
    return json.dumps(record).lower()


def _intact_system():
    return TRUE["synth-raw"]["volumes"]["1"]["entries"][SYSTEM]["content"]["sha1"]


def _intact_sha256():
    return {a["source"]: a["sha256"] for a in TRUE["synth-e01"]["collection"]["artifacts"]}


class RM1ChunksNotAllVerifiedAreNotACleanBill(unittest.TestCase):

    def _not_clean(self, got, why):
        rec = got["robust"]["e01-large"]
        raw = rec.get("integrity_raw") or {}
        self.assertNotIn("error", raw, raw)
        self.assertIsNot(True, raw.get("complete"), "%s: check_image says complete=True with chunks "
                         "not all verified: %s" % (why, raw))
        if "chunks_verified" in raw:
            # the explicit form: chunks_verified False and a problem or warning saying so
            self.assertIs(False, raw["chunks_verified"], why)
            self.assertIn("not checked", _texts([raw.get("problems"), raw.get("warnings")]),
                          "%s: chunks_verified False with no problem or warning worded 'not checked'" % why)
        else:
            # the other form: completeness left open
            self.assertIsNone(raw.get("complete"), "%s: complete is %r with no chunks_verified field"
                              % (why, raw.get("complete")))
        issues = (rec.get("collect") or {}).get("issues") or []
        self.assertIn("not checked", _texts(issues), "%s: the collector's session_issues do not say "
                      "the chunks were not checked: %s" % (why, issues))
        # still read, byte for byte: not a refusal
        copy = (rec.get("image_source") or {}).get("copy") or {}
        self.assertEqual(_intact_system(), copy.get("sha1"), "%s: SYSTEM not read" % why)
        intact = _intact_sha256()
        for source, status, sha in (rec.get("collect") or {}).get("collected") or []:
            self.assertEqual(("success", intact.get(source)), (status, sha), "%s: %s" % (why, source))

    def test_an_e01_larger_than_the_verify_limit(self):
        got = _run(self, ["robust:e01-large"], LIMIT)
        self.assertIn("image_integrity", got.get("verify_limit_set") or [],
                      "image_integrity.VERIFY_ALL_LIMIT is the limit the contract lowers; it is gone")
        self._not_clean(got, "an E01 over the verify limit")

    def test_an_ewf_whose_chunks_the_chain_cannot_check(self):
        """Stand-in for an Ex01 (the round could not build one): the in-house
        chunk map unavailable, as it is for EWF version 2."""
        got = _run(self, ["robust:e01-large"], ["--no-chunk-map"])
        self.assertTrue(got.get("chunk_map_off"),
                        "ewf_chunk_map is the switch the contract turns off; it is gone")
        self._not_clean(got, "an EWF with no in-house chunk check")

    def test_an_e01_under_the_limit_is_still_complete(self):
        """Guard: nothing changes for an image whose chunks were all checked."""
        got = _run(self, ["robust:e01-large"])
        rec = got["robust"]["e01-large"]
        raw = rec.get("integrity_raw") or {}
        self.assertIs(True, raw.get("complete"), raw)
        self.assertNotIn("not checked", _texts((rec.get("collect") or {}).get("issues") or []))


class RM2AChangedImageIsCheckedAfresh(unittest.TestCase):

    def test_a_corrupt_e01_mended_in_place_reads_and_corrupted_again_is_refused(self):
        got = _run(self, ["recheck"])
        r = got["recheck"]
        bad = r["corrupt"]
        self.assertFalse(bad["copy"].get("ok"), "control: the corrupt copy was read")
        good = r["mended"]
        self.assertTrue(good["copy"].get("ok"), "the mended image is still refused: %s"
                        % good["copy"].get("error"))
        self.assertEqual(_intact_system(), good["copy"].get("sha1"))
        integ = good["integrity"]
        self.assertIs(True, integ.get("complete"), "check_image after mending: %s" % integ)
        self.assertFalse(integ.get("corrupt_chunks"), integ)
        self.assertNotIn("image_corrupted", integ.get("problems") or [], integ)
        states = dict((s, st) for s, st, _h in good["collected"]) \
            if isinstance(good["collected"], list) else {}
        self.assertEqual("success", states.get("image:" + SYSTEM), good["collected"])
        again = r["corrupt_again"]
        self.assertFalse(again["copy"].get("ok"), "corrupted again, the image was read")
        self.assertIn("chunk", (again["copy"].get("error") or "").lower())
        self.assertTrue(again["integrity"].get("corrupt_chunks"), again["integrity"])


class LowASplitRawMissingItsFirstPiece(unittest.TestCase):

    def test_opened_as_raw_by_hand_it_is_flagged_or_refused_in_words(self):
        got = _run(self, ["split_first"])
        said = [m for lv, _lg, m in got.get("log") or []
                if lv in WARN and "disk.002" in m.lower() and "missing" in m.lower()]
        for form in ("list", "piece"):
            parts = got["split_first"][form]
            self.assertIsInstance(parts, list, "%s: list_partitions raised %s" % (form, parts))
            flagged = parts and all(p.get("incomplete") for p in parts)
            self.assertTrue(flagged or said, "%s: the pieces from disk.002 were read as a whole "
                            "disk with nothing said: %s" % (form, parts))

    def test_on_its_own_the_image_is_refused_and_preflight_flags_it(self):
        """Guard (holds on c22439a): the automatic route."""
        got = _run(self, ["robust:split-no-first"])
        rec = got["robust"]["split-no-first"]
        self.assertIn("missing_segments", (rec.get("preflight") or {}).get("issues") or [])
        err = ((rec.get("image_source") or {}).get("error") or {}).get("text", "")
        self.assertIn("disk.002", err.lower())


if __name__ == "__main__":
    unittest.main()
