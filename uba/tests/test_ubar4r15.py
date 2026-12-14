"""Round UBA-R4, revision 15 (2026-12-03): Sentinel's reviewer found that
named_zone.NamedZone.day_bounds starts a day an hour early when the zone's
clock change falls at local midnight. Written by the round's test author,
failing first against 791e9e3, before any fix; locked by UBAR4-LOCK.sha256
beside it; the terms are UBAR4-TEST-CONTRACT.md ("Revision 15").

  R15-1  a day whose local midnight does not exist (the clock jumps from
         00:00 to 01:00) starts at the first instant that exists locally:
         America/Havana on 2026-03-08 (UTC-5 to UTC-4) and America/Santiago
         on 2026-09-06 (UTC-4 to UTC-3); it ends where the next day starts
  guard  Europe/London's 23- and 25-hour days (its change at 01:00 UTC) keep
         their bounds
"""

from datetime import datetime

import pytest


def _zone(name):
    from uba.engine.named_zone import NamedZone
    z = NamedZone(name)
    assert z.tz is not None, "the IANA zone %s is read (zoneinfo with its data)" % name
    return z


def _utc(ts):
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")


MIDNIGHT_GAPS = [
    # zone, day, its first local instant in UTC, the next day's first instant in UTC (23 hours later)
    ("America/Havana", "2026-03-08", "2026-03-08 05:00:00", "2026-03-09 04:00:00"),
    ("America/Santiago", "2026-09-06", "2026-09-06 04:00:00", "2026-09-07 03:00:00"),
]


@pytest.mark.parametrize("name,day,start,end", MIDNIGHT_GAPS, ids=["havana", "santiago"])
def test_r15_1_a_day_whose_midnight_does_not_exist_starts_at_its_first_local_instant(name, day, start, end):
    got = _zone(name).day_bounds(day)
    assert (got[0], got[1]) == (_utc(start), _utc(end)), (name, day, [str(g) for g in got])


@pytest.mark.parametrize("name,day,start,end", MIDNIGHT_GAPS, ids=["havana", "santiago"])
def test_r15_1_the_day_before_ends_where_that_day_starts(name, day, start, end):
    from datetime import timedelta
    before = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    z = _zone(name)
    assert z.day_bounds(before)[1] == z.day_bounds(day)[0] == _utc(start), (
        name, [str(b) for b in z.day_bounds(before)], [str(b) for b in z.day_bounds(day)])


LONDON = [("2026-03-29", "2026-03-29 00:00:00", "2026-03-29 23:00:00"),     # 23 hours: BST from 01:00 UTC
          ("2026-10-25", "2026-10-24 23:00:00", "2026-10-26 00:00:00"),     # 25 hours: GMT from 01:00 UTC
          ("2026-06-15", "2026-06-14 23:00:00", "2026-06-15 23:00:00")]


@pytest.mark.parametrize("day,start,end", LONDON, ids=["spring", "autumn", "summer"])
def test_r15_guard_london_s_days_keep_their_bounds(day, start, end):
    got = _zone("Europe/London").day_bounds(day)
    assert (got[0], got[1]) == (_utc(start), _utc(end)), (day, [str(g) for g in got])
