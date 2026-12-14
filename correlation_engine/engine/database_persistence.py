"""
Database Persistence for Correlation Results
Saves correlation results to SQLite database for efficient querying and viewing.

This module provides SQLite-based persistence for correlation results, replacing
JSON file output with a structured database that supports:
- Efficient querying and filtering
- Historical execution tracking
- Match-level detail storage
- Easy integration with GUI viewers

Author: Crow-Eye Team
"""

import sqlite3
import json
from pathlib import Path
from typing import List, Optional, Dict, Any
from datetime import datetime, timezone

import logging

from .correlation_result import CorrelationResult, CorrelationMatch


SUPERSEDED = 'SUPERSEDED'
# A wing's run that did not finish: stopped (PAUSED, CANCELLED) or failed
# inside the engine (FAILED)
UNFINISHED_STATUSES = ('PAUSED', 'CANCELLED', 'FAILED')


def _table_columns(conn, table):
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return set()


def wing_key_sql(alias):
    """A results row's wing in SQL: its id, or its name when it has none."""
    return (f"CASE WHEN COALESCE({alias}.wing_id, '') != '' THEN 'id:' || {alias}.wing_id "
            f"ELSE 'name:' || COALESCE({alias}.wing_name, '') END")


def wing_place_sql(executions_columns, alias="e"):
    """Which of a run's Wings sharing an id (or a name) a row is, in SQL:
    run_occurrence, kept with the execution's wing config (the first such
    Wing in the run is 1, a second one 2). A run that kept none - a run
    from before 0.15.2, a Behaviour Wing's run then - is the first: so a
    wing's rows meet whatever its place in the run, or the wings ticked,
    and only two Wings of one run sharing an id stay two."""
    if 'wing_config_json' not in executions_columns:
        return "1"
    return (f"COALESCE(CASE WHEN json_valid({alias}.wing_config_json) "
            f"THEN json_extract({alias}.wing_config_json, '$.run_occurrence') END, 1)")


def wing_placed_sql(executions_columns, alias="e"):
    """1 when a row's execution kept which of the run's Wings sharing an id
    it is (run_occurrence: a run from 0.15.2 on), else 0."""
    if 'wing_config_json' not in executions_columns:
        return "0"
    return (f"CASE WHEN json_valid({alias}.wing_config_json) AND "
            f"json_extract({alias}.wing_config_json, '$.run_occurrence') IS NOT NULL THEN 1 ELSE 0 END")


def unlisted_unfinished_sql(conn, by_finished_only=False) -> Optional[str]:
    """SELECT of the result_ids of a run's unfinished rows that are not
    listed (D152-CEBAR3), or None for a database without the columns.

    Between a wing that did not finish and the Resume that runs it again,
    a run group can hold several runs of one wing: the partial run of the
    stop, then a rerun that failed (FAILED), then another. Each ran the
    wing from its start, so they hold the same matches again, and listing
    them all counted B's 10,000 matches as 15,000 or 20,000. A wing is its
    id (its name when it has none) and which of the run's Wings sharing
    that id it is (wing_place_sql) - not its place in the list, which a
    Resume after the wings ticked changed, or a run from before 0.15.2,
    does not keep. Of a wing's rows in a run group:
    - a finished row is always listed, and an unfinished one beside it is
      not (a finished wing a database Resume ran again and that failed; a
      rerun that saved but whose superseding raised) - when both rows kept
      their run_occurrence, or the finished one is the later. A run from
      0.15.1 kept none: there an earlier finished row may be a twin (A, B1,
      B2 sharing an id, stopped in B2), so it does not hide B2's partial run;
    - of the unfinished rows left, the one with the most matches is listed
      (the latest on a tie).
    With by_finished_only, only the rows a finished row stands for: a
    stopped run that is not listed only because a bigger failed rerun of
    it is, is still a run to resume (get_paused_executions).
    A row is unfinished when its status says so, when its execution was
    stopped (the cancel in its warnings, as the results viewer reads it),
    or when its execution was never finalized (no duration: the app died).
    One rule for every reader: not_skipped_sql applies it."""
    results = _table_columns(conn, "results")
    executions = _table_columns(conn, "executions")
    if 'status' not in results or 'run_group_id' not in executions:
        return None
    stopped = " OR ".join(
        f"LOWER(COALESCE(e.{c}, '')) LIKE '%cancelled%'"
        for c in ('warnings', 'errors') if c in executions) or "0"
    never_finalized = ("COALESCE(e.execution_duration_seconds, 0) = 0"
                       if 'execution_duration_seconds' in executions else "0")
    statuses = ", ".join(f"'{s}'" for s in UNFINISHED_STATUSES)
    rows = (
        "SELECT x.result_id, e.run_group_id AS g, " + wing_key_sql("x") + " AS k, "
        + wing_place_sql(executions) + " AS o, " + wing_placed_sql(executions) + " AS p, "
        "COALESCE(x.total_matches, 0) AS n, "
        f"CASE WHEN UPPER(COALESCE(x.status, '')) IN ({statuses}) OR {stopped} OR {never_finalized} "
        "THEN 1 ELSE 0 END AS u "
        "FROM results x JOIN executions e ON e.execution_id = x.execution_id "
        "WHERE COALESCE(e.run_group_id, '') != '' "
        f"AND COALESCE(x.status, '') NOT IN ('SKIPPED', '{SUPERSEDED}')")
    by_finished = "(last_finished > result_id OR (p = 1 AND placed_finished = 1))"
    return (
        "SELECT result_id FROM ("
        "SELECT result_id, u, p, "
        "ROW_NUMBER() OVER (PARTITION BY g, k, o, u ORDER BY n DESC, result_id DESC) AS pick, "
        "MAX(CASE WHEN u = 0 THEN result_id END) OVER (PARTITION BY g, k, o) AS last_finished, "
        "MAX(CASE WHEN u = 0 THEN p ELSE 0 END) OVER (PARTITION BY g, k, o) AS placed_finished "
        "FROM (" + rows + ")) WHERE u = 1 AND "
        + (by_finished if by_finished_only else f"(pick > 1 OR {by_finished})"))


def excluded_result_ids(conn) -> list:
    """The result_ids a run does not list - SKIPPED, SUPERSEDED and the
    unfinished rows the rule does not list (not_skipped_sql) - read once,
    sorted. The results table is small (a row per wing run); for a reader
    of the matches table (a million rows), counting every match and
    subtracting these rows' matches uses the indexes, where joining each
    match through the rule does not (Eye's statistics, D152-CEBAR3)."""
    if 'status' not in _table_columns(conn, "results"):
        return []
    excluded = {r[0] for r in conn.execute(
        f"SELECT result_id FROM results WHERE COALESCE(status, '') IN ('SKIPPED', '{SUPERSEDED}')")}
    unlisted = unlisted_unfinished_sql(conn)
    if unlisted:
        excluded |= {r[0] for r in conn.execute(unlisted)}
    return sorted(excluded)


def listed_matches_sql(conn, alias: str = "m") -> str:
    """" AND <alias.>result_id NOT IN (<excluded_result_ids>)" for a query
    of the matches table: the rule read once, its ids written in - no join
    through the rule per match. "" when nothing is excluded."""
    excluded = excluded_result_ids(conn)
    if not excluded:
        return ""
    prefix = f"{alias}." if alias else ""
    return f" AND {prefix}result_id NOT IN ({','.join(str(int(i)) for i in excluded)})"


def unlisted_wing_runs(conn) -> set:
    """{(execution_id, wing_name)} of the wing runs the rule does not list
    (unlisted_unfinished_sql), read once - for a reader that filters many
    statements' rows, such as the identity registry."""
    unlisted = unlisted_unfinished_sql(conn)
    if not unlisted:
        return set()
    return {(r[0], r[1]) for r in conn.execute(
        f"SELECT execution_id, wing_name FROM results WHERE result_id IN ({unlisted})")}


def not_skipped_sql(conn, alias: str = "") -> str:
    """" AND <alias.>status NOT IN ('SKIPPED', 'SUPERSEDED') AND <the
    unfinished-row rule>" for queries listing or counting a run's results.

    A Wing the engine did not run has a SKIPPED results row (its reason in
    progress_info); it is accounting, not a result to draw. A SUPERSEDED row
    is a stopped wing's partial run that a Resume ran again from its start
    (supersede_wing_results): kept for the audit trail, never counted or
    drawn beside the run that replaced it. Of a wing's unfinished runs in a
    run group, one is listed (unlisted_unfinished_sql). Databases written
    before the status column existed get no filter.
    """
    if 'status' not in _table_columns(conn, "results"):
        return ""
    prefix = f"{alias}." if alias else ""
    sql = f" AND COALESCE({prefix}status, '') NOT IN ('SKIPPED', '{SUPERSEDED}')"
    unlisted = unlisted_unfinished_sql(conn)
    if unlisted:
        sql += f" AND {prefix}result_id NOT IN ({unlisted})"
    return sql


def listed_links_sql(conn, alias: str = "identity_wing_links") -> str:
    """" AND <the link's wing run is listed>" for identity_wing_links (its
    alias, or the table's name): a link of a wing's unfinished run that is
    not listed (unlisted_unfinished_sql) is not read either, so a wing's
    links count its matches once."""
    unlisted = unlisted_unfinished_sql(conn)
    if not unlisted:
        return ""
    prefix = f"{alias or 'identity_wing_links'}."
    return (f" AND NOT EXISTS (SELECT 1 FROM results u WHERE u.result_id IN ({unlisted}) "
            f"AND u.execution_id = {prefix}execution_id AND u.wing_name = {prefix}wing_name)")


def stored_wing_config(pipeline_config):
    """A wing's config as its execution row keeps it (wing_config_json):
    the pipeline's one wing, with its place in the run (run_position) and
    which of the run's Wings sharing its id it is (run_occurrence) when the
    run window gave them (D152-CEBAR3). None without a wing."""
    wings = getattr(pipeline_config, 'wing_configs', None) or []
    if not wings:
        return None
    try:
        stored = wings[0].to_dict()
    except Exception:
        return None
    for key in ('run_position', 'run_occurrence'):
        value = getattr(pipeline_config, key, None)
        if value is not None:
            stored[key] = int(value)
    return stored


def _wing_sql(wing_id, wing_name, alias=""):
    """A wing in a WHERE clause: by its id, or by its name when it has none."""
    prefix = f"{alias}." if alias else ""
    if wing_id:
        return f"{prefix}wing_id = ?", [wing_id]
    return f"COALESCE({prefix}wing_id, '') = '' AND {prefix}wing_name = ?", [wing_name or '']


def _earlier_wing_rows(conn, run_group_id, wing_id, wing_name, keep_execution_ids, execution_ids):
    """(result_id, execution_id, progress_info) of a wing's listed results
    rows in the run group (and in `execution_ids`), outside `keep_execution_ids`."""
    if 'status' not in {row[1] for row in conn.execute("PRAGMA table_info(results)")}:
        return []
    exec_columns = {row[1] for row in conn.execute("PRAGMA table_info(executions)")}
    where, params = [], []
    if run_group_id and 'run_group_id' in exec_columns:
        where.append("execution_id IN (SELECT execution_id FROM executions WHERE run_group_id = ?)")
        params.append(run_group_id)
    extra = [int(e) for e in (execution_ids or ()) if e is not None]
    if extra:
        where.append("execution_id IN (%s)" % ",".join("?" * len(extra)))
        params.extend(extra)
    if not where:
        return []
    wing_sql, wing_params = _wing_sql(wing_id, wing_name)
    rows = conn.execute(
        "SELECT result_id, execution_id, progress_info FROM results "
        "WHERE (%s) AND %s AND COALESCE(status, '') NOT IN ('SKIPPED', ?)"
        % (" OR ".join(where), wing_sql),
        params + wing_params + [SUPERSEDED]).fetchall()
    keep = {int(e) for e in (keep_execution_ids or ()) if e is not None}
    return [r for r in rows if r[1] not in keep]


def earlier_wing_results(db_path, run_group_id, wing_id, wing_name,
                         keep_execution_ids=(), execution_ids=()):
    """The executions holding a wing's earlier (still listed) results in a
    run: what a Resume's rerun of the wing will supersede once it saves.
    Read only."""
    from utils.evidence_db import file_uri          # a network share's path too
    conn = sqlite3.connect(file_uri(db_path) + "?mode=ro", uri=True, timeout=30)
    try:
        rows = _earlier_wing_rows(conn, run_group_id, wing_id, wing_name,
                                  keep_execution_ids, execution_ids)
        return sorted({r[1] for r in rows})
    finally:
        conn.close()


