"""Round IMGFIX revision 2 (0.2.47): N1 - the re-label of F3 must
never take another volume's journal rows.

6701d217b moves the rows stored under another label to the journal's own
label when that label holds 90% of the journal row for row
(offline_USNClaw.RELABEL_SHARE). Two volumes share journal history in real
cases - a cloned disk or golden image, two images of one disk taken at
different times, an earlier capture whose journal is a subset of a later
one's - and then a volume's journal was moved to the other's label (the
reviewer: A then a clone B into one case, all 123 of A's rows moved to B,
A's correlation 151/123 -> 59/0).

Lead's ruling (2026-11-28): rows are moved only from a label that has NO
journal copy of its own in the case (no collected $UsnJrnl resolves to it)
AND only within the same image; otherwise both are kept, the new rows are
added under the journal's own label, and nothing is reported as moved.

Pinned here, each case ending with every volume holding exactly what its
image alone gives (MFT, owners, journal rows; the correlation) and no
parse-status line saying rows were moved:
  * a clone: two-ntfs.raw (both partitions), then clone.raw;
  * two images of one disk at different times: earlier.raw, then two-ntfs.raw
    partition 2 (the later capture's journal holds all of the earlier's);
  * a subset journal: two-ntfs.raw partition 2, then earlier.raw;
  * rows stranded by an old engine are not taken by ANOTHER image: the F3
    simulated old case (partition 2's journal rows under partition 1's label),
    then clone.raw - its journal matches them all, partition 1's label has no
    journal copy, but they are not its image's rows.
The F3 cases of revision 1 (test_imgfix_rev1_volumes.py: the simulated old
case and the old engine's) still re-label exactly as they do.

Run from Crow-Eye/:
    python -m pytest Artifacts_Collectors/tests/test_imgfix_rev2_relabel.py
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
import imgfix_rev2_fixture as r2  # noqa: E402

MFT_DB = "mft_claw_analysis.db"
USN_DB = "USN_journal.db"
CORR_DB = "mft_usn_correlated_analysis.db"
TABLES = [(MFT_DB, t) for t in ("mft_records", "mft_standard_info", "mft_file_names",
                                "mft_data_attributes", "ntfs_secure_owners")] + [(USN_DB, "journal_events")]


def _corr(got):
    return {r[0]: list(r[1:]) for r in (got.get("volumes") or {}).get("correlated") or []}


def _one_label(test, got, what):
    found = fx.labels(got["_case"], MFT_DB, "mft_records")
    test.assertEqual(1, len(found), "%s: one volume expected, got %r" % (what, found))
    return next(iter(found))


def _claims_moved(got):
    """Parse-status lines that say rows were moved / re-labelled (a line that
    says nothing or no row was moved is not a claim)."""
    out = []
    for art, o in (got.get("parse_status") or {}).items():
        if not isinstance(o, dict):
            continue
        for s in [o.get("message") or ""] + list(o.get("details") or []):
            if re.search(r"moved|re-?label", s, re.I) and \
                    not re.search(r"\b(nothing|no rows?|none|0 rows?|0 row\(s\))\b", s, re.I):
                out.append("%s: %s" % (art, s))
    return out


class _EachVolumeAsAlone(object):
    """The checks (a mixin). Set by setUpClass: got (the case's last run),
    runs (the runs to check for a clean finish), expect ([(label, the run of
    that volume's image alone)])."""

    def setUp(self):
        for got in self.runs:
            fx.finished(self, got)

    def test_the_volumes_have_their_own_labels(self):
        """A control: every volume of the case has a label of its own."""
        labels = [l for l, _run in self.expect]
        self.assertEqual(len(labels), len(set(labels)), labels)

    def test_each_volume_keeps_its_journal(self):
        want = {}
        for label, run in self.expect:
            n = fx.labels(run["_case"], USN_DB, "journal_events").get(label)
            if n:
                want[label] = n
        want.update(getattr(self, "also_journal", {}))
        self.assertEqual(want, fx.labels(self.got["_case"], USN_DB, "journal_events"))

    def test_each_volume_holds_what_its_image_alone_gives(self):
        diffs = []
        for label, run in self.expect:
            diffs += fx.compare_volume(self.got["_case"], run["_case"], label, TABLES)
        self.assertEqual([], diffs, fx.say(diffs))

    def test_each_volumes_correlation_is_its_own(self):
        both = _corr(self.got)
        diffs = ["%s: %r, alone %r" % (label, both.get(label), _corr(run).get(label))
                 for label, run in self.expect if both.get(label) != _corr(run).get(label)]
        self.assertEqual([], diffs, "correlation per volume (rows, with MFT and USN, with MFT): %r" % both)

    def test_nothing_is_reported_moved(self):
        self.assertEqual([], _claims_moved(self.got))


class N1ACloneOfAVolume(_EachVolumeAsAlone, unittest.TestCase):
    """two-ntfs.raw (both partitions), then clone.raw (partition 2's clone:
    its own label, the same 123 journal entries) into the same case."""

    @classmethod
    def setUpClass(cls):
        _root, images, rev2 = r2.session()
        cls.clean = fx.chain(images["two-ntfs"], "1,2")
        cls.clone_alone = r2.alone(rev2["clone"])
        case = rf.new_case("clone")
        cls.first = rf.chain_into(images["two-ntfs"], case, "1,2")
        cls.got = rf.chain_into(rev2["clone"], case, "1")
        cls.runs = (cls.clean, cls.clone_alone, cls.first, cls.got)
        labels = sorted(fx.labels(cls.clean["_case"], MFT_DB, "mft_records"))
        lc = list(fx.labels(cls.clone_alone["_case"], MFT_DB, "mft_records"))
        cls.expect = [(l, cls.clean) for l in labels] + [(l, cls.clone_alone) for l in lc]

    def test_the_clone_shares_the_journal(self):
        """A control: the clone's journal is partition 2's, entry for entry."""
        lc = _one_label(self, self.clone_alone, "clone")
        j = fx.labels(self.clean["_case"], USN_DB, "journal_events")
        self.assertEqual(1, len(j))
        l2 = next(iter(j))
        self.assertNotEqual(l2, lc)
        _cols, a = fx.volume_rows(self.clean["_case"], USN_DB, "journal_events", l2)
        _cols, b = fx.volume_rows(self.clone_alone["_case"], USN_DB, "journal_events", lc)
        strip = lambda c: sorted(r[1:] for r in c.elements())  # noqa: E731 - volume_letter first
        self.assertEqual(strip(a), strip(b))


class _OneDiskTwoTimes(_EachVolumeAsAlone):
    """earlier.raw and two-ntfs.raw partition 2 (a mixin): one disk captured
    twice; the earlier capture's journal is the later's minus its last 8
    entries."""
    order = None

    @classmethod
    def setUpClass(cls):
        _root, images, rev2 = r2.session()
        cls.facts = rev2["facts"]
        cls.later_alone = fx.chain(images["two-ntfs"], "2")
        cls.earlier_alone = r2.alone(rev2["earlier"])
        steps = {"later": (images["two-ntfs"], "2"), "earlier": (rev2["earlier"], "1")}
        case = rf.new_case("twotimes")
        cls.first = rf.chain_into(*((steps[cls.order[0]][0], case, steps[cls.order[0]][1])))
        cls.got = rf.chain_into(*((steps[cls.order[1]][0], case, steps[cls.order[1]][1])))
        cls.runs = (cls.later_alone, cls.earlier_alone, cls.first, cls.got)
        cls.expect = [(l, cls.later_alone) for l in fx.labels(cls.later_alone["_case"], MFT_DB, "mft_records")]
        cls.expect += [(l, cls.earlier_alone)
                       for l in fx.labels(cls.earlier_alone["_case"], MFT_DB, "mft_records")]

    def test_the_earlier_journal_is_a_subset_of_over_90_percent(self):
        """A control: the earlier capture's journal rows are all in the later
        one's, and they are more than 90% of it."""
        le = _one_label(self, self.earlier_alone, "earlier")
        ll = _one_label(self, self.later_alone, "later")
        self.assertNotEqual(le, ll)
        _c, e = fx.volume_rows(self.earlier_alone["_case"], USN_DB, "journal_events", le)
        _c, l = fx.volume_rows(self.later_alone["_case"], USN_DB, "journal_events", ll)
        strip = lambda c: sorted(r[1:] for r in c.elements())  # noqa: E731
        e, l = strip(e), strip(l)
        self.assertTrue(e and l and len(e) < len(l), (len(e), len(l)))
        self.assertEqual([], [r for r in e if r not in l])
        self.assertGreater(len(e), 0.9 * len(l))
        self.assertEqual(r2.CUT_ENTRIES, len(l) - len(e))


class N1TwoImagesOfOneDiskEarlierFirst(_OneDiskTwoTimes, unittest.TestCase):
    """The earlier capture extracted first, then the later one: the later
    journal holds all of the earlier's rows."""
    order = ("earlier", "later")


class N1ASubsetJournalAfterTheFullOne(_OneDiskTwoTimes, unittest.TestCase):
    """The later capture extracted first, then the earlier one: its journal is
    a subset of the rows already stored."""
    order = ("later", "earlier")


class N1StrandedRowsAreNotTakenByAnotherImage(_EachVolumeAsAlone, unittest.TestCase):
    """The F3 simulated old case (two-ntfs.raw, both partitions; partition 2's
    journal rows and the correlation rows with a USN event relabelled to
    partition 1's label), then clone.raw into it. The clone's journal matches
    every stranded row, and partition 1's label has no journal copy, but the
    rows are not the clone's image's: they stay where they are (re-labelled
    only when two-ntfs.raw itself is parsed again, F3), the clone's rows go
    under its own label."""

    @classmethod
    def setUpClass(cls):
        _root, images, rev2 = r2.session()
        cls.clean = fx.chain(images["two-ntfs"], "1,2")
        cls.clone_alone = r2.alone(rev2["clone"])
        journal = fx.labels(cls.clean["_case"], USN_DB, "journal_events")
        l2 = next(iter(journal))
        l1 = next(iter(set(fx.labels(cls.clean["_case"], MFT_DB, "mft_records")) - {l2}))
        case = rf.new_case("stranded")
        cls.first = rf.chain_into(images["two-ntfs"], case, "1,2")
        con = sqlite3.connect(os.path.join(case, "Target_Artifacts", USN_DB))
        try:
            for (t,) in list(con.execute("SELECT name FROM sqlite_master WHERE type='table'")):
                if "volume_letter" in [r[1] for r in con.execute('PRAGMA table_info("%s")' % t)]:
                    con.execute('UPDATE "%s" SET volume_letter = ? WHERE volume_letter = ?' % t, (l1, l2))
            con.commit()
        finally:
            con.close()
        con = sqlite3.connect(os.path.join(case, "Target_Artifacts", CORR_DB))
        try:
            con.execute("UPDATE mft_usn_correlated SET volume_letter = ? WHERE volume_letter = ? "
                        "AND has_usn_event = 1", (l1, l2))
            con.commit()
        finally:
            con.close()
        cls.stranded = fx.labels(case, USN_DB, "journal_events")
        cls.got = rf.chain_into(rev2["clone"], case, "1")
        cls.runs = (cls.clean, cls.clone_alone, cls.first, cls.got)
        cls.l1 = l1
        cls.expect = [(l, cls.clone_alone) for l in fx.labels(cls.clone_alone["_case"], MFT_DB, "mft_records")]
        cls.also_journal = dict(cls.stranded)

    def test_the_rows_were_stranded(self):
        """A control: before the clone, partition 2's journal rows were all
        under partition 1's label."""
        self.assertEqual([self.l1], list(self.stranded), self.stranded)

    def test_the_stranded_rows_stay(self):
        self.assertEqual(self.stranded[self.l1],
                         fx.labels(self.got["_case"], USN_DB, "journal_events").get(self.l1),
                         "the stranded rows of two-ntfs.raw were moved to the clone's label")


if __name__ == "__main__":
    unittest.main()
