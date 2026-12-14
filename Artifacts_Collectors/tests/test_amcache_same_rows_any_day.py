"""The same Amcache.hve gives the same rows whatever day it is parsed.

AmCache's normalised dates (`link_date_utc` and the others) leave out a value
too far in the future to be a real date - a randomised PE TimeDateStamp. That
bound used to be "now plus a year", read from the clock of the machine doing
the parse, so a stamp a year and a bit ahead was NULL one week and a date the
next: the same evidence gave different rows on different days. The bound is
now the evidence's own time plus a year, and never the clock: the earlier of
the entry key's LastWriteTime and the hive's own last-write time (a key cannot
be written after its hive), using whichever is usable when only one is. A time
from before AmCache existed (2012) is not usable.

A synthetic hive (regf_fixture.HiveBuilder, nothing collected; its base block
says it was last written 2024-09-01) is parsed twice with the parser module's
clock faked to two dates a year apart. The rows must be identical, and each
entry's date must be what its own evidence time allows:

  * a link date 13 months after its key was written is left out;
  * an ordinary link date before its key time is kept;
  * an entry whose key has no time (a zero FILETIME) is bounded by the hive's
    own last-write time, not by a fixed or clock-based ceiling;
  * a key time in 2600 (damaged, or timestomped) does not lift the bound: a
    randomised 2105 link date stays out;
  * a key time from 2005, before AmCache existed, falls back to the hive's
    time, so a 2024 link date is kept.

And a re-parse of an entry with no key time adds no row when only its
normalised date changes (empty one time, a date the next).

A DIRTY hive (primary at sequences 8/7, base block last written 2023-10-01,
an Amcache.hve.LOG1 beside it holding one valid HvLE entry with correct
Marvin32 hashes) is replayed before it is read. The replay brings in keys
written after the base block and leaves that block's time as it was, so
there a key's own time bounds its entry alone:

  * a replayed key written 2026-01-01 keeps its 2025-11-01 link date;
  * a replayed key at 2600 still leaves a 2105 link date out (every bound
    stops at 2038-01-19);
  * the same tree in a CLEAN hive with the same base-block time keeps the
    earlier-of-key-and-hive rule, and the 2025 date is left out.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_amcache_same_rows_any_day.py
"""
import collections
import contextlib
import io
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, CROW_EYE)
import regf_fixture as fx  # noqa: E402
from Artifacts_Collectors import amcacheparser as amc  # noqa: E402
from Artifacts_Collectors import registry_transaction_log as rtl  # noqa: E402

VOLATILE = {"parsed_at", "created_at", "inserted_at", "rowid"}
FILETIME_EPOCH = datetime(1601, 1, 1)

HIVE_WRITTEN = datetime(2024, 9, 1, 12, 0, 0)
KEY_WRITTEN = datetime(2024, 6, 1, 12, 0, 0)
# The two days the parse is run on. On the first, a clock-based bound is
# 2025-03-01; on the second, 2026-03-01.
DAYS = (datetime(2024, 3, 1, 9, 0, 0), datetime(2025, 3, 1, 9, 0, 0))


def filetime(when):
    return int((when - FILETIME_EPOCH) / timedelta(microseconds=1)) * 10


def text(value):
    return fx.V(value[0], fx.REG_SZ, (value[1] + "\x00").encode("utf-16-le"))


def entry(name, link_date, ts):
    return fx.K(name, ts=ts, values=[
        text(("Name", name + ".exe")),
        text(("LowerCaseLongPath", "c:\\tools\\%s.exe" % name)),
        text(("LinkDate", link_date)),
    ])


def with_hive_written(raw, when):
    """The hive's bytes with the base block's Last Written field set to `when`."""
    block = bytearray(raw[:fx.PRIMARY_BASE_BLOCK_LEN])
    struct.pack_into("<Q", block, 0x0C, filetime(when))
    struct.pack_into("<I", block, 508, 0)
    struct.pack_into("<I", block, 508, fx.base_block_checksum(block[:512]))
    return bytes(block) + raw[fx.PRIMARY_BASE_BLOCK_LEN:]


