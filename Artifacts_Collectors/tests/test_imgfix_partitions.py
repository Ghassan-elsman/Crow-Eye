"""Round IMGFIX item 1 (0.2.47): 'Check all' partitions.

With two partitions selected, the image window's scan-index id was
md5(image | source path): `image:/$MFT`, `image:/$Secure:$SDS` (and every other
path two partitions share) got ONE entry, so partition 1's $MFT was never
parsed; and the USN journal, collected only from partition 2 as `$UsnJrnl_$J`,
was paired by its file name with `$MFT` - partition 1's copy - and stored under
partition 1's volume label, while the MFT database held partition 2's: 'Records
with USN matches: 0' on the real image (single-partition run: 85,047).

Pinned, through the image window's own chain (imgfix_runner.py: CollectionWorker,
ImageParsingDialog._index_extracted, ParserInvoker): with both partitions
selected, each partition's $MFT, $Secure:$SDS and $UsnJrnl:$J is indexed and
parsed on its own, and every volume's rows - MFT, file owners, USN journal, the
correlation - are the rows a run of that partition alone gives.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_imgfix_partitions.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402

MFT_DB = "mft_claw_analysis.db"
USN_DB = "USN_journal.db"
CORR_DB = "mft_usn_correlated_analysis.db"
MFT_TABLES = [(MFT_DB, t) for t in ("mft_records", "mft_standard_info", "mft_file_names",
                                    "mft_data_attributes", "ntfs_secure_owners")]
USN_TABLES = [(USN_DB, "journal_events")]


def _types(got, kind):
    return [e for e in got.get("index", []) if e[0] == kind]


def _corr(got):
    return {r[0]: r[1:] for r in (got.get("volumes") or {}).get("correlated") or []}


def _single_label(test, got, what):
    found = fx.labels(got["_case"], MFT_DB, "mft_records")
    test.assertEqual(1, len(found), "%s: one volume expected in the MFT database, got %r" % (what, found))
    return next(iter(found))


class SyntheticTwoPartitions(unittest.TestCase):
    """two-ntfs.raw: partition 1 LICDATA (no journal), partition 2 LICNTFS (the
    synthetic Windows tree, journal on) - the real image's shape."""

    @classmethod
    def setUpClass(cls):
        _root, images = fx.session()
        cls.image = images["two-ntfs"]
        cls.both = fx.chain(cls.image, "1,2")
        cls.p1 = fx.chain(cls.image, "1")
        cls.p2 = fx.chain(cls.image, "2")

    def setUp(self):
        for got in (self.both, self.p1, self.p2):
            fx.finished(self, got)

    def test_the_fixture_has_the_shape(self):
        """A control: partition 1 alone has an MFT and owners and no journal;
        partition 2 alone has all three and its journal correlates."""
        l1, l2 = _single_label(self, self.p1, "partition 1"), _single_label(self, self.p2, "partition 2")
        self.assertNotEqual(l1, l2)
        self.assertEqual({}, fx.labels(self.p1["_case"], USN_DB, "journal_events"))
        self.assertEqual([l2], list(fx.labels(self.p2["_case"], USN_DB, "journal_events")))
        self.assertGreater(_corr(self.p2)[l2][1], 0, "partition 2 alone: no row with an MFT record "
                                                     "and a USN event")
        for got in (self.p1, self.p2):
            self.assertTrue(fx.labels(got["_case"], MFT_DB, "ntfs_secure_owners"), "no file owners")

    def test_no_two_partitions_share_a_scan_index_entry(self):
        self.assertEqual(self.p1["extracted_ids_distinct"] + self.p2["extracted_ids_distinct"],
                         self.both["extracted_ids_distinct"],
                         "items of the two partitions got the same scan-index id")
        self.assertEqual(2, len(_types(self.both, "MFT")), fx.say(map(repr, _types(self.both, "MFT"))))
        self.assertEqual(2, len(_types(self.both, "MFT_Secure")),
                         fx.say(map(repr, _types(self.both, "MFT_Secure"))))
        self.assertEqual(1, len(_types(self.both, "USN")), fx.say(map(repr, _types(self.both, "USN"))))
        self.assertEqual(2, self.both["results"]["MFT"]["n"], "both $MFT files parsed")
        self.assertEqual(2, self.both["results"]["MFT"]["ok"])

    def test_each_partitions_mft_is_parsed(self):
        l1, l2 = _single_label(self, self.p1, "partition 1"), _single_label(self, self.p2, "partition 2")
        want = {l1: fx.labels(self.p1["_case"], MFT_DB, "mft_records")[l1],
                l2: fx.labels(self.p2["_case"], MFT_DB, "mft_records")[l2]}
        self.assertEqual(want, fx.labels(self.both["_case"], MFT_DB, "mft_records"))

    def test_the_journal_is_stored_under_its_own_volume(self):
        self.assertEqual(fx.labels(self.p2["_case"], USN_DB, "journal_events"),
                         fx.labels(self.both["_case"], USN_DB, "journal_events"))

    def test_each_volume_holds_what_its_partition_alone_gives(self):
        """MFT, owners ($Secure:$SDS of THAT partition) and journal rows, compared
        row for row per volume (volatile and case-path columns aside)."""
        diffs = []
        for single, tables in ((self.p1, MFT_TABLES), (self.p2, MFT_TABLES + USN_TABLES)):
            label = _single_label(self, single, "single")
            diffs += fx.compare_volume(self.both["_case"], single["_case"], label, tables)
        self.assertEqual([], diffs, fx.say(diffs))

    def test_the_correlation_matches_per_volume(self):
        l1, l2 = _single_label(self, self.p1, "partition 1"), _single_label(self, self.p2, "partition 2")
        both = _corr(self.both)
        self.assertEqual(_corr(self.p2)[l2], both.get(l2),
                         "partition 2's correlation (rows, with MFT and USN, with MFT): %r" % both)
        self.assertEqual(0, (both.get(l1) or [0, 0])[1], "partition 1 has no journal")
        self.assertEqual({l1, l2}, set(both), "a volume in the correlation that no $MFT has: %r" % both)


