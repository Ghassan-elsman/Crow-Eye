"""D152 item 4 (the Timeline's half): a day map is never read after a write, whatever the size.

0.15.2 (8c334d8) keyed timeline/day_index.py's `_sig` and utils/case_cache.py's `signature` on
the database's size alone, so a read no longer throws the map away. But a re-parse that adds a
row to a page with room left changes no size, and the Timeline then serves the old day map: the
new row is missing from its day. Expected: every committed write makes the map not ready; a read
does not. Locked by correlation_engine/tests/D152-LOCK.sha256 (test author).
"""
import os
import sqlite3
import tempfile
import unittest

from timeline import day_index

COLS = ["a_time", "b_time"]


def _case(wal):
    ta = os.path.join(tempfile.mkdtemp(prefix="d152_"), "Target_Artifacts")
    os.makedirs(ta)
    db = os.path.join(ta, "big.db")
    conn = sqlite3.connect(db)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (name TEXT, a_time TEXT, b_time TEXT)")
    conn.executemany("INSERT INTO t VALUES (?, ?, ?)",
                     [("f%d" % i, "2026-10-%02d 10:00:00" % (1 + i % 9), None) for i in range(200)])
    conn.commit()
    if wal:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return ta, db


class TheDayMapAfterAWrite(unittest.TestCase):

    def test_a_same_size_write_makes_the_map_stale(self):
        for wal in (False, True):
            ta, db = _case(wal)
            self.assertTrue(day_index.build(ta, db, "t", COLS))
            self.assertTrue(day_index.ready(ta, db, "t", COLS))
            size = os.path.getsize(db)
            conn = sqlite3.connect(db)
            conn.execute("INSERT INTO t VALUES ('late', '2026-10-30 10:00:00', NULL)")
            conn.commit()
            if wal:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()
            self.assertEqual(size, os.path.getsize(db), "the write was meant to fit in a page")
            self.assertFalse(day_index.ready(ta, db, "t", COLS),
                             "the old day map is still served after a same-size re-parse "
                             "(wal=%s)" % wal)

    def test_reading_keeps_the_map(self):
        for wal in (False, True):
            ta, db = _case(wal)
            self.assertTrue(day_index.build(ta, db, "t", COLS))
            conn = sqlite3.connect(db)
            if wal:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("SELECT COUNT(*) FROM t").fetchone()
            conn.close()
            self.assertTrue(day_index.ready(ta, db, "t", COLS), "wal=%s" % wal)


if __name__ == "__main__":
    unittest.main()