def _owns_rows(conn, execution_id):
    """True when the execution holds a results row other than a SKIPPED one
    (listed or not)."""
    try:
        return conn.execute("SELECT 1 FROM results WHERE execution_id = ? "
                            "AND COALESCE(status, '') != 'SKIPPED' LIMIT 1", (execution_id,)).fetchone() is not None
    except sqlite3.Error:
        return False


def _recount_executions(conn, execution_ids):
    """Each execution's totals from the results rows it still lists - and
    those of the other executions of their run groups that hold results:
    which of a wing's unfinished runs is listed can change with a new row
    (unlisted_unfinished_sql), so a sibling's totals can change with it."""
    ids = {int(e) for e in execution_ids if e is not None}
    if 'run_group_id' in _table_columns(conn, "executions") and ids:
        marks = ",".join("?" * len(ids))
        ids |= {r[0] for r in conn.execute(
            "SELECT DISTINCT x.execution_id FROM results x JOIN executions e ON e.execution_id = x.execution_id "
            "WHERE COALESCE(x.status, '') != 'SKIPPED' AND e.run_group_id IN ("
            f"SELECT run_group_id FROM executions WHERE execution_id IN ({marks}) "
            "AND COALESCE(run_group_id, '') != '')", sorted(ids))}
    listed_sql = not_skipped_sql(conn)
    for execution_id in sorted(ids):
        listed = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(total_matches), 0), COALESCE(SUM(total_records_scanned), 0) "
            "FROM results WHERE execution_id = ?" + listed_sql, (execution_id,)).fetchone()
        conn.execute("UPDATE executions SET total_wings = ?, total_matches = ?, total_records_scanned = ? "
                     "WHERE execution_id = ?", (listed[0], listed[1], listed[2], execution_id))


def mark_wing_results_failed(db_path, execution_ids, wing_id, wing_name, error):
    """A wing that failed inside the engine (D152-CEBAR3): its results rows
    in `execution_ids` are marked FAILED, never COMPLETED, with the error in
    progress_info and the matches each row really holds as its count. A
    FAILED row is never what supersedes an earlier run (supersede_wing_results).
    Returns how many rows were marked."""
    executions = sorted({int(e) for e in (execution_ids or ()) if e is not None})
    if not executions:
        return 0
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        if 'status' not in {row[1] for row in conn.execute("PRAGMA table_info(results)")}:
            return 0
        wing_sql, wing_params = _wing_sql(wing_id, wing_name)
        rows = conn.execute(
            "SELECT result_id, progress_info FROM results WHERE execution_id IN (%s) AND %s "
            "AND COALESCE(status, '') NOT IN ('SKIPPED', ?)" % (",".join("?" * len(executions)), wing_sql),
            executions + wing_params + [SUPERSEDED]).fetchall()
        stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='seconds')
        for result_id, info in rows:
            try:
                data = json.loads(info) if info else {}
            except (TypeError, ValueError):
                data = {'earlier': info}
            if not isinstance(data, dict):
                data = {'earlier': data}
            data['failed'] = {'error': str(error or 'failed'), 'at_utc': stamp}
            # the matches it really holds - a Behaviour Wing's hits are in
            # behaviour_hits, never in matches: its count is the engine's
            conn.execute("UPDATE results SET status = 'FAILED', progress_info = ?, "
                         "total_matches = CASE WHEN EXISTS (SELECT 1 FROM executions e "
                         "WHERE e.execution_id = results.execution_id AND e.engine_type = 'behavioural') "
                         "THEN total_matches ELSE "
                         "(SELECT COUNT(*) FROM matches m WHERE m.result_id = results.result_id) END "
                         "WHERE result_id = ?", (json.dumps(data), result_id))
        if rows:
            _recount_executions(conn, executions)
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def supersede_wing_results(db_path, run_group_id, wing_id, wing_name, replaced_by,
                           keep_execution_ids=(), execution_ids=(),
                           reason="Resume ran this wing again from its start"):
    """Mark a wing's earlier results in a run SUPERSEDED, once a Resume's
    rerun of the wing (execution `replaced_by`) has saved its own results
    row (D152-CEBAR3): COMPLETED, or PAUSED when it was stopped again.
    Nothing is marked when it has not - a rerun that failed (its row
    FAILED) or died before saving leaves the earlier partial run visible
    and resumable.

    The rows are those of this wing - by its id, or by its name when it has
    none - in the run group's executions (and in `execution_ids`), except
    `replaced_by` and the executions in `keep_execution_ids` (wings finished
    before the stop, and what this Resume has written). Each row keeps its
    counts and matches for the audit trail; its status and progress_info say
    it was superseded, and by which execution. Its execution's totals then
    count only the rows still listed, and the run's identity registry drops
    that execution's links for this wing (the rerun wrote its own). Returns
    the executions superseded.
    """
    if not replaced_by:
        return []
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        if 'status' not in {row[1] for row in conn.execute("PRAGMA table_info(results)")}:
            return []
        wing_sql, wing_params = _wing_sql(wing_id, wing_name)
        saved = conn.execute(
            "SELECT 1 FROM results WHERE execution_id = ? AND %s "
            "AND COALESCE(NULLIF(status, ''), 'COMPLETED') IN ('COMPLETED', 'PAUSED') LIMIT 1" % wing_sql,
            [int(replaced_by)] + wing_params).fetchone()
        if not saved:
            return []
        keep = set(keep_execution_ids or ()) | {int(replaced_by)}
        rows = _earlier_wing_rows(conn, run_group_id, wing_id, wing_name, keep, execution_ids)
        if not rows:
            return []
        stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='seconds')
        for result_id, _execution_id, info in rows:
            try:
                data = json.loads(info) if info else {}
            except (TypeError, ValueError):
                data = {'earlier': info}
            if not isinstance(data, dict):
                data = {'earlier': data}
            data['superseded'] = {'reason': reason, 'by_execution_id': int(replaced_by), 'at_utc': stamp}
            conn.execute("UPDATE results SET status = ?, progress_info = ? WHERE result_id = ?",
                         (SUPERSEDED, json.dumps(data), result_id))
        superseded = sorted({r[1] for r in rows})
        _recount_executions(conn, superseded)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'identity_wing_links'").fetchone():
            conn.execute("DELETE FROM identity_wing_links WHERE execution_id IN (%s) AND %s"
                         % (",".join("?" * len(superseded)), wing_sql), superseded + wing_params)
        conn.commit()
        return superseded
    finally:
        conn.close()


logger = logging.getLogger(__name__)


def _json_safe(obj):
    """Recursively make a value JSON-serializable.

    Feather metadata carries datetimes - timestamp ranges and health-check
    stamps - and `json.dumps` refuses them. Only one of the four places that
    serialize this dict handled it, so the other three raised as soon as they
    were actually reached.
    """
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(item) for item in obj]
    return obj



