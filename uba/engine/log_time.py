"""An event log an old Crow-Eye build wrote in local time (round UBA-R4, R4-8).

Today's parsers write true UTC: the live parser converts pywin32's local
TimeGenerated (Artifacts_Collectors/WinLog_Claw.py _event_time_utc) and the
offline parser reads each record's own SystemTime. A live parse by a build
before that fix labelled local time UTC. Its Log_Claw.db has no RecordNumber
column (today's tables carry it, and prepare_event_tables adds it to an older
table, leaving the older rows NULL).

The marker alone is not enough: an old OFFLINE parse has no RecordNumber
either and is UTC. So a log is read as local time only with the marker (no
RecordNumber column, or rows with it NULL) AND a skew at the case's zone:

  - several Security 4688 process creations sit at the zone's offset from
    Prefetch's run times of the same programs, and none at 0; or
  - the last event-log record lies after the collection moment (the latest
    Prefetch run or SRUM record, UTC) by about the zone's offset.

Then every legacy row's EventTimestampUTC is read converted to UTC with the
case's zone, in ONE reading place: the logs connections of the run's DbPool
(DbPool.set_log_time), so every query of the event log - the extractors, the
sessions, the context and the coverage - reads the converted time.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

LOG_TABLES = ("SecurityLogs", "SystemLogs", "ApplicationLogs")
PAIR_TOLERANCE_S = 120          # a 4688 and a Prefetch run of one program, this close
PAIRS_NEEDED = 3                # several pairs, all at the zone's offset
COLLECTION_SLACK_S = 10 * 60    # the last record against the collection moment


def _dt(ts) -> Optional[datetime]:
    try:
        return datetime.strptime(str(ts or "").strip().replace("T", " ")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _legacy(conn, table):
    """'all' when the table has no RecordNumber, 'some' when rows of it are
    NULL beside numbered rows, '' when every row is numbered (today's) or
    the table holds no row."""
    cols = [r[1] for r in conn.execute('PRAGMA main.table_info("{}")'.format(table))]
    if not cols:
        return ""
    if conn.execute('SELECT 1 FROM main."{}" LIMIT 1'.format(table)).fetchone() is None:
        return ""
    if "RecordNumber" not in cols:
        return "all"
    nulls = conn.execute('SELECT COUNT(*) FROM main."{}" WHERE RecordNumber IS NULL'.format(table)).fetchone()[0]
    if not nulls:
        return ""
    numbered = conn.execute('SELECT COUNT(*) FROM main."{}" WHERE RecordNumber IS NOT NULL'.format(table)).fetchone()[0]
    return "some" if numbered else "all"


def _prefetch_runs(pool):
    """{program file name (lower): [run times]} and the latest run."""
    runs, latest = {}, None
    try:
        if not pool.has_table("prefetch", "prefetch_data"):
            return runs, latest
        conn = pool.get("prefetch")
        for exe, last, times in conn.execute("SELECT executable_name, last_executed, run_times FROM prefetch_data"):
            name = str(exe or "").strip().lower()
            got = []
            try:
                vals = json.loads(times) if times else []
            except ValueError:
                vals = [v for v in str(times or "").replace(";", ",").split(",")]
            for v in (vals if isinstance(vals, list) else []) + [last]:
                t = _dt(v)
                if t is not None:
                    got.append(t)
            if name and got:
                runs.setdefault(name, []).extend(got)
            for t in got:
                latest = t if latest is None or t > latest else latest
    except Exception as e:
        logger.debug("UBA: Prefetch runs not read for the event-log time check (%s)", type(e).__name__)
    return runs, latest


def _srum_latest(pool):
    try:
        if not pool.has_table("srum", "srum_application_usage"):
            return None
        row = pool.get("srum").execute("SELECT MAX(timestamp) FROM srum_application_usage").fetchone()
        return _dt(row[0]) if row else None
    except Exception:
        return None


def _process_pairs(conn, runs):
    """[(a 4688's time, the Prefetch run times of its program)] for every
    4688 whose program Prefetch knows."""
    from uba.utils import log_parser
    out = []
    try:
        rows = conn.execute("SELECT EventTimestampUTC, Keywords, EventDescription FROM main.SecurityLogs "
                            "WHERE EventID = 4688 LIMIT 5000").fetchall()
    except Exception:
        return out
    for ts, kw, desc in rows:
        t = _dt(ts)
        if t is None:
            continue
        try:
            info = log_parser.parse_payload(4688, kw, desc) or {}
        except Exception:
            info = {}
        path = str(info.get("new_process_name") or info.get("process_name") or info.get("new_process") or "")
        name = path.replace("/", "\\").rsplit("\\", 1)[-1].strip().lower()
        if not name or name not in runs:
            continue
        out.append((t, runs[name]))
    return out


def detect(pool, zone_dict) -> Optional[dict]:
    """{"zone": workday.Zone, "partial": bool, "offset_minutes", "name"} when
    the case's event log is an old build's local time, else None.
    `zone_dict` is the case's time zone, or a function giving it, read only
    once the log carries the old build's marker."""
    if pool is None or not pool.path("logs"):
        return None
    conn = pool.get("logs")
    if conn is None:
        return None
    try:
        legacy = {t: _legacy(conn, t) for t in LOG_TABLES}
    except Exception:
        return None
    if not any(legacy.values()):
        return None
    if callable(zone_dict):
        zone_dict = zone_dict()
    if not isinstance(zone_dict, dict) or not zone_dict.get("known"):
        return None
    from uba.engine import workday
    zone = workday.Zone(dict(zone_dict, kind="machine"))
    last = None
    for table, kind in legacy.items():
        if not kind:
            continue
        where = " WHERE RecordNumber IS NULL" if kind == "some" else ""
        try:
            row = conn.execute('SELECT MAX(EventTimestampUTC) FROM main."{}"{}'.format(table, where)).fetchone()
        except Exception:
            continue
        t = _dt(row[0]) if row else None
        if t is not None and (last is None or t > last):
            last = t
    if last is None:
        return None
    offset = zone.offset_at(last)
    if not offset:
        return None
    runs, latest_run = _prefetch_runs(pool)
    found = False
    pairs = []
    # the 4688s against Prefetch's runs of the same programs; any pair at
    # offset 0 vetoes the conversion (round UBA-R4, revision 5, ruling 1)
    if legacy.get("SecurityLogs"):
        pairs = _process_pairs(conn, runs)
        # per 4688: a Prefetch run of its program at its own time (offset
        # 0), or at the zone's offset before it
        at_zero = [1 for t, rs in pairs if any(abs((t - r).total_seconds()) <= PAIR_TOLERANCE_S for r in rs)]
        at_offset = [1 for t, rs in pairs
                     if any(abs((t - r).total_seconds() - offset * 60) <= PAIR_TOLERANCE_S for r in rs)]
        if at_zero:
            return None
        if len(at_offset) >= PAIRS_NEEDED:
            found = True
    # the last record after the collection moment by about the offset: only
    # for a log with no 4688 and Prefetch pairs at all
    if not found and not pairs and offset > 0:
        candidates = [t for t in (latest_run, _srum_latest(pool)) if t is not None]
        if candidates:
            collected = max(candidates)
            delta = (last - collected).total_seconds()
            if COLLECTION_SLACK_S < delta <= offset * 60 + COLLECTION_SLACK_S \
                    and delta >= offset * 60 - 6 * COLLECTION_SLACK_S:
                found = True
    if not found:
        return None
    return {"zone": zone, "partial": any(k == "some" for k in legacy.values()) and not all(
        k == "all" for k in legacy.values() if k), "offset_minutes": offset, "name": zone.name}


def offset_words(minutes) -> str:
    m = int(round(minutes or 0))
    return "UTC{}{:02d}:{:02d}".format("-" if m < 0 else "+", abs(m) // 60, abs(m) % 60)


def note(found) -> str:
    """The plain note the engine keeps (stats["event_log_note"])."""
    name = str(found.get("name") or "").strip()
    return ("The event log was written by an older Crow-Eye build in the computer's local time ({}{}), not "
            "UTC; its times were converted to UTC with the case's time zone.").format(
        offset_words(found.get("offset_minutes")), ", " + name if name else "")


def converter(zone):
    """A function from a stored local time to its UTC text, cached."""
    cache = {}

    def to_utc(ts):
        if ts is None:
            return None
        key = str(ts)
        if key in cache:
            return cache[key]
        t = _dt(key)
        out = key if t is None else zone.to_utc(t).strftime("%Y-%m-%d %H:%M:%S")
        if len(cache) < 500000:
            cache[key] = out
        return out
    return to_utc
