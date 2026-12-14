"""Opening a case's evidence databases for reading: the evidence database
files are never modified.

Every database under ``<case>/Target_Artifacts`` is evidence: its content,
hash and times must be what the parse left. A dashboard, the timeline, the
UBA and Eye only read it, and how they open it decides what a read writes:

- a plain ``sqlite3.connect(path)`` opens read-write. A statement that writes
  (the AI dashboard's CREATE INDEX of round D152-PERF on a 2.9 GB
  ai_agents.db) changes the file, its hash and its mtime - and with its size
  the UBA's stored analysis went stale, a 3-minute re-analysis on the next
  open (round D152-PERF2);
- ``mode=ro`` refuses every write to the database file. A reader of a
  database in WAL mode (prefetch and the MFT parsers write in WAL) shares
  SQLite's ``-wal`` and ``-shm`` files beside it, creating them when they
  are missing: the database file is untouched, its sidecars appear;
- ``mode=ro&immutable=1`` takes no lock and creates nothing. It reads the
  database file alone and assumes nothing changes it, so a write made while
  it reads goes unseen, or - a checkpoint rewriting pages under a running
  statement - returns old and new rows mixed (review F2, N3).

So: the evidence database files are never modified; SQLite may create its
``-shm``/``-wal`` beside a WAL database while it is read during a parse, by a
long-lived view, or by a short read after another process wrote it (the
checked connection then reads plain). In detail:

``uri(path)`` / ``live_connect(path)`` - plain ``mode=ro``: every connection
kept between uses or read in steps (the data layer's loaders and search, the
timeline's pool, the power events, the table view, the export, Eye's data
source). SQLite's own locking keeps each statement on one state of the
database.

``connect(path)`` - a short read: ``immutable=1`` where the database file
holds everything and nothing writes it (a database in WAL mode, in a case's
Target_Artifacts folder, whose ``-wal`` holds no frame, while no section that
writes the case runs: busy_guard.is_writing_case - a parse, a re-parse, an
import). Each statement's rows, read by any fetch or a for loop, are
checked: when the database's signature() moved while it ran, the statement
runs again on a plain ``mode=ro`` connection and those rows are returned;
one whose database changed since the connection opened (a commit still in
the ``-wal``, which an immutable reader never reads) is read plain at once.
From the first change, and from the first statement that leaves state a new
connection would not have (an ATTACH, a temp object), the connection reads
through that ONE plain connection for the rest of its life, with its
functions, collations, aggregates, progress handler, authorizer and PRAGMA
settings replayed there; state it cannot carry is an error, never dropped
(_CheckedConnection, review R3-1 and L1). Used by the dashboards, the
timeline's bridge and the table loaders; a reader that attaches a database
as it opens (the Dynamic Linking statistics) opens with live_connect. The UBA opens
``immutable_uri`` and compares its sources at the start and the end of a run
instead (behavior_engine._sources_state).

A rollback-journal database is always opened ``mode=ro``: a read takes a
shared lock and creates nothing. A WAL database whose ``-wal`` holds frames
(a parse still running, or one stopped before its checkpoint) is too, so
those frames are read.

The limit (N4): signature() sees a write by the size, the mtime and the
header of the files. On a file system whose times are coarse (FAT keeps 2 s,
exFAT 10 ms) or that a network share reports late, a checkpoint inside the
same tick as the statement's first look can leave the mtime as it was; a
write that grows the database or its ``-wal`` is still seen. Accepted.

The URI is percent-encoded (file_uri), a network share's path included, so a
space or a '#' in a case folder's name cannot cut the path short.
"""

import collections
import logging
import os
import re
import sqlite3
import sys
import threading
from urllib.parse import quote

logger = logging.getLogger(__name__)

_HEADER = b"SQLite format 3\0"