def build_hive(path):
    files = fx.K("InventoryApplicationFile", ts=filetime(KEY_WRITTEN), subkeys=[
        # 13 months after its key was written: not a date this entry can hold.
        entry("late", "07/01/2025 00:00:00", filetime(KEY_WRITTEN)),
        # Linked before the entry was written: a date.
        entry("early", "01/10/2024 08:00:00", filetime(KEY_WRITTEN)),
        # No key time at all: bounded by the hive's own last-write time
        # (2025-09-01), so mid-October 2025 is out.
        entry("untimed", "10/15/2025 00:00:00", 0),
        # A key "written" in 2600, after its own hive: the hive's time bounds it.
        entry("forged", "11/16/2105 00:00:00", filetime(datetime(2600, 1, 1))),
        # A key time from before AmCache existed: the hive's time bounds it.
        entry("prewin8", "05/01/2024 00:00:00", filetime(datetime(2005, 1, 1))),
    ])
    root = fx.K("{11517B7C-E79D-4e20-961B-75A811715ADD}", subkeys=[
        fx.K("Root", subkeys=[files])])
    raw = fx.HiveBuilder(minor=5).build_tree(root)
    with open(path, "wb") as handle:
        handle.write(with_hive_written(raw, HIVE_WRITTEN))


def faked_clock(day):
    """amcacheparser's `datetime`, with now() fixed at `day` (naive UTC)."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return day.replace(tzinfo=tz) if tz is not None else day

        @classmethod
        def utcnow(cls):
            return day
    return Clock


@contextlib.contextmanager
def parsed_on(day):
    """amcacheparser's clock fixed at `day` for the duration."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(amc, "datetime", faked_clock(day)))
        if hasattr(amc, "_PLAUSIBLE_UNTIL"):
            # The old clock-based bound was cached for the life of the process.
            stack.enter_context(mock.patch.object(amc, "_PLAUSIBLE_UNTIL", None))
        yield


def rows(db):
    out = collections.Counter()
    con = sqlite3.connect(db)
    try:
        for (table,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % table)]
            keep = [c for c in cols if c.lower() not in VOLATILE]
            for row in con.execute('SELECT %s FROM "%s"' % (
                    ", ".join('"%s"' % c for c in keep), table)):
                out[json.dumps([table] + [str(v) for v in row])] += 1
    finally:
        con.close()
    return out


def link_dates(db):
    con = sqlite3.connect(db)
    try:
        return dict(con.execute(
            "SELECT id, link_date_utc FROM InventoryApplicationFile").fetchall())
    finally:
        con.close()


class SameRowsAnyDay(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="amcache_any_day_")
        cls.hive = os.path.join(cls.work, "Amcache.hve")
        build_hive(cls.hive)
        cls.dbs = []
        for n, day in enumerate(DAYS):
            db = os.path.join(cls.work, "amcache-%d.db" % n)
            with parsed_on(day), contextlib.redirect_stdout(io.StringIO()):
                parser = amc.AmcacheParser(cls.hive, db, offline_mode=True)
                parser.parse()
            cls.dbs.append(db)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_the_parse_wrote_the_entries(self):
        self.assertEqual(sorted(link_dates(self.dbs[0])),
                         ["early", "forged", "late", "prewin8", "untimed"])

    def test_the_same_hive_gives_the_same_rows_on_any_day(self):
        first, second = rows(self.dbs[0]), rows(self.dbs[1])
        self.assertEqual(first, second,
                         "parsed on %s and on %s, the same hive gave different rows: "
                         "only on the first %s / only on the second %s"
                         % (DAYS[0].date(), DAYS[1].date(),
                            list((first - second).elements())[:3],
                            list((second - first).elements())[:3]))

    def test_each_date_is_bounded_by_its_own_evidence_time(self):
        for db, day in zip(self.dbs, DAYS):
            got = link_dates(db)
            self.assertIsNone(got["late"],
                              "parsed on %s: a link date 13 months after the entry "
                              "was written is not a date" % day.date())
            self.assertEqual(got["early"], "2024-01-10 08:00:00")
            self.assertIsNone(got["untimed"],
                              "parsed on %s: an entry with no key time is bounded by "
                              "the hive's own last-write time" % day.date())

    def test_a_key_time_after_its_hive_does_not_lift_the_bound(self):
        for db, day in zip(self.dbs, DAYS):
            self.assertIsNone(link_dates(db)["forged"],
                              "parsed on %s: a key time of 2600 let a randomised 2105 "
                              "link date through as a date" % day.date())

    def test_a_key_time_before_amcache_existed_falls_back_to_the_hive(self):
        for db, day in zip(self.dbs, DAYS):
            self.assertEqual(link_dates(db)["prewin8"], "2024-05-01 00:00:00",
                             "parsed on %s: a 2005 key time is not when an AmCache "
                             "entry was written; the hive's time bounds it" % day.date())

    def test_the_hive_time_is_the_base_block_last_written(self):
        from Artifacts_Collectors.crow_regf import Registry
        r = Registry.Registry(self.hive)
        try:
            self.assertEqual(amc._hive_written_time(r), HIVE_WRITTEN)
        finally:
            r.close()

    def test_a_direct_call_without_evidence_time_never_reads_the_clock(self):
        when = "12/20/2030 00:00:00"
        with parsed_on(DAYS[0]):
            first = amc._parse_amcache_date(when)
        with parsed_on(DAYS[1] + timedelta(days=3650)):
            second = amc._parse_amcache_date(when)
        self.assertEqual(first, second)


