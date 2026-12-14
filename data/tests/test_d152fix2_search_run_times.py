"""D152-FIX2 (L7): Database Search's time filter and Prefetch's run_times.

D152-FIX (B17, ruling 6) mapped `prefetch_data.run_times` - a JSON LIST of up
to eight run times - as an exact time (timeline/data/artifact_map.py), and
`data/timestamp_detector.detect_timestamp_columns` takes every mapped column
as a time column. So Database Search now meets the list in its time filter.

WHAT IT DOES TODAY (checked on d15c5fd8e with the rows below):
  * detect_timestamp_columns names run_times; the time-filtered search's data
    check (detect_all_timestamp_columns, verify_data=True) then drops it,
    because a JSON list does not parse as one time. The filter keys on
    last_executed and the file times only.
  * Nothing errors. But TOOL.EXE, which ran on 1 and 3 March (run_times),
    and CLEAN.EXE, which ran on 2 March, are found on no day but their last
    run: the earlier runs are silently dropped. The timeline (B17) and Eye's
    query_timeline already show those runs on their days.

THE RULE PINNED HERE (the lead: "splits the list or excludes the column, and
never errors or silently drops rows"; excluding it IS silently dropping the
earlier runs, so the list is split):
  * A Prefetch row is found on a day when any of its runs falls in the
    window: last_executed or any run_times entry. The hit names run_times as
    the matched time, at the run's own time.
  * A day with no run finds nothing; the last-run day finds each row once.
  * A run_times value that is not a JSON list does not break the search.

Synthetic rows only (the B17 fixture), in a temporary case folder.
"""
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from data.unified_search_engine import UnifiedDatabaseSearchEngine  # noqa: E402

TOOL = ("TOOL.EXE", "2026-03-05 10:00:00",
        ["2026-03-03 09:00:00", "2026-03-01 08:00:00"])
CLEAN = ("CLEAN.EXE", "2026-03-05 11:00:00",
         ["2026-03-05 11:00:00", "2026-03-02 07:00:00"])
BAD = ("BAD.EXE", "2026-03-05 12:00:00", "not a list")
FILE_TIME = "2025-11-20 12:00:00"


def _case():
    root = tempfile.mkdtemp(prefix="d152fix2_l7_")
    ta = os.path.join(root, "Target_Artifacts")
    os.makedirs(ta)
    con = sqlite3.connect(os.path.join(ta, "prefetch_data.db"))
    con.execute("CREATE TABLE prefetch_data (filename TEXT, executable_name "
                "TEXT, run_count INTEGER, last_executed TEXT, run_times TEXT, "
                "created_on TEXT, modified_on TEXT, accessed_on TEXT)")
    for exe, last, runs in (TOOL, CLEAN, BAD):
        con.execute("INSERT INTO prefetch_data VALUES (?,?,?,?,?,?,?,?)",
                    ("%s-0BD30981.pf" % exe, exe, 2, last,
                     runs if isinstance(runs, str) else json.dumps(runs),
                     FILE_TIME, FILE_TIME, FILE_TIME))
    con.commit()
    con.close()
    return root


class TheTimeFilterReadsEveryRun(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = _case()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, True)

    def day(self, d):
        """{executable_name: [(matched column, its time)]} for March `d`."""
        eng = UnifiedDatabaseSearchEngine(self.root)
        try:
            results = eng.search(
                search_term="EXE", databases=["prefetch_data.db"],
                max_results_per_table=100, timeout_seconds=60,
                start_time=dt.datetime(2026, 3, d, 0, 0, 0),
                end_time=dt.datetime(2026, 3, d, 23, 59, 59),
                record_history=False)
        except Exception as exc:
            self.fail("the time-filtered search on Prefetch raised %s: %s"
                      % (type(exc).__name__, exc))
        out = {}
        for r in results:
            for hit in r.get_all_results():
                row = getattr(hit, "row_data", None) or \
                    getattr(hit, "record_data", None) or {}
                stamps = [(m.column_name,
                           m.parsed_value.strftime("%Y-%m-%d %H:%M")
                           if m.parsed_value else None)
                          for m in (getattr(hit, "matched_timestamps", None) or [])]
                out.setdefault(row.get("executable_name"), []).append(stamps)
        return out

    def assert_found_by_run(self, d, exe, when):
        got = self.day(d)
        self.assertIn(exe, got, "%s ran on 2026-03-%02d (run_times) but the "
                      "time filter found only %s: the run was silently "
                      "dropped" % (exe, d, sorted(got)))
        self.assertEqual(1, len(got[exe]), "%s listed %d times" % (exe, len(got[exe])))
        self.assertIn(("run_times", when), got[exe][0],
                      "the hit does not name the run it was found by: %r"
                      % got[exe][0])

    def test_day_1_finds_the_run_held_in_run_times(self):
        self.assert_found_by_run(1, "TOOL.EXE", "2026-03-01 08:00")

    def test_day_3_finds_the_run_held_in_run_times(self):
        self.assert_found_by_run(3, "TOOL.EXE", "2026-03-03 09:00")

    def test_day_2_finds_the_real_shaped_rows_earlier_run(self):
        self.assert_found_by_run(2, "CLEAN.EXE", "2026-03-02 07:00")
        self.assertEqual(["CLEAN.EXE"], sorted(self.day(2)),
                         "only CLEAN.EXE ran on 2 March")

    def test_control_a_day_with_no_run_finds_nothing(self):
        self.assertEqual({}, self.day(4))

    def test_control_the_last_run_day_finds_each_row_once(self):
        got = self.day(5)
        self.assertEqual(["BAD.EXE", "CLEAN.EXE", "TOOL.EXE"], sorted(got),
                         "a row whose run_times is not a list was lost, or "
                         "a last run was missed")
        self.assertEqual({1}, {len(v) for v in got.values()},
                         "a row was listed more than once: %r" % got)


if __name__ == "__main__":
    unittest.main()
