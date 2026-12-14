"""D152 item 2(a): a burst card states its own window, in sensible units.

The 0.15.2 Workday on a real case read "<account>: 7931 files were renamed in an application data
area within 6257.4 hours - unusually large number of files at once" (rel-0152 report, screenshot
06_uba_workday.png). Two faults:

* `files._rename_burst_event` groups every rename chain of one folder area and account, whatever
  their times, so renames 260 days apart are one "burst" that claims to be "at once";
* `description.humanize_duration` prints anything past an hour in hours, so 260 days reads
  "6257.4 hours".

Expected: renames far apart in time are separate cards (each burst is one stretch of activity),
every burst card's "within ..." is that card's own span (ts_start..ts_end), and a long span reads
in days (a span over two days is never stated in hours).

Locked by correlation_engine/tests/D152-LOCK.sha256 (test author). Round UA (origin/ua) touches files.py only to add a
`drive` detail; nothing here depends on lanes, actors or counts.
"""
import os
import re
import sqlite3
from datetime import datetime

from uba.engine import description
from uba.engine.behavior_engine import BehaviorEngine

_UNIT = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400}
_WITHIN = re.compile(r"within (?:about )?([\d,]+(?:\.\d+)?) (second|minute|hour|day|week)s?\b")


def _seconds(phrase):
    m = _WITHIN.search(phrase)
    assert m, "no 'within N unit' in %r" % phrase
    return float(m.group(1).replace(",", "")) * _UNIT[m.group(2)], m.group(2)


def _ts(text):
    return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")


def test_a_long_span_reads_in_days_not_thousands_of_hours():
    phrase = description.span_phrase("2025-06-01 10:00:00", "2026-02-15 13:36:00")
    secs, unit = _seconds(phrase)
    assert unit in ("day", "week"), phrase
    assert abs(secs - (_ts("2026-02-15 13:36:00") - _ts("2025-06-01 10:00:00")).total_seconds()) \
        <= _UNIT[unit], phrase


def test_short_spans_keep_their_units():
    assert _seconds(description.span_phrase("2026-02-15 13:36:00", "2026-02-15 13:36:40"))[1] \
        == "second"
    assert _seconds(description.span_phrase("2026-02-15 13:36:00", "2026-02-15 13:40:00"))[1] \
        == "minute"
    assert _seconds(description.span_phrase("2026-02-15 01:00:00", "2026-02-15 13:42:00"))[1] \
        == "hour"


def _rename_rows(start_day, n, frn0):
    rows = []
    for i in range(n):
        ts = "%s 13:%02d:%02d" % (start_day, 36 + i // 60, i % 60)
        for name, reason in (("old_%d.dat" % (frn0 + i), "RENAME_OLD_NAME"),
                             ("new_%d.dat" % (frn0 + i), "RENAME_NEW_NAME | CLOSE")):
            rows.append(("C", name, 0, 2, str(frn0 + i), "777", ts, reason, "", "", "", 0, ""))
    return rows


def test_renames_months_apart_are_separate_bursts_each_stating_its_own_span(artifacts_dir):
    con = sqlite3.connect(os.path.join(str(artifacts_dir), "USN_journal.db"))
    rows = _rename_rows("2025-06-01", 150, 10000) + _rename_rows("2026-02-15", 150, 20000)
    for k, r in enumerate(rows):
        r = list(r)
        r[2] = 100000 + k
        con.execute("INSERT INTO journal_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", r)
    con.commit()
    con.close()

    eng = BehaviorEngine(str(artifacts_dir))
    eng.run()
    events = eng.store.query_events(filters={}, page_size=2000)["events"]
    bursts = [e for e in events if e["activity"] == "file_renamed"
              and (e.get("aggregate_count") or 0) >= 100]
    assert bursts, "no rename burst came out of 300 renames"

    for e in bursts:
        start, end = _ts(e["ts_start"]), _ts(e.get("ts_end") or e["ts_start"])
        span = (end - start).total_seconds()
        assert span < 86400, (
            "one rename card spans %s .. %s: renames 260 days apart were folded into one "
            "'at once' burst: %s" % (e["ts_start"], e.get("ts_end"), e["description"]))
        if "within" in e["description"]:
            stated, unit = _seconds(e["description"])
            assert abs(stated - span) <= _UNIT[unit], (e["description"], span)
    # Both stretches are still told: 150 + 150 files.
    assert sum(e["aggregate_count"] for e in bursts) == 300
