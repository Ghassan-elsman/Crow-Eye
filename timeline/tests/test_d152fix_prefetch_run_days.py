"""D152-FIX B17: a Prefetch run held in run_times is on its own day.

A .pf keeps its last eight runs (`run_times`, a JSON list) beside its last
run (`last_executed`). The timeline selected Prefetch rows by
`last_executed` alone - the day view (getPrefetchData) and the heat map's
count (getAggregatedCounts' fetch_prefetch) - so a program run on Monday and
again on Friday was on Friday only: Monday's run vanished from Monday.
The server edition reads Prefetch run days this way; the desktop follows.

THE RULE PINNED HERE
  * Day view: a Prefetch row is returned for a window when its
    `last_executed` OR any of its `run_times` falls in the window. A row with
    no run in the window is not returned (a text match on the JSON is a
    prefilter at most, never the answer).
  * Heat map: each run counts once in its own day and hour cell: the
    `last_executed` run, and every `run_times` run. A run_times entry equal
    to `last_executed` is the same run and counts once, not twice (a real
    .pf lists its last run first in run_times). Confirmed by the lead.
  * Bounds (the lead's ruling 6): getTimeBounds() starts at the earliest
    run, run_times included.
  * The map (ruling 6): artifact_map's Prefetch entry names run_times as an
    exact execution time, and Eye's query_timeline returns each run as its
    own event, once. The legacy timeline_data_manager is left alone (the
    shipped timeline does not construct it).

Synthetic rows only. Row TOOL.EXE: last_executed 2026-03-05 10:00, run_times
2026-03-03 09:00 and 2026-03-01 08:00 (the lead's fixture). Row CLEAN.EXE:
the real shape, last_executed 2026-03-05 11:00 and run_times listing it
first, then 2026-03-02 07:00.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from timeline.timeline_bridge import TimelineBridge  # noqa: E402

TOOL = ("TOOL.EXE", "2026-03-05 10:00:00",
        ["2026-03-03 09:00:00", "2026-03-01 08:00:00"])
CLEAN = ("CLEAN.EXE", "2026-03-05 11:00:00",
         ["2026-03-05 11:00:00", "2026-03-02 07:00:00"])
# The file times are kept far from the window so only runs decide.
FILE_TIME = "2025-11-20 12:00:00"


def _make_case(folder, rows=(TOOL, CLEAN)):
    con = sqlite3.connect(os.path.join(folder, "prefetch_data.db"))
    con.execute("CREATE TABLE prefetch_data (filename TEXT, executable_name "
                "TEXT, run_count INTEGER, last_executed TEXT, run_times "
                "TEXT, created_on TEXT, modified_on TEXT, accessed_on TEXT)")
    for exe, last, runs in rows:
        con.execute("INSERT INTO prefetch_data VALUES (?,?,?,?,?,?,?,?)",
                    ("%s-0BD30981.pf" % exe, exe, len(runs), last,
                     json.dumps(runs), FILE_TIME, FILE_TIME, FILE_TIME))
    con.commit()
    con.close()


def _day(d):
    return "2026-03-%02dT00:00:00Z" % d, "2026-03-%02dT23:59:59Z" % d


class DayView(unittest.TestCase):
    """getPrefetchData(start, end): the rows the day draws."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="d152fix_b17_day_")
        _make_case(cls.tmp)
        cls.bridge = TimelineBridge(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def names(self, d):
        rows = json.loads(self.bridge.getPrefetchData(*_day(d)))
        return sorted(r.get("executable_name") for r in rows)

    def test_day_1_shows_the_run_held_in_run_times(self):
        self.assertIn("TOOL.EXE", self.names(1),
                      "TOOL.EXE ran on 2026-03-01 (run_times) but the day "
                      "view selects Prefetch by last_executed only")

    def test_day_3_shows_the_run_held_in_run_times(self):
        self.assertIn("TOOL.EXE", self.names(3),
                      "TOOL.EXE ran on 2026-03-03 (run_times) but the day "
                      "view selects Prefetch by last_executed only")

    def test_day_2_shows_the_real_shaped_rows_earlier_run(self):
        self.assertEqual(["CLEAN.EXE"], self.names(2),
                         "CLEAN.EXE ran on 2026-03-02; TOOL.EXE did not")

    def test_a_row_returned_for_a_run_day_carries_its_runs(self):
        rows = json.loads(self.bridge.getPrefetchData(*_day(1)))
        tool = [r for r in rows if r.get("executable_name") == "TOOL.EXE"]
        self.assertEqual(1, len(tool), "TOOL.EXE once on day 1")
        self.assertEqual(2, len(tool[0].get("run_times_parsed") or []),
                         "the row carries its parsed runs, so the lane can "
                         "draw the run on this day")

    def test_control_the_last_run_day_still_shows_both(self):
        self.assertEqual(["CLEAN.EXE", "TOOL.EXE"], self.names(5))

    def test_control_a_day_with_no_run_shows_nothing(self):
        self.assertEqual([], self.names(4))


class HeatMap(unittest.TestCase):
    """getAggregatedCounts(start, end)['prefetch']: [{day, hour, count}]."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix_b17_heat_")
        _make_case(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cells(self, start, end):
        got = json.loads(TimelineBridge(self.tmp).getAggregatedCounts(
            start, end))
        out = {}
        for c in got.get("prefetch") or []:
            key = (str(c["day"])[:10], int(c["hour"]))
            out[key] = out.get(key, 0) + int(c["count"])
        return out

    def test_each_run_day_counts_the_row(self):
        cells = self.cells("2026-03-01T00:00:00Z", "2026-03-05T23:59:59Z")
        self.assertEqual(1, cells.get(("2026-03-01", 8), 0),
                         "TOOL.EXE's 2026-03-01 08:00 run is not counted: "
                         "the heat map counts last_executed only; got %s"
                         % cells)
        self.assertEqual(1, cells.get(("2026-03-03", 9), 0),
                         "TOOL.EXE's 2026-03-03 09:00 run is not counted; "
                         "got %s" % cells)
        self.assertEqual(1, cells.get(("2026-03-02", 7), 0),
                         "CLEAN.EXE's 2026-03-02 07:00 run is not counted; "
                         "got %s" % cells)

    def test_a_window_that_ends_before_the_last_run_still_counts_its_runs(self):
        cells = self.cells("2026-03-01T00:00:00Z", "2026-03-03T23:59:59Z")
        days = sorted({d for d, _h in cells})
        self.assertEqual(["2026-03-01", "2026-03-02", "2026-03-03"], days,
                         "runs inside the window are counted even when the "
                         "file's last run is later; got %s" % cells)

    def test_the_last_run_counts_once_when_run_times_lists_it_too(self):
        cells = self.cells("2026-03-01T00:00:00Z", "2026-03-05T23:59:59Z")
        self.assertEqual(1, cells.get(("2026-03-05", 11), 0),
                         "CLEAN.EXE's last run (last_executed, and first in "
                         "run_times) is one run; got %s" % cells)

    def test_control_the_last_run_cells(self):
        cells = self.cells("2026-03-01T00:00:00Z", "2026-03-05T23:59:59Z")
        self.assertEqual(1, cells.get(("2026-03-05", 10), 0))
        self.assertEqual(0, cells.get(("2026-03-04", 10), 0))


def _minute(ts):
    """'2026-03-01T08:00:00Z' or '2026-03-01 08:00:00' -> '2026-03-01 08:00'."""
    return str(ts or "").replace("T", " ")[:16]


class TimeBounds(unittest.TestCase):
    """The lead's ruling 6: getTimeBounds() spans every Prefetch run.

    `_BOUNDS_SOURCES` takes Prefetch's span from `last_executed` alone, so a
    case whose earliest event is an older run held in run_times opened the
    timeline after it: the run was outside the window the case says it has.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152fix_b17_bounds_")
        _make_case(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bounds(self):
        return json.loads(TimelineBridge(self.tmp).getTimeBounds())

    def test_the_earliest_run_in_run_times_opens_the_case(self):
        got = self.bounds()
        self.assertEqual("2026-03-01 08:00", _minute(got.get("start")),
                         "TOOL.EXE's 2026-03-01 08:00 run (run_times) is the "
                         "case's earliest event; the bounds start at %r"
                         % got.get("start"))

    def test_control_the_latest_run_closes_it(self):
        self.assertEqual("2026-03-05 11:00", _minute(self.bounds().get("end")))


class TheMapNamesRunTimes(unittest.TestCase):
    """The lead's ruling 6: artifact_map's Prefetch entry includes run_times,
    an EXACT execution time (not a key upper bound)."""

    def test_prefetch_maps_run_times_as_executed(self):
        from timeline.data import artifact_map as amap
        entries = [e for e in amap.TIMESTAMP_MAPPINGS["Prefetch"]
                   if e[0] == "prefetch_data" and e[1] == "run_times"]
        self.assertEqual(1, len(entries),
                         "TIMESTAMP_MAPPINGS['Prefetch'] does not name "
                         "prefetch_data.run_times, so Eye's time sweep and the "
                         "timestamp detector never see a run that was not "
                         "the last")
        self.assertEqual("executed", entries[0][2])
        self.assertFalse(amap.is_key_time(entries[0]))


class EyeQueryTimeline(unittest.TestCase):
    """The lead's ruling 6: Eye's query_timeline reads the map, so a Prefetch
    run held in run_times is an event in its own window, once.

    Each run comes back as its own exact event at the run's time; a run
    listed both as last_executed and in run_times is one event.
    """

    @classmethod
    def setUpClass(cls):
        import types
        from eye.services.database_service import ForensicDatabaseService
        from eye.services.forensic_handlers import ForensicHandlers
        cls.tmp = tempfile.mkdtemp(prefix="d152fix_b17_eye_")
        cls.art = os.path.join(cls.tmp, "Target_Artifacts")
        os.makedirs(cls.art)
        _make_case(cls.art)
        cls.ds = ForensicDatabaseService(cls.art)
        cls.fh = ForensicHandlers(types.SimpleNamespace(
            database_service=cls.ds, search_service=None,
            correlation_service=None))

    @classmethod
    def tearDownClass(cls):
        try:
            cls.ds.close_all()
        except Exception:
            pass
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def events(self, start, end):
        got = self.fh.handle_query_timeline({
            "start_time": start, "end_time": end,
            "artifact_types": ["Prefetch"]})
        self.assertTrue(got.get("success"), got)
        return sorted((_minute(e.get("timestamp")),
                       (e.get("what") or "").split("-")[0])
                      for e in got.get("events") or [])

    def test_the_runs_before_the_last_are_events(self):
        self.assertEqual(
            [("2026-03-01 08:00", "TOOL.EXE"),
             ("2026-03-02 07:00", "CLEAN.EXE"),
             ("2026-03-03 09:00", "TOOL.EXE")],
            self.events("2026-03-01 00:00:00", "2026-03-03 23:59:59"),
            "the runs held in run_times are missing from Eye's timeline")

    def test_the_last_run_is_one_event(self):
        """A guard: CLEAN.EXE's last run is last_executed AND the first entry
        of run_times; it is one event, not two."""
        self.assertEqual(
            [("2026-03-05 10:00", "TOOL.EXE"),
             ("2026-03-05 11:00", "CLEAN.EXE")],
            self.events("2026-03-05 00:00:00", "2026-03-05 23:59:59"))


if __name__ == "__main__":
    unittest.main()
