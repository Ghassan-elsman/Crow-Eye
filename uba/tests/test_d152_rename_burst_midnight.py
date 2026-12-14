"""D152 round 3, item 7: a rename burst that runs across midnight UTC is one burst.

Round D152 (2acaad1) split the renames of one folder and account into stretches of activity with
`files._rename_windows`. Its docstring says it uses "the same stretch of activity rule as the
other bursts" - the create / delete / modify bursts of `aggregation.BurstAggregator`, which split
only where the records pause longer than `aggregation.GAP_SECONDS` (5 minutes). The code also
splits where the UTC date changes. So 150 files renamed in one go from 23:59 to 00:01 UTC come
out as two cards (60 files, then 90 files), and the
burst's real size and span are never stated; in a zone east of UTC the split falls in the middle
of the afternoon.

Expected: the same rule as the other bursts - a pause longer than the gap splits, a change of
date does not. A burst across midnight is one card holding every file, and its "within ..." is
its whole span.

Controls (pass today): a pause longer than the gap still splits; the create bursts already keep
a midnight run together.

Locked by correlation_engine/tests/D152-LOCK3.sha256 (test author). Fails on rel-0152-fix 02f7a64.
"""
import os
import re
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

from uba.engine import aggregation
from uba.engine.behavior_engine import BehaviorEngine
from uba.engine.extractors import files

_FMT = "%Y-%m-%d %H:%M:%S"
_START = datetime(2026, 2, 14, 23, 59, 0)          # 150 renames, one a second, to 00:01:29
_WITHIN = re.compile(r"within (?:about )?([\d,]+(?:\.\d+)?) (second|minute|hour|day|week)s?\b")
_UNIT = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400}


def _chain(ts):
    return SimpleNamespace(ts_start=ts.strftime(_FMT), ts_end=ts.strftime(_FMT))


def test_rename_windows_keeps_a_run_across_midnight_together():
    items = [(_chain(_START + timedelta(seconds=i)), ("", "", "")) for i in range(150)]
    windows = files._rename_windows(items)
    assert len(windows) == 1, (
        "150 renames one second apart, 23:59:00 to 00:01:29 UTC, came out as %d windows of %s"
        % (len(windows), [len(w) for w in windows]))


def test_control_rename_windows_still_splits_on_a_pause_longer_than_the_gap():
    gap = aggregation.GAP_SECONDS + 60
    items = [(_chain(_START + timedelta(seconds=i)), ("", "", "")) for i in range(10)]
    items += [(_chain(_START + timedelta(seconds=9 + gap + i)), ("", "", "")) for i in range(10)]
    assert [len(w) for w in files._rename_windows(items)] == [10, 10]


def _rows(start, n, frn0):
    rows = []
    for i in range(n):
        ts = (start + timedelta(seconds=i)).strftime(_FMT)
        for name, reason in (("old_%d.dat" % (frn0 + i), "RENAME_OLD_NAME"),
                             ("new_%d.dat" % (frn0 + i), "RENAME_NEW_NAME | CLOSE")):
            rows.append(["C", name, 0, 2, str(frn0 + i), "777", ts, reason, "", "", "", 0, ""])
    return rows


def _events(artifacts_dir, rows):
    con = sqlite3.connect(os.path.join(str(artifacts_dir), "USN_journal.db"))
    for k, r in enumerate(rows):
        r[2] = 300000 + k
        con.execute("INSERT INTO journal_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", r)
    con.commit()
    con.close()
    eng = BehaviorEngine(str(artifacts_dir))
    eng.run()
    return eng.store.query_events(filters={}, page_size=2000)["events"]


def test_a_rename_burst_across_midnight_is_one_card_stating_its_whole_span(artifacts_dir):
    events = _events(artifacts_dir, _rows(_START, 150, 40000))
    bursts = [e for e in events if e["activity"] == "file_renamed"
              and (e.get("aggregate_count") or 0) > 20]
    assert len(bursts) == 1, (
        "one stretch of 150 renames across midnight UTC became %d cards: %s"
        % (len(bursts), [(e["ts_start"], e.get("ts_end"), e["aggregate_count"])
                         for e in bursts]))
    card = bursts[0]
    assert card["aggregate_count"] == 150, card["description"]
    assert card["ts_start"][:19] == _START.strftime(_FMT)
    assert (card.get("ts_end") or "")[:19] == (_START + timedelta(seconds=149)).strftime(_FMT)
    m = _WITHIN.search(card["description"])
    assert m, card["description"]
    stated = float(m.group(1).replace(",", "")) * _UNIT[m.group(2)]
    assert abs(stated - 149) <= _UNIT[m.group(2)], card["description"]


def test_control_create_bursts_already_keep_a_midnight_run_together(artifacts_dir):
    rows = []
    for i in range(150):
        ts = (_START + timedelta(seconds=i)).strftime(_FMT)
        rows.append(["C", "made_%d.dat" % i, 0, 2, str(50000 + i), "777", ts,
                     "FILE_CREATE | CLOSE", "", "", "", 0, ""])
    events = _events(artifacts_dir, rows)
    made = [e for e in events if e["activity"] == "file_created"
            and (e.get("aggregate_count") or 0) > 20]
    assert len(made) == 1 and made[0]["aggregate_count"] == 150, [
        (e["ts_start"], e.get("ts_end"), e.get("aggregate_count")) for e in made]
