"""
Read-only access to the case's parsed artifact databases.

Every connection is opened with the SQLite URI ``mode=ro`` so writing to (or
indexing) evidence databases is impossible by construction. Database file
names vary slightly between Crow-Eye versions (e.g. ``prefetch_data.db`` at
the artifacts root vs inside ``Prefetch/``), so each logical database has an
ordered list of candidate relative paths and the first existing one wins.
"""

import os
import sqlite3
import sys
import logging
import threading
import weakref
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# The app-wide read-only URI (utils/evidence_db.immutable_uri): a database in
# WAL mode with nothing in its -wal, no parse running, is opened immutable as
# well, so no -wal or -shm is made beside the evidence (round D152-PERF2). An
# immutable reader never sees a write made while it reads, so a run compares
# its sources at its start and its end (behavior_engine._sources_state) and an
# analysis read across a write is never kept as current (review N3). The
# engine run on its own (the uba package alone) keeps the plain mode=ro.
try:
    # immutable where safe (above)
    from utils.evidence_db import immutable_uri as _evidence_uri
    from utils.evidence_db import signature as _evidence_signature
except ImportError:                                    # pragma: no cover
    _evidence_uri = _evidence_signature = None


def evidence_uri(db_path: str) -> str:
    """The read-only URI an evidence database is opened with."""
    if _evidence_uri is not None:
        return _evidence_uri(db_path)
    # the engine alone (no utils package): the same URI, read-only
    from urllib.parse import quote
    p = os.path.abspath(db_path).replace("\\", "/")
    if p.startswith("//"):
        return "file:////" + quote(p.lstrip("/"), safe="/:$") + "?mode=ro"
    return "file:///" + quote(p.lstrip("/"), safe="/:") + "?mode=ro"


# Logical DB name -> candidate paths relative to Target_Artifacts, in
# priority order. Verified against a real case (Discord 2 26.6.26) plus the
# alternates used by older parser versions / the offline importer.
DB_CANDIDATES: Dict[str, List[str]] = {
    "registry": ["registry_data.db"],
    "lnk": ["LnkDB.db"],
    "logs": ["Log_Claw.db", os.path.join("event_logs", "event_logs.db")],
    "prefetch": ["prefetch_data.db", os.path.join("Prefetch", "prefetch_data.db")],
    "shimcache": ["shimcache.db"],
    "amcache": ["amcache.db"],
    "recyclebin": ["recyclebin_analysis.db"],
    "srum": ["srum_data.db", os.path.join("srum_database", "srum_data.db")],
    "mft": ["mft_claw_analysis.db", os.path.join("MFT_USN", "MFT_data.db")],
    "usn": ["USN_journal.db", os.path.join("MFT_USN", "USN_journal.db")],
    "mft_usn_correlated": ["mft_usn_correlated_analysis.db"],
    # Browser_Claw writes this flat in Target_Artifacts (Browser_Claw.py's
    # OUTPUT_DB_NAME beside case_artifacts_dir), the same place the timeline
    # module resolves it from.
    "browser": ["browser_analysis.db"],
    # AI_Agent_Claw.py: Claude Code, Gemini CLI and Codex session records.
    "ai_agents": ["ai_agents.db"],
}

# Tables whose row counts indicate "there is parsed data" for getStatus().
KEY_TABLES: Dict[str, List[str]] = {
    "registry": ["UserAssist", "BAM", "Shellbags", "UserProfiles", "USBDevices",
                 "InstalledSoftware", "SystemServices", "MUICache"],
    "lnk": ["LNK_Files", "Automatic_JumpLists", "Custom_JumpLists"],
    "logs": ["SecurityLogs", "SystemLogs", "ApplicationLogs"],
    "prefetch": ["prefetch_data"],
    "shimcache": ["shimcache_entries"],
    "amcache": ["InventoryApplication", "InventoryApplicationFile",
                "InventoryApplicationShortcut", "InventoryDriverBinary",
                "InventoryDevicePnp"],
    "recyclebin": ["recycle_bin_entries"],
    "srum": ["srum_application_usage", "srum_network_data_usage",
             "srum_network_connectivity"],
    "mft": ["mft_records", "filename_changes"],
    "usn": ["journal_events"],
    "mft_usn_correlated": ["mft_usn_correlated"],
    # Chromium and Gecko side by side: a case can have either, or both. Without
    # an entry here data_status() reports the database present with zero rows,
    # and the React empty state says the case has no parsed data.
    "browser": ["browser_history", "browser_downloads", "browser_cookies",
                "browser_extensions", "browser_sessions",
                "browser_gecko_history"],
    "ai_agents": ["ai_agent_sessions", "ai_agent_steps"],
}