class ReparseOfAnUntimedEntry(unittest.TestCase):
    """An entry whose key gives no time is identified by its stored values.
    Its normalised date is Crow-Eye's reading of the raw one, so a reading
    that changes between parses (empty, then a date) is not a new entry."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="amcache_untimed_")
        hive = os.path.join(self.work, "Amcache.hve")
        build_hive(hive)
        self.db = os.path.join(self.work, "amcache.db")
        with contextlib.redirect_stdout(io.StringIO()):
            self.parser = amc.AmcacheParser(hive, self.db, offline_mode=True)

    def tearDown(self):
        try:
            self.parser._close_connection()
        finally:
            shutil.rmtree(self.work, ignore_errors=True)

    def test_a_changed_reading_adds_no_row(self):
        values = {"Name": "tool.exe", "LowerCaseLongPath": "c:\\tools\\tool.exe",
                  "LinkDate": "06/01/2025 00:00:00"}
        # First parse: the hive's time leaves the 2025 link date out.
        self.parser._hive_written = datetime(2024, 1, 1)
        self.parser._normalize_and_insert("InventoryApplicationFile", "untimed-1",
                                          dict(values), None)
        # Second parse: a later hive time lets the same raw date through.
        self.parser._hive_written = datetime(2025, 1, 1)
        self.parser._normalize_and_insert("InventoryApplicationFile", "untimed-1",
                                          dict(values), None)
        self.parser._close_connection()
        con = sqlite3.connect(self.db)
        try:
            got = con.execute("SELECT link_date, link_date_utc FROM InventoryApplicationFile "
                              "WHERE id = 'untimed-1'").fetchall()
        finally:
            con.close()
        self.assertEqual(got, [("06/01/2025 00:00:00", None)],
                         "a re-parse whose normalised date changed added a row: %s" % got)


# ---- a dirty hive and its transaction log --------------------------------

STALE_BASE_BLOCK = datetime(2023, 10, 1, 0, 0, 0)


def amcache_tree(entries):
    files = fx.K("InventoryApplicationFile", ts=filetime(datetime(2023, 9, 1)),
                 subkeys=entries)
    return fx.K("{11517B7C-E79D-4e20-961B-75A811715ADD}", subkeys=[
        fx.K("Root", subkeys=[files])])


def with_base_block(raw, seq1, seq2, written):
    """The hive's bytes with its sequences and Last Written field set."""
    block = bytearray(raw[:fx.PRIMARY_BASE_BLOCK_LEN])
    struct.pack_into("<II", block, 4, seq1, seq2)
    struct.pack_into("<Q", block, 0x0C, filetime(written))
    struct.pack_into("<I", block, 508, 0)
    struct.pack_into("<I", block, 508, fx.base_block_checksum(block[:512]))
    return bytes(block) + raw[fx.PRIMARY_BASE_BLOCK_LEN:]


def log_entry(sequence, hbins):
    """One HvLE entry carrying the whole hbins area as a single dirty page,
    padded to whole 512-byte sectors, both Marvin32 hashes correct."""
    body = struct.pack("<II", 0, len(hbins)) + hbins
    size = rtl._LOG_ENTRY_HEADER_LEN + len(body)
    if size % rtl.LOG_BASE_BLOCK_LEN:
        pad = rtl.LOG_BASE_BLOCK_LEN - size % rtl.LOG_BASE_BLOCK_LEN
        body += b"\x00" * pad
        size += pad
    entry_ = bytearray(size)
    entry_[0:4] = rtl.LOG_ENTRY_SIGNATURE
    struct.pack_into("<IIIII", entry_, 4, size, 0, sequence, len(hbins), 1)
    entry_[rtl._LOG_ENTRY_HEADER_LEN:] = body
    # hash1 covers the body; hash2 the first 32 bytes, hash1 included.
    struct.pack_into("<Q", entry_, 24, rtl.marvin32(bytes(entry_[rtl._LOG_ENTRY_HEADER_LEN:])))
    struct.pack_into("<Q", entry_, 32, rtl.marvin32(bytes(entry_[:32])))
    return bytes(entry_)


