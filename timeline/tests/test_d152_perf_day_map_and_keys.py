"""D152-PERF: the Timeline's day map built early, and the case's key taken once.

* A day map an earlier build stamped is not reused: 0.15.1 stamped it with the database's size
  alone, which is what missed a same-size re-parse. It is built again - and now a few seconds
  after the Timeline opens, not after the first slow day click (each click scanned 3.9 M rows,
  12-16 s, until it was built). The timer is cancelled when the Timeline's bridge goes, and
  starts nothing for a bridge pointed at another case.
* The case's key (every database's signature) was taken twice per question by the timeline and
  the MFT/USN dashboard, and every signature re-read each table's max(rowid) through SQLite; now
  the key is taken once per question and a database's digest is read again only until it has
  settled (two readings 3 s apart that agree, with nothing of the file moved), and again for
  real at least every 30 s, so a write that hid from the file's state (its mtime put back) is
  seen within that bound.
"""
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from timeline import case_cache as tl_cache
from timeline import day_index
from utils import case_cache

COLS = ["a_time", "b_time"]


def _case(wal=False, rows=400):
    ta = os.path.join(tempfile.mkdtemp(prefix="d152perf_tl_"), "Target_Artifacts")
    os.makedirs(ta)
    db = os.path.join(ta, "big.db")
    conn = sqlite3.connect(db)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (name TEXT, a_time TEXT, b_time TEXT)")
    conn.executemany("INSERT INTO t VALUES (?, ?, ?)",
                     [("f%d" % i, "2026-10-%02d 10:00:00" % (1 + i % 9), None) for i in range(rows)])
    conn.commit()
    if wal:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return ta, db


class TheMapStartsWhenTheTimelineOpens(unittest.TestCase):

    def test_once_per_bridge_after_the_delay_with_the_clicks_arguments(self):
        from timeline.timeline_bridge import TimelineBridge
        ta, _db = _case()
        corr = os.path.join(ta, "mft_usn_correlated_analysis.db")
        conn = sqlite3.connect(corr)
        conn.execute("CREATE TABLE mft_usn_correlated (fn_filename TEXT, si_creation_time TEXT)")
        conn.commit()
        conn.close()
        b = TimelineBridge(ta)
        calls, timers = [], []

        class Timer:
            def __init__(self, delay, fn):
                timers.append((delay, fn))
                self.daemon = False

            def start(self):
                pass

            def cancel(self):
                pass

        with mock.patch("timeline.timeline_bridge.threading.Timer", Timer), \
                mock.patch.object(day_index, "build_in_background",
                                  side_effect=lambda *a: calls.append(a)):
            b.getTimeBounds()
            b.getTimeBounds()
            b._day_map_soon()
            self.assertEqual(len(timers), 1, "started more than once")
            self.assertEqual(timers[0][0], TimelineBridge.DAY_MAP_DELAY_SECONDS)
            self.assertEqual(calls, [])                 # nothing before the delay
            timers[0][1]()
        self.assertEqual(len(calls), 1)
        case_dir, source, table, cols = calls[0]
        self.assertEqual((case_dir, os.path.normcase(source), table),
                         (b.case_dir, os.path.normcase(corr), "mft_usn_correlated"))
        self.assertEqual(cols, b._mapped_time_columns("MftUsn", "mft_usn_correlated"))
        self.assertTrue(cols)

    def _bridge_with_table(self, parent=None):
        from timeline.timeline_bridge import TimelineBridge
        ta, _db = _case()
        conn = sqlite3.connect(os.path.join(ta, "mft_usn_correlated_analysis.db"))
        conn.execute("CREATE TABLE mft_usn_correlated (fn_filename TEXT, si_creation_time TEXT)")
        conn.commit()
        conn.close()
        return TimelineBridge(ta, parent=parent)

    def test_the_timer_is_cancelled_when_the_bridge_goes(self):
        from PyQt5 import sip
        from PyQt5.QtCore import QObject
        from timeline.timeline_bridge import TimelineBridge
        parent = QObject()
        b = self._bridge_with_table(parent)
        with mock.patch.object(day_index, "build_in_background",
                               side_effect=AssertionError("built for a closed timeline")), \
                mock.patch.object(TimelineBridge, "DAY_MAP_DELAY_SECONDS", 30.0):
            b._day_map_soon()
            timer = b._day_map_timer
            self.assertTrue(timer.is_alive())
            sip.delete(parent)                       # the dialog closes: its bridge goes with it
            timer.join(5)
            self.assertFalse(timer.is_alive(), "the timer outlived its bridge")
            self.assertTrue(timer.finished.is_set())

    def test_cancel_day_map_drops_it(self):
        from timeline.timeline_bridge import TimelineBridge
        b = self._bridge_with_table()
        with mock.patch.object(day_index, "build_in_background",
                               side_effect=AssertionError("built after a cancel")), \
                mock.patch.object(TimelineBridge, "DAY_MAP_DELAY_SECONDS", 30.0):
            b._day_map_soon()
            timer = b._day_map_timer
            b.cancel_day_map()
            timer.join(5)
            self.assertFalse(timer.is_alive())
            self.assertIsNone(b._day_map_timer)
            b.cancel_day_map()                       # twice is harmless

    def test_a_timer_that_fires_for_another_case_or_after_a_cancel_starts_nothing(self):
        timers, calls = [], []

        class Timer:
            def __init__(self, delay, fn):
                timers.append(fn)
                self.daemon = False

            def start(self):
                pass

            def cancel(self):
                pass

        for change in ("case", "cancel"):
            with self.subTest(change=change):
                b = self._bridge_with_table()
                del timers[:]
                with mock.patch("timeline.timeline_bridge.threading.Timer", Timer), \
                        mock.patch.object(day_index, "build_in_background",
                                          side_effect=lambda *a: calls.append(a)):
                    b._day_map_soon()
                    if change == "case":
                        b.case_dir = _case()[0]
                    else:
                        b.cancel_day_map()
                    timers[0]()                      # fired anyway (the race with the cancel)
                self.assertEqual(calls, [])

    def test_a_case_without_the_table_starts_nothing(self):
        from timeline.timeline_bridge import TimelineBridge
        ta, _db = _case()
        b = TimelineBridge(ta)
        with mock.patch.object(day_index, "build_in_background",
                               side_effect=AssertionError("built without a source")), \
                mock.patch.object(TimelineBridge, "DAY_MAP_DELAY_SECONDS", 0.0):
            b._day_map_soon()
            time.sleep(0.3)