_DB_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db3")


def is_file_db_name(name: str) -> bool:
    """A database named by its path inside Target_Artifacts (an analyst rule
    can read any parsed database, not only UBA's logical ones): relative, no
    '..', with a database suffix."""
    text = str(name or "").replace("\\", "/")
    if not text or text in DB_CANDIDATES or not text.lower().endswith(_DB_SUFFIXES):
        return False
    if text.startswith("/") or os.path.isabs(text) or ":" in text:
        return False
    return ".." not in text.split("/")


def resolve_db_path(artifacts_dir: str, logical_name: str) -> Optional[str]:
    """Return the absolute path of a logical database, or None if absent.

    ``logical_name`` is one of DB_CANDIDATES, or a path relative to
    Target_Artifacts (is_file_db_name) that must stay inside it."""
    for rel in DB_CANDIDATES.get(logical_name, []):
        path = os.path.join(artifacts_dir, rel)
        if os.path.isfile(path):
            return path
    if artifacts_dir and is_file_db_name(logical_name):
        root = os.path.realpath(artifacts_dir)
        path = os.path.realpath(os.path.join(root, *logical_name.replace("\\", "/").split("/")))
        if path.startswith(root + os.sep) and os.path.isfile(path):
            return path
    return None


def discover_databases(artifacts_dir: str, max_depth: int = 3) -> List[dict]:
    """Every SQLite database in Target_Artifacts an analyst rule can read.

    UBA's logical databases first (by their logical name), then any other
    database file, named by its path relative to Target_Artifacts. A file one
    of the logical names resolves to is listed once, under that name, so a
    rule written against it reads the same evidence the built-in rules do.
    -wal / -shm / journal files are skipped."""
    out, seen = [], set()
    if not artifacts_dir or not os.path.isdir(artifacts_dir):
        return out
    for logical in DB_CANDIDATES:
        path = resolve_db_path(artifacts_dir, logical)
        if path:
            seen.add(os.path.normcase(os.path.realpath(path)))
            out.append({"name": logical, "path": path, "logical": True,
                        "rel": os.path.relpath(path, artifacts_dir).replace("\\", "/")})
    base_depth = artifacts_dir.rstrip("\\/").count(os.sep)
    extra = []
    for folder, dirs, files in os.walk(artifacts_dir):
        if folder.count(os.sep) - base_depth >= max_depth:
            dirs[:] = []
        dirs.sort()
        for name in sorted(files):
            if not name.lower().endswith(_DB_SUFFIXES):
                continue
            path = os.path.join(folder, name)
            key = os.path.normcase(os.path.realpath(path))
            if key in seen:
                continue
            seen.add(key)
            rel = os.path.relpath(path, artifacts_dir).replace("\\", "/")
            extra.append({"name": rel, "path": path, "logical": False, "rel": rel})
    return out + extra


# How long a read waits for another writer's lock before it is tried once
# more (DbPool._probe, round UBA-R3, revision 8, M1)
BUSY_TIMEOUT_SECONDS = 10


class DatabaseBusy(RuntimeError):
    """A case database another parse held locked: the UBA run stops for that
    case and stores nothing (round UBA-R3, revisions 8 and 9, M1)."""

    def __init__(self, roles):
        self.roles = sorted(roles)
        super(DatabaseBusy, self).__init__("; ".join(busy_words(r) for r in self.roles))


def busy_words(role: str) -> str:
    """The plain line for a database that was busy: nothing runs again by
    itself, so it says what to do (round UBA-R3, revision 9, L4)."""
    return ("the %s database was busy (another parse was writing); run UBA again when it has finished"
            % role_of(role))


# Case databases the engine reads by file outside the pool (the volume map's
# partitions), named by their role too
_OTHER_ROLES = ("partitions", "case")


def role_of(logical_name: str) -> str:
    """A database's name in a log line: its logical role ('registry'), or
    "analyst rule's" for a database an analyst rule names by its path, which
    can carry a person's name (round UBA-R3, revision 8, L6)."""
    name = str(logical_name or "")
    return name if name in DB_CANDIDATES or name in _OTHER_ROLES else "analyst rule's"


def _is_lock(e) -> bool:
    text = str(e).lower()
    return isinstance(e, sqlite3.OperationalError) and ("locked" in text or "busy" in text)


