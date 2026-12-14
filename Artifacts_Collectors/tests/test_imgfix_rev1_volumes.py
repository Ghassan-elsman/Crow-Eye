"""Round IMGFIX revision 1 (0.2.47): the review's findings on item 1,
the volumes of a two-partition image (F3, F4).

  F3  an OLD two-partition case - its journal rows stored under partition 1's
      label by the engine before the fix - parsed again: the rows of that
      journal copy are RE-LABELLED to the volume they belong to (moved, not
      deleted; the re-parse's own rows of the same journal absorb them as
      duplicates), the correlation is computed again, and the case ends with
      exactly a clean case's rows per volume, no false MFT+USN match, and the
      parse status says how many rows were moved. Two old cases:
        * simulated: a clean case whose journal rows (and the correlation rows
          with a USN event) are relabelled to partition 1's label, then
          re-parsed (imgfix_runner.py `reparse`: every scan-index entry, nothing
          extracted);
        * made by the engine before the fix (IMGFIX_OLD_ENGINE: the Crow-Eye
          folder of dbdccfa42 or any engine with the bug; skipped, saying so,
          where it is not set), then the image extracted into it again with
          this engine (the image window on the old case): its index holds one
          $MFT entry and its custody record no partition, so only the image
          can say which partition each item came from.
  F4  the same image extracted a second time into the same case copies no
      $MFT, $Secure:$SDS or $UsnJrnl:$J again (the duplicate is known by its
      hash AND the volume it was read from - two partitions' byte-identical
      $SDS stay two copies, item 1), nothing else either, and every volume's
      rows stay what they were.

Run from Crow-Eye/:
    python -m pytest Artifacts_Collectors/tests/test_imgfix_rev1_volumes.py
"""
import os
import re
import sqlite3
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402
import imgfix_rev1_fixture as rf  # noqa: E402

MFT_DB = "mft_claw_analysis.db"
USN_DB = "USN_journal.db"
CORR_DB = "mft_usn_correlated_analysis.db"
MFT_TABLES = [(MFT_DB, t) for t in ("mft_records", "mft_standard_info", "mft_file_names",
                                    "mft_data_attributes", "ntfs_secure_owners")]
USN_TABLES = [(USN_DB, "journal_events")]
OLD_ENGINE = os.environ.get("IMGFIX_OLD_ENGINE", "")
METAFILE_TYPES = ("MFT", "MFT_Secure", "USN")


def _corr(got):
    return {r[0]: list(r[1:]) for r in (got.get("volumes") or {}).get("correlated") or []}


def _db(case, name):
    return os.path.join(case, "Target_Artifacts", name)


def _labels_of(clean):
    """(partition 1's label, partition 2's label) in a clean two-partition case:
    partition 2 is the only one with a journal."""
    journal = list(fx.labels(clean["_case"], USN_DB, "journal_events"))
    mft = set(fx.labels(clean["_case"], MFT_DB, "mft_records"))
    if len(journal) != 1 or len(mft) != 2 or journal[0] not in mft:
        raise AssertionError("the clean case is not the fixture's shape: journal %r, MFT %r" % (journal, mft))
    return next(iter(mft - set(journal))), journal[0]


def _corr_now(case):
    path = _db(case, CORR_DB)
    if not os.path.exists(path):
        return {}
    con = fx._ro(path)
    try:
        return {r[0]: list(r[1:]) for r in con.execute(
            "SELECT volume_letter, COUNT(*), SUM(CASE WHEN has_mft_record = 1 AND has_usn_event = 1 "
            "THEN 1 ELSE 0 END), SUM(CASE WHEN has_mft_record = 1 THEN 1 ELSE 0 END) "
            "FROM mft_usn_correlated GROUP BY volume_letter")}
    finally:
        con.close()


def _moved_said(got, counts):
    """Parse-status strings that give one of `counts` as rows moved / re-labelled."""
    out = []
    for _art, o in (got.get("parse_status") or {}).items():
        if not isinstance(o, dict):
            continue
        for s in [o.get("message") or ""] + list(o.get("details") or []):
            if not re.search(r"moved|re-?label", s, re.I):
                continue
            nums = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", s)}
            if nums & set(counts):
                out.append(s)
    return out