class TheCaseKey(unittest.TestCase):

    def setUp(self):
        case_cache._DIGESTS.clear()
        self.clock = [1000.0]
        p = mock.patch.object(case_cache.time, "monotonic", lambda: self.clock[0])
        p.start()
        self.addCleanup(p.stop)
        self.reads = []
        real = case_cache._content_counters
        q = mock.patch.object(case_cache, "_content_counters",
                              side_effect=lambda path: self.reads.append(path) or real(path))
        q.start()
        self.addCleanup(q.stop)

    def test_a_settled_digest_is_not_read_again(self):
        for wal in (False, True):
            case_cache._DIGESTS.clear()
            _ta, db = _case(wal)
            del self.reads[:]
            first = case_cache.db_signature(db)
            for _ in range(5):
                self.assertEqual(case_cache.db_signature(db), first)
            self.assertEqual(len(self.reads), 6, "read again until settled")
            self.clock[0] += case_cache.SETTLE_SECONDS
            self.assertEqual(case_cache.db_signature(db), first)      # the reading that settles it
            del self.reads[:]
            for _ in range(50):
                self.assertEqual(case_cache.db_signature(db), first)
            self.assertEqual(self.reads, [], "a settled digest was read again (wal=%s)" % wal)

    def test_any_write_after_it_settled_is_seen(self):
        for wal in (False, True):
            for sql in ("UPDATE t SET a_time = '2026-11-01 00:00:00' WHERE rowid = 3",
                        "DELETE FROM t WHERE rowid = (SELECT max(rowid) FROM t)",
                        "INSERT INTO t VALUES ('n', NULL, NULL)"):
                with self.subTest(wal=wal, sql=sql):
                    case_cache._DIGESTS.clear()
                    _ta, db = _case(wal)
                    first = case_cache.db_signature(db)
                    self.clock[0] += case_cache.SETTLE_SECONDS
                    self.assertEqual(case_cache.db_signature(db), first)
                    time.sleep(0.02)                  # past the file system's time tick
                    conn = sqlite3.connect(db)
                    conn.execute(sql)
                    conn.commit()
                    if wal:
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    conn.close()
                    del self.reads[:]
                    after = case_cache.db_signature(db)
                    self.assertNotEqual(after, first)
                    self.assertEqual(len(self.reads), 1, "the changed file's digest was not read")

    def test_a_write_hidden_from_the_state_is_seen_within_the_bound(self):
        """The reviewer's probe_utime: after the digest settled, an INSERT that keeps the size and
        the header, whose file then gets its old mtime back (os.utime, a copy keeping times).
        The state cannot see it; the kept digest answers for it for less than MAX_TRUST_SECONDS,
        never longer."""
        self.assertLessEqual(case_cache.MAX_TRUST_SECONDS, 30.0)
        hid = {}
        for wal in (True, False):
            with self.subTest(wal=wal):
                case_cache._DIGESTS.clear()
                _ta, db = _case(wal, rows=50)
                first = case_cache.db_signature(db)
                self.clock[0] += case_cache.SETTLE_SECONDS
                self.assertEqual(case_cache.db_signature(db), first)        # settled
                st = os.stat(db)
                with open(db, "rb") as f:
                    head0 = f.read(100)
                conn = sqlite3.connect(db)
                conn.execute("INSERT INTO t VALUES ('late', NULL, NULL)")
                conn.commit()
                conn.close()
                os.utime(db, ns=(st.st_atime_ns, st.st_mtime_ns))
                with open(db, "rb") as f:
                    hidden = f.read(100) == head0 and os.path.getsize(db) == st.st_size \
                        and not os.path.exists(db + "-wal")
                hid[wal] = hidden
                del self.reads[:]
                self.clock[0] += case_cache.MAX_TRUST_SECONDS - 1
                if hidden:                     # the limit, as documented: not seen yet
                    self.assertEqual(case_cache.db_signature(db), first)
                    self.assertEqual(self.reads, [])
                self.clock[0] += 1
                after = case_cache.db_signature(db)
                self.assertNotEqual(after, first, "the write was not seen after the bound")
                self.assertEqual(len(self.reads), 1)
        # in WAL mode the header does not move: the scenario really hides the write there
        self.assertTrue(hid[True], hid)

    def test_a_settled_digest_that_still_agrees_stays_kept(self):
        _ta, db = _case()
        first = case_cache.db_signature(db)
        self.clock[0] += case_cache.SETTLE_SECONDS
        case_cache.db_signature(db)
        for _ in range(3):
            self.clock[0] += case_cache.MAX_TRUST_SECONDS
            del self.reads[:]
            self.assertEqual(case_cache.db_signature(db), first)
            self.assertEqual(len(self.reads), 1, "not read again after the bound")
            for _ in range(20):
                self.assertEqual(case_cache.db_signature(db), first)
            self.assertEqual(len(self.reads), 1, "read again inside the bound")

    def test_a_digest_that_moved_without_the_file_moving_never_settles(self):
        _ta, db = _case()
        answers = iter([["a"], ["b"], ["b"], ["c"]])
        with mock.patch.object(case_cache, "_content_counters", side_effect=lambda p: next(answers)):
            case_cache.db_signature(db)
            self.clock[0] += case_cache.SETTLE_SECONDS
            self.assertEqual(case_cache.db_signature(db)[2], ["b"])   # disagreed: starts over
            self.assertEqual(case_cache.db_signature(db)[2], ["b"])   # agrees, but not 3 s apart
            self.assertEqual(case_cache.db_signature(db)[2], ["c"])   # so still read

    def test_the_timeline_signs_the_case_once_per_question(self):
        from timeline.timeline_bridge import TimelineBridge
        ta, _db = _case()
        b = TimelineBridge(ta)
        signed = []
        real = case_cache.signature
        count = mock.Mock(side_effect=lambda d: signed.append(d) or real(d))
        # the timeline's own name for it, and the store's (which get() used when not handed one)
        with mock.patch.object(case_cache, "signature", count), mock.patch.object(tl_cache, "signature", count):
            self.assertEqual(b._cached_answer("perf-k", lambda: "A"), "A")
            self.assertEqual(len(signed), 1)
            self.assertEqual(b._cached_answer("perf-k", lambda: "B"), "A")
            self.assertEqual(len(signed), 2)
        self.assertEqual(tl_cache.get(ta, "perf-k"), "A")

    def test_the_mftusn_dashboard_signs_the_case_once_per_question(self):
        try:
            from visualizations.mftusn_bridge import MftUsnBridge
            from visualizations import async_bridge  # noqa: F401  (Qt present)
        except ImportError:                                  # pragma: no cover
            self.skipTest("PyQt5 unavailable")
        ta, _db = _case()
        b = MftUsnBridge(ta)
        signed = []
        real = case_cache.signature
        answers = []
        with mock.patch.object(case_cache, "signature", side_effect=lambda d: signed.append(d) or real(d)):
            v1 = b._cached("overview", "{}", lambda a: answers.append(1) or "OV1")
            self.assertEqual((v1, len(signed)), ("OV1", 1))
        self.assertEqual(case_cache.get(ta, "overview|{}", "Charts", "mftusn_answers.json"), "OV1")


if __name__ == "__main__":
    unittest.main()