class _PooledConnection(sqlite3.Connection):
    """A pooled connection that tells its pool when a query meets another
    writer's lock: the role is busy for the rest of the run, wherever the
    lock showed up, not only at the first probe (round UBA-R3, revision 9,
    M1). The error is raised as before."""

    def _met_lock(self, e):
        pool = getattr(self, "uba_pool", None)
        if pool is not None and _is_lock(e):
            pool.mark_busy(getattr(self, "uba_role", ""))

    def execute(self, *args, **kwargs):
        try:
            return super(_PooledConnection, self).execute(*args, **kwargs)
        except sqlite3.OperationalError as e:
            self._met_lock(e)
            raise

    def executemany(self, *args, **kwargs):
        try:
            return super(_PooledConnection, self).executemany(*args, **kwargs)
        except sqlite3.OperationalError as e:
            self._met_lock(e)
            raise


def _is_not_a_database(e) -> bool:
    text = str(e).lower()
    return isinstance(e, sqlite3.DatabaseError) and ("not a database" in text or "malformed" in text)


def _close(conn):
    try:
        conn.close()
    except sqlite3.Error:
        pass


def _shadow_log_times(conn, fn):
    """Temp views over the event-log tables, of the same names, whose
    EventTimestampUTC is read through `fn` (an old build's local time to UTC,
    round UBA-R4, R4-8): only the rows with no RecordNumber where the table
    has one. SQLite reads a temp view before the main table of that name, so
    every query of the log reads the converted time; rowid stays the row's."""
    try:
        conn.create_function("uba_log_utc", 1, fn)
        for (table,) in conn.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'").fetchall():
            cols = [r[1] for r in conn.execute('PRAGMA main.table_info("{}")'.format(table))]
            if "EventTimestampUTC" not in cols:
                continue
            conv = ("CASE WHEN RecordNumber IS NULL THEN uba_log_utc(EventTimestampUTC) ELSE EventTimestampUTC END"
                    if "RecordNumber" in cols else "uba_log_utc(EventTimestampUTC)")
            parts = ["rowid AS rowid"] + [
                ("{} AS EventTimestampUTC".format(conv) if c == "EventTimestampUTC" else '"{}"'.format(c))
                for c in cols if c.lower() != "rowid"]
            conn.execute('CREATE TEMP VIEW IF NOT EXISTS "{0}" AS SELECT {1} FROM main."{0}"'.format(
                table, ", ".join(parts)))
    except sqlite3.Error as e:
        logger.warning("UBA: the event log's local times could not be converted (%s)", type(e).__name__)


def open_ro(db_path: str) -> sqlite3.Connection:
    """Open a SQLite database strictly read-only, rows accessible by name.
    A database in WAL mode with nothing in its -wal is opened immutable: no
    -wal or -shm made or written beside the evidence (utils/evidence_db,
    round D152-PERF2)."""
    # the signature first, then the URI's check of the -wal: a write between
    # the two is then seen as a change (review L3)
    sig = _evidence_signature(db_path) if _evidence_signature else None
    uri = evidence_uri(db_path)
    if "immutable=1" not in uri:
        sig = None
    # a _PooledConnection: the pool that keeps it hears of any lock it meets
    conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SECONDS, factory=_PooledConnection)
    # the references the connection holds to itself (its statement cache: a
    # cycle only the cycle collector frees), counted now, while this name is
    # its only holder: DbPool closes a retired one nothing else holds
    conn.uba_own_refs = sys.getrefcount(conn) - 2
    conn.row_factory = sqlite3.Row
    if sig is not None:
        # opened immutable: it never sees a later write, so the pool opens
        # it again once its database changes (DbPool.get, review F2)
        conn.uba_evidence = (db_path, sig)
    return conn


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute('PRAGMA table_info("{}")'.format(table))]


def row_count(conn: sqlite3.Connection, table: str) -> int:
    try:
        return conn.execute('SELECT COUNT(*) FROM "{}"'.format(table)).fetchone()[0]
    except sqlite3.Error:
        return 0