class _ReParsedOldCase(object):
    """The checks of an old case parsed again (a mixin: no tests of its own).
    Set by setUpClass: clean (a clean case's run), got (the re-parse's run),
    l1, l2, moved (the counts that may be given as moved), before_journal,
    before_corr."""

    def setUp(self):
        for got in (self.clean, self.got):
            fx.finished(self, got)

    def test_the_old_case_had_the_bug(self):
        """A control: before the re-parse the journal was under partition 1's
        label (and partition 2's journal rows under no other)."""
        self.assertEqual([self.l1], list(self.before_journal), self.before_journal)

    def test_the_journal_is_under_its_own_volume(self):
        self.assertEqual(fx.labels(self.clean["_case"], USN_DB, "journal_events"),
                         fx.labels(self.got["_case"], USN_DB, "journal_events"))

    def test_each_volume_holds_exactly_what_a_clean_case_holds(self):
        diffs = fx.compare_volume(self.got["_case"], self.clean["_case"], self.l1, MFT_TABLES + USN_TABLES)
        diffs += fx.compare_volume(self.got["_case"], self.clean["_case"], self.l2, MFT_TABLES + USN_TABLES)
        self.assertEqual([], diffs, fx.say(diffs))

    def test_the_correlation_is_computed_again(self):
        both = _corr(self.got)
        self.assertEqual(0, (both.get(self.l1) or [0, 0])[1],
                         "false MFT+USN matches under partition 1's label: %r" % both)
        self.assertEqual(_corr(self.clean), both)

    def test_the_parse_status_gives_the_moved_count(self):
        said = _moved_said(self.got, self.moved)
        everything = []
        for art, o in (self.got.get("parse_status") or {}).items():
            if isinstance(o, dict):
                everything += ["%s: %s" % (art, s) for s in [o.get("message") or ""] + list(o.get("details") or [])]
        self.assertTrue(said, "no parse-status line gives the rows moved / re-labelled (%s): %s"
                        % (" or ".join(str(n) for n in sorted(self.moved)), fx.say(everything)))


class F3OldCaseSimulated(_ReParsedOldCase, unittest.TestCase):
    """A clean case of two-ntfs.raw (both partitions), made old: its journal
    rows and its correlation rows with a USN event relabelled from partition 2's
    label to partition 1's - what the engine before the fix stored - then
    re-parsed."""

    @classmethod
    def setUpClass(cls):
        _root, images = fx.session()
        cls.clean = fx.chain(images["two-ntfs"], "1,2")
        cls.l1, cls.l2 = _labels_of(cls.clean)
        case = rf.new_case("sim")
        cls.made = rf.chain_into(images["two-ntfs"], case, "1,2")
        moved = {}
        con = sqlite3.connect(_db(case, USN_DB))
        try:
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tables:
                cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % t)]
                if "volume_letter" in cols:
                    cur = con.execute('UPDATE "%s" SET volume_letter = ? WHERE volume_letter = ?' % t,
                                      (cls.l1, cls.l2))
                    moved[t] = cur.rowcount
            con.commit()
        finally:
            con.close()
        con = sqlite3.connect(_db(case, CORR_DB))
        try:
            con.execute("UPDATE mft_usn_correlated SET volume_letter = ? WHERE volume_letter = ? "
                        "AND has_usn_event = 1", (cls.l1, cls.l2))
            con.commit()
        finally:
            con.close()
        cls.moved = {moved.get("journal_events", -1), sum(moved.values())}
        cls.before_journal = fx.labels(case, USN_DB, "journal_events")
        cls.before_corr = _corr_now(case)
        cls.got = rf.reparse(case)

    def test_the_simulation_made_false_matches(self):
        """A control: the relabelled correlation matched partition 2's journal
        under partition 1's label."""
        fx.finished(self, self.made)
        self.assertGreater((self.before_corr.get(self.l1) or [0, 0])[1], 0, self.before_corr)


