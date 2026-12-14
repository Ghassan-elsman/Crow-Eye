"""The reader's own zone, by name (round UBA-R4, revision 5, ruling 13).

Kept out of workday.py: Crow-Eye Sentinel generates its copy of workday
from the standard-library modules it lists, and zoneinfo is not one of them.
"""

from datetime import datetime, timedelta, timezone


class NamedZone:
    """The reader's own zone with each date's own offset: an IANA zone name
    (the page's Intl.DateTimeFormat().resolvedOptions().timeZone) read
    through zoneinfo, else this computer's local zone. The same face as
    workday.Zone: offset_at, local, to_utc, day_bounds, words."""

    kind = "mine"
    known = True
    fallback = False

    def __init__(self, name=None):
        self.name = str(name or "")
        self.tz = None
        if self.name:
            try:
                from zoneinfo import ZoneInfo
                self.tz = ZoneInfo(self.name)
            except Exception:
                self.tz = None

    def offset_at(self, utc: datetime) -> float:
        try:
            aware = utc.replace(tzinfo=timezone.utc)
            off = aware.astimezone(self.tz).utcoffset() if self.tz is not None else aware.astimezone().utcoffset()
            return off.total_seconds() / 60.0 if off is not None else 0.0
        except (OverflowError, OSError, ValueError):
            return 0.0

    def local(self, utc: datetime) -> datetime:
        return utc + timedelta(minutes=self.offset_at(utc))

    def to_utc(self, local: datetime) -> datetime:
        """The UTC instant of a local time. A local time inside a
        spring-forward gap (it never shows on the clock) maps to the first
        instant after the gap, the clock change itself (round UBA-R4,
        revision 15, R15-1: a day whose midnight does not exist starts at
        its first local instant)."""
        guess = local - timedelta(minutes=self.offset_at(local))
        got = local - timedelta(minutes=self.offset_at(guess))
        if self.local(got) == local:
            return got
        # in a gap: under the offset before the change the instant falls
        # after it, under the offset after the change before it; the change
        # lies between the two
        offsets = sorted({self.offset_at(local - timedelta(days=1)), self.offset_at(local + timedelta(days=1))})
        if len(offsets) < 2:
            return got
        lo = local - timedelta(minutes=offsets[1])     # the later offset: before the change
        hi = local - timedelta(minutes=offsets[0])     # the earlier offset: after the change
        before = self.offset_at(lo)
        if before == self.offset_at(hi):
            return got
        while (hi - lo).total_seconds() > 1:
            mid = lo + timedelta(seconds=int((hi - lo).total_seconds()) // 2)
            if self.offset_at(mid) == before:
                lo = mid
            else:
                hi = mid
        return hi

    def day_bounds(self, day: str):
        start = datetime.strptime(day, "%Y-%m-%d")
        return self.to_utc(start), self.to_utc(start + timedelta(days=1))

    def words(self, at: datetime) -> str:
        m = int(round(self.offset_at(at)))
        return "your time, UTC{}{:02d}:{:02d}".format("-" if m < 0 else "+", abs(m) // 60, abs(m) % 60)