class DbPool:
    """Lazy pool of read-only connections, one per thread per logical DB.

    Missing databases are remembered as None so rules can degrade cleanly
    without repeated filesystem probing.

    **Why the pool is keyed by thread.** A ``sqlite3.Connection`` may only be
    used by the thread that opened it. UBA runs its analysis on
    ``AnalysisWorker`` (a QThread) and then answers the React UI from the GUI
    thread, so a pool keyed on the logical name alone hands the GUI thread a
    connection the worker opened. That is not theoretical - it crashed
    Crow-Eye on UBA -> Sessions:

        sqlite3.ProgrammingError: SQLite objects created in a thread can only
        be used in that same thread.

    ``check_same_thread=False`` would silence it and is the wrong answer: it
    permits two threads to interleave on one connection. The timeline module
    reached the same conclusion and wrote it down - see
    ``timeline/data/timeline_data_manager.py`` line 373, "BUG FIX #1: Removed
    check_same_thread=False for thread safety". This is that module's
    ``(thread_id, key)`` pool, scaled down to UBA's needs.
    """

    def __init__(self, artifacts_dir: str):
        self.artifacts_dir = artifacts_dir
        # (thread id, logical name) -> connection or None. Never keyed on the
        # name alone; see the class docstring.
        self._conns: Dict[Tuple[int, str], Optional[sqlite3.Connection]] = {}
        # Resolved paths are just strings, so they are shared across threads -
        # a database that is missing is missing for everyone, and probing the
        # filesystem once per thread would be waste.
        self._paths: Dict[str, Optional[str]] = {}
        # logical databases whose file is not SQLite (_probe), said once
        self._unreadable = set()
        # logical databases another writer held locked past the wait and one
        # more try (_probe): the engine stops the run on them (round UBA-R3,
        # revision 8, M1). Never a cache: a later call tries again
        self.busy = set()
        self._lock = threading.Lock()
        # an old build's local-time event log (round UBA-R4, R4-8): the
        # function reading a stored time as UTC, set by the engine
        # (uba/engine/log_time.py); None reads the log as stored
        self.log_time = None
        # (thread id, logical name, weak reference to the connection) taken out
        # of the pool because its database changed. Never closed while held: a
        # cursor of it may still be reading (review N2), or a caller may hold
        # it for the run (files._OwnerIndex, review L2 of D152-PERF2b). A
        # connection sits in a cycle through its own statement cache, so only
        # the cycle collector would free one nobody holds: get() closes, on
        # its thread, the retired ones nothing but that cycle holds
        # (_close_unheld). close() and cleanup_thread_connections() close the
        # ones still alive
        self._retired = []

    def _retire(self, thread_id: int, name: str, conn):
        """Keep a weak reference to a retired connection; dead ones dropped."""
        try:
            ref = weakref.ref(conn)
        except TypeError:                       # no weak reference: kept to the end
            ref = (lambda c: (lambda: c))(conn)
        self._retired = [r for r in self._retired if r[2]() is not None]
        self._retired.append((thread_id, name, ref))

    def _close_unheld(self, thread_id: int):
        """Close this thread's retired connections that nothing holds but
        their own cycle: the references counted when each was opened
        (open_ro's uba_own_refs) and no more - no caller, no cursor. One
        without that count is left to its holders and the collector."""
        unheld = []
        with self._lock:
            keep = []
            for entry in self._retired:
                conn = entry[2]()
                if conn is None:
                    continue
                own = getattr(conn, "uba_own_refs", None)
                # less this name and getrefcount's argument
                if entry[0] == thread_id and own is not None and sys.getrefcount(conn) - 2 <= own:
                    unheld.append(conn)
                else:
                    keep.append(entry)
                del conn
            self._retired = keep
        for conn in unheld:
            _close(conn)

    def _take_retired(self, keep):
        """Remove and return (thread id, name, connection) of the retired
        connections still alive for which keep(thread id) is False."""
        out = [(t, n, r()) for t, n, r in self._retired if not keep(t)]
        self._retired = [r for r in self._retired if keep(r[0])]
        return [x for x in out if x[2] is not None]

    def set_log_time(self, fn):
        """Read every event-log time through `fn` from now on (round UBA-R4,
        R4-8: the one reading place). This thread's open logs connection is
        closed so the next read opens one that converts; another thread's is
        dropped from the pool (it opens anew on its next read)."""
        me = threading.get_ident()
        with self._lock:
            self.log_time = fn
            for key in [k for k in self._conns if k[1] == "logs"]:
                conn = self._conns.pop(key)
                if conn is not None and key[0] == me:
                    _close(conn)

    def path(self, logical_name: str) -> Optional[str]:
        with self._lock:
            if logical_name not in self._paths:
                self._paths[logical_name] = resolve_db_path(self.artifacts_dir, logical_name)
            return self._paths[logical_name]

    def get(self, logical_name: str) -> Optional[sqlite3.Connection]:
        """The connection for this logical DB **on the calling thread**."""
        key = (threading.get_ident(), logical_name)
        with self._lock:
            if key in self._conns:
                conn = self._conns[key]
                kept = getattr(conn, "uba_evidence", None)
                if kept is None or _evidence_signature(kept[0]) == kept[1]:
                    return conn
                # its database changed since it was opened immutable: a new
                # connection sees the write (D152-PERF2 review F2). The old
                # one is retired, never closed here: a cursor of it may still
                # be iterating, or a caller hold it for the run (N2, L2)
                del self._conns[key]
                self._retire(key[0], key[1], conn)
                del conn
        self._close_unheld(key[0])           # the one just retired, too, when nothing holds it
        # Resolve and open outside the lock: opening a file should not block
        # another thread that only wants a connection it already has.
        path = self.path(logical_name)
        conn = None
        if path:
            try:
                conn = open_ro(path)
            except sqlite3.Error as e:
                # its role and the error's type only: the path and the
                # error's text can quote a person's folder (round UBA-R3,
                # revision 8, L6)
                logger.warning("UBA: cannot open the %s database (%s)", role_of(logical_name), type(e).__name__)
                conn = None
            if conn is not None:
                state = self._probe(logical_name, conn)
                if state == "busy":
                    # never remembered as missing: the next call tries again (M1)
                    return None
                if state != "ok":
                    conn = None
            if conn is not None:
                # from here on, any query of this connection that meets a lock
                # makes the role busy for the run (revision 9, M1)
                try:
                    conn.uba_pool, conn.uba_role = self, logical_name
                except AttributeError:      # a plain connection: no hearing
                    pass
            if conn is not None and logical_name == "logs" and self.log_time is not None:
                _shadow_log_times(conn, self.log_time)
        with self._lock:
            # Another call on this same thread may have won the race; keep the
            # first connection so the thread only ever has one per database.
            if key in self._conns:
                existing = self._conns[key]
                if conn is not None and conn is not existing:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                return existing
            self._conns[key] = conn
        return conn

    def _probe(self, logical_name: str, conn: sqlite3.Connection) -> str:
        """'ok', 'busy', 'missing' or 'unreadable': whether an opened database
        reads. SQLite opens any file and fails only at the first query.

        - A file that is not SQLite ("file is not a database", "malformed")
          is read as missing, said once per run by its role, never its path
          (round UBA-R3, revision 7, R1).
        - A database another writer holds locked is waited for (the
          connection's busy timeout), then tried once more. Still locked, it
          is busy: recorded in `busy` for the engine, which stops the run and
          stores nothing, and never remembered as missing; the next call tries
          again, at once when the role was already found busy (revision 8,
          M1). A later good probe never takes the role off `busy`: the run
          read it without that source (revision 9, M1).
        - Any other error is said by its role and type, and the database is
          not used on this thread."""
        quick = logical_name in self.busy
        for attempt in (1, 2):
            try:
                if quick:
                    conn.execute("PRAGMA busy_timeout = 0")
                conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
                if quick:
                    conn.execute("PRAGMA busy_timeout = %d" % int(BUSY_TIMEOUT_SECONDS * 1000))
                return "ok"
            except sqlite3.Error as e:
                if _is_lock(e):
                    if quick:
                        break
                    continue
                _close(conn)
                if _is_not_a_database(e):
                    with self._lock:
                        said = logical_name in self._unreadable
                        self._unreadable.add(logical_name)
                        # missing for every thread from now on
                        self._paths[logical_name] = None
                    if not said:
                        logger.warning("UBA: the %s database is not readable (%s); it is read as missing",
                                       role_of(logical_name), type(e).__name__)
                    return "missing"
                logger.warning("UBA: the %s database could not be read (%s)", role_of(logical_name),
                               type(e).__name__)
                return "unreadable"
        _close(conn)
        with self._lock:
            self.busy.add(logical_name)
        return "busy"

    def mark_busy(self, logical_name: str):
        """A query met another writer's lock on this role (revision 9, M1)."""
        if logical_name:
            with self._lock:
                self.busy.add(logical_name)

    def has_table(self, logical_name: str, table: str) -> bool:
        conn = self.get(logical_name)
        return bool(conn) and table_exists(conn, table)

    def has_column(self, logical_name: str, table: str, column: str) -> bool:
        """Whether a case is new enough to carry this column.

        An extractor that selects a column an older case does not have gets an
        empty result and a log line, because _rows() catches the error - so the
        whole behaviour disappears from the report with nothing on screen to
        say why. Asking first is the difference between a degraded answer and
        a missing one.
        """
        conn = self.get(logical_name)
        if not conn or not table_exists(conn, table):
            return False
        try:
            return column in table_columns(conn, table)
        except sqlite3.Error:
            return False

    def cleanup_thread_connections(self, thread_id: Optional[int] = None):
        """Close the connections belonging to one thread. Defaults to this one.

        A worker calls this as it finishes, so its connections go away with it
        rather than lingering until the pool is dropped - the same contract as
        ``timeline/data/query_worker.py``, which calls the timeline manager's
        method of this name at the end of ``run()``.
        """
        if thread_id is None:
            thread_id = threading.get_ident()
        with self._lock:
            keys = [k for k in self._conns if k[0] == thread_id]
            conns = [self._conns.pop(k) for k in keys]
            if threading.get_ident() == thread_id:
                # only its own thread can close them: called from another
                # thread, they stay listed for that one (D152-PERF2c)
                conns += [c for _t, _n, c in self._take_retired(lambda t: t != thread_id)]
        mine = threading.get_ident() == thread_id
        for conn in conns:
            if conn is None:
                continue
            if not mine:
                # Closing another thread's connection raises ProgrammingError.
                # Dropping the reference is the whole job: CPython finalises it
                # when the last reference goes.
                continue
            try:
                conn.close()
            except sqlite3.Error as e:
                logger.warning("UBA: closing a pooled connection failed (%s)", type(e).__name__)

    def close(self):
        """Release every connection this pool holds, from any thread.

        Connections owned by other threads are dropped rather than closed. The
        previous version called ``close()`` on them inside ``except
        sqlite3.Error``, which also catches ProgrammingError - so every
        cross-thread close failed silently and the handles leaked while the
        code looked like it was tidying up.
        """
        with self._lock:
            keys = list(self._conns)
            conns = [self._conns.pop(k) for k in keys]
            retired = self._take_retired(lambda t: False)
            keys += [(t, n) for t, n, _c in retired]
            conns += [c for _t, _n, c in retired]
        me = threading.get_ident()
        for (thread_id, name), conn in zip(keys, conns):
            if conn is None:
                continue
            if thread_id != me:
                logger.debug("UBA: leaving the %s database to thread %s to finalise", role_of(name), thread_id)
                continue
            try:
                conn.close()
            except sqlite3.Error as e:
                logger.warning("UBA: closing the %s database failed (%s)", role_of(name), type(e).__name__)