class F3OldCaseFromTheOldEngine(_ReParsedOldCase, unittest.TestCase):
    """two-ntfs.raw (both partitions) extracted and parsed by the engine
    before the fix (IMGFIX_OLD_ENGINE), then extracted into the same case
    again by this engine."""

    @classmethod
    def setUpClass(cls):
        if not OLD_ENGINE or not os.path.isabs(OLD_ENGINE) or \
                os.path.normcase(os.path.abspath(OLD_ENGINE)) == os.path.normcase(fx.CROW_EYE) or \
                not os.path.isdir(os.path.join(OLD_ENGINE, "Artifacts_Collectors")):
            raise unittest.SkipTest("IMGFIX_OLD_ENGINE (the absolute path of the Crow-Eye folder of the "
                                    "engine before the fix, e.g. a worktree of dbdccfa42) is not set: %r"
                                    % OLD_ENGINE)
        _root, images = fx.session()
        cls.clean = fx.chain(images["two-ntfs"], "1,2")
        cls.l1, cls.l2 = _labels_of(cls.clean)
        case = rf.new_case("oldengine")
        cls.old = rf.chain_into(images["two-ntfs"], case, "1,2", engine=OLD_ENGINE)
        cls.before_journal = fx.labels(case, USN_DB, "journal_events")
        cls.before_corr = _corr_now(case)
        cls.moved = {sum(cls.before_journal.values())}
        cls.got = rf.chain_into(images["two-ntfs"], case, "1,2")

    def test_the_old_engine_ran(self):
        """A control."""
        fx.finished(self, self.old)


class F4SecondExtractionOfTheSameImage(unittest.TestCase):
    """two-ntfs.raw (both partitions) extracted twice into one case."""

    @classmethod
    def setUpClass(cls):
        _root, images = fx.session()
        cls.clean = fx.chain(images["two-ntfs"], "1,2")
        cls.l1, cls.l2 = _labels_of(cls.clean)
        case = rf.new_case("twice")
        cls.first = rf.chain_into(images["two-ntfs"], case, "1,2")
        cls.files_first = rf.files_under(case)
        cls.got = rf.chain_into(images["two-ntfs"], case, "1,2")
        cls.files_second = rf.files_under(case)

    def setUp(self):
        for got in (self.clean, self.first, self.got):
            fx.finished(self, got)

    def test_no_volume_metafile_is_copied_again(self):
        meta = lambda files: sorted(p for p in files if p.rsplit("/", 1)[-1].startswith("$"))  # noqa: E731
        self.assertEqual(meta(self.files_first), meta(self.files_second))
        again = [c for c in self.got.get("collection", [])
                 if c[0] in METAFILE_TYPES and c[3] in ("success", "skipped_duplicate")
                 and (c[2] or "").replace("\\", "/") not in self.files_first]
        self.assertEqual([], again, "the second extraction's $MFT / $SDS / journal items are not the "
                                    "first's copies: %s" % fx.say(map(repr, again)))

    def test_nothing_is_copied_again(self):
        """Found while pinning F4: besides the metafiles, the second run copied
        Registry_Hives/SYSTEM_1 and ShimCache/SYSTEM_1 again (on vdl.raw:
        Prefetch/CALC.EXE-77EF9DB4_1.pf, a duplicate row). The hash registry is
        loaded from the case on the first duplicate check, AFTER that item was
        written - its own new copy is then 'the existing file' - and it holds
        one path per hash, so a second category with the same bytes is never
        known as already collected."""
        self.assertEqual([], sorted(self.files_second - self.files_first),
                         "files the second extraction of the same image copied again")

    def test_every_volume_keeps_its_rows(self):
        diffs = fx.compare_volume(self.got["_case"], self.clean["_case"], self.l1, MFT_TABLES + USN_TABLES)
        diffs += fx.compare_volume(self.got["_case"], self.clean["_case"], self.l2, MFT_TABLES + USN_TABLES)
        self.assertEqual([], diffs, fx.say(diffs))
        self.assertEqual(_corr(self.clean), _corr(self.got))
        self.assertEqual(fx.labels(self.clean["_case"], MFT_DB, "mft_records"),
                         fx.labels(self.got["_case"], MFT_DB, "mft_records"))


if __name__ == "__main__":
    unittest.main()
