"""Round IMGFIX item 3 (0.2.47): ParserResult.records_parsed.

A directory parser (Prefetch, EVTX, SRUM, Registry, LNK, Recycle Bin, Browser,
AI agents, Amcache) runs once for all its files, and ParserInvoker fans its
result out into one ParserResult per file with records_parsed = total // files.
When a parser writes fewer records than it was given files, every share is 0:
on the real image Prefetch wrote 85 rows from 86 files and its results summed
to 0 (and to less than the total whenever the division leaves a remainder).

Pinned: the per-file results of one artifact type sum to what its parser read;
for Prefetch that is the rows it wrote to prefetch_data; and for every type of
a run, to the records its parse-status outcome reports. Checked over the other
parsers of the real image too: Prefetch was the only one at zero while writing.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_imgfix_records.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import imgfix_fixture as fx  # noqa: E402


def _prefetch_rows(got):
    return (got.get("tables") or {}).get("prefetch_data.db", {}).get("prefetch_data", 0)


def _against_status(got):
    """[type, results' sum, parse-status records] where they differ."""
    out = []
    status = got.get("parse_status") or {}
    for kind, r in sorted((got.get("results") or {}).items()):
        art = r.get("canonical")
        if not art or r.get("skipped") == r.get("n"):
            continue
        o = status.get(art) or {}
        if r["records"] != o.get("records"):
            out.append("%s: per-file results sum to %s, the parse status says %s records"
                       % (kind, r["records"], o.get("records")))
    return out


class FewerRecordsThanFiles(unittest.TestCase):
    """Three .pf files, one of them not a Prefetch file: 2 rows from 3 files."""

    @classmethod
    def setUpClass(cls):
        root, _images = fx.session()
        case, cls.good = fx.prefetch_case(root)
        cls.got = fx.parse_folder(case)

    def setUp(self):
        fx.finished(self, self.got)

    def test_the_fixture(self):
        self.assertEqual(3, self.got["artifacts"])
        self.assertEqual(3, self.got["results"]["Prefetch"]["n"])
        self.assertEqual(self.good, _prefetch_rows(self.got), "rows written")

    def test_the_results_sum_to_the_rows_written(self):
        self.assertEqual(_prefetch_rows(self.got), self.got["results"]["Prefetch"]["records"])

    def test_the_results_agree_with_the_parse_status(self):
        diffs = _against_status(self.got)
        self.assertEqual([], diffs, fx.say(diffs))


class RealImageRecords(unittest.TestCase):
    """The real image, partitions 1 and 2 (shared with the other IMGFIX tests)."""

    @classmethod
    def setUpClass(cls):
        image = fx.real_image_or_skip()
        cls.got = fx.chain(image, "1,2", fx.REAL_NEEDLES)

    def setUp(self):
        fx.finished(self, self.got)

    def test_prefetch_results_sum_to_the_rows_written(self):
        r = self.got["results"]["Prefetch"]
        self.assertEqual(fx.REAL_PREFETCH_FILES, r["n"])
        self.assertGreater(_prefetch_rows(self.got), 0)
        self.assertEqual(_prefetch_rows(self.got), r["records"])

    def test_no_type_reads_records_its_results_do_not_say(self):
        diffs = _against_status(self.got)
        self.assertEqual([], diffs, fx.say(diffs))

    def test_no_parser_is_at_zero_while_writing(self):
        zero = [k for k, r in sorted((self.got.get("results") or {}).items())
                if r.get("canonical") and r["records"] == 0 and r["ok"]
                and ((self.got.get("parse_status") or {}).get(r["canonical"]) or {}).get("records")]
        self.assertEqual([], zero)


if __name__ == "__main__":
    unittest.main()