# The status only has to say whether there is data; counting every row of the MFT,
# USN and event-log tables took seconds on a large case, on the GUI thread, before the
# User Behavior window could draw (2026-11-01). A table at the cap is listed in
# "capped": at least that many rows, never presented as the exact number.
STATUS_COUNT_CAP = 200000


def row_count_capped(conn: sqlite3.Connection, table: str, cap: int) -> int:
    try:
        return conn.execute('SELECT COUNT(*) FROM (SELECT 1 FROM "{}" LIMIT ?)'.format(table),
                            (int(cap),)).fetchone()[0]
    except sqlite3.Error:
        return 0


def data_status(artifacts_dir: str) -> dict:
    """Summarize which parsed databases exist and how much data they hold.

    Drives the React empty-state: if no known database contains rows, the UI
    tells the user to parse the computer data or add artifact evidence first.
    """
    status = {"artifacts_dir": artifacts_dir, "databases": {}, "parsed_data_available": False}
    if not artifacts_dir or not os.path.isdir(artifacts_dir):
        return status
    for name in DB_CANDIDATES:
        path = resolve_db_path(artifacts_dir, name)
        entry = {"present": path is not None, "path": path, "tables": {}, "total_rows": 0}
        if path:
            try:
                conn = open_ro(path)
                try:
                    for table in KEY_TABLES.get(name, []):
                        if table_exists(conn, table):
                            n = row_count_capped(conn, table, STATUS_COUNT_CAP)
                            entry["tables"][table] = n
                            entry["total_rows"] += n
                            if n >= STATUS_COUNT_CAP:
                                entry.setdefault("capped", []).append(table)
                finally:
                    conn.close()
            except sqlite3.Error as e:
                # its role and the error's type only (round UBA-R3, revision 8, L6)
                logger.warning("UBA: status probe failed for the %s database (%s)", role_of(name),
                               type(e).__name__)
        status["databases"][name] = entry
        if entry["total_rows"] > 0:
            status["parsed_data_available"] = True
    return status
