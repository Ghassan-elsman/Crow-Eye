"""
Derived in-memory SQLite store of BehaviorEvents.

The evidence databases are never touched after analysis: all interactive
queries (filters, pagination, summaries) hit this store, which is ours to
index freely. Timeless events (ts_start IS NULL) are kept and served by a
dedicated flag so the UI can render its "activity without exact time" strip.
"""

import json
import sqlite3
import threading
from typing import Iterable, Optional

from uba import edition
from uba.engine.models import BehaviorEvent, is_user_type

try:
    from uba.engine import computer_own
except ImportError:         # the slim edition (uba/edition.py)
    computer_own = None

# The slim edition: every row is the AI agent's or Other (edition.lane_of)
SLIM = edition.is_slim()

_SCHEMA = """
CREATE TABLE events (
    event_id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    behavior_class TEXT NOT NULL,
    activity TEXT NOT NULL,
    ts_start TEXT,
    ts_end TEXT,
    actor_type TEXT NOT NULL,
    actor_name TEXT NOT NULL,
    actor_basis TEXT NOT NULL,
    description TEXT NOT NULL,
    severity TEXT NOT NULL,
    confidence TEXT NOT NULL,
    session_context TEXT,
    caveat TEXT,
    session_user TEXT,
    app_name TEXT,
    actor_sid TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    user_rule INTEGER NOT NULL DEFAULT 0,
    aggregate_count INTEGER NOT NULL DEFAULT 1,
    details_json TEXT,
    evidence_json TEXT,
    operator TEXT NOT NULL DEFAULT '',
    operator_kind TEXT NOT NULL DEFAULT '',
    operator_basis TEXT NOT NULL DEFAULT '',
    app_state TEXT NOT NULL DEFAULT '',
    app_state_basis TEXT NOT NULL DEFAULT '',
    own_kind TEXT NOT NULL DEFAULT '',
    own_basis TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_events_operator ON events(operator);
CREATE INDEX idx_events_ts ON events(ts_start);
CREATE INDEX idx_events_rule ON events(rule_id);
CREATE INDEX idx_events_actor ON events(actor_name);
CREATE INDEX idx_events_session_user ON events(session_user);
CREATE INDEX idx_events_app ON events(app_name);
CREATE INDEX idx_events_class ON events(behavior_class);
CREATE INDEX idx_events_severity ON events(severity);
CREATE INDEX idx_events_activity ON events(activity);
CREATE INDEX idx_events_actor_sid ON events(actor_sid);
"""

_COLUMNS = [
    "event_id", "rule_id", "behavior_class", "activity", "ts_start", "ts_end",
    "actor_type", "actor_name", "actor_basis", "description", "severity",
    "confidence", "session_context", "caveat", "session_user", "app_name",
    "actor_sid", "host", "user_rule", "aggregate_count", "details_json", "evidence_json",
    "operator", "operator_kind", "operator_basis", "app_state", "app_state_basis",
    # round UA: 'windows', 'app' or '' by the one predicate (the full edition's),
    # so a tile and the filter it opens count the same rows
    "own_kind",
    # round 6: what the label rests on ('name only' among them, point 5) and
    # the row's one lane (the full edition's lane of the row: person, ai, computer, apps,
    # undecided), so every tile, drill-down and Workday line counts by lane
    "own_basis", "actor",
]


# Who drove an event, as one key (the full edition writes operator / operator_kind):
#   ai_agent  the agent's own session record says it ran it (rule ai_agent_turn),
#             or Crow-Eye Sentinel's signals named it (operator_kind ai_agent)
#   script    automation of any other kind
#   person / remote / program, or unknown when nothing decided it.
# The desktop names an AI agent only from its session record (the
# other agent signals are Crow-Eye Sentinel's).
# Round UBA-R4, revision 2 (B): every ai_agent* record (its turns and its
# sessions) is the AI driver, and so is a row the agent's own record names
# (the full edition's attribution pass's operator_kind ai_agent on a run, launch, foreground
# record or file change), never a browser record.
DRIVERS = ("person", "remote", "program", "script", "ai_agent", "unknown")
OVERLAP_LOOKBACK_DAYS = 2   # the lookback without a store to ask (overlap_where's default)
SPAN_MARGIN_S = 3600        # added to the longest stored span (round UBA-R4, revision 8c)
_META_SQL = "CREATE TABLE IF NOT EXISTS store_meta (key TEXT PRIMARY KEY, value TEXT)"
LONGEST_SPAN_KEY = "longest_span_s"