class StreamingMatchWriter:
    """
    Efficient streaming writer for correlation matches.
    
    Batches match inserts for better performance and lower memory usage.
    Matches are written directly to the database without holding them in memory.
    
    Usage:
        >>> writer = StreamingMatchWriter(db_path, batch_size=1000)
        >>> result_id = writer.create_result(execution_id, wing_id, wing_name)
        >>> for match in matches:
        ... writer.write_match(result_id, match)
        >>> writer.flush() # Write any remaining matches
        >>> writer.close()
    """
    
    def __init__(self, db_path: str, batch_size: int = 1000):
        """
        Initialize streaming writer.
        
        Args:
            db_path: Path to SQLite database
            batch_size: Number of matches to batch before writing
        """
        self.db_path = db_path
        self.batch_size = batch_size
        self.conn = sqlite3.connect(db_path)
        self.conn.execute("PRAGMA journal_mode=WAL") # Better concurrent access
        self.conn.execute("PRAGMA synchronous=NORMAL") # Faster writes
        self._batch = []
        self._total_written = 0
        
        # Ensure schema exists
        self._ensure_schema()
    
    def _ensure_schema(self):
        """Ensure required tables exist for streaming writes"""
        cursor = self.conn.cursor()
        
        # Create results table if not exists
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS results (
                result_id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id INTEGER,
                wing_id TEXT NOT NULL,
                wing_name TEXT NOT NULL,
                total_matches INTEGER,
                feathers_processed INTEGER,
                total_records_scanned INTEGER,
                duplicates_prevented INTEGER,
                matches_failed_validation INTEGER,
                execution_duration_seconds REAL,
                anchor_feather_id TEXT,
                anchor_selection_reason TEXT,
                filters_applied TEXT,
                feather_metadata TEXT,
                status TEXT DEFAULT 'COMPLETED',
                progress_info TEXT
            )
        """)
        
        # Migration: Add new columns if they don't exist (for existing databases).
        # Use sqlite3.OperationalError specifically so genuine bugs (e.g.
        # KeyboardInterrupt, MemoryError) aren't silently swallowed.
        try:
            cursor.execute("SELECT feather_metadata FROM results LIMIT 1")
        except sqlite3.OperationalError:
            try:
                cursor.execute("ALTER TABLE results ADD COLUMN feather_metadata TEXT")
                print("[Database] Migration: Added feather_metadata column to results table")
            except sqlite3.OperationalError:
                pass # Column might already exist or table doesn't exist yet

        try:
            cursor.execute("SELECT status FROM results LIMIT 1")
        except sqlite3.OperationalError:
            try:
                cursor.execute("ALTER TABLE results ADD COLUMN status TEXT DEFAULT 'COMPLETED'")
                print("[Database] Migration: Added status column to results table")
            except sqlite3.OperationalError:
                pass

        try:
            cursor.execute("SELECT progress_info FROM results LIMIT 1")
        except sqlite3.OperationalError:
            try:
                cursor.execute("ALTER TABLE results ADD COLUMN progress_info TEXT")
                print("[Database] Migration: Added progress_info column to results table")
            except sqlite3.OperationalError:
                pass # Column might already exist or table doesn't exist yet
        
        # Create matches table if not exists
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS matches (
                match_id TEXT PRIMARY KEY,
                result_id INTEGER,
                timestamp TEXT,
                match_score REAL,
                confidence_score REAL,
                confidence_category TEXT,
                feather_count INTEGER,
                time_spread_seconds REAL,
                anchor_feather_id TEXT,
                anchor_artifact_type TEXT,
                matched_application TEXT,
                matched_file_path TEXT,
                matched_event_id TEXT,
                is_duplicate BOOLEAN,
                weighted_score_value REAL,
                weighted_score_interpretation TEXT,
                feather_records TEXT,
                score_breakdown TEXT,
                anchor_start_time TEXT,
                anchor_end_time TEXT,
                anchor_record_count INTEGER,
                semantic_data TEXT
            )
        """)
        
        # Create feather_metadata table if not exists
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feather_metadata (
                metadata_id INTEGER PRIMARY KEY AUTOINCREMENT,
                result_id INTEGER,
                feather_id TEXT,
                artifact_type TEXT,
                database_path TEXT,
                total_records INTEGER,
                identities_extracted INTEGER DEFAULT 0,
                identities_found INTEGER DEFAULT 0,
                FOREIGN KEY (result_id) REFERENCES results(result_id)
            )
        """)
        
        # Create indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_execution ON results(execution_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_matches_result ON matches(result_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_feather_metadata_result ON feather_metadata(result_id)")
        
        self.conn.commit()
    
    def create_result(self, execution_id: int, wing_id: str, wing_name: str,
                     feathers_processed: int = 0, total_records_scanned: int = 0) -> int:
        """
        Create a result record and return its ID.
        
        Args:
            execution_id: Parent execution ID
            wing_id: Wing identifier
            wing_name: Wing name
            feathers_processed: Number of feathers processed
            total_records_scanned: Total records scanned
        
        Returns:
            result_id: Database ID for this result
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            INSERT INTO results (
                execution_id, wing_id, wing_name, total_matches,
                feathers_processed, total_records_scanned, duplicates_prevented,
                matches_failed_validation, execution_duration_seconds,
                anchor_feather_id, anchor_selection_reason, filters_applied
            ) VALUES (?, ?, ?, 0, ?, ?, 0, 0, 0, '', '', '{}')
        """, (execution_id, wing_id, wing_name, feathers_processed, total_records_scanned))
        self.conn.commit()
        return cursor.lastrowid
    
    def write_match(self, result_id: int, match: CorrelationMatch):
        """
        Write a match to the batch buffer.
        
        Args:
            result_id: Parent result ID
            match: CorrelationMatch to write
        """
        # Extract weighted score information
        weighted_score_value = None
        weighted_score_interpretation = None
        if match.weighted_score and isinstance(match.weighted_score, dict):
            weighted_score_value = match.weighted_score.get('score')
            weighted_score_interpretation = match.weighted_score.get('interpretation')
        
        # Extract anchor metadata (added by identity engine)
        anchor_start_time = getattr(match, 'anchor_start_time', None)
        anchor_end_time = getattr(match, 'anchor_end_time', None)
        anchor_record_count = getattr(match, 'anchor_record_count', None)
        
        # Extract semantic data
        semantic_data = getattr(match, 'semantic_data', None)
        
        # Add to batch
        self._batch.append((
            match.match_id,
            result_id,
            match.timestamp,
            match.match_score,
            match.confidence_score,
            match.confidence_category,
            match.feather_count,
            match.time_spread_seconds,
            match.anchor_feather_id,
            match.anchor_artifact_type,
            match.matched_application,
            match.matched_file_path,
            match.matched_event_id,
            match.is_duplicate,
            weighted_score_value,
            weighted_score_interpretation,
            json.dumps(match.feather_records),
            json.dumps(match.score_breakdown) if match.score_breakdown else None,
            anchor_start_time,
            anchor_end_time,
            anchor_record_count,
            json.dumps(semantic_data) if semantic_data else None
        ))
        
        # Flush if batch is full
        if len(self._batch) >= self.batch_size:
            self._flush_batch()
    
    def _flush_batch(self):
        """Write batch to database"""
        if not self._batch:
            return
        
        cursor = self.conn.cursor()
        cursor.executemany("""
            INSERT INTO matches (
                match_id, result_id, timestamp, match_score, confidence_score,
                confidence_category, feather_count, time_spread_seconds,
                anchor_feather_id, anchor_artifact_type, matched_application,
                matched_file_path, matched_event_id, is_duplicate,
                weighted_score_value, weighted_score_interpretation,
                feather_records, score_breakdown,
                anchor_start_time, anchor_end_time, anchor_record_count,
                semantic_data
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, self._batch)
        self.conn.commit()
        
        self._total_written += len(self._batch)
        self._batch = []
    
    def flush(self):
        """Flush any remaining matches in the batch"""
        self._flush_batch()
    
    def update_result_count(self, result_id: int, total_matches: int, 
                           execution_duration: float = 0.0,
                           duplicates_prevented: int = 0,
                           feather_metadata: dict = None):
        """
        Update result record with final counts.
        
        Args:
            result_id: Result ID to update
            total_matches: Final match count
            execution_duration: Execution duration in seconds
            duplicates_prevented: Number of duplicates prevented
            feather_metadata: Feather metadata dictionary
        """
        cursor = self.conn.cursor()
        
        # Serialize feather_metadata to JSON if provided
        feather_metadata_json = None
        if feather_metadata:
            feather_metadata_json = json.dumps(_json_safe(feather_metadata))
        
        cursor.execute("""
            UPDATE results SET 
                total_matches = ?,
                execution_duration_seconds = ?,
                duplicates_prevented = ?,
                feather_metadata = ?
            WHERE result_id = ?
        """, (total_matches, execution_duration, duplicates_prevented, feather_metadata_json, result_id))
        
        # Also save to feather_metadata table for backwards compatibility
        if feather_metadata:
            for feather_id, metadata in feather_metadata.items():
                cursor.execute("""
                    INSERT OR REPLACE INTO feather_metadata (
                        result_id, feather_id, artifact_type, database_path, total_records
                    ) VALUES (?, ?, ?, ?, ?)
                """, (
                    result_id,
                    feather_id,
                    metadata.get('artifact_type', ''),
                    metadata.get('database_path', ''),
                    metadata.get('records_processed', metadata.get('total_records', 0))
                ))
        
        self.conn.commit()
    
    def update_result_counts(self, result_id: int, total_matches: int,
                            feathers_processed: int = 0,
                            total_records_scanned: int = 0,
                            status: str = "COMPLETED",
                            progress_info: dict = None):
        """
        Update result record with final counts and status (enhanced for pause/resume).
        
        Args:
            result_id: Result ID to update
            total_matches: Final match count
            feathers_processed: Number of feathers processed
            total_records_scanned: Total records scanned
            status: Execution status (COMPLETED, PAUSED, FAILED)
            progress_info: Additional progress information for resume capability
        """
        cursor = self.conn.cursor()
        
        # Convert progress_info to JSON string if provided
        progress_json = None
        if progress_info:
            import json
            progress_json = json.dumps(progress_info)
        
        cursor.execute("""
            UPDATE results SET 
                total_matches = ?,
                feathers_processed = ?,
                total_records_scanned = ?,
                status = ?,
                progress_info = ?
            WHERE result_id = ?
        """, (total_matches, feathers_processed, total_records_scanned, status, progress_json, result_id))
        self.conn.commit()
    
    def get_total_written(self) -> int:
        """Get total number of matches written"""
        return self._total_written
    
    def get_paused_executions(self) -> List[Dict[str, Any]]:
        """Get list of paused executions that can be resumed"""
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT DISTINCT e.execution_id, e.run_name, e.pipeline_name, e.start_time,
                   r.progress_info, r.wing_name, r.total_matches
            FROM executions e
            JOIN results r ON e.execution_id = r.execution_id
            WHERE r.status = 'PAUSED'
            ORDER BY e.start_time DESC
        """)
        
        columns = [desc[0] for desc in cursor.description]
        paused_executions = []
        
        for row in cursor.fetchall():
            execution_data = dict(zip(columns, row))

            # Parse progress info if available
            if execution_data['progress_info']:
                import json
                try:
                    execution_data['progress_details'] = json.loads(execution_data['progress_info'])
                except (json.JSONDecodeError, TypeError):
                    execution_data['progress_details'] = {}
            else:
                execution_data['progress_details'] = {}

            paused_executions.append(execution_data)
        
        return paused_executions
    
    def close(self):
        """Close database connection"""
        self.flush()
        if self.conn:
            self.conn.close()
    
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


# The file beside correlation_results.db that holds the case's key for
# signal alert refs (round CE48-4, review of bce6776 M-2)
SIGNAL_REF_KEY_FILE = "signal_ref.key"


class SignalRefKeyDamaged(Exception):
    """The case's signal ref key file exists but holds no key."""

    def __init__(self, path, reason=""):
        self.path = path
        super().__init__("the secret key file for signals %s holds no readable key (%s)" % (path, reason))


