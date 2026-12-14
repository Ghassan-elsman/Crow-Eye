"""A dashboard's kept answers outlive its dialog, and only while the case does.

Each bridge kept its answers on itself, so closing and reopening a dashboard
asked every question again (the MFT/USN overview 10 s and its strip 9 s on a
3.9 M-row case). They are now kept for the session (async_bridge's store) and
the unfiltered MFT/USN opening answers beside the case (utils/case_cache.py).
What a careless version gets wrong:

- an answer kept past a re-parse: a parse in WAL mode writes the -wal file
  and leaves the database's own mtime alone, so a key on the .db alone holds;
- every stored answer thrown away because a reader touched an EMPTY WAL (its
  mtime moves on every open, nothing written);
- two cases' answers mixed, keyed on the question alone.
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest

from PyQt5 import QtWebEngineWidgets  # noqa: F401  (before any QCoreApplication)
from PyQt5 import QtWidgets

from utils import case_cache
from visualizations import async_bridge
from visualizations.async_bridge import AsyncBridge, db_state

# A QApplication, never a bare QCoreApplication: the widget tests after this
# module take whatever instance exists, and widgets need a QApplication.
_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["x"])


class _Bridge(AsyncBridge):
    calls = 0

    def __init__(self, path):
        super().__init__()
        self.path = path

    def answer(self, args_json):
        def compute(_a):
            type(self).calls += 1
            return "computed %d" % type(self).calls
        return self.cached_result("q", args_json, compute, [self.path])


def _db(folder, name="t.db"):
    path = os.path.join(folder, name)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    return path


class TheSessionStore(unittest.TestCase):

    def setUp(self):
        AsyncBridge().clear_cache()
        _Bridge.calls = 0
        self.dir = tempfile.mkdtemp(prefix="reopen_")

    def test_a_reopened_dashboard_is_answered_from_the_session(self):
        path = _db(self.dir)
        first = _Bridge(path).answer("{}")
        again = _Bridge(path).answer("{}")          # a new bridge: a reopened dialog
        self.assertEqual((first, again, 1), ("computed 1", "computed 1", _Bridge.calls))
        # another case's database is another key
        other = _db(tempfile.mkdtemp(prefix="reopen_"))
        self.assertEqual("computed 2", _Bridge(other).answer("{}"))

    def test_a_write_to_the_wal_is_a_new_answer(self):
        path = _db(self.dir)
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        before = db_state([path])
        self.assertEqual("computed 1", _Bridge(path).answer("{}"))
        conn.execute("INSERT INTO t VALUES (2)")
        conn.commit()
        try:
            self.assertNotEqual(before, db_state([path]))
            self.assertEqual("computed 2", _Bridge(path).answer("{}"))
        finally:
            conn.close()


class BesideTheCase(unittest.TestCase):
    """utils/case_cache.py, the answers kept beside the case (D152 item 4, rewritten by the
    test author; locked by correlation_engine/tests/D152-LOCK.sha256).

    The intended key: an answer outlives every READ of the case (opening a database, an empty
    -wal created or touched, a loader setting WAL mode on a database already in it) and dies
    with every committed WRITE - whether the write grew the file or fitted in its existing pages,
    and whether it still sits in the -wal or was checkpointed. 0.15.2's size-only signature
    (8c334d8) keeps the first half and loses the second: a re-parse that adds a row to a page
    with room left changes no size, so the stale answer is served.

    The two tests that were here before predate the size-only key and failed on rel-0152 for
    the wrong reason - they changed the case by hand (32 zero bytes written into the -wal, an
    os.utime on the .db) rather than by a write. They now write through SQLite."""

    def _ta(self):
        ta = os.path.join(tempfile.mkdtemp(prefix="cc_"), "Target_Artifacts")
        os.makedirs(ta)
        return ta

    def test_an_empty_wal_touched_is_not_a_change(self):
        ta = self._ta()
        db = _db(ta, "a.db")
        wal = os.path.join(ta, "a.db-wal")
        open(wal, "wb").close()
        sig = case_cache.signature(ta)
        case_cache.put(ta, "k", "ANSWER", "Charts", "x.json", sig=sig)
        later = time.time() + 5
        os.utime(wal, (later, later))                  # a reader opened it
        self.assertEqual("ANSWER", case_cache.get(ta, "k", "Charts", "x.json"))
        # A row written that still sits in the WAL (no checkpoint yet) is a change.
        os.remove(wal)
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.close()
        case_cache.put(ta, "k", "ANSWER", "Charts", "x.json")
        self.assertEqual("ANSWER", case_cache.get(ta, "k", "Charts", "x.json"))
        writer = sqlite3.connect(db)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO t VALUES (2)")
        writer.commit()
        try:
            self.assertGreater(os.path.getsize(db + "-wal"), 0)
            self.assertIsNone(case_cache.get(ta, "k", "Charts", "x.json"))
        finally:
            writer.close()

    def test_stale_entries_are_dropped_when_one_is_stored(self):
        ta = self._ta()
        db = _db(ta, "a.db")
        case_cache.put(ta, "old", 1, "Charts", "y.json")
        size = os.path.getsize(db)
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO t VALUES (3)")       # fits in the page: no growth
        conn.commit()
        conn.close()
        self.assertEqual(size, os.path.getsize(db))
        case_cache.put(ta, "new", 2, "Charts", "y.json")
        with open(case_cache.path_for(ta, "Charts", "y.json"), encoding="utf-8") as h:
            self.assertEqual(["new"], list(json.load(h)))

    def test_a_reparse_that_keeps_the_file_size_is_a_change(self):
        for wal in (False, True):
            ta = self._ta()
            db = _db(ta, "a.db")
            if wal:
                c = sqlite3.connect(db)
                c.execute("PRAGMA journal_mode=WAL")
                c.close()
            case_cache.put(ta, "k", "ANSWER", "Charts", "z.json")
            size = os.path.getsize(db)
            conn = sqlite3.connect(db)
            conn.execute("INSERT INTO t VALUES (4)")
            conn.commit()
            if wal:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()
            self.assertEqual(size, os.path.getsize(db), "the write was meant to fit in a page")
            self.assertIsNone(case_cache.get(ta, "k", "Charts", "z.json"),
                              "a stale answer was served after a same-size re-parse (wal=%s)"
                              % wal)

    def test_reading_the_case_is_not_a_change(self):
        for wal in (False, True):
            ta = self._ta()
            db = _db(ta, "a.db")
            if wal:
                c = sqlite3.connect(db)
                c.execute("PRAGMA journal_mode=WAL")
                c.close()
            case_cache.put(ta, "k", "ANSWER", "Charts", "r.json")
            for _ in range(2):                         # a loader: read-write open, read, close
                conn = sqlite3.connect(db)
                if wal:
                    conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("SELECT COUNT(*) FROM t").fetchone()
                conn.close()
            self.assertEqual("ANSWER", case_cache.get(ta, "k", "Charts", "r.json"),
                             "reading the case threw the answer away (wal=%s)" % wal)


if __name__ == "__main__":
    unittest.main()
