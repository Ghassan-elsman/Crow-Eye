"""D152 round 3, item 5 (reviewer M2): the cache key sees every committed write, in both journal
modes, before and after a checkpoint; a read never moves it.

`utils/case_cache.db_signature` (round D152, 2acaad1) is [size, header counters, a digest of every
table's max(rowid), WAL state]. In rollback mode every commit moves the header's change counter.
In WAL mode it does not: a commit only appends frames to the -wal. While the frames sit in the
-wal the WAL state sees them; once they are checkpointed (the last connection closes, or a
checkpoint runs) the -wal is gone or empty, and an UPDATE, a DELETE, or a DELETE followed by a
re-INSERT of the same id leaves size, page count, schema cookie and every max(rowid) as they
were. The key reports "unchanged", and every cache built on it serves the old answer:

* the answers kept beside the case (utils/case_cache.get/put: the timeline's opening questions,
  the MFT/USN overview),
* the session cache of the dashboards (visualizations/async_bridge.db_state -> cached_result),
* the Timeline's day map (timeline/day_index._sig -> ready()).

Real exposure: MFT_Claw keeps its database in WAL mode and UPDATEs mft_records and mft_file_names
on a re-parse (file names, sizes, sequence numbers), so a re-parsed MFT shows the old dashboard.

Expected, through all three entry points:

* every committed INSERT, UPDATE, DELETE, and DELETE + re-INSERT of the same id changes the key -
  in rollback mode, and in WAL mode both while the write still sits in the -wal (another
  connection holds the database open) and after it has been checkpointed;
* a read never changes it: a read-write open with a SELECT, a read-only open, a loader re-setting
  WAL mode on a database already in WAL mode, a read while a write sits in the -wal.

A checkpoint by itself (moving frames already counted into the file) may change the key or not;
it is not tested. Neither is a write that rewrites a row with the value it already holds.

Locked by correlation_engine/tests/D152-LOCK3.sha256 (test author). Fails on rel-0152-fix 02f7a64:
WAL mode, after a checkpoint, for UPDATE, DELETE and DELETE + re-INSERT, at every entry point.
"""
import importlib.util
import os
import sqlite3
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from utils import case_cache  # noqa: E402
from timeline import day_index  # noqa: E402

COLS = ["a_time"]