class ResultsDatabase:
    """
    SQLite database for storing correlation results.
    
    This class manages a SQLite database that stores correlation execution results
    in a structured format, enabling efficient querying and viewing of results.
    
    Database Schema:
        executions: Pipeline execution metadata
        results: Wing-level correlation results
        matches: Individual correlation matches
    
    Usage:
        >>> db = ResultsDatabase("correlation_results.db")
        >>> execution_id = db.save_execution(pipeline_name, execution_time, results, output_dir)
        >>> recent = db.get_recent_executions(limit=10)
        >>> db.close()
    """
    
    def __init__(self, db_path: str):
        """
        Initialize database connection and create schema.
        
        Args:
            db_path: Path to SQLite database file (will be created if doesn't exist)
        """
        self.db_path = Path(db_path)
        self.conn = None
        self._create_schema()
    
    def _create_schema(self):
        """Create database schema if it doesn't exist"""
        # Use longer timeout (30 seconds) and enable WAL mode for better concurrency
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        cursor = self.conn.cursor()
        
        # Enable WAL mode for better concurrent access
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000") # 30 seconds in milliseconds
        
        # Executions table - stores pipeline execution metadata
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS executions (
                execution_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_name TEXT NOT NULL,
                pipeline_name TEXT NOT NULL,
                execution_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                execution_duration_seconds REAL,
                total_wings INTEGER,
                total_matches INTEGER,
                total_records_scanned INTEGER,
                output_directory TEXT,
                case_name TEXT,
                investigator TEXT,
                errors TEXT,
                warnings TEXT,
                engine_type TEXT DEFAULT 'time_based',
                wing_config_json TEXT,
                pipeline_config_json TEXT,
                time_period_start TEXT,
                time_period_end TEXT,
                identity_filters_json TEXT,
                run_number INTEGER DEFAULT 1,
                run_group_id TEXT
            )
        """)
        
        # Results table - stores wing-level results
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS results (
                result_id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id INTEGER,
                wing_id TEXT NOT NULL,
                wing_name TEXT NOT NULL,
                total_matches INTEGER,
                feathers_processed INTEGER,
                total_records_scanned INTEGER,
                duplicates_prevented INTEGER,
                matches_failed_validation INTEGER,
                execution_duration_seconds REAL,
                anchor_feather_id TEXT,
                anchor_selection_reason TEXT,
                filters_applied TEXT,
                feather_metadata TEXT,
                status TEXT DEFAULT 'COMPLETED',
                progress_info TEXT,
                FOREIGN KEY (execution_id) REFERENCES executions(execution_id)
            )
        """)
        
        # Matches table - stores individual correlation matches
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS matches (
                match_id TEXT PRIMARY KEY,
                result_id INTEGER,
                timestamp TEXT,
                match_score REAL,
                confidence_score REAL,
                confidence_category TEXT,
                feather_count INTEGER,
                time_spread_seconds REAL,
                anchor_feather_id TEXT,
                anchor_artifact_type TEXT,
                matched_application TEXT,
                matched_file_path TEXT,
                matched_event_id TEXT,
                is_duplicate BOOLEAN,
                weighted_score_value REAL,
                weighted_score_interpretation TEXT,
                feather_records TEXT,
                score_breakdown TEXT,
                anchor_start_time TEXT,
                anchor_end_time TEXT,
                anchor_record_count INTEGER,
                semantic_data TEXT,
                compressed BOOLEAN DEFAULT 0,
                FOREIGN KEY (result_id) REFERENCES results(result_id)
            )
        """)
        
        # Feather metadata table - stores feather information per result
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feather_metadata (
                metadata_id INTEGER PRIMARY KEY AUTOINCREMENT,
                result_id INTEGER,
                feather_id TEXT,
                artifact_type TEXT,
                database_path TEXT,
                total_records INTEGER,
                identities_extracted INTEGER DEFAULT 0,
                identities_found INTEGER DEFAULT 0,
                FOREIGN KEY (result_id) REFERENCES results(result_id)
            )
        """)

        # Cross-wing identity registry — maintained incrementally by
        # identity_run_reconciler as each identity wing of a run finishes.
        # A main identity is unique per run group; sub-identities (variants)
        # hang off it; wing links record which wing(s) discovered each.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS run_identities (
                identity_pk INTEGER PRIMARY KEY AUTOINCREMENT,
                run_group_id TEXT NOT NULL,
                identity_key TEXT NOT NULL,
                display_name TEXT,
                identity_type TEXT DEFAULT 'name',
                first_wing_name TEXT,
                first_execution_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(run_group_id, identity_key)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS run_sub_identities (
                sub_pk INTEGER PRIMARY KEY AUTOINCREMENT,
                identity_pk INTEGER NOT NULL,
                sub_key TEXT NOT NULL,
                display_name TEXT,
                first_wing_name TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(identity_pk, sub_key),
                FOREIGN KEY (identity_pk) REFERENCES run_identities(identity_pk)
            )
        """)
        # NOTE: no SQL UNIQUE across (identity_pk, sub_pk, wing_name,
        # execution_id) — SQLite treats NULL sub_pk values as distinct, so
        # main-level links would never dedupe. The reconciler dedupes in
        # Python (SELECT with "sub_pk IS ?" then INSERT/UPDATE).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS identity_wing_links (
                link_id INTEGER PRIMARY KEY AUTOINCREMENT,
                identity_pk INTEGER NOT NULL,
                sub_pk INTEGER,
                wing_id TEXT,
                wing_name TEXT NOT NULL,
                execution_id INTEGER,
                match_count INTEGER DEFAULT 0,
                FOREIGN KEY (identity_pk) REFERENCES run_identities(identity_pk),
                FOREIGN KEY (sub_pk) REFERENCES run_sub_identities(sub_pk)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_run_identities_group ON run_identities(run_group_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_iwl_identity ON identity_wing_links(identity_pk)")
        
        # Create indexes for faster queries
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_execution ON results(execution_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_wing ON results(wing_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_matches_result ON matches(result_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_matches_timestamp ON matches(timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_matches_score ON matches(match_score)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_matches_application ON matches(matched_application)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_feather_metadata_result ON feather_metadata(result_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_executions_engine ON executions(engine_type)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_executions_time ON executions(execution_time)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_executions_pipeline ON executions(pipeline_name)")

        self._create_behaviour_schema(cursor)
        self._create_signal_schema(cursor)

        self.conn.commit()
        
        # Migration: Add new columns to existing databases
        self._migrate_schema(cursor)
        
        print(f"[Database] Schema created/verified: {self.db_path}")
    
    def _migrate_schema(self, cursor):
        """
        Add new columns to existing tables if they don't exist.
        This handles upgrading existing databases to the new schema.
        """
        # Check if anchor metadata columns exist in matches table
        cursor.execute("PRAGMA table_info(matches)")
        existing_columns = {row[1] for row in cursor.fetchall()}
        
        # Add anchor_start_time if missing
        if 'anchor_start_time' not in existing_columns:
            try:
                cursor.execute("ALTER TABLE matches ADD COLUMN anchor_start_time TEXT")
                print("[Database] Migration: Added anchor_start_time column")
            except Exception as e:
                pass # Column might already exist
        
        # Add anchor_end_time if missing
        if 'anchor_end_time' not in existing_columns:
            try:
                cursor.execute("ALTER TABLE matches ADD COLUMN anchor_end_time TEXT")
                print("[Database] Migration: Added anchor_end_time column")
            except Exception as e:
                pass
        
        # Add anchor_record_count if missing
        if 'anchor_record_count' not in existing_columns:
            try:
                cursor.execute("ALTER TABLE matches ADD COLUMN anchor_record_count INTEGER")
                print("[Database] Migration: Added anchor_record_count column")
            except Exception as e:
                pass
        
        # Add semantic_data if missing
        if 'semantic_data' not in existing_columns:
            try:
                cursor.execute("ALTER TABLE matches ADD COLUMN semantic_data TEXT")
                print("[Database] Migration: Added semantic_data column")
            except Exception as e:
                pass
        
        # Check if feather_metadata column exists in results table
        cursor.execute("PRAGMA table_info(results)")
        results_columns = {row[1] for row in cursor.fetchall()}
        
        # Add feather_metadata if missing
        if 'feather_metadata' not in results_columns:
            try:
                cursor.execute("ALTER TABLE results ADD COLUMN feather_metadata TEXT")
                print("[Database] Migration: Added feather_metadata column to results table")
            except Exception as e:
                pass # Column might already exist
        
        # Add compressed flag if missing (for feather_records compression)
        if 'compressed' not in existing_columns:
            try:
                cursor.execute("ALTER TABLE matches ADD COLUMN compressed BOOLEAN DEFAULT 0")
                print("[Database] Migration: Added compressed column for feather_records compression")
            except Exception as e:
                pass
        
        # Check if run_name and run_number columns exist in executions table
        cursor.execute("PRAGMA table_info(executions)")
        exec_columns = {row[1] for row in cursor.fetchall()}

        # Add run_group_id if missing (links per-wing executions of one run).
        # The index lives here (not _create_schema's index block) because on
        # legacy DBs the column only exists after this ALTER runs.
        if 'run_group_id' not in exec_columns:
            try:
                cursor.execute("ALTER TABLE executions ADD COLUMN run_group_id TEXT")
                print("[Database] Migration: Added run_group_id column to executions table")
            except Exception as e:
                pass
        try:
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_executions_run_group ON executions(run_group_id)")
        except Exception as e:
            pass
        
        # Add run_name if missing
        if 'run_name' not in exec_columns:
            try:
                cursor.execute("ALTER TABLE executions ADD COLUMN run_name TEXT")
                print("[Database] Migration: Added run_name column")
                # Update existing records with generated run names
                cursor.execute("""
                    UPDATE executions 
                    SET run_name = engine_type || '_Run_' || execution_id || '_' || 
                                   strftime('%Y%m%d_%H%M%S', execution_time)
                    WHERE run_name IS NULL
                """)
            except Exception as e:
                pass
        
        # Add run_number if missing
        if 'run_number' not in exec_columns:
            try:
                cursor.execute("ALTER TABLE executions ADD COLUMN run_number INTEGER DEFAULT 1")
                print("[Database] Migration: Added run_number column")
            except Exception as e:
                pass
        
        # Check if identities_found column exists in feather_metadata table
        cursor.execute("PRAGMA table_info(feather_metadata)")
        feather_meta_columns = {row[1] for row in cursor.fetchall()}
        
        # Add identities_found if missing (for tracking identities that participated in matches)
        if 'identities_found' not in feather_meta_columns:
            try:
                cursor.execute("ALTER TABLE feather_metadata ADD COLUMN identities_found INTEGER DEFAULT 0")
                print("[Database] Migration: Added identities_found column to feather_metadata table")
            except Exception as e:
                pass
        
        # Check if identities_extracted column exists in feather_metadata table
        cursor.execute("PRAGMA table_info(feather_metadata)")
        feather_meta_columns = {row[1] for row in cursor.fetchall()}
        
        # Add identities_extracted if missing
        if 'identities_extracted' not in feather_meta_columns:
            try:
                cursor.execute("ALTER TABLE feather_metadata ADD COLUMN identities_extracted INTEGER DEFAULT 0")
                print("[Database] Migration: Added identities_extracted column to feather_metadata table")
            except Exception as e:
                pass # Column might already exist
                pass
        
        self.conn.commit()
    
    def _generate_run_name(self, engine_type: str, pipeline_name: str = None) -> tuple:
        """
        Generate a unique run name with timestamp and run number.
        
        Args:
            engine_type: Engine type ("time_based" or "identity_based")
            pipeline_name: Optional pipeline name
            
        Returns:
            Tuple of (run_name, run_number)
        """
        cursor = self.conn.cursor()
        
        # Get the next run number for this engine type
        cursor.execute("""
            SELECT COALESCE(MAX(run_number), 0) + 1 
            FROM executions 
            WHERE engine_type = ?
        """, (engine_type,))
        run_number = cursor.fetchone()[0]
        
        # Generate timestamp
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        # Create run name. The prefix comes from the registry: comparing with
        # "time_based" alone named every time_window_scanning run "Identity_".
        from . import engine_registry
        engine_prefix = engine_registry.run_prefix(engine_type)
        if pipeline_name:
            run_name = f"{engine_prefix}_{pipeline_name}_Run{run_number:03d}_{timestamp}"
        else:
            run_name = f"{engine_prefix}_Run{run_number:03d}_{timestamp}"
        
        return run_name, run_number
    
    def create_execution_placeholder(self, pipeline_name: str, output_dir: str,
                                    case_name: str = "", investigator: str = "",
                                    engine_type: str = "identity_based",
                                    wing_config: Dict[str, Any] = None,
                                    pipeline_config: Dict[str, Any] = None,
                                    time_period_start: str = None,
                                    time_period_end: str = None,
                                    identity_filters: List[str] = None,
                                    run_group_id: str = None) -> int:
        """
        Create execution record placeholder before wing execution for streaming support.

        Returns:
            execution_id: Database ID for this execution
        """
        cursor = self.conn.cursor()

        # Generate unique run name
        run_name, run_number = self._generate_run_name(engine_type, pipeline_name)

        # Insert execution record with placeholder values
        cursor.execute("""
            INSERT INTO executions (
                run_name, run_number, pipeline_name, execution_duration_seconds, total_wings,
                total_matches, total_records_scanned, output_directory,
                case_name, investigator, errors, warnings,
                engine_type, wing_config_json, pipeline_config_json,
                time_period_start, time_period_end, identity_filters_json,
                run_group_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            run_name,
            run_number,
            pipeline_name,
            0.0, # Placeholder - will be updated
            0, # Placeholder - will be updated
            0, # Placeholder - will be updated
            0, # Placeholder - will be updated
            output_dir,
            case_name,
            investigator,
            json.dumps([]), # Empty errors initially
            json.dumps([]), # Empty warnings initially
            engine_type,
            json.dumps(wing_config) if wing_config else None,
            json.dumps(pipeline_config) if pipeline_config else None,
            time_period_start,
            time_period_end,
            json.dumps(identity_filters) if identity_filters else None,
            run_group_id
        ))
        
        execution_id = cursor.lastrowid
        self.conn.commit()
        
        print(f"[Database] Created execution '{run_name}' (ID: {execution_id}) for streaming")
        return execution_id
    
    def record_skipped_wing(self, execution_id: int, skip: Dict[str, Any]) -> int:
        """A `results` row with status SKIPPED for a Wing the engine did not run.

        ``skip`` carries wing_id, wing_name, wing_category, engine_type and the
        one-line reason (engine_registry.wing_skip_message), kept in
        ``progress_info`` so the run's accounting names every Wing it was
        given, run or not.
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            INSERT INTO results (
                execution_id, wing_id, wing_name, total_matches,
                feathers_processed, total_records_scanned, duplicates_prevented,
                matches_failed_validation, execution_duration_seconds,
                filters_applied, feather_metadata, status, progress_info
            ) VALUES (?, ?, ?, 0, 0, 0, 0, 0, 0.0, ?, ?, 'SKIPPED', ?)
        """, (
            execution_id,
            skip.get('wing_id') or '',
            skip.get('wing_name') or '',
            json.dumps({}),
            json.dumps({}),
            json.dumps({
                'skip_reason': skip.get('reason', ''),
                'wing_category': skip.get('wing_category'),
                'engine_type': skip.get('engine_type'),
            }),
        ))
        self.conn.commit()
        return cursor.lastrowid

    def update_execution_stats(self, execution_id: int, execution_duration: float = 0.0,
                               total_matches: int = 0, total_records_scanned: int = 0,
                               errors: List[str] = None, warnings: List[str] = None):
        """
        Update execution record with final statistics after streaming completes.
        
        Args:
            execution_id: Execution ID to update
            execution_duration: Total execution duration in seconds
            total_matches: Total number of matches
            total_records_scanned: Total records scanned
            errors: List of error messages
            warnings: List of warning messages
        """
        cursor = self.conn.cursor()

        # Derive the totals from the `results` rows this execution summarises,
        # rather than trusting whatever the caller passed.
        #
        # The execution row is the first thing an analyst opens, and it was
        # wrong about its own run: `total_matches`, `total_wings` and
        # `total_records_scanned` all read 0 while `results` held 127,226
        # matches for one wing. `total_wings` was never written by this method
        # at all, and the other two were only as good as the argument supplied.
        # Computing them from the child rows means the summary cannot disagree
        # with what it summarises.
        derived_matches = derived_wings = derived_scanned = None
        try:
            row = cursor.execute("""
                SELECT COUNT(*), COALESCE(SUM(total_matches), 0),
                       COALESCE(SUM(total_records_scanned), 0)
                FROM results WHERE execution_id = ?""" + not_skipped_sql(self.conn) + """
            """, (execution_id,)).fetchone()
            # an execution whose rows are all unlisted (a wing's unfinished
            # run another one of its runs stands for) totals 0, not the
            # caller's figures
            if row and (row[0] or _owns_rows(self.conn, execution_id)):
                derived_wings, derived_matches, derived_scanned = row[0], row[1], row[2]
        except sqlite3.Error as e:
            # An older database without the column shape - fall back to the
            # caller's values rather than losing the update entirely.
            logger.debug("Could not derive execution totals from results: %s", e)

        if derived_matches is not None:
            final_matches, final_scanned, final_wings = (
                derived_matches, derived_scanned, derived_wings)
        else:
            # This execution owns no results rows.
            #
            # The pipeline creates one execution per wing (linked by
            # run_group_id) but finalises only the LAST one, passing the sum of
            # every wing. So the last execution was being stamped with a total
            # it did not own while the execution that DID own the results kept
            # reporting 0 - on the reference case, execution 2 claimed 2,378
            # matches owning none, and execution 1 owned 2,357 and said 0.
            #
            # Writing someone else's total here would make that worse, so the
            # caller's figures are only used when there is genuinely nothing to
            # derive from, and the run-group pass below fixes the siblings.
            final_matches, final_scanned, final_wings = (
                total_matches, total_records_scanned, 0)
            if total_matches:
                logger.info(
                    "Execution %s owns no results rows; recording the caller's "
                    "totals and reconciling the rest of the run group",
                    execution_id)

        cursor.execute("""
            UPDATE executions SET
                execution_duration_seconds = ?,
                total_matches = ?,
                total_wings = ?,
                total_records_scanned = ?,
                errors = ?,
                warnings = ?
            WHERE execution_id = ?
        """, (
            execution_duration,
            final_matches,
            final_wings,
            final_scanned,
            json.dumps(errors) if errors else None,
            json.dumps(warnings) if warnings else None,
            execution_id
        ))
        self.conn.commit()
        print(f"[Database] Updated execution {execution_id} stats: "
              f"{final_matches:,} matches across {final_wings} wing(s), "
              f"{final_scanned:,} records scanned")

        self.reconcile_run_group(execution_id)

    def reconcile_run_group(self, execution_id: int) -> int:
        """Make every execution in this run group agree with its own results.

        One run creates one execution per wing, tied together by
        `run_group_id`, but only the last of them is finalised. Its siblings
        keep whatever they were inserted with - zeros - even though they own
        the results rows and the matches. An analyst opening the run sees an
        execution claiming thousands of matches next to ones claiming none,
        and neither figure describes what that execution actually holds.

        Each sibling is recomputed from the results rows it owns. Returns how
        many rows were corrected, so a caller can tell whether the run was
        already consistent.
        """
        cursor = self.conn.cursor()
        try:
            row = cursor.execute(
                "SELECT run_group_id FROM executions WHERE execution_id = ?",
                (execution_id,)).fetchone()
        except sqlite3.Error:
            return 0
        if not row or not row[0]:
            return 0

        try:
            siblings = cursor.execute(
                "SELECT execution_id FROM executions WHERE run_group_id = ? "
                "AND execution_id != ?", (row[0], execution_id)).fetchall()
        except sqlite3.Error:
            return 0

        corrected = 0
        for (sibling_id,) in siblings:
            try:
                totals = cursor.execute("""
                    SELECT COUNT(*), COALESCE(SUM(total_matches), 0),
                           COALESCE(SUM(total_records_scanned), 0)
                    FROM results WHERE execution_id = ?""" + not_skipped_sql(self.conn) + """
                """, (sibling_id,)).fetchone()
            except sqlite3.Error:
                continue
            if not totals or not (totals[0] or _owns_rows(self.conn, sibling_id)):
                continue
            cursor.execute("""
                UPDATE executions
                SET total_wings = ?, total_matches = ?, total_records_scanned = ?
                WHERE execution_id = ?
            """, (totals[0], totals[1], totals[2], sibling_id))
            corrected += 1
            print(f"[Database] Reconciled execution {sibling_id}: "
                  f"{totals[1]:,} matches across {totals[0]} wing(s)")
        if corrected:
            self.conn.commit()
        return corrected

    def save_execution(self, pipeline_name: str, execution_time: float, 
                      results: List[CorrelationResult], output_dir: str,
                      case_name: str = "", investigator: str = "",
                      errors: List[str] = None, warnings: List[str] = None,
                      engine_type: str = "time_based",
                      wing_config: Dict[str, Any] = None,
                      pipeline_config: Dict[str, Any] = None,
                      time_period_start: str = None,
                      time_period_end: str = None,
                      identity_filters: List[str] = None,
                      run_group_id: str = None) -> int:
        """
        Save pipeline execution and all results to database.
        
        Args:
            pipeline_name: Name of the pipeline that was executed
            execution_time: Total execution time in seconds
            results: List of CorrelationResult objects
            output_dir: Output directory path
            case_name: Case name (optional)
            investigator: Investigator name (optional)
            errors: List of error messages (optional)
            warnings: List of warning messages (optional)
            engine_type: Engine type used ("time_based" or "identity_based")
            wing_config: Wing configuration dictionary (optional)
            pipeline_config: Pipeline configuration dictionary (optional)
            time_period_start: Time period filter start (ISO format, optional)
            time_period_end: Time period filter end (ISO format, optional)
            identity_filters: List of identity filter patterns (optional)
        
        Returns:
            execution_id: Database ID for this execution
        """
        cursor = self.conn.cursor()
        
        total_matches = sum(r.total_matches for r in results)
        total_records = sum(r.total_records_scanned for r in results)
        
        # Check if we already have an execution_id from streaming (stored in results)
        existing_execution_id = None
        if results and hasattr(results[0], '_result_id'):
            # Query to find execution_id from result_id
            cursor.execute("SELECT execution_id FROM results WHERE result_id = ?", (results[0]._result_id,))
            row = cursor.fetchone()
            if row and row[0] > 0:
                existing_execution_id = row[0]
        
        if existing_execution_id:
            # Update existing execution record
            cursor.execute("""
                UPDATE executions SET
                    execution_duration_seconds = ?,
                    total_wings = ?,
                    total_matches = ?,
                    total_records_scanned = ?,
                    errors = ?,
                    warnings = ?
                WHERE execution_id = ?
            """, (
                execution_time,
                len(results),
                total_matches,
                total_records,
                json.dumps(errors or []),
                json.dumps(warnings or []),
                existing_execution_id
            ))
            execution_id = existing_execution_id
            
            # Get run name for logging
            cursor.execute("SELECT run_name FROM executions WHERE execution_id = ?", (execution_id,))
            row = cursor.fetchone()
            run_name = row[0] if row else f"execution_{execution_id}"
            print(f"[Database] Updated execution '{run_name}' (ID: {execution_id}) with final results")
        else:
            # Generate unique run name
            run_name, run_number = self._generate_run_name(engine_type, pipeline_name)
            
            # Insert new execution record
            cursor.execute("""
                INSERT INTO executions (
                    run_name, run_number, pipeline_name, execution_duration_seconds, total_wings,
                    total_matches, total_records_scanned, output_directory,
                    case_name, investigator, errors, warnings,
                    engine_type, wing_config_json, pipeline_config_json,
                    time_period_start, time_period_end, identity_filters_json,
                    run_group_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                run_name,
                run_number,
                pipeline_name,
                execution_time,
                len(results),
                total_matches,
                total_records,
                output_dir,
                case_name,
                investigator,
                json.dumps(errors or []),
                json.dumps(warnings or []),
                engine_type,
                json.dumps(wing_config) if wing_config else None,
                json.dumps(pipeline_config) if pipeline_config else None,
                time_period_start,
                time_period_end,
                json.dumps(identity_filters) if identity_filters else None,
                run_group_id
            ))
            
            execution_id = cursor.lastrowid
            print(f"[Database] Saved execution '{run_name}' (ID: {execution_id})")
        
        print(f"[Database] - Engine: {engine_type}")
        if time_period_start or time_period_end:
            print(f"[Database] - Time Filter: {time_period_start} to {time_period_end}")
        if identity_filters:
            print(f"[Database] - Identity Filters: {', '.join(identity_filters)}")
        print(f"[Database] - {len(results)} wings, {total_matches:,} total matches")
        
        # Save each result
        for i, result in enumerate(results, 1):
            print(f"[Database] - Saving wing {i}/{len(results)}: {result.wing_name} ({result.total_matches:,} matches)")
            self.save_result(execution_id, result)
        
        self.conn.commit()
        return execution_id
    
    def save_result(self, execution_id: int, result: CorrelationResult):
        """
        Save a single wing result and all its matches.
        
        If the result was already streamed to the database (has _result_id set),
        this will update the existing result record and link it to the new execution,
        rather than creating a duplicate.
        
        Args:
            execution_id: Parent execution ID
            result: CorrelationResult object to save
        """
        cursor = self.conn.cursor()
        
        # Check if this result was already streamed to the database
        # In streaming mode, matches are written directly with a result_id
        streamed_result_id = getattr(result, '_result_id', 0)
        
        if streamed_result_id > 0:
            # Result was streamed - update the existing result record to link to this execution
            print(f"[Database] Result was streamed (result_id={streamed_result_id}) - updating execution link")
            
            # Serialize feather_metadata to JSON
            feather_metadata_json = None
            if result.feather_metadata:
                feather_metadata_json = json.dumps(_json_safe(result.feather_metadata))
            
            # Update the existing result record to point to the new execution
            cursor.execute("""
                UPDATE results SET 
                    execution_id = ?,
                    total_matches = ?,
                    feathers_processed = ?,
                    total_records_scanned = ?,
                    duplicates_prevented = ?,
                    matches_failed_validation = ?,
                    execution_duration_seconds = ?,
                    anchor_feather_id = ?,
                    anchor_selection_reason = ?,
                    filters_applied = ?,
                    feather_metadata = ?
                WHERE result_id = ?
            """, (
                execution_id,
                result.total_matches,
                result.feathers_processed,
                result.total_records_scanned,
                result.duplicates_prevented,
                result.matches_failed_validation,
                result.execution_duration_seconds,
                result.anchor_feather_id,
                result.anchor_selection_reason,
                json.dumps(result.filters_applied),
                feather_metadata_json,
                streamed_result_id
            ))
            
            result_id = streamed_result_id
            
            # Update feather metadata (delete old and insert new)
            cursor.execute("DELETE FROM feather_metadata WHERE result_id = ?", (result_id,))
        else:
            # Normal case - insert new result record
            # Serialize feather_metadata to JSON
            feather_metadata_json = None
            if result.feather_metadata:
                feather_metadata_json = json.dumps(_json_safe(result.feather_metadata))
            
            cursor.execute("""
                INSERT INTO results (
                    execution_id, wing_id, wing_name, total_matches,
                    feathers_processed, total_records_scanned, duplicates_prevented,
                    matches_failed_validation, execution_duration_seconds,
                    anchor_feather_id, anchor_selection_reason, filters_applied,
                    feather_metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                execution_id,
                result.wing_id,
                result.wing_name,
                result.total_matches,
                result.feathers_processed,
                result.total_records_scanned,
                result.duplicates_prevented,
                result.matches_failed_validation,
                result.execution_duration_seconds,
                result.anchor_feather_id,
                result.anchor_selection_reason,
                json.dumps(result.filters_applied),
                feather_metadata_json
            ))
            
            result_id = cursor.lastrowid

        if getattr(result, '_stopped_mid_run', False):
            # an engine stopped inside the wing (the Time-Window engine's
            # Stop between its windows): a partial run, PAUSED like the
            # identity engine's Stop - never COMPLETED (D152-RESUME2 R9)
            cursor.execute("UPDATE results SET status = 'PAUSED' WHERE result_id = ? "
                           "AND COALESCE(NULLIF(status, ''), 'COMPLETED') = 'COMPLETED'", (result_id,))
        
        # Save feather metadata
        for feather_id, metadata in result.feather_metadata.items():
            # Handle case where metadata might be a boolean or non-dict value
            if isinstance(metadata, dict):
                artifact_type = metadata.get('artifact_type', '')
                database_path = metadata.get('database_path', '')
                total_records = metadata.get('total_records', 0)
                identities_extracted = metadata.get('identities_extracted', 0)
                identities_found = metadata.get('identities_found', 0)
            else:
                # Skip non-dict metadata entries (e.g., boolean values)
                print(f"[Database] Warning: Skipping non-dict metadata for feather {feather_id}: {type(metadata)}")
                continue
            
            cursor.execute("""
                INSERT INTO feather_metadata (
                    result_id, feather_id, artifact_type, database_path, total_records, identities_extracted, identities_found
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                result_id,
                feather_id,
                artifact_type,
                database_path,
                total_records,
                identities_extracted,
                identities_found
            ))
        
        # Save all matches (only if not already streamed)
        if streamed_result_id == 0:
            total_matches = len(result.matches)
            
            # DEBUG: Verify matches before saving
            print(f"[Database] DEBUG: Saving {total_matches} matches for result_id {result_id}")
            
            batch_size = 1000 # Commit every 1000 matches for better performance
            
            for i, match in enumerate(result.matches):
                self.save_match(result_id, match)
                
                # Progress update every 1000 matches or at specific percentages
                if (i + 1) % batch_size == 0:
                    # Commit batch for better performance
                    self.conn.commit()
                    progress_pct = ((i + 1) / total_matches) * 100
                    print(f"[Database] Saving progress: {progress_pct:.1f}% ({i + 1:,}/{total_matches:,} matches)")
            
            # Final progress message
            print(f"[Database] Saving progress: 100% ({total_matches:,}/{total_matches:,} matches)")
        else:
            print(f"[Database] Skipping match save - {result.total_matches:,} matches already in database")
        
        self.conn.commit()
    
    def save_match(self, result_id: int, match: CorrelationMatch):
        """
        Save a single correlation match with compression for large feather_records.
        
        Args:
            result_id: Parent result ID
            match: CorrelationMatch object to save
        """
        import gzip
        
        cursor = self.conn.cursor()
        
        # Extract weighted score information
        weighted_score_value = None
        weighted_score_interpretation = None
        if match.weighted_score and isinstance(match.weighted_score, dict):
            weighted_score_value = match.weighted_score.get('score')
            weighted_score_interpretation = match.weighted_score.get('interpretation')
        
        # Serialize feather_records
        feather_records_json = json.dumps(match.feather_records)
        feather_records_size = len(feather_records_json.encode('utf-8'))
        
        # Compress if larger than 1MB
        compressed = False
        if feather_records_size > 1024 * 1024: # 1MB threshold
            feather_records_data = gzip.compress(feather_records_json.encode('utf-8'))
            compressed = True
            if self.debug_mode:
                print(f"[Database] Compressed feather_records: {feather_records_size:,} bytes -> {len(feather_records_data):,} bytes")
        else:
            feather_records_data = feather_records_json
        
        # Two writers put rows in `matches`: this one, and
        # StreamingMatchWriter.write_match. They must agree on the columns, or
        # a match means different things depending on whether the run happened
        # to trip streaming mode. This list was missing the three anchor-window
        # columns the streaming writer already wrote, so every match from a
        # non-streamed wing came back with no anchor window at all.
        cursor.execute("""
            INSERT INTO matches (
                match_id, result_id, timestamp, match_score, confidence_score,
                confidence_category, feather_count, time_spread_seconds,
                anchor_feather_id, anchor_artifact_type, matched_application,
                matched_file_path, matched_event_id, is_duplicate,
                weighted_score_value, weighted_score_interpretation,
                feather_records, score_breakdown, compressed,
                anchor_start_time, anchor_end_time, anchor_record_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?, ?)
        """, (
            match.match_id,
            result_id,
            match.timestamp,
            match.match_score,
            match.confidence_score,
            match.confidence_category,
            match.feather_count,
            match.time_spread_seconds,
            match.anchor_feather_id,
            match.anchor_artifact_type,
            match.matched_application,
            match.matched_file_path,
            match.matched_event_id,
            match.is_duplicate,
            weighted_score_value,
            weighted_score_interpretation,
            feather_records_data,
            json.dumps(match.score_breakdown) if match.score_breakdown else None,
            compressed,
            getattr(match, 'anchor_start_time', None),
            getattr(match, 'anchor_end_time', None),
            getattr(match, 'anchor_record_count', None)
        ))
    
    def update_result_count(self, result_id: int, total_matches: int, 
                           execution_duration: float = 0.0,
                           duplicates_prevented: int = 0,
                           feather_metadata: dict = None):
        """
        Update result record with final counts and feather metadata.
        
        This method is used to update result records after correlation completes,
        particularly for adding feather metadata that is calculated post-correlation.
        
        Args:
            result_id: Result ID to update
            total_matches: Final match count
            execution_duration: Execution duration in seconds
            duplicates_prevented: Number of duplicates prevented
            feather_metadata: Feather metadata dictionary
        """
        cursor = self.conn.cursor()
        
        # Serialize feather_metadata to JSON if provided
        feather_metadata_json = None
        if feather_metadata:
            feather_metadata_json = json.dumps(_json_safe(feather_metadata))
        
        # Update results table
        cursor.execute("""
            UPDATE results SET 
                total_matches = ?,
                execution_duration_seconds = ?,
                duplicates_prevented = ?,
                feather_metadata = ?
            WHERE result_id = ?
        """, (total_matches, execution_duration, duplicates_prevented, feather_metadata_json, result_id))
        
        # Also save to feather_metadata table for backwards compatibility
        if feather_metadata:
            # Delete existing feather metadata for this result
            cursor.execute("DELETE FROM feather_metadata WHERE result_id = ?", (result_id,))
            
            # Insert new feather metadata
            for feather_id, metadata in feather_metadata.items():
                # Skip internal metadata entries (starting with _)
                if feather_id.startswith('_'):
                    continue
                
                # Handle case where metadata might not be a dict
                if not isinstance(metadata, dict):
                    continue
                
                cursor.execute("""
                    INSERT INTO feather_metadata (
                        result_id, feather_id, artifact_type, database_path, total_records, identities_extracted, identities_found
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    result_id,
                    feather_id,
                    metadata.get('artifact_type', ''),
                    metadata.get('database_path', ''),
                    metadata.get('records_processed', metadata.get('total_records', 0)),
                    metadata.get('identities_extracted', 0),
                    metadata.get('identities_found', 0)
                ))
        
        self.conn.commit()
    
    def get_recent_executions(self, limit: int = 10, engine_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Get recent pipeline executions.
        
        Args:
            limit: Maximum number of executions to return
            engine_type: Optional filter by engine type ("time_based" or "identity_based")
        
        Returns:
            List of execution dictionaries with run_name
        """
        cursor = self.conn.cursor()
        
        query = """
            SELECT execution_id, run_name, run_number, pipeline_name, execution_time,
                   execution_duration_seconds, total_wings, total_matches,
                   case_name, investigator, engine_type,
                   time_period_start, time_period_end
            FROM executions
        """
        
        params = []
        if engine_type:
            query += " WHERE engine_type = ?"
            params.append(engine_type)
        
        query += " ORDER BY execution_time DESC LIMIT ?"
        params.append(limit)
        
        cursor.execute(query, params)
        
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    
    def query_executions(self, 
                        start_date: Optional[str] = None,
                        end_date: Optional[str] = None,
                        engine_type: Optional[str] = None,
                        pipeline_name: Optional[str] = None,
                        limit: int = 100) -> List[Dict[str, Any]]:
        """
        Query executions with filters.
        
        Args:
            start_date: Filter by execution time >= this date (ISO format)
            end_date: Filter by execution time <= this date (ISO format)
            engine_type: Filter by engine type ("time_based" or "identity_based")
            pipeline_name: Filter by pipeline name (partial match)
            limit: Maximum number of results
        
        Returns:
            List of execution dictionaries with run_name
        """
        cursor = self.conn.cursor()
        
        query = """
            SELECT execution_id, run_name, run_number, pipeline_name, execution_time,
                   execution_duration_seconds, total_wings, total_matches,
                   total_records_scanned, case_name, investigator,
                   engine_type, time_period_start, time_period_end
            FROM executions
            WHERE 1=1
        """
        params = []
        
        if start_date:
            query += " AND execution_time >= ?"
            params.append(start_date)
        
        if end_date:
            query += " AND execution_time <= ?"
            params.append(end_date)
        
        if engine_type:
            query += " AND engine_type = ?"
            params.append(engine_type)
        
        if pipeline_name:
            query += " AND pipeline_name LIKE ?"
            params.append(f"%{pipeline_name}%")
        
        query += " ORDER BY execution_time DESC LIMIT ?"
        params.append(limit)
        
        cursor.execute(query, params)
        
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    
    def get_execution_metadata(self, execution_id: int) -> Optional[Dict[str, Any]]:
        """
        Get complete metadata for a specific execution.
        
        Args:
            execution_id: Execution ID to query
        
        Returns:
            Dictionary with complete execution metadata or None if not found
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT * FROM executions WHERE execution_id = ?
        """, (execution_id,))
        
        row = cursor.fetchone()
        if not row:
            return None
        
        columns = [desc[0] for desc in cursor.description]
        metadata = dict(zip(columns, row))
        
        # Parse JSON fields
        if metadata.get('errors'):
            metadata['errors'] = json.loads(metadata['errors'])
        if metadata.get('warnings'):
            metadata['warnings'] = json.loads(metadata['warnings'])
        if metadata.get('wing_config_json'):
            metadata['wing_config'] = json.loads(metadata['wing_config_json'])
        if metadata.get('pipeline_config_json'):
            metadata['pipeline_config'] = json.loads(metadata['pipeline_config_json'])
        if metadata.get('identity_filters_json'):
            metadata['identity_filters'] = json.loads(metadata['identity_filters_json'])
        
        return metadata
    
    def get_execution_results(self, execution_id: int) -> List[Dict[str, Any]]:
        """
        Get all results for a specific execution.
        
        Args:
            execution_id: Execution ID to query
        
        Returns:
            List of result dictionaries
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT result_id, wing_id, wing_name, total_matches,
                   feathers_processed, total_records_scanned,
                   duplicates_prevented, execution_duration_seconds
            FROM results
            WHERE execution_id = ?""" + not_skipped_sql(self.conn) + """
        """, (execution_id,))
        
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    
    def get_matches(self, result_id: int, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Get matches for a specific result.
        
        Args:
            result_id: Result ID to query
            limit: Optional limit on number of matches
        
        Returns:
            List of match dictionaries
        """
        cursor = self.conn.cursor()
        
        query = """
            SELECT match_id, timestamp, match_score, confidence_score,
                   confidence_category, feather_count, time_spread_seconds,
                   anchor_feather_id, anchor_artifact_type,
                   matched_application, matched_file_path,
                   weighted_score_value, weighted_score_interpretation
            FROM matches
            WHERE result_id = ?
            ORDER BY timestamp
        """
        
        if limit:
            query += f" LIMIT {limit}"
        
        cursor.execute(query, (result_id,))
        
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    
    def get_match_details(self, match_id: str) -> Optional[Dict[str, Any]]:
        """
        Get full details for a specific match including feather records.
        
        Args:
            match_id: Match ID to query
        
        Returns:
            Match dictionary with full details or None if not found
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT * FROM matches WHERE match_id = ?
        """, (match_id,))
        
        row = cursor.fetchone()
        if not row:
            return None
        
        columns = [desc[0] for desc in cursor.description]
        match_dict = dict(zip(columns, row))
        
        # Parse JSON fields
        if match_dict.get('feather_records'):
            match_dict['feather_records'] = json.loads(match_dict['feather_records'])
        if match_dict.get('score_breakdown'):
            match_dict['score_breakdown'] = json.loads(match_dict['score_breakdown'])
        
        return match_dict
    
    def load_correlation_result(self, result_id: int) -> Optional[CorrelationResult]:
        """
        Load a complete CorrelationResult object from the database.
        
        Args:
            result_id: Result ID to load
        
        Returns:
            CorrelationResult object or None if not found
        """
        cursor = self.conn.cursor()
        
        # Get result metadata - only select columns that exist
        cursor.execute("""
            SELECT r.*, e.pipeline_name, e.case_name, e.investigator, e.engine_type
            FROM results r
            JOIN executions e ON r.execution_id = e.execution_id
            WHERE r.result_id = ?
        """, (result_id,))
        
        result_row = cursor.fetchone()
        if not result_row:
            return None
        
        result_columns = [desc[0] for desc in cursor.description]
        result_data = dict(zip(result_columns, result_row))
        
        # Get all matches for this result
        matches = []
        cursor.execute("""
            SELECT * FROM matches WHERE result_id = ? ORDER BY timestamp
        """, (result_id,))
        
        match_columns = [desc[0] for desc in cursor.description]
        for match_row in cursor.fetchall():
            try:
                match_data = dict(zip(match_columns, match_row))

                # Parse JSON fields with decompression support
                feather_records = {}
                if match_data.get('feather_records'):
                    import gzip

                    # Check if data is compressed
                    is_compressed = match_data.get('compressed', False)
                    feather_records_data = match_data['feather_records']

                    if is_compressed:
                        # Decompress the data
                        try:
                            if isinstance(feather_records_data, bytes):
                                decompressed = gzip.decompress(feather_records_data)
                            else:
                                # Handle case where it's stored as string
                                decompressed = gzip.decompress(feather_records_data.encode('latin1'))
                            feather_records = json.loads(decompressed.decode('utf-8'))
                            if self.debug_mode:
                                print(f"[Database] Decompressed feather_records for match {match_data['match_id']}")
                        except Exception as e:
                            print(f"[Database] Error decompressing feather_records: {e}")
                            # Try to parse as regular JSON as fallback
                            try:
                                feather_records = json.loads(feather_records_data)
                            except (json.JSONDecodeError, TypeError):
                                feather_records = {}
                    else:
                        # Regular JSON parsing
                        try:
                            feather_records = json.loads(feather_records_data)
                        except (json.JSONDecodeError, TypeError) as e:
                            print(f"[Database] Error parsing feather_records for match {match_data.get('match_id', 'unknown')}: {e}")
                            feather_records = {}

                score_breakdown = {}
                if match_data.get('score_breakdown'):
                    try:
                        score_breakdown = json.loads(match_data['score_breakdown'])
                    except (json.JSONDecodeError, TypeError) as e:
                        print(f"[Database] Warning: Failed to parse score_breakdown for match {match_data.get('match_id', 'unknown')}: {e}")
                        score_breakdown = {}

                # Create weighted score dict
                weighted_score = None
                if match_data.get('weighted_score_value') is not None:
                    weighted_score = {
                        'score': match_data['weighted_score_value'],
                        'interpretation': match_data.get('weighted_score_interpretation', '')
                    }

                # Create CorrelationMatch object
                match = CorrelationMatch(
                    match_id=match_data['match_id'],
                    timestamp=match_data['timestamp'],
                    match_score=match_data.get('match_score', 0.0),
                    confidence_score=match_data.get('confidence_score', 0.0),
                    confidence_category=match_data.get('confidence_category', 'unknown'),
                    feather_count=match_data.get('feather_count', 0),
                    time_spread_seconds=match_data.get('time_spread_seconds', 0),
                    anchor_feather_id=match_data.get('anchor_feather_id', ''),
                    anchor_artifact_type=match_data.get('anchor_artifact_type', ''),
                    matched_application=match_data.get('matched_application', ''),
                    matched_file_path=match_data.get('matched_file_path', ''),
                    matched_event_id=match_data.get('matched_event_id'),
                    feather_records=feather_records,
                    score_breakdown=score_breakdown,
                    weighted_score=weighted_score
                )

                # Add anchor metadata if available
                if match_data.get('anchor_start_time'):
                    match.anchor_start_time = match_data['anchor_start_time']
                if match_data.get('anchor_end_time'):
                    match.anchor_end_time = match_data['anchor_end_time']
                if match_data.get('anchor_record_count'):
                    match.anchor_record_count = match_data['anchor_record_count']

                # Behaviour context (engine/behaviour_context), when attached.
                if match_data.get('behaviour_context'):
                    try:
                        match.behaviour_context = json.loads(match_data['behaviour_context'])
                    except (TypeError, ValueError):
                        pass

                # Add semantic data if available
                if match_data.get('semantic_data'):
                    try:
                        semantic_data_raw = json.loads(match_data['semantic_data'])
                        match.semantic_data = semantic_data_raw

                    except (json.JSONDecodeError, TypeError) as e:
                        # Handle corrupted semantic data gracefully
                        print(f"[Database] Warning: Failed to parse semantic_data for match {match_data['match_id']}: {e}")
                        match.semantic_data = {}

                matches.append(match)
            except Exception as e:
                match_id = match_data.get('match_id', 'unknown') if 'match_data' in locals() else 'unknown'
                print(f"[Database] Error loading match {match_id}, skipping: {e}")
                continue
        
        # Parse feather metadata
        feather_metadata = {}
        if result_data.get('feather_metadata'):
            feather_metadata = json.loads(result_data['feather_metadata'])
        
        # Create CorrelationResult object
        correlation_result = CorrelationResult(
            wing_id=result_data['wing_id'],
            wing_name=result_data['wing_name'],
            matches=matches,
            total_matches=result_data.get('total_matches', len(matches)),
            feathers_processed=result_data.get('feathers_processed', 0),
            total_records_scanned=result_data.get('total_records_scanned', 0),
            duplicates_prevented=result_data.get('duplicates_prevented', 0),
            matches_failed_validation=result_data.get('matches_failed_validation', 0),
            execution_duration_seconds=result_data.get('execution_duration_seconds', 0.0),
            anchor_feather_id=result_data.get('anchor_feather_id', ''),
            anchor_selection_reason=result_data.get('anchor_selection_reason', ''),
            filters_applied=json.loads(result_data.get('filters_applied') or '{}'),
            feather_metadata=feather_metadata
        )
        
        return correlation_result
    
    def load_execution_results(self, execution_id: int) -> List[CorrelationResult]:
        """
        Load all CorrelationResult objects for a specific execution.
        
        Args:
            execution_id: Execution ID to load results for
        
        Returns:
            List of CorrelationResult objects
        """
        # Get all result IDs for this execution
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT result_id FROM results WHERE execution_id = ?
        """, (execution_id,))
        
        results = []
        for (result_id,) in cursor.fetchall():
            result = self.load_correlation_result(result_id)
            if result:
                results.append(result)
        
        return results
    
    # ------------------------------------------------------------------
    # Behavioural engine (engine/behavioural_engine.py)
    #
    # A Behavioural run is an `executions` row (engine_type 'behavioural', run
    # name 'Behavioural_...') with one `results` row per Behaviour Wing, like
    # any other engine. What it found lives in its own tables:
    #
    #   behaviour_hits    one row per Wing rule that fired for one person: who
    #                     (SID, name, host), when (first/last UTC), the UBA
    #                     events it rests on, and those events' evidence
    #                     references (db / table / rowids).
    #   behaviour_actors  one row per person per run: names seen, events
    #                     evaluated, events that could not be (no time), hits.
    #   behaviour_runs    the run's custody record: the UBA store it read
    #                     (rules version and SHA-256, switches, built time),
    #                     each Wing's SHA-256, source tables, UTC times.
    #
    # A hit is a POINTER (kind = 'pointer'), never evidence on its own: it
    # names UBA events, which name artifact rows. Cite the artifact rows,
    # re-read from the case, not the hit.
    # ------------------------------------------------------------------

    BEHAVIOUR_HIT_NOTE = ("A pointer to UBA behaviour events, not evidence. Cite the "
                          "artifact rows its evidence references name, re-read from the case.")

    def _create_behaviour_schema(self, cursor):
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS behaviour_hits (
                hit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id INTEGER NOT NULL,
                result_id INTEGER,
                wing_id TEXT NOT NULL,
                wing_name TEXT,
                rule TEXT NOT NULL,
                rule_name TEXT,
                rule_type TEXT,
                actor_sid TEXT,
                actor_name TEXT,
                host TEXT,
                first_ts TEXT,
                last_ts TEXT,
                severity TEXT,
                uba_severity TEXT,
                technique_id TEXT,
                tactic TEXT,
                event_ids TEXT,
                steps_json TEXT,
                evidence_refs TEXT,
                conditions TEXT,
                machine_steps INTEGER DEFAULT 0,
                uba_rules_hash TEXT,
                wing_hash TEXT,
                kind TEXT NOT NULL DEFAULT 'pointer',
                note TEXT,
                created_utc TEXT,
                FOREIGN KEY (execution_id) REFERENCES executions(execution_id),
                FOREIGN KEY (result_id) REFERENCES results(result_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS behaviour_actors (
                actor_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id INTEGER NOT NULL,
                actor_sid TEXT,
                actor_name TEXT,
                host TEXT,
                names_json TEXT,
                events_evaluated INTEGER DEFAULT 0,
                events_timeless INTEGER DEFAULT 0,
                events_outside_time_filter INTEGER DEFAULT 0,
                hits INTEGER DEFAULT 0,
                wings_json TEXT,
                note TEXT,
                FOREIGN KEY (execution_id) REFERENCES executions(execution_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS behaviour_runs (
                execution_id INTEGER PRIMARY KEY,
                status TEXT,
                started_utc TEXT,
                finished_utc TEXT,
                case_directory TEXT,
                artifacts_directory TEXT,
                uba_store_path TEXT,
                uba_built_at_utc TEXT,
                uba_loaded_from_store INTEGER,
                uba_rules_version TEXT,
                uba_rules_sha256 TEXT,
                uba_rules_count INTEGER,
                uba_disabled_rules TEXT,
                uba_user_rules_hash TEXT,
                wing_hashes TEXT,
                source_tables TEXT,
                not_evaluated TEXT,
                custody_json TEXT,
                FOREIGN KEY (execution_id) REFERENCES executions(execution_id)
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_behaviour_hits_execution "
                       "ON behaviour_hits(execution_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_behaviour_hits_actor "
                       "ON behaviour_hits(actor_sid)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_behaviour_actors_execution "
                       "ON behaviour_actors(execution_id)")

    def save_behaviour_result(self, execution_id: int, wing_id: str, wing_name: str,
                              total_hits: int, events_evaluated: int,
                              duration_seconds: float, status: str = 'COMPLETED',
                              info: Optional[Dict[str, Any]] = None,
                              filters: Optional[Dict[str, Any]] = None) -> int:
        """The `results` row of one Behaviour Wing in a Behavioural run.

        ``total_matches`` holds its hits and ``total_records_scanned`` the
        behaviour events it evaluated, so the run's totals (derived from these
        rows by update_execution_stats) mean the same as for other engines.
        ``info`` (steps not evaluable, events not evaluated, notes) goes to
        progress_info, where a SKIPPED row keeps its reason.
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            INSERT INTO results (
                execution_id, wing_id, wing_name, total_matches,
                feathers_processed, total_records_scanned, duplicates_prevented,
                matches_failed_validation, execution_duration_seconds,
                filters_applied, feather_metadata, status, progress_info
            ) VALUES (?, ?, ?, ?, 0, ?, 0, 0, ?, ?, ?, ?, ?)
        """, (
            execution_id, wing_id or '', wing_name or '', int(total_hits or 0),
            int(events_evaluated or 0), float(duration_seconds or 0.0),
            json.dumps(_json_safe(filters or {})), json.dumps({}),
            status, json.dumps(_json_safe(info or {})),
        ))
        self.conn.commit()
        return cursor.lastrowid

    def save_behaviour_hits(self, execution_id: int, result_id: Optional[int],
                            hits: List[Dict[str, Any]],
                            hit_ids: Optional[Dict[int, int]] = None) -> int:
        """Insert the hits of one Wing. Returns how many were written.
        ``hit_ids``, when given, is filled with {id(hit): its hit_id}, so a
        signal alert can list the rows it rests on (round CE48-4)."""
        if not hits:
            return 0
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        def js(value):
            return json.dumps(_json_safe(value if value is not None else []))

        rows = []
        for h in hits:
            rows.append((
                execution_id, result_id, h.get('wing_id') or '', h.get('wing_name') or '',
                h.get('rule') or '', h.get('rule_name') or '', h.get('rule_type') or '',
                h.get('actor_sid') or '', h.get('actor_name') or '', h.get('host') or '',
                h.get('first_ts'), h.get('last_ts'), h.get('severity') or '',
                h.get('uba_severity') or '', js(h.get('technique_id')), js(h.get('tactic')),
                js(h.get('event_ids')), js(h.get('steps')), js(h.get('evidence_refs')),
                js(h.get('conditions')), int(h.get('machine_steps') or 0),
                h.get('uba_rules_hash') or '', h.get('wing_hash') or '',
                'pointer', h.get('note') or self.BEHAVIOUR_HIT_NOTE, now,
            ))
        sql = """
            INSERT INTO behaviour_hits (
                execution_id, result_id, wing_id, wing_name, rule, rule_name, rule_type,
                actor_sid, actor_name, host, first_ts, last_ts, severity, uba_severity,
                technique_id, tactic, event_ids, steps_json, evidence_refs, conditions,
                machine_steps, uba_rules_hash, wing_hash, kind, note, created_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        if hit_ids is None:
            self.conn.executemany(sql, rows)
        else:
            cursor = self.conn.cursor()
            for h, row in zip(hits, rows):
                cursor.execute(sql, row)
                hit_ids[id(h)] = cursor.lastrowid
        self.conn.commit()
        return len(rows)

    def save_behaviour_actors(self, execution_id: int, actors: List[Dict[str, Any]]) -> int:
        """One row per person of the run (plus, when there were any, a row with
        no SID counting the events attributed to a name no profile matched)."""
        if not actors:
            return 0
        rows = [(
            execution_id, a.get('actor_sid') or '', a.get('actor_name') or '',
            a.get('host') or '', json.dumps(_json_safe(a.get('names') or [])),
            int(a.get('events_evaluated') or 0), int(a.get('events_timeless') or 0),
            int(a.get('events_outside_time_filter') or 0), int(a.get('hits') or 0),
            json.dumps(_json_safe(a.get('wings') or {})), a.get('note') or '',
        ) for a in actors]
        self.conn.executemany("""
            INSERT INTO behaviour_actors (
                execution_id, actor_sid, actor_name, host, names_json,
                events_evaluated, events_timeless, events_outside_time_filter,
                hits, wings_json, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
        self.conn.commit()
        return len(rows)

    def save_behaviour_run(self, execution_id: int, record: Dict[str, Any]) -> None:
        """The run's custody record (one row, replaced if written again)."""
        def js(key):
            return json.dumps(_json_safe(record.get(key)))
        self.conn.execute("""
            INSERT OR REPLACE INTO behaviour_runs (
                execution_id, status, started_utc, finished_utc, case_directory,
                artifacts_directory, uba_store_path, uba_built_at_utc,
                uba_loaded_from_store, uba_rules_version, uba_rules_sha256,
                uba_rules_count, uba_disabled_rules, uba_user_rules_hash,
                wing_hashes, source_tables, not_evaluated, custody_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            execution_id, record.get('status'), record.get('started_utc'),
            record.get('finished_utc'), record.get('case_directory'),
            record.get('artifacts_directory'), record.get('uba_store_path'),
            record.get('uba_built_at_utc'), int(bool(record.get('uba_loaded_from_store'))),
            record.get('uba_rules_version'), record.get('uba_rules_sha256'),
            record.get('uba_rules_count'), js('uba_disabled_rules'),
            record.get('uba_user_rules_hash') or '', js('wing_hashes'),
            js('source_tables'), js('not_evaluated'), json.dumps(_json_safe(record)),
        ))
        self.conn.commit()

    # ------------------------------------------------------------------
    # Signal alerts (round CE48-4; design "Signal over noise" section 3)
    #
    #   signal_alerts        one row per alert: a program (or file) a signal
    #                        Wing raised on this machine, keyed on its ref.
    #                        Never dropped and rebuilt: a re-run adds only new
    #                        rows; on a row it finds again it keeps alert_id,
    #                        ref and the earliest first_ts, moves last_ts to
    #                        the latest, gives the latest run's severity and
    #                        keeps the highest any run gave in peak_severity.
    #                        hit_ids are the behaviour_hits rows (of the run
    #                        that last found it) the alert rests on. No column
    #                        names a person: subject_path is masked and the
    #                        hits keep who. origin (round CE48-5) is the
    #                        program's provenance as JSON {kind, risky, host,
    #                        words}: a download's host, never its URL or a
    #                        person; NULL when no origin was read.
    #
    #   The case's random key for the refs is NOT in this database (review of
    #   bce6776, M-2: any table is read by whoever lists the case's tables,
    #   Eye among them). It is one file beside it, SIGNAL_REF_KEY_FILE (64 hex
    #   characters), never copied into an alert: a ref is an HMAC of (host,
    #   kind, full path), so it cannot be recomputed from a guessed path
    #   outside the case. A database from before this fix may still hold a
    #   signal_alert_secret table; it is left as it is and never read.
    # ------------------------------------------------------------------

    _SIGNAL_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}

    def _create_signal_schema(self, cursor):
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS signal_alerts (
                alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
                ref TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                subject TEXT,
                subject_path TEXT,
                host TEXT,
                severity TEXT,
                peak_severity TEXT,
                wing_ids TEXT,
                hits INTEGER DEFAULT 0,
                hit_ids TEXT,
                first_ts TEXT,
                last_ts TEXT,
                first_execution_id INTEGER,
                last_execution_id INTEGER,
                created_utc TEXT,
                updated_utc TEXT,
                origin TEXT
            )
        """)
        # where the program came from (round CE48-5): a database from step 4
        # gets the column, its rows none (the Signals tab says "Not checked
        # yet" for them)
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(signal_alerts)")}
        if "origin" not in columns:
            cursor.execute("ALTER TABLE signal_alerts ADD COLUMN origin TEXT")

    def signal_ref_key_path(self) -> Path:
        """The case's ref key file, beside this database."""
        return Path(self.db_path).parent / SIGNAL_REF_KEY_FILE

    def signal_ref_secret(self) -> bytes:
        """The case's key for signal alert refs: made once (random) and kept
        in SIGNAL_REF_KEY_FILE beside this database, never in a table.

        A key file that cannot be read as a key raises SignalRefKeyDamaged
        and is left as it is: a new key would give every alert of the case a
        new ref, so the next run would store each again (review L-1)."""
        key_path = self.signal_ref_key_path()
        if key_path.exists():
            try:
                text = key_path.read_text(encoding="ascii").strip()
                secret = bytes.fromhex(text)
            except (OSError, UnicodeDecodeError, ValueError) as e:
                raise SignalRefKeyDamaged(key_path, str(e)) from e
            if len(secret) < 16:
                raise SignalRefKeyDamaged(key_path, "%d bytes, too short" % len(secret))
            return secret
        import os
        secret = os.urandom(32)
        tmp = key_path.with_name(key_path.name + ".tmp")
        tmp.write_text(secret.hex() + "\n", encoding="ascii")
        os.replace(str(tmp), str(key_path))
        return secret

    def save_signal_alerts(self, execution_id: Optional[int],
                           alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Store a run's signal alerts (each with its ``hit_ids``) and return
        the stored rows, in the alerts' order. A row found again is updated in
        place (see the section note); no row is ever deleted."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        rank = self._SIGNAL_RANK
        refs = []
        for a in alerts or []:
            ref = str(a.get("ref") or "")
            if not ref:
                continue
            refs.append(ref)
            severity = a.get("severity") or "info"
            wing_ids = json.dumps(sorted(a.get("wing_ids") or []))
            hit_ids = json.dumps([int(h) for h in a.get("hit_ids") or []])
            origin = self._signal_origin_json(a.get("origin"))
            old = self.conn.execute(
                "SELECT first_ts, last_ts, peak_severity, origin FROM signal_alerts WHERE ref = ?",
                (ref,)).fetchone()
            if old is None:
                self.conn.execute("""
                    INSERT INTO signal_alerts (
                        ref, kind, subject, subject_path, host, severity, peak_severity,
                        wing_ids, hits, hit_ids, first_ts, last_ts, first_execution_id,
                        last_execution_id, created_utc, updated_utc, origin
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (ref, a.get("kind") or "", a.get("subject") or "", a.get("subject_path") or "",
                      a.get("host") or "", severity, severity, wing_ids, int(a.get("hits") or 0),
                      hit_ids, a.get("first_ts"), a.get("last_ts"), execution_id, execution_id,
                      now, now, origin))
                continue
            old_first, old_last, old_peak, old_origin = old
            # a run that read no origin keeps the one an earlier run read
            origin = origin or old_origin
            firsts = [t for t in (old_first, a.get("first_ts")) if t]
            lasts = [t for t in (old_last, a.get("last_ts")) if t]
            peak = old_peak if rank.get(old_peak, -1) >= rank.get(severity, -1) else severity
            self.conn.execute("""
                UPDATE signal_alerts SET kind = ?, subject = ?, subject_path = ?, host = ?,
                    severity = ?, peak_severity = ?, wing_ids = ?, hits = ?, hit_ids = ?,
                    first_ts = ?, last_ts = ?, last_execution_id = ?, updated_utc = ?, origin = ?
                WHERE ref = ?
            """, (a.get("kind") or "", a.get("subject") or "", a.get("subject_path") or "",
                  a.get("host") or "", severity, peak, wing_ids, int(a.get("hits") or 0), hit_ids,
                  min(firsts) if firsts else None, max(lasts) if lasts else None, execution_id,
                  now, origin, ref))
        self.conn.commit()
        stored = {row["ref"]: row for row in self.get_signal_alerts()}
        return [stored[r] for r in refs if r in stored]

    # the only keys an alert's origin keeps (round CE48-5): never a URL
    _SIGNAL_ORIGIN_KEYS = ("kind", "risky", "host", "words")

    @classmethod
    def _signal_origin_json(cls, origin) -> Optional[str]:
        """An alert's origin as stored: its kind, risky, host and words only,
        as JSON; None when there is none."""
        if not isinstance(origin, dict) or not origin.get("kind"):
            return None
        kept = {k: origin.get(k) for k in cls._SIGNAL_ORIGIN_KEYS if origin.get(k) is not None}
        kept["risky"] = bool(origin.get("risky"))
        return json.dumps(kept, sort_keys=True)

    def get_signal_alerts(self) -> List[Dict[str, Any]]:
        """Every signal alert of the case, JSON lists decoded (``wing_ids``,
        ``hit_ids``) and its ``origin`` as a dict (None when no origin was
        read), in the order they were first stored."""
        try:
            out = self._rows_as_dicts("SELECT * FROM signal_alerts ORDER BY alert_id")
        except sqlite3.OperationalError:            # a database from before CE48-4
            return []
        for row in out:
            for key in ("wing_ids", "hit_ids"):
                try:
                    row[key] = json.loads(row[key]) if row.get(key) else []
                except (TypeError, ValueError):
                    row[key] = []
            try:
                origin = json.loads(row["origin"]) if row.get("origin") else None
            except (TypeError, ValueError):
                origin = None
            row["origin"] = origin if isinstance(origin, dict) else None
        return out

    def _rows_as_dicts(self, sql: str, params=()) -> List[Dict[str, Any]]:
        cursor = self.conn.execute(sql, params)
        columns = [d[0] for d in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def get_behaviour_hits(self, execution_id: Optional[int] = None,
                           actor_sid: Optional[str] = None,
                           wing_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Hits, JSON columns decoded. Each carries kind 'pointer' and its note."""
        where, params = [], []
        for column, value in (('execution_id', execution_id), ('actor_sid', actor_sid),
                              ('wing_id', wing_id)):
            if value is not None:
                where.append(f"{column} = ?")
                params.append(value)
        sql = "SELECT * FROM behaviour_hits"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY first_ts, hit_id"
        return self._decoded_hits(self._rows_as_dicts(sql, params))

    def get_behaviour_hits_by_ids(self, hit_ids) -> List[Dict[str, Any]]:
        """The behaviour_hits rows with these hit_ids (a signal alert's
        evidence, round CE48-4), decoded as get_behaviour_hits does."""
        ids = [int(h) for h in (hit_ids or []) if h is not None]
        out: List[Dict[str, Any]] = []
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            out += self._rows_as_dicts(
                "SELECT * FROM behaviour_hits WHERE hit_id IN (%s)" % ",".join("?" * len(chunk)),
                chunk)
        out.sort(key=lambda r: (r.get("first_ts") or "", r.get("hit_id") or 0))
        return self._decoded_hits(out)

    @staticmethod
    def _decoded_hits(out: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for row in out:
            for key in ('technique_id', 'tactic', 'event_ids', 'steps_json',
                        'evidence_refs', 'conditions'):
                try:
                    row[key] = json.loads(row[key]) if row.get(key) else []
                except (TypeError, ValueError):
                    pass
            row['steps'] = row.pop('steps_json', [])
        return out

    def get_behaviour_actors(self, execution_id: int) -> List[Dict[str, Any]]:
        out = self._rows_as_dicts(
            "SELECT * FROM behaviour_actors WHERE execution_id = ? "
            "ORDER BY hits DESC, actor_name", (execution_id,))
        for row in out:
            for key in ('names_json', 'wings_json'):
                try:
                    row[key] = json.loads(row[key]) if row.get(key) else None
                except (TypeError, ValueError):
                    pass
        return out

    def get_behaviour_run(self, execution_id: int) -> Optional[Dict[str, Any]]:
        rows = self._rows_as_dicts(
            "SELECT * FROM behaviour_runs WHERE execution_id = ?", (execution_id,))
        if not rows:
            return None
        row = rows[0]
        try:
            row['custody'] = json.loads(row.pop('custody_json') or '{}')
        except (TypeError, ValueError):
            row['custody'] = {}
        return row

    def get_latest_execution_id(self) -> Optional[int]:
        """
        Get the ID of the most recent execution.
        
        Returns:
            Latest execution ID or None if no executions exist
        """
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT execution_id FROM executions 
            ORDER BY execution_time DESC 
            LIMIT 1
        """)
        
        row = cursor.fetchone()
        return row[0] if row else None

    def get_paused_executions(self) -> List[Dict[str, Any]]:
        """Get list of paused executions that can be resumed: not a stopped
        run of a wing that a finished run of it stands for (a rerun that
        saved, whose superseding raised). One that is not listed only
        because a bigger failed rerun of it is stays here (D152-CEBAR3)."""
        cursor = self.conn.cursor()
        stood_for = unlisted_unfinished_sql(self.conn, by_finished_only=True)
        cursor.execute("""
            SELECT DISTINCT e.execution_id, e.run_name, e.pipeline_name, e.execution_time,
                   r.progress_info, r.wing_name, r.total_matches
            FROM executions e
            JOIN results r ON e.execution_id = r.execution_id
            WHERE r.status = 'PAUSED'""" + (f" AND r.result_id NOT IN ({stood_for})" if stood_for else "") + """
            ORDER BY e.execution_time DESC
        """)
        
        columns = [desc[0] for desc in cursor.description]
        paused_executions = []
        
        for row in cursor.fetchall():
            execution_data = dict(zip(columns, row))

            # Parse progress info if available
            if execution_data['progress_info']:
                import json
                try:
                    execution_data['progress_details'] = json.loads(execution_data['progress_info'])
                except (json.JSONDecodeError, TypeError):
                    execution_data['progress_details'] = {}
            else:
                execution_data['progress_details'] = {}

            paused_executions.append(execution_data)
        
        return paused_executions

    def close(self):
        """Close database connection"""
        if self.conn:
            self.conn.close()
            print(f"[Database] Connection closed")
    
    def __enter__(self):
        """Context manager entry"""
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit"""
        self.close()