def overlap_where(start: str, end: str, lookback_s: Optional[float] = None):
    """(SQL, params) selecting the timed events that overlap [start, end):
    those starting in it, and those starting before it, by at most
    `lookback_s` (the store's longest stored span plus a margin:
    UBAEventStore.lookback_s; OVERLAP_LOOKBACK_DAYS without one), whose end
    lies after its start (round UBA-R4, revision 8, ruling 1; revision 8c:
    every event overlapping a day is listed on it, however long). The
    ts_start index bounds the read."""
    from datetime import datetime, timedelta
    seconds = float(lookback_s) if lookback_s is not None else OVERLAP_LOOKBACK_DAYS * 86400.0
    try:
        back = (datetime.strptime(str(start)[:19], "%Y-%m-%d %H:%M:%S")
                - timedelta(seconds=max(0.0, seconds))).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError):
        back = "0000-00-00 00:00:00"
    return ("ts_start IS NOT NULL AND ts_start >= ? AND ts_start < ? "
            "AND (ts_start >= ? OR COALESCE(ts_end, ts_start) > ?)", [back, end, start, start])


DRIVER_SQL = ("(CASE WHEN substr(rule_id, 1, 8) = 'ai_agent' "
              "OR (operator_kind = 'ai_agent' AND substr(COALESCE(rule_id, ''), 1, 8) <> 'browser_') "
              "THEN 'ai_agent' "
              "WHEN operator = 'automation' THEN 'script' "
              "WHEN operator = 'person' THEN 'person' "
              "WHEN operator = 'remote_person' THEN 'remote' "
              "WHEN operator = 'program' THEN 'program' ELSE 'unknown' END)")


# The AI tool's own session record (ai_agents.db: ai_agent_turn and its kin,
# every rule named ai_agent*): the only row the desktop keeps on the AI lane
# (round 11, R11-9: the record-based lane is kept). The desktop
# detects and infers nothing (an agent's signals, a timer's
# rhythm and typing with no mouse are Sentinel's), so a row stored "ai" that
# is no such record (a browser record carrying the agent marker, a verdict
# from Sentinel's signals) is not decided here.
_AI_RECORD_PREFIX = "ai_agent"
_LANES = ("person", "ai", "computer", "apps")
# The browser's records (browser_*): a browser's agent marker is never the AI
# lane on the desktop (round 11, R11-5 and R11-9), whatever is stored
_BROWSER_PREFIX = "browser_"


def keeps_ai_lane(row) -> bool:
    """Whether a row stored "ai" keeps the AI lane: the AI tool's own record,
    or a row that record names (a command it ran, a file it changed), which
    the full edition's attribution pass alone stores "ai" (round UBA-R4, R4-AI; the lead's Q4).
    Never a browser record. Read from actor and rule_id alone, as the lane
    SQL reads it."""
    rule = str((row or {}).get("rule_id") or "")
    return rule.startswith(_AI_RECORD_PREFIX) or (bool(rule) and not rule.startswith(_BROWSER_PREFIX))


# The row's lane as stored (round 6), the one every tile, drill-down and
# Workday line counts: an empty one (a row added before the lane was set, a
# store from before the split) is not decided, never a guess and never the
# person from the full edition's stored attribution (round 11, R11-8); "ai" stands on
# the AI tool's own record (R11-9) and on the rows that record names, which
# the full edition's attribution pass stores "ai" (round UBA-R4, R4-AI), never on a browser
# record. _row_to_dict reads a row the same way.
_LANE_SQL = ("(CASE WHEN actor IN ('person', 'computer', 'apps') THEN actor "
             "WHEN actor = 'ai' AND (substr(rule_id, 1, 8) = '%s' OR (COALESCE(rule_id, '') <> '' "
             "AND substr(rule_id, 1, 8) <> '%s')) THEN 'ai' "
             "ELSE 'undecided' END)" % (_AI_RECORD_PREFIX, _BROWSER_PREFIX))
if SLIM:
    # the slim edition's two lanes, read from the rule alone
    _LANE_SQL = ("(CASE WHEN substr(COALESCE(rule_id, ''), 1, 8) = '%s' THEN '%s' ELSE '%s' END)"
                 % (edition.AI_RULE_PREFIX, edition.AI, edition.OTHER))