def _async_bridge():
    spec = importlib.util.spec_from_file_location(
        "d152_async_bridge_r3", os.path.join(ROOT, "visualizations", "async_bridge.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bridge():
    return _async_bridge()


# ------------------------------------------------------------------ the case
def _case(tmp_path, wal):
    ta = tmp_path / "Target_Artifacts"
    ta.mkdir()
    db = str(ta / "mft_claw_analysis.db")
    conn = sqlite3.connect(db)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT, a_time TEXT)")
    conn.executemany("INSERT INTO t (name, a_time) VALUES (?, ?)",
                     [("file_%03d.dat" % i, "2026-10-%02d 10:00:00" % (1 + i % 9))
                      for i in range(200)])
    conn.commit()
    conn.close()
    return str(ta), db


def _write(db, sql, args=()):
    conn = sqlite3.connect(db)
    try:
        if isinstance(sql, (list, tuple)):
            for one, a in sql:
                conn.execute(one, a)
                conn.commit()
        else:
            conn.execute(sql, args)
            conn.commit()
    finally:
        conn.close()


WRITES = {
    "insert": ("INSERT INTO t (name, a_time) VALUES ('late.dat', '2026-10-30 10:00:00')", ()),
    # Same length: the row keeps its size and its page; only its bytes change (a re-parse that
    # corrects a time or a name).
    "update": ("UPDATE t SET a_time = '2026-10-31 11:11:11' WHERE id = 50", ()),
    "update_name": ("UPDATE t SET name = 'file_XYZ.dat' WHERE id = 7", ()),
    "delete": ("DELETE FROM t WHERE id = 120", ()),
    # The newest row deleted and written again under the same id: max(rowid) is as it was.
    "delete_then_reinsert": ([("DELETE FROM t WHERE id = 200", ()),
                              ("INSERT INTO t (id, name, a_time) VALUES "
                               "(200, 'other_00.dat', '2026-10-29 09:00:00')", ())], ()),
}


class _Keys:
    """The three entry points' view of one case: (db_signature, db_state, day map ready, the
    stored answer)."""

    def __init__(self, bridge, ta, db):
        self.bridge, self.ta, self.db = bridge, ta, db
        assert day_index.build(ta, db, "t", COLS), "the day map was not built"
        sig = case_cache.signature(ta)
        case_cache.put(ta, "q", {"answer": 1}, "Cache", "d152_r3.json", sig=sig)
        self.before = (case_cache.db_signature(db), bridge.db_state([db]))
        assert self.fresh_everywhere(), "a stored answer is not served right after it was stored"

    def fresh_everywhere(self):
        return (case_cache.db_signature(self.db) == self.before[0]
                and self.bridge.db_state([self.db]) == self.before[1]
                and day_index.ready(self.ta, self.db, "t", COLS)
                and case_cache.get(self.ta, "q", "Cache", "d152_r3.json") is not None)

    def stale_everywhere(self):
        """{entry point: still serving the old answer?}"""
        return {
            "case_cache.db_signature": case_cache.db_signature(self.db) == self.before[0],
            "async_bridge.db_state": self.bridge.db_state([self.db]) == self.before[1],
            "day_index.ready (_sig)": day_index.ready(self.ta, self.db, "t", COLS),
            "case_cache.get": case_cache.get(self.ta, "q", "Cache", "d152_r3.json") is not None,
        }


@pytest.fixture(autouse=True)
def _forget_memory_copies():
    case_cache._MEM.clear()
    yield
    case_cache._MEM.clear()


# ------------------------------------------------------------------- writes
@pytest.mark.parametrize("kind", sorted(WRITES))
def test_rollback_mode_every_committed_write_changes_the_key(tmp_path, bridge, kind):
    ta, db = _case(tmp_path, wal=False)
    keys = _Keys(bridge, ta, db)
    sql, args = WRITES[kind]
    _write(db, sql, args)
    served = {k: v for k, v in keys.stale_everywhere().items() if v}
    assert not served, "rollback mode, %s: the old answer is still served by %s" % (kind, served)


@pytest.mark.parametrize("kind", sorted(WRITES))
def test_wal_mode_a_write_still_in_the_wal_changes_the_key(tmp_path, bridge, kind):
    ta, db = _case(tmp_path, wal=True)
    holder = sqlite3.connect(db)           # another reader: the writer's close cannot checkpoint
    try:
        holder.execute("SELECT count(*) FROM t").fetchone()
        keys = _Keys(bridge, ta, db)
        sql, args = WRITES[kind]
        _write(db, sql, args)
        assert os.path.getsize(db + "-wal") > 0, "the write was meant to sit in the -wal"
        served = {k: v for k, v in keys.stale_everywhere().items() if v}
        assert not served, "WAL mode, %s still in the -wal: old answer served by %s" % (
            kind, served)
    finally:
        holder.close()


@pytest.mark.parametrize("kind", sorted(WRITES))
@pytest.mark.parametrize("checkpoint", ["last close", "wal_checkpoint(TRUNCATE)"])
def test_wal_mode_a_checkpointed_write_changes_the_key(tmp_path, bridge, kind, checkpoint):
    ta, db = _case(tmp_path, wal=True)
    keys = _Keys(bridge, ta, db)
    size = os.path.getsize(db)
    sql, args = WRITES[kind]
    if checkpoint == "last close":
        _write(db, sql, args)              # the last connection closes: checkpointed, -wal gone
    else:
        conn = sqlite3.connect(db)
        try:
            for one, a in (sql if isinstance(sql, (list, tuple)) else [(sql, args)]):
                conn.execute(one, a)
                conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            conn.close()
    assert not os.path.exists(db + "-wal") or os.path.getsize(db + "-wal") == 0, \
        "the write was meant to be checkpointed"
    if kind != "insert":
        assert os.path.getsize(db) == size, "the write was meant to fit in the existing pages"
    served = {k: v for k, v in keys.stale_everywhere().items() if v}
    assert not served, (
        "WAL mode, %s checkpointed (%s): the old answer is still served by %s - the key sees "
        "size, header counters, max(rowid) and the -wal, and none of them moved"
        % (kind, checkpoint, sorted(served)))


# -------------------------------------------------------------------- reads
def _read_rw(db):
    conn = sqlite3.connect(db)
    try:
        conn.execute("SELECT count(*), max(a_time) FROM t").fetchone()
    finally:
        conn.close()


def _read_ro(db):
    from urllib.request import pathname2url
    conn = sqlite3.connect("file:" + pathname2url(os.path.abspath(db)) + "?mode=ro", uri=True)
    try:
        conn.execute("SELECT * FROM t WHERE id = 3").fetchall()
    finally:
        conn.close()


def _reset_wal(db):
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode=WAL").fetchone()
        conn.execute("SELECT count(*) FROM t").fetchone()
    finally:
        conn.close()


READS = {"read-write open + SELECT": _read_rw, "read-only open": _read_ro,
         "a loader re-setting WAL mode": _reset_wal}


@pytest.mark.parametrize("wal", [False, True], ids=["rollback", "wal"])
@pytest.mark.parametrize("read", sorted(READS))
def test_a_read_never_changes_the_key(tmp_path, bridge, wal, read):
    if read == "a loader re-setting WAL mode" and not wal:
        pytest.skip("switching a rollback database to WAL is a write, not a read")
    ta, db = _case(tmp_path, wal=wal)
    keys = _Keys(bridge, ta, db)
    for _ in range(2):
        READS[read](db)
    assert keys.fresh_everywhere(), "a read (%s, %s) threw the stored answer away: %s" % (
        read, "WAL" if wal else "rollback", keys.stale_everywhere())


def test_a_read_while_a_write_sits_in_the_wal_does_not_change_the_key(tmp_path, bridge):
    ta, db = _case(tmp_path, wal=True)
    holder = sqlite3.connect(db)
    try:
        holder.execute("SELECT 1").fetchone()
        _write(db, *WRITES["update"])
        keys = _Keys(bridge, ta, db)       # the answer computed after the write
        _read_rw(db)
        _read_ro(db)
        assert keys.fresh_everywhere(), keys.stale_everywhere()
    finally:
        holder.close()