class RealImageTwoPartitions(unittest.TestCase):
    """The verifier's Windows 10 disk: 1 System Reserved, 2 Windows."""

    @classmethod
    def setUpClass(cls):
        image = fx.real_image_or_skip()
        cls.both = fx.chain(image, "1,2", fx.REAL_NEEDLES)
        cls.p1 = fx.chain(image, "1")
        cls.p2 = fx.chain(image, "2")

    def setUp(self):
        for got in (self.both, self.p1, self.p2):
            fx.finished(self, got)

    def test_partition_2_alone_correlates_as_the_proof_found(self):
        l2 = _single_label(self, self.p2, "partition 2")
        self.assertEqual(fx.REAL_SINGLE_PARTITION_MATCHED, _corr(self.p2)[l2][1])

    def test_both_mfts_are_parsed_and_each_volume_has_its_rows(self):
        l1, l2 = _single_label(self, self.p1, "partition 1"), _single_label(self, self.p2, "partition 2")
        diffs = []
        for db, table in MFT_TABLES + USN_TABLES:
            want = {}
            for single, label in ((self.p1, l1), (self.p2, l2)):
                n = fx.labels(single["_case"], db, table).get(label)
                if n:
                    want[label] = n
            got = fx.labels(self.both["_case"], db, table)
            if want != got:
                diffs.append("%s %s: per volume %r, single runs %r" % (db, table, got, want))
        self.assertEqual([], diffs, fx.say(diffs))

    def test_the_windows_partition_correlates_as_alone(self):
        l1, l2 = _single_label(self, self.p1, "partition 1"), _single_label(self, self.p2, "partition 2")
        both = _corr(self.both)
        self.assertEqual(_corr(self.p2)[l2], both.get(l2), "rows, with MFT and USN, with MFT: %r" % both)
        self.assertEqual(fx.REAL_SINGLE_PARTITION_MATCHED, (both.get(l2) or [0, 0])[1])
        self.assertEqual({l1, l2}, set(both), "a volume in the correlation that no $MFT has: %r" % both)


if __name__ == "__main__":
    unittest.main()