# Held for review (round UBA-R4, revision 20, R16; revision 21, item 15): a
# Not decided row the full edition sets apart, counted apart from the rows missing
# evidence; one definition, the full edition's test for a held row (the engine and the
# Workday read the same), matched here ignoring case. Inside the Not decided
# lane: every row still sits in exactly one lane.
if SLIM:
    # the slim edition holds nothing for review
    HELD_WORDS = ()
    _HELD_SQL = "(0)"
else:
    HELD_WORDS = computer_own.HELD_WORDS
    _HELD_SQL = ("({} = 'undecided' AND (LOWER(COALESCE(severity, '')) IN ({}) OR {}))".format(
        _LANE_SQL, ", ".join("'{}'".format(s.lower()) for s in computer_own.HELD_SEVERITIES),
        " OR ".join("LOWER(COALESCE(operator_basis, '')) LIKE '%{}%'".format(w.lower()) for w in HELD_WORDS)))


# The rows without a time read in one total order, a page at a time: a
# cursor of "~" and the last row's [account, activity, id] (round UBA-R4,
# revision 28, item 1)
_TIMELESS_ORDER = "COALESCE(actor_name, ''), COALESCE(activity, ''), event_id"
_TIMELESS_CURSOR = "~"


# The row's lane with Held for review as a lane of its own (revision 20d, the
# lead's ruling B): what the `lanes` filter opens, so a driver's per-lane
# count and its drill-down agree
_SPLIT_LANE_SQL = "(CASE WHEN {} THEN 'held' ELSE {} END)".format(_HELD_SQL, _LANE_SQL)


def stored_lane(row) -> str:
    """The row's lane exactly as _LANE_SQL reads it, so the drill-down's row
    and the tile that opened it agree."""
    if SLIM:
        return edition.lane_of(row)
    lane = str((row or {}).get("actor") or "")
    if lane == "ai":
        return "ai" if keeps_ai_lane(row) else "undecided"
    return lane if lane in _LANES else "undecided"


# What the AI lane rests on, in the drill-down's own_basis: the record, in
# neutral words (never a detection)
AI_RECORD_BASIS = "an AI tool's own session record"