def write_dirty_hive(folder, before, after):
    """Amcache.hve holding `before` (sequences 8/7, base block last written
    STALE_BASE_BLOCK) and Amcache.hve.LOG1 whose one entry (sequence 8)
    replays it into `after`. The two trees must lay out alike."""
    old = fx.HiveBuilder(minor=5).build_tree(amcache_tree(before))
    new = fx.HiveBuilder(minor=5).build_tree(amcache_tree(after))
    if old[0x24:0x28] != new[0x24:0x28] or len(old) != len(new):
        raise AssertionError("the dirty hive's two trees must have the same layout")
    hive = os.path.join(folder, "Amcache.hve")
    with open(hive, "wb") as handle:
        handle.write(with_base_block(old, 8, 7, STALE_BASE_BLOCK))
    block = bytearray(rtl.LOG_BASE_BLOCK_LEN)
    block[0:4] = rtl.HIVE_SIGNATURE
    struct.pack_into("<II", block, 4, 8, 8)
    struct.pack_into("<I", block, rtl._OFF_CHECKSUM, rtl.base_block_checksum(bytes(block)))
    with open(hive + ".LOG1", "wb") as handle:
        handle.write(bytes(block) + log_entry(8, new[fx.PRIMARY_BASE_BLOCK_LEN:]))
    return hive


def write_clean_hive(folder, entries):
    """The same tree in a clean hive with the same stale base-block time."""
    raw = fx.HiveBuilder(minor=5).build_tree(amcache_tree(entries))
    hive = os.path.join(folder, "Amcache.hve")
    with open(hive, "wb") as handle:
        handle.write(with_base_block(raw, 8, 8, STALE_BASE_BLOCK))
    return hive


# Before the replay: older keys, other dates (same lengths, so the same layout).
BEFORE = [
    entry("fresh", "01/01/2023 00:00:00", filetime(datetime(2023, 9, 1))),
    entry("forged", "01/01/2023 00:00:00", filetime(datetime(2023, 9, 1))),
]
# After it: a key written 2026-01-01 with a 2025-11-01 link date, and a key
# timestomped to 2600 with a randomised 2105 one.
AFTER = [
    entry("fresh", "11/01/2025 00:00:00", filetime(datetime(2026, 1, 1))),
    entry("forged", "11/16/2105 00:00:00", filetime(datetime(2600, 1, 1))),
]


def parse_into(hive, db):
    with contextlib.redirect_stdout(io.StringIO()):
        parser = amc.AmcacheParser(hive, db, offline_mode=True)
        parser.parse()


def read_rows(db, sql):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


class ADirtyHiveIsBoundedByItsKeys(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="amcache_dirty_")
        dirty = os.path.join(cls.work, "dirty")
        clean = os.path.join(cls.work, "clean")
        os.makedirs(dirty)
        os.makedirs(clean)
        cls.dirty_db = os.path.join(cls.work, "dirty.db")
        cls.clean_db = os.path.join(cls.work, "clean.db")
        parse_into(write_dirty_hive(dirty, BEFORE, AFTER), cls.dirty_db)
        parse_into(write_clean_hive(clean, AFTER), cls.clean_db)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_the_hive_was_replayed(self):
        self.assertEqual([tuple(str(v) for v in row) for row in read_rows(
            self.dirty_db, "SELECT was_dirty, replayed FROM AmcacheHiveState")], [("1", "1")])
        got = dict(read_rows(self.dirty_db, "SELECT id, link_date FROM InventoryApplicationFile"))
        self.assertEqual(got, {"fresh": "11/01/2025 00:00:00", "forged": "11/16/2105 00:00:00"},
                         "the rows are not the replayed ones")

    def test_a_replayed_key_keeps_its_date(self):
        got = dict(read_rows(self.dirty_db,
                             "SELECT id, link_date_utc FROM InventoryApplicationFile"))
        self.assertEqual(got["fresh"], "2025-11-01 00:00:00",
                         "the stale base block (2023-10-01) capped a key written "
                         "2026-01-01 and emptied its 2025-11-01 link date")

    def test_a_replayed_key_in_2600_still_leaves_2105_out(self):
        got = dict(read_rows(self.dirty_db,
                             "SELECT id, link_date_utc FROM InventoryApplicationFile"))
        self.assertIsNone(got["forged"])

    def test_a_clean_hive_keeps_the_earlier_of_key_and_hive(self):
        got = dict(read_rows(self.clean_db,
                             "SELECT id, link_date_utc FROM InventoryApplicationFile"))
        self.assertEqual(got, {"fresh": None, "forged": None},
                         "a clean hive last written 2023-10-01 bounds its entries at "
                         "2024-10-01")


if __name__ == "__main__":
    unittest.main()