def _wal_mode(path):
    """Whether the database file is in WAL mode (header bytes 18 and 19 are
    2; they stay 2 after its -wal is checkpointed away)."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(20)
    except OSError:
        return False
    return len(head) == 20 and head.startswith(_HEADER) and head[18] == 2 and head[19] == 2


def _wal_frames(path):
    """Whether the database's -wal holds at least one frame (a 32-byte header
    and more): an empty or missing -wal holds nothing the file does not."""
    try:
        return os.stat(path + "-wal").st_size > 32
    except OSError:
        return False


def _plain(path):
    """The path without a Win32 namespace prefix, made absolute: ``\\\\?\\C:\\x``
    is ``C:\\x``, ``\\\\?\\UNC\\server\\share\\x`` is ``\\\\server\\share\\x``."""
    p = str(path)
    if p[:8].upper() in ("\\\\?\\UNC\\", "//?/UNC/"):
        p = "\\\\" + p[8:]
    elif p[:4] in ("\\\\?\\", "\\\\.\\", "//?/", "//./"):
        p = p[4:]
    return os.path.abspath(p)


def file_uri(path):
    """``file:`` URI of a local or network path, percent-encoded (a space, a
    '#', a '?' or a '%' in a folder's name cannot cut the path short).

    A drive path is ``file:///C:/...``. A UNC path (``\\\\server\\share\\...``)
    is ``file:////server/share/...`` - an empty authority and the UNC path:
    SQLite refuses ``file://server/...`` (an authority other than 'localhost'),
    which urllib's pathname2url gives, so a case on a network share read
    nothing (round D152-PERF2 review, F1)."""
    p = _plain(path).replace("\\", "/")
    if p.startswith("//"):
        return "file:////" + quote(p.lstrip("/"), safe="/:$")
    return "file:///" + quote(p.lstrip("/"), safe="/:")


def _in_target_artifacts(path):
    """Whether the file lies in a case's Target_Artifacts folder: evidence,
    written by a parse alone. A database elsewhere (the correlation engine's
    output, written in WAL mode while it runs) is never opened immutable: a
    writer starting while an immutable reader reads would go unseen."""
    parts = os.path.normcase(_plain(path)).replace("/", "\\").split("\\")
    return "target_artifacts" in parts[:-1]


def is_evidence(path):
    """Whether a database is evidence (in a case's Target_Artifacts folder):
    nothing but a parse writes it - a view, a loader or an indexer refuses
    (round D152-PERF2, review F3)."""
    return _in_target_artifacts(path)


def _parse_running():
    """Whether Crow-Eye is writing a case's evidence now: a parse, a re-parse,
    an import, the MFT/USN correlation (ui/busy_guard.is_writing_case). A
    Database Search, a File Browser copy or a case open writes no evidence
    (N1). Without the GUI (the module never imported: tests, the UBA in a
    worker or on a server after its parse) nothing of Crow-Eye writes beside
    the reader."""
    guard = sys.modules.get("ui.busy_guard")
    if guard is None:
        return False
    try:
        check = getattr(guard, "is_writing_case", None) or guard.is_writing
        return bool(check())
    except Exception:
        return True


_HOT_SEEN = set()
_HOT_LOCK = threading.Lock()


def _note_hot_journal(path):
    """A rollback-journal database whose -journal holds a write that did not
    finish (a parse stopped mid-commit): a read-only reader may not roll it
    back, so SQLite refuses the read and the view shows the table empty. Said
    once per database, so it is not silent (review F7)."""
    try:
        if os.stat(path + "-journal").st_size <= 0:
            return
    except OSError:
        return
    key = os.path.normcase(os.path.abspath(path))
    with _HOT_LOCK:
        if key in _HOT_SEEN:
            return
        _HOT_SEEN.add(key)
    logger.warning("%s: database has an unfinished write (hot journal); shown empty",
                   os.path.basename(path))


def uri(path):
    """Plain read-only URI (``mode=ro``) for an evidence database: for a
    connection kept between uses or read in steps (module docstring)."""
    if not _wal_mode(path):
        _note_hot_journal(path)
    return file_uri(path) + "?mode=ro"


def immutable_uri(path):
    """``uri(path)`` plus ``immutable=1`` where that is safe (module
    docstring) - for a reader that checks for a write itself (connect(), the
    UBA)."""
    base = uri(path)
    if (_wal_mode(path) and _in_target_artifacts(path) and not _wal_frames(path)
            and not _parse_running()):
        base += "&immutable=1"
    return base


def live_connect(path, **kwargs):
    """``sqlite3.connect`` on ``uri(path)``: plain read-only, for a connection
    kept between uses or read in steps."""
    kwargs["uri"] = True
    return sqlite3.connect(uri(path), **kwargs)


# A statement that leaves state on its connection a new connection would not
# have: an attached database, a temp table, view, virtual table, index or
# trigger, a PRAGMA on the temp schema. From the first one a checked
# connection reads through its plain connection, which then holds that state
# itself (review R3-1). Matched with the comments taken out (_bare), the temp
# schema's name quoted or not.
_STATEFUL_SQL = re.compile(
    r"^\s*(?:ATTACH|DETACH"
    r"|PRAGMA\s+[\"'`\[]?temp[\"'`\]]?\s*\."
    r"|CREATE\s+(?:TEMP|TEMPORARY)\b"
    r"|CREATE\s+(?:UNIQUE\s+|VIRTUAL\s+)?(?:TABLE|VIEW|INDEX|TRIGGER)\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"[\"'`\[]?temp[\"'`\]]?\s*\.)",
    re.I)
# A connection setting (PRAGMA [schema.]name = value): replayed on the plain
# connection.
_PRAGMA_SET = re.compile(r"^\s*PRAGMA\s+(?:[\"'`\[]?\w+[\"'`\]]?\s*\.\s*)?\w+\s*(?:=|\()", re.I)
_COMMENTS = re.compile(r"/\*.*?(?:\*/|$)|--[^\n]*", re.S)


def _bare(sql):
    """`sql` with its comments taken out, for the patterns above only (a
    comment-like text inside a string can only make a read switch to plain
    early, never miss state)."""
    return _COMMENTS.sub(" ", sql) if isinstance(sql, str) else ""


class _CheckedCursor(sqlite3.Cursor):
    """A cursor of a checked connection (N3, R3-1).

    While its connection is immutable, a statement's rows are read whole at
    the first fetch - fetchall, fetchone, fetchmany or a for loop - and when
    the database changed while it ran (a checkpoint rewriting pages under it
    can mix old and new rows, or make SQLite report the file malformed) the
    statement runs again on the connection's plain ``mode=ro`` connection.
    Once its connection reads plain, a statement runs there and streams."""

    _ev_rows = None          # the immutable read's rows, buffered
    _ev_inner = None         # the plain connection's cursor, once it reads there
    _ev_failed = False
    _ev_sig = None

    def execute(self, sql, parameters=()):
        conn = self.connection
        self._ev_sql, self._ev_params = sql, parameters
        self._ev_rows = self._ev_inner = self._ev_sig = None
        self._ev_failed = False
        if conn._ev_live is None:
            bare = _bare(sql)
            if _STATEFUL_SQL.match(bare):
                conn._ev_switch("an attached database or a temp object")
            elif _PRAGMA_SET.match(bare):
                conn._ev_record(("pragma", sql), lambda c, s=sql, p=parameters: c.execute(s, p))
        if conn._ev_live is None:
            self._ev_sig = signature(conn._ev_path)
            if self._ev_sig != conn._ev_opened:
                # written since the connection opened (a commit still in the
                # -wal, which an immutable reader never reads)
                conn._ev_switch(None)
        if conn._ev_live is not None:
            return self._ev_run_live()
        try:
            return super().execute(sql, parameters)
        except sqlite3.DatabaseError:
            if not self._ev_moved():
                raise
            self._ev_failed = True           # the first fetch reads it again
            return self

    def executemany(self, sql, seq_of_parameters):
        # only a temp object takes a write on a read-only connection
        self.connection._ev_switch("a write to a temp object")
        self._ev_rows = None
        inner = self._ev_inner = self.connection._ev_live.cursor()
        inner.executemany(sql, seq_of_parameters)
        return self

    def _ev_run_live(self):
        live = self.connection._ev_live
        live.text_factory = self.connection.text_factory
        inner = live.cursor()
        inner.row_factory = self.row_factory      # the cursor's own, or the connection's
        inner.arraysize = self.arraysize
        inner.execute(self._ev_sql, self._ev_params)
        self._ev_rows, self._ev_inner = None, inner
        return self

    def _ev_moved(self):
        return self._ev_sig is not None and signature(self.connection._ev_path) != self._ev_sig

    def _ev_again(self):
        logger.info("%s changed while it was read; read again",
                    os.path.basename(self.connection._ev_path))
        self.connection._ev_switch(None)
        self._ev_run_live()

    def _ev_read(self):
        """The buffered rows, or None when the statement reads plain (_ev_inner)."""
        if self._ev_inner is not None:
            return None
        rows = self._ev_rows
        if rows is None:
            if self._ev_failed:
                self._ev_again()
                return None
            try:
                read = super().fetchall()
            except sqlite3.DatabaseError:
                if not self._ev_moved():
                    raise
                self._ev_again()
                return None
            if self._ev_moved():
                self._ev_again()
                return None
            rows = self._ev_rows = collections.deque(read)
        return rows

    def fetchall(self):
        rows = self._ev_read()
        if rows is None:
            return self._ev_inner.fetchall()
        out = list(rows)
        rows.clear()
        return out

    def fetchone(self):
        rows = self._ev_read()
        if rows is None:
            return self._ev_inner.fetchone()
        return rows.popleft() if rows else None

    def fetchmany(self, size=None):
        n = self.arraysize if size is None else size
        rows = self._ev_read()
        if rows is None:
            return self._ev_inner.fetchmany(n)
        return [rows.popleft() for _ in range(min(n, len(rows)))]

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    @property
    def description(self):
        if self._ev_inner is not None:
            return self._ev_inner.description
        return sqlite3.Cursor.description.__get__(self)

    def close(self):
        if self._ev_inner is not None:
            self._ev_inner.close()
        super().close()


class _CheckedConnection(sqlite3.Connection):
    """An immutable connection whose statements are checked (_CheckedCursor).

    It switches, once and for the rest of its life, to ONE plain ``mode=ro``
    connection of the same database (review L1, R3-1):

    - when the database changed (under a statement, or since the open);
    - from the first statement that leaves state a new connection would not
      have: an ATTACH, a temp table, view, index or trigger, a script.

    The state it can carry - SQL functions, aggregates, window functions,
    collations, the progress handler, the authorizer, the trace callback,
    PRAGMA settings, the row and text factories - is replayed on the plain
    connection. A change found while the immutable connection holds state it
    cannot carry (an attached or temp database the patterns above missed) is
    an error, never a silent read without it. A setting made through the base
    class (sqlite3.Connection.set_authorizer(conn, ...)) bypasses these
    methods and is not replayed: SQLite gives no way to read one back."""

    _ev_live = None

    def _ev_record(self, key, call):
        self.__dict__.setdefault("_ev_state", {})[key] = call
        if self._ev_live is not None:
            call(self._ev_live)

    def _ev_holds_state(self):
        # asked with the caller's progress handler and authorizer off, which
        # could stop the question itself; both are set back after it
        state = self.__dict__.get("_ev_state", {})
        sqlite3.Connection.set_progress_handler(self, None, 0)
        sqlite3.Connection.set_authorizer(self, None)
        try:
            rows = sqlite3.Connection.cursor(self, sqlite3.Cursor).execute(
                "PRAGMA database_list").fetchall()
        except sqlite3.Error:
            return True
        finally:
            for key in (("progress",), ("authorizer",)):
                if key in state:
                    state[key](self)
        return any(r[1] != "main" for r in rows)

    def _ev_switch(self, reason):
        """Read through the plain connection from now on (class docstring)."""
        if self._ev_live is not None:
            return
        if reason is None and self._ev_holds_state():
            raise sqlite3.OperationalError(
                "%s changed while it was read, and this connection holds an attached "
                "database or a temp object a new connection would not have: open it "
                "with evidence_db.live_connect" % os.path.basename(self._ev_path))
        logger.debug("%s: read plain from now on (%s)", os.path.basename(self._ev_path),
                     reason or "the database changed")
        live = sqlite3.connect(uri(self._ev_path), uri=True, **self._ev_kwargs)
        live.row_factory, live.text_factory = self.row_factory, self.text_factory
        for call in self.__dict__.get("_ev_state", {}).values():
            try:
                call(live)
            except sqlite3.Error as e:          # a setting the plain connection refuses
                logger.debug("not replayed on the plain connection: %s", e)
        self._ev_live = live

    def cursor(self, factory=None):
        return super().cursor(factory or _CheckedCursor)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, seq_of_parameters):
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, script):
        self._ev_switch("a script")
        return self._ev_live.executescript(script)

    def create_function(self, name, *args, **kwargs):
        self._ev_record(("function", name, args[:1]),
                        lambda c: sqlite3.Connection.create_function(c, name, *args, **kwargs))
        return super().create_function(name, *args, **kwargs)

    def create_aggregate(self, name, *args, **kwargs):
        self._ev_record(("aggregate", name, args[:1]),
                        lambda c: sqlite3.Connection.create_aggregate(c, name, *args, **kwargs))
        return super().create_aggregate(name, *args, **kwargs)

    def create_window_function(self, name, *args, **kwargs):
        self._ev_record(("window", name, args[:1]),
                        lambda c: sqlite3.Connection.create_window_function(c, name, *args, **kwargs))
        return super().create_window_function(name, *args, **kwargs)

    def create_collation(self, name, *args, **kwargs):
        self._ev_record(("collation", name),
                        lambda c: sqlite3.Connection.create_collation(c, name, *args, **kwargs))
        return super().create_collation(name, *args, **kwargs)

    def set_progress_handler(self, *args, **kwargs):
        self._ev_record(("progress",),
                        lambda c: sqlite3.Connection.set_progress_handler(c, *args, **kwargs))
        return super().set_progress_handler(*args, **kwargs)

    def set_authorizer(self, *args, **kwargs):
        self._ev_record(("authorizer",),
                        lambda c: sqlite3.Connection.set_authorizer(c, *args, **kwargs))
        return super().set_authorizer(*args, **kwargs)

    def set_trace_callback(self, *args, **kwargs):
        self._ev_record(("trace",),
                        lambda c: sqlite3.Connection.set_trace_callback(c, *args, **kwargs))
        return super().set_trace_callback(*args, **kwargs)

    def interrupt(self):
        if self._ev_live is not None:
            self._ev_live.interrupt()
        return super().interrupt()

    def commit(self):
        if self._ev_live is not None:
            self._ev_live.commit()
        return super().commit()

    def rollback(self):
        if self._ev_live is not None:
            self._ev_live.rollback()
        return super().rollback()

    def close(self):
        if self._ev_live is not None:
            self._ev_live.close()
        return super().close()


def connect(path, **kwargs):
    """A short read of an evidence database (module docstring): immutable
    where safe, read through one plain ``mode=ro`` connection from the first
    change of the database or the first state a new connection would not
    have (_CheckedConnection); plain ``mode=ro`` otherwise. Keyword arguments
    (timeout, check_same_thread) pass on; a caller's own factory gets a plain
    connection."""
    kwargs["uri"] = True
    opened = signature(path)          # before the open: a write after it is seen
    target = immutable_uri(path)
    if "immutable=1" not in target or "factory" in kwargs:
        return sqlite3.connect(uri(path), **kwargs)
    conn = sqlite3.connect(target, factory=_CheckedConnection, **kwargs)
    conn._ev_path, conn._ev_opened = path, opened
    conn._ev_kwargs = {k: v for k, v in kwargs.items() if k in ("timeout", "check_same_thread")}
    return conn


def signature(path):
    """What a committed write to the database changes and a read never does:
    (size, mtime, -wal size, header change counter). In rollback mode every
    commit moves the change counter (header offset 24); in WAL mode a commit
    grows the -wal, and a checkpoint writes the file (its size or mtime).
    None when the file is gone."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    try:
        wal = os.stat(path + "-wal").st_size
        if wal <= 32:
            wal = 0           # missing, empty, or a header alone: nothing in it
    except OSError:
        wal = 0
    counter = None
    try:
        with open(path, "rb") as handle:
            head = handle.read(28)
        if len(head) == 28 and head.startswith(_HEADER):
            counter = int.from_bytes(head[24:28], "big")
    except OSError:
        pass
    return (st.st_size, st.st_mtime_ns, wal, counter)