class UBAEventStore:
    def __init__(self, create_schema: bool = True):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if create_schema:
            self.conn.executescript(_SCHEMA)
            # The two-column index is built here, not in _SCHEMA: the schema
            # readers (a schema reader, test parser_schema) take the
            # comma inside `(ts_start, event_id)` for a column of `events`.
            self.ensure_indexes()
        # create_schema=False is for persisted_store.load(), which copies a
        # stored database (schema, rows and indexes) into this one.
        # One reader at a time: the UBA window runs its heavier reads off the
        # GUI thread (uba_bridge ASYNC_SLOTS), and this one connection is
        # shared with the slots that stay on it.
        self.lock = threading.RLock()

    def ensure_indexes(self):
        """Indexes added after a store was first written. A stored analysis
        is copied in whole (persisted_store.load), so an older one lacks
        them; building one over the copy in memory is cheap."""
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts_id "
                          "ON events(ts_start, event_id)")
        self.ensure_lanes()
        self.conn.commit()

    def ensure_lanes(self):
        """The label's basis and the row's lane columns on a store copied in
        without them, empty: never patched from the store's own stored label,
        which may be stale (round 7, R11). A store written before them is a
        format below 7, which persisted_store refuses and the engine rebuilds;
        an empty lane reads as not decided (_LANE_SQL) until then."""
        cols = set(r[1] for r in self.conn.execute("PRAGMA table_info(events)"))
        if not cols:
            return
        for col in ("own_basis", "actor"):
            if col not in cols:
                self.conn.execute("ALTER TABLE events ADD COLUMN %s TEXT NOT NULL DEFAULT ''" % col)

    # ------------------------------------------------------------------ #
    def add_events(self, events: Iterable[BehaviorEvent]) -> int:
        rows = [ev.to_row() for ev in events]
        if not rows:
            return 0
        if SLIM:
            # no label and no basis; the lane by the rule alone
            for r in rows:
                r["own_kind"], r["own_basis"], r["actor"] = "", "", edition.lane_of(r)
        for r in rows:
            if "own_kind" not in r:
                r["own_kind"] = computer_own.own_kind(r)
            if "own_basis" not in r:
                r["own_basis"] = computer_own.basis(r) if r["own_kind"] else ""
            if "actor" not in r:
                r["actor"] = computer_own.actor_of(r, kind=r["own_kind"])
        placeholders = ",".join("?" for _ in _COLUMNS)
        before = self.conn.total_changes
        self.conn.executemany(
            "INSERT OR IGNORE INTO events ({}) VALUES ({})".format(
                ",".join(_COLUMNS), placeholders),
            [[r[c] for c in _COLUMNS] for r in rows],
        )
        # the longest stored span, kept on every write (revision 8c)
        self.note_spans((r.get("ts_start"), r.get("ts_end")) for r in rows)
        self.conn.commit()
        # What was stored: INSERT OR IGNORE drops duplicates, and len(rows)
        # reported them as added.
        return self.conn.total_changes - before

    # ------------------------------------------------------------------ #
    # The longest stored span (ts_end - ts_start), kept in store_meta and
    # raised on every write (add_events, the full edition's hourly merge), so a day's
    # overlap read looks back exactly as far as the longest event reaches
    # (round UBA-R4, revision 8c). A store copied in without it (an older
    # stored analysis) has it worked out once, on first use.
    @staticmethod
    def _span_s(start, end) -> float:
        from datetime import datetime
        try:
            a = datetime.strptime(str(start)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
            b = datetime.strptime(str(end)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, (b - a).total_seconds())

    def _meta_get(self, key):
        try:
            row = self.conn.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
        except sqlite3.Error:
            return None
        return row[0] if row else None

    def _meta_set(self, key, value):
        self.conn.execute(_META_SQL)
        self.conn.execute("INSERT OR REPLACE INTO store_meta (key, value) VALUES (?, ?)", (key, str(value)))

    def note_spans(self, spans) -> None:
        """Raise the stored longest span to the longest of `spans` [(ts_start,
        ts_end)]; every writer of events calls it."""
        longest = 0.0
        for start, end in spans:
            if start and end:
                longest = max(longest, self._span_s(start, end))
        current = self.longest_span_s()
        if longest > current:
            self._meta_set(LONGEST_SPAN_KEY, longest)

    def refresh_longest_span(self) -> float:
        """Work the longest stored span out again from every row (one read)."""
        row = self.conn.execute(
            "SELECT MAX((julianday(replace(substr(ts_end, 1, 19), 'T', ' ')) - "
            "julianday(replace(substr(ts_start, 1, 19), 'T', ' '))) * 86400.0) FROM events "
            "WHERE ts_start IS NOT NULL AND ts_end IS NOT NULL").fetchone()
        longest = max(0.0, float(row[0] or 0.0)) if row else 0.0
        self._meta_set(LONGEST_SPAN_KEY, longest)
        self.conn.commit()
        return longest

    def longest_span_s(self) -> float:
        value = self._meta_get(LONGEST_SPAN_KEY)
        if value is None:
            return self.refresh_longest_span()
        try:
            return float(value)
        except (TypeError, ValueError):
            return self.refresh_longest_span()

    def lookback_s(self) -> float:
        """How far before a window an overlapping event may start: the
        longest stored span plus SPAN_MARGIN_S."""
        return self.longest_span_s() + SPAN_MARGIN_S

    def events_for_day(self, day: str, limit: int = 20000) -> list:
        """Every timed event of one UTC day, oldest first, as dicts (the day
        summary reads them; story_digest): an event that overlaps the day,
        not only one starting in it (round UBA-R4, revision 8, ruling 1;
        revision 8c: however long it is)."""
        start = day + " 00:00:00"
        where, params = overlap_where(start, day + " 99", self.lookback_s())
        rows = self.conn.execute(
            "SELECT * FROM events WHERE {} ORDER BY ts_start, event_id LIMIT ?".format(where),
            params + [int(limit)]).fetchall()
        return [dict(r) for r in rows]

    def query_events(self, filters: Optional[dict] = None,
                     cursor: Optional[str] = None,
                     page_size: int = 200) -> dict:
        """Keyset-paginated event query, newest first by default.

        cursor is "<ts_start>|<event_id>" of the last row of the previous
        page. Timeless events are excluded unless filters['timeless'] is
        truthy, in which case ONLY timeless events are returned.

        filters['order'] = 'asc' reads the story forwards instead. Timestamps
        are fixed-width UTC strings, so string comparison is chronological and
        both directions stay keyset-paginated.
        """
        filters = filters or {}
        where, params = self._build_where(filters)

        ascending = str(filters.get("order", "desc")).lower() == "asc"
        timeless = bool(filters.get("timeless"))
        # the Held list holds the held rows without a time too (round
        # UBA-R4, revision 27, M5): they sort after the timed rows (before
        # them read forwards), each page's cursor naming its zone
        held_lane = "held" in [v for v in (filters.get("lanes") or []) if v is not None]
        held_list = not timeless and held_lane
        # the page's cursor is no filter: its clause is kept apart, so every
        # page's total is the whole list's (revision 29, item 7)
        after, after_params = [], []
        if timeless:
            where.append("ts_start IS NULL")
            if held_lane:
                # the held rows without a time are listed with the Held
                # list's timed rows, never twice (revision 27, M5)
                where.append("NOT {}".format(_HELD_SQL))
            # the rows without a time page by a cursor too (revision 28, item
            # 1): their order (account, activity, id) is total
            if cursor and str(cursor).startswith(_TIMELESS_CURSOR):
                try:
                    key = json.loads(str(cursor)[len(_TIMELESS_CURSOR):])
                except ValueError:
                    key = None
                if isinstance(key, list) and len(key) == 3:
                    after.append("({}) > (?, ?, ?)".format(_TIMELESS_ORDER))
                    after_params += [str(v) for v in key]
        elif held_list:
            where.append("(ts_start IS NOT NULL OR {})".format(_HELD_SQL))
            if cursor and "|" in cursor:
                ts, eid = cursor.split("|", 1)
                if not ts:
                    after.append("((ts_start IS NULL AND event_id > ?) OR ts_start IS NOT NULL)" if ascending
                                 else "(ts_start IS NULL AND event_id < ?)")
                    after_params.append(eid)
                else:
                    after.append("(ts_start, event_id) > (?, ?)" if ascending
                                 else "(ts_start IS NULL OR (ts_start, event_id) < (?, ?))")
                    after_params.extend([ts, eid])
        else:
            where.append("ts_start IS NOT NULL")
            if cursor and "|" in cursor:
                ts, eid = cursor.split("|", 1)
                comparison = ">" if ascending else "<"
                # A row value, so the (ts_start, event_id) index answers it.
                # Written as an OR the planner made a multi-index OR and then
                # sorted: 0.23 s for every page after the first, on 38,611
                # activities, against 0.003 s.
                after.append("(ts_start, event_id) {0} (?, ?)".format(comparison))
                after_params.extend([ts, eid])

        total_sql = " AND ".join(where) if where else "1=1"
        total_params = list(params)
        where_sql = " AND ".join(where + after) if (where or after) else "1=1"
        page_params = list(params) + after_params
        if timeless:
            order = "ORDER BY {} ".format(_TIMELESS_ORDER)
        elif ascending:
            order = "ORDER BY ts_start ASC, event_id ASC"
        else:
            order = "ORDER BY ts_start DESC, event_id DESC"
        sql = "SELECT * FROM events WHERE {} {} LIMIT ?".format(where_sql, order)
        rows = self.conn.execute(sql, page_params + [page_size]).fetchall()

        # the whole list's count, on every page
        total = self.conn.execute(
            "SELECT COUNT(*) FROM events WHERE {}".format(total_sql), total_params).fetchone()[0]

        events = [self._row_to_dict(r) for r in rows]
        if filters.get("start") or filters.get("end"):
            # an AI agent's per-day lines carry the view's window, so a zone's
            # regroup keeps only the days inside it (round UBA-R4, revision
            # 17, G: the 2 Dec view never shows 1 Dec's line)
            window = [str(filters.get("start") or ""), str(filters.get("end") or "")]
            for e in events:
                if e.get("rule_id") in ("ai_agent_session", "ai_agent_turn"):
                    e["view_window"] = window
        next_cursor = None
        if not timeless and len(rows) == page_size:
            last = rows[-1]
            next_cursor = "{}|{}".format(last["ts_start"] or "", last["event_id"])
        elif timeless and len(rows) == page_size:
            last = rows[-1]
            key = [str(last["actor_name"] or ""), str(last["activity"] or ""), str(last["event_id"])]
            more = self.conn.execute(
                "SELECT 1 FROM events WHERE {} AND ({}) > (?, ?, ?) LIMIT 1".format(total_sql, _TIMELESS_ORDER),
                total_params + key).fetchone()
            if more:
                next_cursor = _TIMELESS_CURSOR + json.dumps(key)
        return {"events": events, "next_cursor": next_cursor, "total": total}

    def get_event(self, event_id: str) -> Optional[dict]:
        """One event by its id, or the merged event that holds it: hourly
        SRUM records stored as one event (the full edition's hourly merge) are found
        by any member's id, through the event_aliases table, else the merged
        row's details.members (round UBA-R4, revision 8, ruling 5)."""
        row = self.conn.execute(
            "SELECT * FROM events WHERE event_id = ?", (event_id,)).fetchone()
        if row:
            return self._row_to_dict(row)
        try:
            alias = self.conn.execute(
                "SELECT event_id FROM event_aliases WHERE member_id = ?", (event_id,)).fetchone()
        except sqlite3.Error:
            alias = None
        if alias:
            row = self.conn.execute("SELECT * FROM events WHERE event_id = ?", (alias[0],)).fetchone()
            if row:
                return self._row_to_dict(row)
        needle = json.dumps(str(event_id or ""))
        for row in self.conn.execute(
                "SELECT * FROM events WHERE rule_id = 'app_foreground_usage' AND instr(details_json, ?) > 0",
                (needle,)):
            try:
                members = (json.loads(row["details_json"] or "{}") or {}).get("members") or []
            except (ValueError, AttributeError):
                members = []
            if str(event_id) in [str(m) for m in members]:
                return self._row_to_dict(row)
        return None

    # ------------------------------------------------------------------ #
    def summary(self, filters: Optional[dict] = None) -> dict:
        """Aggregates for stat tiles + hour-of-day × day heatmap."""
        filters = filters or {}
        where, params = self._build_where(filters)
        where_sql = " AND ".join(where) if where else "1=1"

        def _group(expr, label, within=where_sql):
            sql = ("SELECT {} AS k, COUNT(*) AS n, SUM(aggregate_count) AS total "
                   "FROM events WHERE {} GROUP BY k ORDER BY n DESC").format(expr, within)
            return [{label: r["k"], "events": r["n"], "records": r["total"] or 0}
                    for r in self.conn.execute(sql, params)]

        # The lanes count only the rows with a time; the rows without one are
        # counted apart, "Without a time: N", as the Workday counts them
        # (round UBA-R4, revision 24, M-d; revision 25, H4: filtered or not)
        lane_sql = where_sql + " AND ts_start IS NOT NULL"

        heatmap = [
            {"day": r["d"], "hour": r["h"], "events": r["n"],
             "max_severity": r["max_sev"]}
            for r in self.conn.execute(
                "SELECT substr(ts_start, 1, 10) AS d, "
                "CAST(substr(ts_start, 12, 2) AS INTEGER) AS h, COUNT(*) AS n, "
                "MAX(CASE severity WHEN 'critical' THEN 4 WHEN 'suspicious' THEN 3 "
                "WHEN 'notable' THEN 2 ELSE 1 END) AS max_sev "
                "FROM events WHERE ts_start IS NOT NULL AND {} "
                "GROUP BY d, h".format(where_sql), params)
        ]
        # Held for review counted apart from Not decided (revision 20, R16):
        # its own entry in by_lane, taken out of the undecided one, so every
        # row still sits in exactly one entry
        held = self._held_count(lane_sql, params)
        by_lane = [{"actor": r["actor"] or "undecided", "events": r["events"], "records": r["records"]}
                   for r in _group(_LANE_SQL, "actor", lane_sql)]
        if held["events"]:
            for entry in by_lane:
                if entry["actor"] == "undecided":
                    entry["events"] -= held["events"]
                    entry["records"] -= held["records"]
            by_lane = [e for e in by_lane if e["actor"] != "undecided" or e["events"] > 0]
            by_lane.append({"actor": "held", "events": held["events"], "records": held["records"]})
        span = self.conn.execute(
            "SELECT MIN(ts_start), MAX(ts_end) FROM events "
            "WHERE ts_start IS NOT NULL AND {}".format(where_sql), params).fetchone()

        # Who drove it (the full edition): one key per event, the same expression
        # the "drivers" filter matches, so a tile's number is what it opens;
        # each count split by the row's lane (round 7, R1), which draws its
        # colour and which `lanes` opens beside the driver
        driver_heatmap = [
            {"day": r["d"], "hour": r["h"], "driver": r["k"], "actor": r["a"], "events": r["n"]}
            for r in self.conn.execute(
                "SELECT substr(ts_start, 1, 10) AS d, "
                "CAST(substr(ts_start, 12, 2) AS INTEGER) AS h, {} AS k, {} AS a, COUNT(*) AS n "
                "FROM events WHERE ts_start IS NOT NULL AND {} "
                "GROUP BY d, h, k, a".format(DRIVER_SQL, _SPLIT_LANE_SQL, where_sql), params)
        ]
        by_driver = [
            {"driver": r["k"], "actor": r["a"], "events": r["n"], "records": r["total"] or 0}
            for r in self.conn.execute(
                "SELECT {} AS k, {} AS a, COUNT(*) AS n, SUM(aggregate_count) AS total "
                "FROM events WHERE {} GROUP BY k, a ORDER BY n DESC, k, a".format(DRIVER_SQL, _SPLIT_LANE_SQL,
                                                                                   where_sql),
                params)
        ]
        timeless_count = self.conn.execute(
            "SELECT COUNT(*) FROM events WHERE ts_start IS NULL AND {}".format(where_sql), params).fetchone()[0]
        return {
            "by_driver": by_driver,
            "by_app_state": _group("app_state", "app_state"),
            "driver_heatmap": driver_heatmap,
            "by_class": _group("behavior_class", "behavior_class"),
            "by_rule": _group("rule_id", "rule_id"),
            "by_severity": _group("severity", "severity"),
            "by_activity": _group("activity", "activity"),
            "by_actor": _group("actor_name", "actor_name"),
            # round UA: the rows each label holds, what own_kinds opens
            "by_own_kind": [{"own_kind": r["own_kind"], "events": r["events"], "records": r["records"]}
                            for r in _group("own_kind", "own_kind") if r["own_kind"]],
            # round 6 (one count): the rows each lane holds, what lanes opens;
            # every row is in exactly one
            "by_lane": by_lane,
            # the Not decided rows the full edition sets apart, counted apart
            # (revision 20, R16): Not decided then means missing evidence
            "held_for_review": held,
            "heatmap": heatmap,
            "time_span": {"start": span[0], "end": span[1]},
            "timeless_count": timeless_count,
            # the rows counted apart from by_lane: those without a time
            # (revisions 24 M-d and 25 H4)
            "without_time": timeless_count,
            # the held rows among them, which the Held list shows too
            # (revision 27, M5)
            "held_without_time": self._held_count(where_sql + " AND ts_start IS NULL", params)["events"],
        }

    def _held_count(self, where_sql, params) -> dict:
        """{"events", "records"} of the Held for review rows (revision 20,
        R16)."""
        r = self.conn.execute(
            "SELECT COUNT(*), SUM(aggregate_count) FROM events WHERE {} AND {}".format(_HELD_SQL, where_sql),
            params).fetchone()
        return {"events": r[0] or 0, "records": r[1] or 0}

    # ------------------------------------------------------------------ #
    @staticmethod
    def _build_where(filters: dict):
        where, params = [], []

        def _in(column, values):
            values = [v for v in (values or []) if v is not None]
            if values:
                where.append("{} IN ({})".format(
                    column, ",".join("?" for _ in values)))
                params.extend(values)

        _in("rule_id", filters.get("rules"))
        _in("behavior_class", filters.get("classes"))
        _in("severity", filters.get("severities"))
        _in("activity", filters.get("activities"))
        _in("confidence", filters.get("confidences"))
        _in("app_name", filters.get("apps"))
        # The person key: one SID matches every name that person appeared
        # under. "" is not accepted here - an unresolved SID is not a person.
        _in("actor_sid", [s for s in (filters.get("actor_sids") or []) if s])
        _in("host", filters.get("hosts"))
        _in("({})".format(DRIVER_SQL), filters.get("drivers"))
        _in("app_state", filters.get("app_states"))
        # Windows itself or an application by itself (round UA): exactly the
        # rows the predicate labels so, never a class
        _in("own_kind", filters.get("own_kinds"))
        # the row's one lane (round 6): person, ai, computer, apps, undecided,
        # held. "held" (Held for review) is a lane of its own: the rows the
        # full edition sets apart, and "undecided" opens only the rest of Not
        # decided (revision 20d, the lead's ruling B)
        lanes = [v for v in (filters.get("lanes") or []) if v is not None]
        if lanes:
            parts = []
            if "held" in lanes:
                parts.append(_HELD_SQL)
            if "undecided" in lanes:
                parts.append("({} = 'undecided' AND NOT {})".format(_LANE_SQL, _HELD_SQL))
            others = [v for v in lanes if v not in ("held", "undecided")]
            if others:
                parts.append("{} IN ({})".format(_LANE_SQL, ",".join("?" for _ in others)))
                params.extend(others)
            where.append("(" + " OR ".join(parts) + ")")

        actors = filters.get("actors")
        if actors:
            # "" is a legal filter value meaning "unattributed".
            # When include_session_user is set, also match events where the
            # named person was the logged-in user (labelled, not attributed) —
            # lets a manager pull "everything while X was signed in".
            marks = ",".join("?" for _ in actors)
            if filters.get("include_session_user"):
                where.append("(actor_name IN ({m}) OR session_user IN ({m}))".format(m=marks))
                params.extend(actors)
                params.extend(actors)
            else:
                where.append("actor_name IN ({})".format(marks))
                params.extend(actors)
        if filters.get("start"):
            where.append("(ts_start IS NULL OR ts_end >= ?)")
            params.append(filters["start"])
        if filters.get("end"):
            where.append("(ts_start IS NULL OR ts_start <= ?)")
            params.append(filters["end"])
        if filters.get("search"):
            where.append("(description LIKE ? OR actor_name LIKE ? OR details_json LIKE ?)")
            needle = "%{}%".format(filters["search"])
            params.extend([needle, needle, needle])
        return where, params

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        stored_kind = d.pop("own_kind", None)
        # An analyst-created rule's event (the window's "Your rule" icon).
        d["user_rule"] = bool(d.get("user_rule"))
        d["details"] = json.loads(d.pop("details_json") or "{}")
        evidence = json.loads(d.pop("evidence_json") or "[]")
        d["evidence_count"] = sum(e.get("count", 0) or len(e.get("rowids", []))
                                  for e in evidence) or len(evidence)
        d["evidence"] = evidence
        # Who it was, by the one predicate (the full edition's, round UA): the
        # story's lanes fold Windows' own and the applications' own work and
        # count it, whatever the class or the operator say.
        # The verdict stored with the row stands: it was judged under the
        # case's own system drive, volume map and registrations (the lead's
        # rulings 1 and 2), which the defaults here do not know.
        if SLIM:
            # the slim edition: the row's two-lane lane, no label, no basis
            d["own_kind"], d["own_basis"], d["actor"] = "", "", edition.lane_of(d)
            return d
        stored = stored_kind
        d["own_kind"] = stored if stored in computer_own.KINDS + ("",) else computer_own.own_kind(d)
        # what the label rests on travels with the row (round 6, point 5:
        # "name only" is said where the lane is explained)
        if d.get("own_basis") is None:
            d["own_basis"] = computer_own.basis(d) if d["own_kind"] else ""
        # the lane stored with the row (classify_own_work and the full
        # edition's attribution), the one every tile and drill-down counts, read as the lane
        # SQL reads it: no stored lane is not decided and is never recomputed
        # from the stored verdict, which may predate the case's rules (round
        # 11, R11-8); "ai" only on the AI tool's own record (R11-9)
        d["actor"] = stored_lane(d)
        if d["actor"] == "ai" and not d.get("own_basis"):
            d["own_basis"] = AI_RECORD_BASIS
        # off the person's lane the words never open with the person (round
        # 9, R9-3): "On alice's account: ..." as the digest says it. Only a
        # person's account is named so: a program's name heading its own
        # words ("PsExec: ...") is no account
        if is_user_type(d.get("actor_type")):
            d["description"] = computer_own.lane_words(d.get("description"), d.get("actor_name"), d["actor"])
        return d
