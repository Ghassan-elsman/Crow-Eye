"""
File and program links (round CE48-ID): search a file and see
every program that read or changed it, or search a program and see its files.

The Identity engine's family: ``IdentityBasedEngineAdapter.build_file_links``
builds the links into the run's ``correlation_results.db``; the Identity and
Time-Window results open them in the map pop-up (``gui/file_app_map.py``).

Two kinds of link, never mixed:

- **proven**: one record names both the program and the file.
  - Prefetch ``resources`` (the files a run loaded; the program is never one
    of its own files, ruling Q9);
  - Jump Lists (Automatic and Custom), the program by its AppID / AppDesc;
  - Office File MRU (its ``[T...]`` FILETIME, ruling Q5) and Trust Records;
  - LastVisitedPidlMRU (``LastSaveMRU``): a program and the FOLDER its file
    dialog last used, never a file in it (ruling Q4).
  OpenSaveMRU, RecentDocs, plain LNK files and CIDSizeMRU name no program or
  no file, so they make no link (ruling Q6).
- **nearby**: a file changed (the MFT/USN correlator's rows) while a program
  ran (a Prefetch run, a SRUM App Timeline span). Its words are always
  "changed while X ran", never "X changed it", and it never counts as proof.

Paths are keyed by ``file_key`` - ``the full edition's path_key`` (one normaliser,
never a second) plus file:/// URLs, the correlator's volume-relative paths and
Win32's trailing dots and spaces (on Win32-form paths only). Paths are placed
through the CASE's volume map (from its own Prefetch, as UBA places volumes),
never the volumes of the PC running Crow-Eye.

Storage, in the results database (ruling Q10):

- ``file_app_links``: the proven links, each with its ``link_kind`` ('' for
  no time, so a rebuild never repeats a row: SQLite's UNIQUE treats NULLs as
  distinct);
- ``file_app_runs`` and ``file_app_changes``: the run windows ('' end for a
  Prefetch run) and the change rows nearby links are computed from at query
  time (1 M changes x overlapping runs is too many to store); a SRUM span
  over 24 h is bogus and never stored;
- ``file_app_subjects``: every file and program key with its shown name, for
  the search;
- ``file_app_meta``: the case's volume map the keys were made with, the
  case's profile and account names to mask, and each case database's mtime
  and size (an unchanged case is not read again).

A rebuild adds only new rows (INSERT OR IGNORE). Other rules or another
BUILD_VERSION is another key space: the derived tables are dropped and built
again (they are derived data, not evidence).
Shown text is masked with behavioural_engine.mask_text. Headless: no Qt.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from uba.engine import path_geometry

# a case's paths read by the one reading (path_geometry.reader): Crow-Eye
# Sentinel's predicate where it is present, else the public geometry
_paths = path_geometry.reader()

logger = logging.getLogger(__name__)

# The setting (ruling Q3): how far a Prefetch run, which records its start
# only, reaches past its start when no window is chosen. GlobalConfig field,
# kept in global_config.json and read with read_global_setting.
RUN_REACH_KEY = "file_links_prefetch_run_reach_minutes"
DEFAULT_RUN_REACH_MINUTES = 10

LINK_KINDS = ("proven", "nearby")
DIRECTIONS = ("file", "program")

# The case databases read, by their file under Target_Artifacts
PREFETCH_DB = "prefetch_data.db"
LNK_DB = "LnkDB.db"
REGISTRY_DB = "registry_data.db"
SRUM_DB = "srum_data.db"
CORRELATED_DB = "mft_usn_correlated_analysis.db"

# Each source's own name, as a link's `source`
SOURCE_OF_TABLE = {
    "prefetch_data": "prefetch",
    "Automatic_JumpLists": "jumplist",
    "Custom_JumpLists": "jumplist",
    "OfficeDocuments": "office_mru",
    "LastSaveMRU": "lastvisited_mru",
    "srum_app_timeline": "srum",
    "mft_usn_correlated": "usn",
}

# How much one query returns (the map and the table stay quiet on a very
# busy program; the view says when a cap was reached)
SEARCH_LIMIT = 200       # subjects one query matches
CHANGE_LIMIT = 5000      # changes read for one file
NEARBY_LIMIT = 2000      # nearby links for one subject
TOTAL_LINK_LIMIT = 5000  # links one search lists across its subjects (the review's H5);
                         # the subjects past it are listed with their links on demand

# A SRUM span longer than this is bogus (the review's H4): counted in the
# build's stats as long_spans, never stored, never used for nearby links
LONG_SPAN_SECONDS = 24 * 3600

# The case databases a build reads - its sources and everything case_rules
# reads for the volume map (the re-review's B3); each one's mtime and size
# are kept in file_app_meta, and an unchanged case is not read again (M5)
SOURCE_DBS = ("prefetch_data.db", "LnkDB.db", "registry_data.db", "srum_data.db",
              "mft_usn_correlated_analysis.db", "partition_analysis.db", "amcache.db", "authenticode.db")
# The ones case_rules reads (CE48-ID-2): while each keeps its mtime and size,
# a build with rules=None takes the case's rules from file_app_meta and does
# not run case_rules again
RULE_DBS = ("prefetch_data.db", "partition_analysis.db", "registry_data.db", "amcache.db", "authenticode.db")
# case_rules' fallback (the case could not be read) carries this attribute:
# stored as rules_from "fallback", never kept (the review of 8668ce35e, L1)
FALLBACK_MARK = "_file_links_fallback"
# How long a read of the results database waits for another run's lock
# (seconds); past it the read raises and the view says the results are busy,
# never "not built" (the re-check of e1c1cbc0b, M2). The GUI-thread reads
# (search, counts, the map, the openers) wait BUSY_TIMEOUT_SECONDS; the
# build, off the GUI thread, waits BUILD_BUSY_TIMEOUT_SECONDS on every
# connection it opens to the results database (its kept-meta read, its
# writes).
BUSY_TIMEOUT_SECONDS = 3.0
BUILD_BUSY_TIMEOUT_SECONDS = 30
# A new build version (or other rules) is another key space: the derived
# tables are dropped and built again (the re-review's B2)
BUILD_VERSION = "3"
DERIVED_TABLES = ("file_app_links", "file_app_runs", "file_app_changes", "file_app_subjects")
# The case tables a build reads, row by row: their rows are the build's n of N
# on the run's bar (D152-CEBAR3) - on a timed test case, 7.5 minutes with
# no line in the log and the bar at 97%, nearly all of it the MFT/USN rows.
BUILD_TABLES = ((PREFETCH_DB, "prefetch_data"), (LNK_DB, "Automatic_JumpLists"),
                (LNK_DB, "Custom_JumpLists"), (REGISTRY_DB, "OfficeDocuments"),
                (REGISTRY_DB, "LastSaveMRU"), (SRUM_DB, "srum_app_timeline"),
                (CORRELATED_DB, "mft_usn_correlated"))
PROGRESS_EVERY_ROWS = 2000
# The build's SQLite page cache, in KiB (its connection only, for the build)
BUILD_CACHE_KIB = 65536

# Trailing dots and spaces are decided by the reader (the re-review's B1):
# Win32 readers drop them; Prefetch (a live case writes \VOLUME{serial} as
# C:\...), SRUM and the MFT/USN correlator keep them: 'evil.exe.' there is
# another file. A reader not named here, or none (a typed query), goes by
# the path's form.
STRIP_SOURCES = frozenset(("jumplist", "lnk", "office_mru", "office_trust", "lastvisited_mru"))
KEEP_SOURCES = frozenset(("prefetch", "srum", "usn", "mft"))

NEARBY_WORDS = "changed while %s ran"

_FMT = "%Y-%m-%d %H:%M:%S"
_PLAIN_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?$")
_OFFICE_TIME_RE = re.compile(r"\[T([0-9A-Fa-f]{16})\]")
_SRUM_SUFFIX_RE = re.compile(r"\s*\[[^\]]*\]\s*$")
_WIN32_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_KEY_TAIL_RE = re.compile(r"^(?:[a-z]:|\\device\\harddiskvolume\d+|\\\\\?\\volume\{[^}\\]*\})(\\.*)$")
_PLACED_RE = re.compile(r"^[a-z]:\\")
_NAME_KEY_RE = re.compile(r"^(name|appid|office):")
_SEGMENT_SPLIT_RE = re.compile(r"([\\/])")


# ------------------------------------------------------------------ time
def naive_utc(value) -> Optional[str]:
    """A recorded time as naive UTC text ('2026-06-01 10:00:00'), None for
    none. Crow-Eye's parsers store UTC (utils/time_utils); an aware value is
    converted to UTC, a naive one is UTC already."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if not s:
            return None
        m = _PLAIN_TS_RE.match(s)
        if m:
            text = m.group(1) + " " + m.group(2)
            return None if text.startswith(("1601-", "1970-01-01 00:00:00", "0000-")) else text
        try:
            from utils.time_utils import parse_unknown_timestamp
            dt = parse_unknown_timestamp(s)
        except Exception:
            return None
    try:
        from utils.time_utils import format_forensic_timestamp
        text = format_forensic_timestamp(dt)
    except Exception:
        return None
    return None if not text or text.startswith(("1601-", "1970-01-01 00:00:00")) else text


def _dt(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.strptime(text[:19], _FMT)
    except ValueError:
        return None


def _text(dt: datetime) -> str:
    return dt.strftime(_FMT)


def _filetime_text(hex_text: str) -> Optional[str]:
    """An Office MRU [T...] stamp (16 hex digits, a FILETIME) as naive UTC."""
    try:
        value = int(hex_text, 16)
        if not value:
            return None
        from utils.time_utils import filetime_to_datetime, format_forensic_timestamp
        return format_forensic_timestamp(filetime_to_datetime(value)) or None
    except Exception:
        return None


def run_reach_minutes() -> int:
    """The Prefetch run reach setting, in minutes (10 by default, ruling Q3)."""
    try:
        from config.case_history_manager import read_global_setting
        value = read_global_setting(RUN_REACH_KEY, DEFAULT_RUN_REACH_MINUTES)
        return max(0, int(value))
    except Exception:
        return DEFAULT_RUN_REACH_MINUTES


# ------------------------------------------------------------------- keys
def _strip_trailing(path: str) -> str:
    """Win32 drops a name's trailing dots and spaces: 'Report.docx.' and
    'Documents.\\' are 'Report.docx' and 'Documents\\' (ruling Q2). A segment
    that is only dots ('.', '..') is left as it is."""
    parts = _SEGMENT_SPLIT_RE.split(path)
    out = []
    for part in parts:
        if part in ("\\", "/") or not part or not part.strip(". "):
            out.append(part)
        else:
            out.append(part.rstrip(". "))
    return "".join(out)


def file_key(raw, rules=None, volume=None, source=None) -> Optional[str]:
    """One file's key in every form a record writes it: the full edition's path_key
    (one normaliser, never a second), plus

    - a file:/// URL, percent-decoded (the full edition's _file_url_path);
    - the MFT/USN correlator's volume-relative './Users/...', its
      volume_letter given as `volume`;
    - Win32's trailing dots and spaces, dropped per segment by the reader
      `source` (the link's source name; the re-review's B1): the Win32
      readers (STRIP_SOURCES: Jump Lists and LNK, MRU, Office) drop them;
      Prefetch, SRUM and the correlator (KEEP_SOURCES) never do - a live
      case's Prefetch writes \\VOLUME{serial} as C:\\..., so a drive letter
      proves nothing - and 'evil.exe.' there is another file. With no
      source (a typed query) the path's form decides (the review's H2): a
      drive-letter path or a file:/// URL drops them, an NT-native name
      (\\DEVICE\\..., \\VOLUME{..}\\, \\??\\, \\\\?\\) and a ./ name keep them.

    None for what cannot be placed: a bare name, %USERPROFILE%, a relative
    path, a broken correlator chain, empty. An unplaced volume keeps its own
    key; an unknown 8.3 name is never guessed."""
    if raw is None:
        return None
    s = str(raw).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith("file:///"):
        s = _paths._file_url_path(s)
    elif low.startswith("file:"):
        return None                       # a share or a host: no drive to place
    if "[unknown parent" in low:
        return None                       # the correlator's broken chain
    reader = str(source or "").strip().lower()
    if reader in STRIP_SOURCES:
        strip = True
    elif reader in KEEP_SOURCES:
        strip = False
    else:
        strip = bool(_WIN32_DRIVE_RE.match(s))   # a typed query: by the path's form
    if s.startswith("./") or s.startswith(".\\"):
        letter = str(volume or "").strip().rstrip(":\\/")
        if len(letter) != 1 or not letter.isalpha():
            return None
        s = letter + ":\\" + s[2:]
        strip = strip and reader in STRIP_SOURCES
    if strip:
        s = _strip_trailing(s)
    return _paths.path_key(s, rules)


def is_path_key(key: str) -> bool:
    """A key made from a path (not a program known only by a name)."""
    return bool(key) and not _NAME_KEY_RE.match(key)


def _key_tail(key: str) -> str:
    """A path key below its root ('\\windows\\system32\\notepad.exe'), so
    the same file on a placed and an unplaced form of one volume compares."""
    m = _KEY_TAIL_RE.match(key or "")
    return m.group(1) if m else ""


def _base(path: str) -> str:
    return re.split(r"[\\/]", str(path or ""))[-1]


def program_name(key: str, shown: str = "") -> str:
    """A program's file name for the words ('notepad.exe'), its shown name
    when it is known only by a name."""
    if is_path_key(key):
        return key.rsplit("\\", 1)[-1]
    return str(shown or key.split(":", 1)[-1])


def _name_key(prefix: str, name: str) -> str:
    return "%s:%s" % (prefix, str(name).strip().lower())


# ------------------------------------------------------------ the database
def _ref(db: str, table: str, rowid: int) -> Dict[str, Any]:
    return {"db": db, "table": table, "rowid": int(rowid)}


def _ev(refs: Sequence[Dict[str, Any]]) -> str:
    return json.dumps(list(refs), sort_keys=True, separators=(",", ":"))


def is_busy_error(error) -> bool:
    """A lock or busy error (another connection is writing): never "absent"
    (the re-check of e1c1cbc0b, M2)."""
    text = str(error or "").lower()
    return isinstance(error, sqlite3.OperationalError) and ("locked" in text or "busy" in text)


def _open_ro(path: str, timeout: Optional[float] = None) -> Optional[sqlite3.Connection]:
    """A case or results database, read only; None when it is not there.
    A lock is waited out for `timeout` seconds: BUSY_TIMEOUT_SECONDS (the
    GUI's) when None; a build passes BUILD_BUSY_TIMEOUT_SECONDS (the final
    re-check of 4484b2f29, B2)."""
    if not path or not os.path.isfile(path):
        return None
    try:
        uri = Path(os.path.abspath(path)).as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_SECONDS if timeout is None else timeout)
        return con
    except sqlite3.Error as e:
        logger.warning("File links: %s could not be opened (%s)", os.path.basename(path), e)
        return None


class _SourceBusy(Exception):
    """A case database another connection holds (a lock or busy error past
    the build's timeout): the build skips that source and says so (B2)."""


def _columns(con: sqlite3.Connection, table: str, busy_raises: bool = False) -> set:
    try:
        return {r[1] for r in con.execute('PRAGMA table_info("%s")' % table)}
    except sqlite3.Error as e:
        if busy_raises and is_busy_error(e):
            raise _SourceBusy(str(e))
        return set()


def _select(con: sqlite3.Connection, table: str, cols: Sequence[str], busy_raises: bool = False):
    """rowid and the wanted columns of a table, NULL for a column an older
    parser did not write; nothing when the table is not there. With
    `busy_raises` (a build's case reads) a lock or busy error raises
    _SourceBusy, never "no rows"."""
    have = _columns(con, table, busy_raises)
    if not have:
        return
    picked = ", ".join('"%s"' % c if c in have else "NULL" for c in cols)
    try:
        cur = con.execute('SELECT rowid, %s FROM "%s"' % (picked, table))
    except sqlite3.Error as e:
        if busy_raises and is_busy_error(e):
            raise _SourceBusy(str(e))
        logger.warning("File links: %s not read (%s)", table, e)
        return
    try:
        for row in cur:
            yield row
    except sqlite3.Error as e:
        if busy_raises and is_busy_error(e):
            raise _SourceBusy(str(e))
        raise


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS file_app_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        link_kind TEXT NOT NULL,
        source TEXT NOT NULL,
        file_key TEXT NOT NULL,
        file_shown TEXT,
        program_key TEXT NOT NULL,
        program_shown TEXT,
        ts TEXT NOT NULL DEFAULT '',          -- '' for no time (H1: NULLs never repeat a UNIQUE)
        words TEXT,
        evidence TEXT NOT NULL,
        UNIQUE (link_kind, source, file_key, program_key, ts, evidence))""",
    "CREATE INDEX IF NOT EXISTS idx_file_app_links_file ON file_app_links(file_key, ts)",
    "CREATE INDEX IF NOT EXISTS idx_file_app_links_program ON file_app_links(program_key, ts)",
    """CREATE TABLE IF NOT EXISTS file_app_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        program_key TEXT NOT NULL,
        program_shown TEXT,
        source TEXT NOT NULL,
        start_ts TEXT NOT NULL,
        end_ts TEXT NOT NULL DEFAULT '',      -- '' for a Prefetch run (no recorded end)
        evidence TEXT NOT NULL,
        UNIQUE (program_key, source, start_ts, end_ts, evidence))""",
    "CREATE INDEX IF NOT EXISTS idx_file_app_runs_span ON file_app_runs(start_ts, end_ts)",
    "CREATE INDEX IF NOT EXISTS idx_file_app_runs_program ON file_app_runs(program_key, start_ts)",
    """CREATE TABLE IF NOT EXISTS file_app_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_key TEXT NOT NULL,
        source TEXT NOT NULL,
        ts TEXT NOT NULL,
        evidence TEXT NOT NULL,
        UNIQUE (file_key, ts, source))""",
    "CREATE INDEX IF NOT EXISTS idx_file_app_changes_ts ON file_app_changes(ts)",
    """CREATE TABLE IF NOT EXISTS file_app_subjects (
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        shown TEXT,
        match_text TEXT,
        PRIMARY KEY (kind, key))""",
    """CREATE TABLE IF NOT EXISTS file_app_meta (
        name TEXT PRIMARY KEY,
        value TEXT)""",
)


def _has_table(con: sqlite3.Connection, table: str) -> bool:
    """Whether the database holds `table`. Only "no such table" reads as
    absent: a lock, a busy database or any other error raises (the
    re-check of e1c1cbc0b, M2: a results database another run is writing is
    never "not built")."""
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                           (table,)).fetchone() is not None
    except sqlite3.OperationalError as e:
        if "no such table" in str(e).lower():
            return False
        raise


# ------------------------------------------------------------ the case
def case_rules(artifacts_dir: str):
    """the case's path rules for the case in `artifacts_dir`: its own volume
    map, from its own Prefetch (and partitions), placed as UBA places
    volumes (behavior_engine.case_of_folder: volume_map, system_drive_of,
    volume_trust, for_case). Never the volumes of the PC running Crow-Eye.
    When the case cannot be read the fallback (C:, no map) is marked
    (FALLBACK_MARK): a build never keeps it (the review of 8668ce35e, L1)."""
    try:
        from uba.engine import behavior_engine as _uba
        return _uba.case_rules(case=_uba.case_of_folder(artifacts_dir))
    except Exception as e:
        logger.warning("File links: the case's volume map could not be read (%s); C: and no map", e)
        rules = _paths.for_case()
        try:
            setattr(rules, FALLBACK_MARK, True)
        except Exception:
            pass
        return rules


def case_names(artifacts_dir: str, build: bool = False) -> List[str]:
    """The case's profile folder names and its people's account names
    (UserProfiles, UserAccounts), to mask in what is shown (round CE48-4's
    rules); [] when the case has no such tables. `build`: read as a build
    reads (BUILD_BUSY_TIMEOUT_SECONDS; a held database raises _SourceBusy)."""
    names = set()
    con = _open_ro(os.path.join(artifacts_dir or "", REGISTRY_DB),
                   timeout=BUILD_BUSY_TIMEOUT_SECONDS if build else None)
    if con is None:
        return []
    try:
        for _rowid, sid, user, image in _select(con, "UserProfiles",
                                                ("user_sid", "username", "profile_image_path"), build):
            if not str(sid or "").upper().startswith("S-1-5-21-"):
                continue
            for value in (user, _base(image)):
                if str(value or "").strip():
                    names.add(str(value).strip())
        for _rowid, sid, user in _select(con, "UserAccounts", ("user_sid", "username"), build):
            if str(sid or "").upper().startswith("S-1-5-21-") and str(user or "").strip():
                names.add(str(user).strip())
    finally:
        con.close()
    return sorted(names)


# ------------------------------------------------------------ the sources
class _Collector(object):
    """What one build found, before it is stored."""

    def __init__(self, rules, progress=None, rows_total=0):
        self.rules = rules
        self.links: List[tuple] = []
        self.runs: List[tuple] = []
        self.subjects: Dict[Tuple[str, str], str] = {}
        self._keys: Dict[Tuple[str, Optional[str], Optional[str]], Optional[str]] = {}
        # the case databases skipped as busy (B2): counted in the stats, and
        # their state is not stored, so the next build reads them
        self.busy: set = set()
        # n of N for the run's bar (D152-CEBAR3): the rows read from the
        # case's tables, of about rows_total (their largest rowids)
        self.progress = progress
        self.rows_read = 0
        self.rows_total = max(0, int(rows_total or 0))

    def count(self, rows):
        """`rows`, counted for the build's progress: every PROGRESS_EVERY_ROWS."""
        for row in rows:
            self.rows_read += 1
            if self.progress is not None and self.rows_read % PROGRESS_EVERY_ROWS == 0:
                self.report()
            yield row

    def report(self, last=False):
        if self.progress is None:
            return
        total = max(self.rows_total, self.rows_read)
        try:
            self.progress(total if last else self.rows_read, total)
        except Exception as e:                      # progress never breaks a build
            logger.debug("File links: progress not reported (%s)", e)

    def source_busy(self, db_name: str, error):
        logger.warning("File links: %s is busy (another program holds it: %s); not read in this build, "
                       "read again by the next one", db_name, error)
        self.busy.add(db_name)

    def key(self, raw, volume=None, source=None) -> Optional[str]:
        k = (raw, volume, source)
        if k not in self._keys:
            if len(self._keys) > 400000:
                self._keys.clear()
            self._keys[k] = file_key(raw, self.rules, volume, source)
        return self._keys[k]

    def subject(self, kind: str, key: str, shown: str):
        if (kind, key) not in self.subjects:
            self.subjects[(kind, key)] = shown or key

    def proven(self, source, fkey, pkey, pshown, ts, words, refs):
        self.subject("file", fkey, fkey)
        self.subject("program", pkey, pshown)
        self.links.append(("proven", source, fkey, fkey, pkey, pshown, ts or "", words, _ev(refs)))

    def run(self, pkey, pshown, source, start, end, refs):
        if not start:
            return
        self.subject("program", pkey, pshown)
        self.runs.append((pkey, pshown, source, start, end or "", _ev(refs)))


def _prefetch_program(exe: str, app_id: str, paths: Sequence[str], col: _Collector):
    """(key, raw path) of a Prefetch file's program: the run's own path
    (_meta.app_id) where the case's map places it, else the loaded file of
    the same name, else either unplaced, else its name only."""
    exe_l = str(exe or "").strip().lower()

    def same_name(p):
        base = _base(p).lower()
        return bool(exe_l) and (base == exe_l or (len(exe_l) >= 29 and base.startswith(exe_l)))

    app_key = col.key(app_id, source="prefetch") if app_id else None
    cands = [(p, col.key(p, source="prefetch")) for p in paths if same_name(p)]
    if app_key and _PLACED_RE.match(app_key):
        return app_key, app_id
    for p, k in cands:
        if k and _PLACED_RE.match(k):
            return k, p
    if app_key:
        return app_key, app_id
    for p, k in cands:
        if k:
            return k, p
    if exe_l:
        return _name_key("name", exe_l), exe
    return None, None


def _read_prefetch(art: str, col: _Collector):
    con = _open_ro(os.path.join(art, PREFETCH_DB), timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    if con is None:
        return
    try:
        for rowid, exe, last, run_times, resources in col.count(_select(
                con, "prefetch_data", ("executable_name", "last_executed", "run_times", "resources"), True)):
            app_id, paths = "", []
            for item in _paths._json_list(resources):
                if not isinstance(item, dict):
                    continue
                meta = item.get("_meta")
                if isinstance(meta, dict) and meta.get("app_id"):
                    app_id = str(meta.get("app_id"))
                if item.get("path"):
                    paths.append(str(item.get("path")))
            pkey, _raw = _prefetch_program(exe, app_id, paths, col)
            if not pkey:
                continue
            pshown = pkey if is_path_key(pkey) else str(exe or "").strip()
            name = program_name(pkey, pshown)
            refs = [_ref(PREFETCH_DB, "prefetch_data", rowid)]
            ts = naive_utc(last)
            tail = _key_tail(pkey)
            for p in paths:
                fkey = col.key(p, source="prefetch")
                if not fkey or fkey == pkey or (tail and _key_tail(fkey) == tail):
                    continue          # the program is not one of its own loaded files (Q9)
                col.proven("prefetch", fkey, pkey, pshown, ts,
                           "%s loaded it when it ran (Prefetch)" % name, refs)
            starts = [naive_utc(t) for t in _paths._json_list(run_times)] or [ts]
            for start in sorted(set(s for s in starts if s)):
                col.run(pkey, pshown, "prefetch", start, None, refs)
    except _SourceBusy as e:
        col.source_busy(PREFETCH_DB, e)
    finally:
        con.close()


def _read_jumplists(art: str, col: _Collector):
    con = _open_ro(os.path.join(art, LNK_DB), timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    if con is None:
        return
    try:
        for table in ("Automatic_JumpLists", "Custom_JumpLists"):
            for rowid, appid, desc, local, access in col.count(_select(
                    con, table, ("AppID", "AppDesc", "Local_Path", "Time_Access"), True)):
                fkey = col.key(local, source="jumplist")
                if not fkey:
                    continue
                appid_l = str(appid or "").strip().lower()
                desc_s = str(desc or "").strip()
                if desc_s.lower() == "unknown":
                    desc_s = ""
                if not appid_l and not desc_s:
                    continue
                pkey = _name_key("appid", appid_l) if appid_l else _name_key("name", desc_s)
                pshown = desc_s or "AppID %s" % appid_l
                col.proven("jumplist", fkey, pkey, pshown, naive_utc(access),
                           "%s listed it in its Jump List" % pshown, [_ref(LNK_DB, table, rowid)])
    except _SourceBusy as e:
        col.source_busy(LNK_DB, e)
    finally:
        con.close()


def _read_registry(art: str, col: _Collector):
    con = _open_ro(os.path.join(art, REGISTRY_DB), timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    if con is None:
        return
    try:
        for rowid, app, kind, document, last in col.count(_select(
                con, "OfficeDocuments", ("application", "kind", "document", "last_written"), True)):
            app_s = str(app or "").strip()
            doc = str(document or "").strip()
            if not app_s or not doc:
                continue
            refs = [_ref(REGISTRY_DB, "OfficeDocuments", rowid)]
            pkey = _name_key("office", app_s)
            if str(kind or "").strip().lower() == "trustrecord":
                fkey = col.key(doc, source="office_trust")
                if fkey:
                    col.proven("office_trust", fkey, pkey, app_s, naive_utc(last),
                               "%s trusted it (editing or content was enabled)" % app_s, refs)
                continue
            # File MRU: [F..][T<FILETIME>][O..]*<path> (ruling Q5); the [T]
            # stamp first, the row's last_written as the fallback, else none
            path = doc.split("*", 1)[1] if doc.startswith("[") and "*" in doc else doc
            fkey = col.key(path, source="office_mru")
            if not fkey:
                continue
            m = _OFFICE_TIME_RE.search(doc.split("*", 1)[0])
            ts = (_filetime_text(m.group(1)) if m else None) or naive_utc(last)
            col.proven("office_mru", fkey, pkey, app_s, ts,
                       "%s listed it in its recent files" % app_s, refs)
        # LastVisitedPidlMRU: a program and the folder its dialog last used
        # (ruling Q4): the folder is proven, no file in it is
        for rowid, app, folder, access, key_write in col.count(_select(
                con, "LastSaveMRU", ("application", "folder_path", "access_date", "key_last_write"), True)):
            app_s = str(app or "").strip()
            fkey = col.key(folder, source="lastvisited_mru")
            if not app_s or not fkey:
                continue
            col.proven("lastvisited_mru", fkey, _name_key("name", app_s), app_s,
                       naive_utc(access) or naive_utc(key_write),
                       "%s used this folder in its open or save dialog" % app_s,
                       [_ref(REGISTRY_DB, "LastSaveMRU", rowid)])
    except _SourceBusy as e:
        col.source_busy(REGISTRY_DB, e)
    finally:
        con.close()


def _read_srum(art: str, col: _Collector, stats: Dict[str, int]):
    """SRUM App Timeline spans as run windows: end = end_time (else the
    record time), start = end - span_ms (else duration_ms), the full edition's
    reading. A span over LONG_SPAN_SECONDS (24 h) is bogus (the review's
    H4): counted in stats["long_spans"], never stored."""
    con = _open_ro(os.path.join(art, SRUM_DB), timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    if con is None:
        return
    try:
        for rowid, stamp, end_time, span, duration, app_path in col.count(_select(
                con, "srum_app_timeline", ("timestamp", "end_time", "span_ms", "duration_ms", "app_path"), True)):
            end = _dt(naive_utc(end_time) or naive_utc(stamp))
            try:
                ms = float(span or duration or 0)
            except (TypeError, ValueError):
                ms = 0.0
            if end is None or ms <= 0:
                continue
            if ms > LONG_SPAN_SECONDS * 1000.0:
                stats["long_spans"] += 1
                continue
            path = _SRUM_SUFFIX_RE.sub("", str(app_path or ""))
            pkey = col.key(path, source="srum")
            if not pkey:
                continue
            start = end - timedelta(milliseconds=ms)
            col.run(pkey, pkey, "srum", _text(start), _text(end), [_ref(SRUM_DB, "srum_app_timeline", rowid)])
    except _SourceBusy as e:
        col.source_busy(SRUM_DB, e)
    finally:
        con.close()


def _store_changes(art: str, col: _Collector, out: sqlite3.Connection) -> int:
    """The MFT/USN correlator's rows as changes: a USN record's time
    (source 'usn') and the MFT $SI modified time (source 'mft'), streamed
    into the results database in batches."""
    con = _open_ro(os.path.join(art, CORRELATED_DB), timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    if con is None:
        return 0
    stored = 0
    batch, subjects = [], []
    seen = set()
    sql = "INSERT OR IGNORE INTO file_app_changes (file_key, source, ts, evidence) VALUES (?, ?, ?, ?)"
    subject_sql = "INSERT OR IGNORE INTO file_app_subjects (kind, key, shown, match_text) VALUES (?, ?, ?, ?)"

    def write_changes(rows):
        # In the UNIQUE index's order (file_key, ts, source): the inserts walk
        # the index instead of jumping about it (D152-CEBAR3). A stable sort,
        # so of two rows with one key the first read is still the one kept.
        rows.sort(key=_change_order)
        out.executemany(sql, rows)

    # Into an empty table (a first build, or a rebuild after the key space
    # changed) the time index is built once, after the rows, not row by row.
    fresh = out.execute("SELECT 1 FROM file_app_changes LIMIT 1").fetchone() is None
    if fresh:
        out.execute("DROP INDEX IF EXISTS idx_file_app_changes_ts")
    try:
        try:
            for rowid, volume, path, usn_ts, si_mod in col.count(_select(
                    con, "mft_usn_correlated",
                    ("volume_letter", "reconstructed_path", "usn_timestamp", "si_modification_time"), True)):
                fkey = col.key(path, volume, source="usn")
                if not fkey:
                    continue
                ev = None
                for source, value in (("usn", usn_ts), ("mft", si_mod)):
                    ts = naive_utc(value)
                    if not ts:
                        continue
                    if ev is None:
                        ev = '[{"db":"%s","rowid":%d,"table":"mft_usn_correlated"}]' % (CORRELATED_DB, rowid)
                    batch.append((fkey, source, ts, ev))
                if ev is not None and fkey not in seen:
                    seen.add(fkey)
                    subjects.append(("file", fkey, fkey, fkey))
                if len(batch) >= 50000:
                    write_changes(batch)
                    stored += len(batch)
                    batch = []
                if len(subjects) >= 50000:
                    subjects.sort()             # one row per key: any order is the same rows
                    out.executemany(subject_sql, subjects)
                    subjects = []
        except _SourceBusy as e:
            col.source_busy(CORRELATED_DB, e)
        if batch:
            write_changes(batch)
            stored += len(batch)
        if subjects:
            subjects.sort()
            out.executemany(subject_sql, subjects)
    finally:
        con.close()
        if fresh:
            out.execute("CREATE INDEX IF NOT EXISTS idx_file_app_changes_ts ON file_app_changes(ts)")
    return stored


def _change_order(row):
    """A change row's place in the UNIQUE (file_key, ts, source) index."""
    return (row[0], row[2], row[1])


def _source_state(art: str) -> Dict[str, str]:
    """Each case database's mtime and size, as file_app_meta keeps them."""
    out = {}
    for name in SOURCE_DBS:
        try:
            st = os.stat(os.path.join(art, name))
            out["source_db:" + name] = "mtime_ns=%d size=%d" % (st.st_mtime_ns, st.st_size)
        except OSError:
            out["source_db:" + name] = "missing"
    return out


def _rules_text(rules) -> str:
    return json.dumps([getattr(rules, "system_drive", "") or "c:",
                       dict(sorted((getattr(rules, "volumes", None) or {}).items()))])


def _stored_meta(results_db: str) -> Optional[Dict[str, str]]:
    """What the last build kept in file_app_meta; None when the results
    database holds no build. A results database another run holds locked
    raises (M2): read as "no build" it would skip the rekey."""
    if not os.path.isfile(results_db):
        return None
    try:
        con = sqlite3.connect(results_db, timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    except sqlite3.Error:
        return None
    try:
        if not _has_table(con, "file_app_meta") or not _has_table(con, "file_app_links"):
            return None
        return _meta(con)
    except sqlite3.Error as e:
        if is_busy_error(e):
            raise
        return None
    finally:
        con.close()


def _same_key_space(meta: Dict[str, str], rules_text: str) -> bool:
    """Built by this build version with these very rules (the re-review's B2)."""
    return meta.get("build_version") == BUILD_VERSION and meta.get("rules") == rules_text


def _unchanged(meta: Optional[Dict[str, str]], state: Dict[str, str], rules_text: str) -> bool:
    """The results database was built from these very case databases (their
    mtime and size), by this build, with these rules."""
    if meta is None or not _same_key_space(meta, rules_text):
        return False
    return all(meta.get(name) == value for name, value in state.items())


def _case_rules_kept(meta: Optional[Dict[str, str]], state: Dict[str, str]):
    """The case's own rules as the last build kept them, when that build
    computed them (case_rules, not its fallback: L1), with the same
    the full edition's RULES_VERSION (L2), and none of RULE_DBS changed since
    (their mtime and size); None otherwise: case_rules reads the case
    again."""
    if not meta or meta.get("rules_from") != "case" or meta.get("build_version") != BUILD_VERSION:
        return None
    if meta.get("rules_version") != str(getattr(_paths, "RULES_VERSION", "")):
        return None
    if not meta.get("rules") or meta.get("rules") != _rules_text(_stored_rules(meta)):
        return None
    if any(meta.get("source_db:" + name) != state.get("source_db:" + name) for name in RULE_DBS):
        return None
    return _stored_rules(meta)


def _note_rules(results_db: str, meta: Dict[str, str], rules_from: str):
    """A skipped build whose rules were computed again (another
    RULES_VERSION, or after a fallback) and came out the same: where they
    came from is written, so the next build can keep them."""
    if rules_from == "given":
        return
    now = {"rules_from": rules_from, "rules_version": str(getattr(_paths, "RULES_VERSION", ""))}
    if all(meta.get(k) == v for k, v in now.items()):
        return
    try:
        con = sqlite3.connect(results_db, timeout=BUILD_BUSY_TIMEOUT_SECONDS)
        try:
            con.executemany("INSERT OR REPLACE INTO file_app_meta (name, value) VALUES (?, ?)", sorted(now.items()))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.debug("File links: the rules' origin not noted (%s)", e)


def _migrate_nulls(out: sqlite3.Connection):
    """A results database built before the review's H1 kept NULL for no time
    and no end: made '' once, any row it repeats dropped."""
    for table, column in (("file_app_links", "ts"), ("file_app_runs", "end_ts")):
        try:
            if out.execute("SELECT 1 FROM %s WHERE %s IS NULL LIMIT 1" % (table, column)).fetchone():
                out.execute("UPDATE OR IGNORE %s SET %s = '' WHERE %s IS NULL" % (table, column, column))
                out.execute("DELETE FROM %s WHERE %s IS NULL" % (table, column))
        except sqlite3.Error as e:
            logger.debug("File links: %s.%s not migrated (%s)", table, column, e)


def _same_folder(a, b) -> bool:
    """The same folder (case and separators aside)."""
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _rows_estimate(art: str) -> int:
    """About how many rows a build reads (BUILD_TABLES): each table's largest
    rowid, which costs nothing to read (a count walks the table). 0 for a
    table that is not there or cannot be read."""
    total = 0
    for db_name, table in BUILD_TABLES:
        con = _open_ro(os.path.join(art, db_name), timeout=BUSY_TIMEOUT_SECONDS)
        if con is None:
            continue
        try:
            row = con.execute('SELECT max(rowid) FROM "%s"' % table).fetchone()
            total += int(row[0] or 0) if row else 0
        except (sqlite3.Error, TypeError, ValueError):
            pass
        finally:
            con.close()
    return total


def will_build(artifacts_dir: str, results_db: str) -> bool:
    """Whether build_links(artifacts_dir, results_db) would read the case,
    without reading it: False when the results database holds a build of
    these very case databases, by this build, with the rules the case's last
    build kept (the run's plan gives the build its share of the bar only
    when it will run, D152-CEBAR3). True when it cannot tell."""
    try:
        art = os.path.abspath(artifacts_dir or "")
        meta = _stored_meta(results_db)
        if meta is None:
            return True
        state = _source_state(art)
        rules = _case_rules_kept(meta, state)
        if rules is None:
            return True
        return not _unchanged(meta, state, _rules_text(rules))
    except Exception:
        return True


def _stats(**values) -> Dict[str, int]:
    out = {"proven_read": 0, "proven_new": 0, "runs": 0, "changes_read": 0, "long_spans": 0,
           "skipped": 0, "cancelled": 0, "busy": 0}
    out.update(values)
    return out


def build_links(artifacts_dir: str, results_db: str, rules=None, cancel=None,
                progress=None) -> Dict[str, int]:
    """Read the case's own tables under `artifacts_dir` (Target_Artifacts)
    and store the links in `results_db` (file_app_links and the tables
    nearby links are computed from). `rules` give the case's volume map;
    None reads the case's own (case_rules: its Prefetch, as UBA places
    volumes), computed first and always compared with the stored ones -
    unless none of RULE_DBS changed since the build that computed them:
    then file_app_meta's are used and case_rules is not run (CE48-ID-2;
    never case_rules' fallback, nor under another reading's RULES_VERSION). A
    re-run adds only new rows; a case whose databases did not change since
    (their mtime and size, kept in file_app_meta) is not read again (the
    review's M5). Other rules or another BUILD_VERSION is another key space:
    the derived tables (DERIVED_TABLES) are dropped and built again (the
    re-review's B2). `cancel`, a callable, is checked between
    sources: a cancelled build stores nothing. The case databases are read
    with BUILD_BUSY_TIMEOUT_SECONDS; one still held past it is skipped and
    counted in `busy`, and its state is not stored (the build is kept as
    incomplete), so the next build of the unchanged case reads it (the
    final re-check of 4484b2f29, B2). An existing rollback-journal results
    database is switched to WAL by the build that writes it (B1b). Returns
    counts read: proven_read, proven_new, runs, changes_read, long_spans
    (SRUM spans over 24 h, never used), skipped, cancelled, busy.
    `progress(done, total)`, a callable, hears the rows read from the case's
    tables of about how many (_rows_estimate), every PROGRESS_EVERY_ROWS and
    at the end (D152-CEBAR3)."""
    art = os.path.abspath(artifacts_dir or "")
    state = _source_state(art)
    meta = _stored_meta(results_db)
    # the last build's names, kept for a busy registry only when that build
    # read this very case (the last re-check of 5723cc12a, L1: privacy)
    stored_names = None
    if meta and _same_folder(meta.get("artifacts_dir"), art):
        stored_names = meta.get("mask_names")
    # the case's rules first, always compared (the re-review's B3); while the
    # databases case_rules reads are unchanged, the stored ones (CE48-ID-2)
    rules_from = "given"
    if rules is None:
        rules_from = "case"
        rules = _case_rules_kept(meta, state)
        if rules is None:
            rules = case_rules(art)
            if getattr(rules, FALLBACK_MARK, False):
                rules_from = "fallback"
    rules_text = _rules_text(rules)
    if _unchanged(meta, state, rules_text):
        logger.info("File links: the case's databases are unchanged since the last build; not read again")
        _note_rules(results_db, meta, rules_from)
        return _stats(skipped=1)
    rekey = meta is not None and not _same_key_space(meta, rules_text)

    def cancelled() -> bool:
        try:
            return bool(cancel is not None and cancel())
        except Exception:
            return False

    col = _Collector(rules, progress=progress,
                     rows_total=_rows_estimate(art) if progress is not None else 0)
    col.report()
    stats = _stats()
    for reader in (_read_prefetch, _read_jumplists, _read_registry):
        if cancelled():
            return _stats(cancelled=1)
        reader(art, col)
    if cancelled():
        return _stats(cancelled=1)
    _read_srum(art, col, stats)
    if cancelled():
        return _stats(cancelled=1)

    folder = os.path.dirname(os.path.abspath(results_db))
    if folder:
        os.makedirs(folder, exist_ok=True)
    created = not os.path.isfile(results_db) or os.path.getsize(results_db) == 0
    out = sqlite3.connect(results_db, timeout=BUILD_BUSY_TIMEOUT_SECONDS)
    try:
        if created:
            # a results database this build creates is WAL: a search reads
            # while a later run writes (the re-check of e1c1cbc0b, M2)
            out.execute("PRAGMA journal_mode=WAL")
        else:
            # an older rollback-journal one is switched now (B1b); when the
            # switch fails (another connection has it open) it stays as it is
            try:
                mode = out.execute("PRAGMA journal_mode").fetchone()[0]
                if str(mode or "").lower() != "wal":
                    out.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error as e:
                logger.info("File links: the results database stays in its journal mode (%s)", e)
        out.execute("PRAGMA synchronous = NORMAL")
        # The build's page cache (D152-CEBAR3): the changes' two indexes
        # outgrow SQLite's 2 MB default on a real case (5.2 M changes).
        out.execute("PRAGMA cache_size = -%d" % BUILD_CACHE_KIB)
        if rekey:
            # another key space (other rules or build version): the derived
            # tables are dropped and built again (the re-review's B2)
            logger.info("File links: the rules or the build changed; the derived tables are built again")
            for table in DERIVED_TABLES:
                out.execute("DROP TABLE IF EXISTS %s" % table)
        for ddl in _SCHEMA:
            out.execute(ddl)
        _migrate_nulls(out)
        before = out.execute("SELECT count(*) FROM file_app_links").fetchone()[0]
        out.executemany(
            "INSERT OR IGNORE INTO file_app_links (link_kind, source, file_key, file_shown, program_key, "
            "program_shown, ts, words, evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", col.links)
        out.executemany(
            "INSERT OR IGNORE INTO file_app_runs (program_key, program_shown, source, start_ts, end_ts, "
            "evidence) VALUES (?, ?, ?, ?, ?, ?)", col.runs)
        out.executemany(
            "INSERT OR IGNORE INTO file_app_subjects (kind, key, shown, match_text) VALUES (?, ?, ?, ?)",
            [(kind, key, shown, ("%s\n%s" % (key, shown)).lower())
             for (kind, key), shown in col.subjects.items()])
        changes = _store_changes(art, col, out)
        after = out.execute("SELECT count(*) FROM file_app_links").fetchone()[0]
        try:
            names_text = json.dumps(case_names(art, build=True))
        except _SourceBusy as e:
            # the names unread: this case's last ones kept, never another
            # case's (L1); "[]" when the last build read another case
            col.source_busy(REGISTRY_DB, e)
            names_text = stored_names or "[]"
        meta = {
            "system_drive": getattr(rules, "system_drive", "") or "c:",
            "volumes": json.dumps(dict(sorted((getattr(rules, "volumes", None) or {}).items()))),
            "rules": rules_text,
            "rules_from": rules_from,
            "rules_version": str(getattr(_paths, "RULES_VERSION", "")),
            "mask_names": names_text,
            "artifacts_dir": art,
            "long_spans": str(stats["long_spans"]),
            "build_version": BUILD_VERSION,
            # the case databases skipped as busy: the build is incomplete (B2)
            "incomplete": json.dumps(sorted(col.busy)) if col.busy else "",
        }
        # a busy source's state is not stored (its old one dropped): the
        # next build of the unchanged case is not skipped and reads it (B2)
        busy_state = sorted("source_db:" + name for name in col.busy)
        meta.update({name: value for name, value in state.items() if name not in busy_state})
        out.execute("DELETE FROM file_app_meta WHERE name = 'max_span_seconds'")
        out.executemany("DELETE FROM file_app_meta WHERE name = ?", [(name,) for name in busy_state])
        out.executemany("INSERT OR REPLACE INTO file_app_meta (name, value) VALUES (?, ?)", sorted(meta.items()))
        out.commit()
    finally:
        out.close()
    col.report(last=True)
    stats.update(proven_read=len(col.links), proven_new=after - before, runs=len(col.runs), changes_read=changes,
                 busy=len(col.busy))
    logger.info("File links: %(proven_read)d proven links read (%(proven_new)d new), %(runs)d run "
                "windows, %(changes_read)d changes, %(long_spans)d SRUM spans over 24 h not used, "
                "%(busy)d case databases busy (read by the next build)", stats)
    return stats


def build_into_output(output_dir: str, artifacts_dir: str, rules=None, cancel=None,
                      progress=None) -> Dict[str, int]:
    """build_links into <output_dir>/correlation_results.db (the run's own
    results database), as the engines call it."""
    return build_links(artifacts_dir, os.path.join(output_dir, "correlation_results.db"), rules=rules,
                       cancel=cancel, progress=progress)


def build_for_engine(engine, artifacts_dir: Optional[str] = None, rules=None,
                     cancel=None, progress=None) -> Optional[Dict[str, int]]:
    """What an engine's build_file_links does: the links into its own
    results database (<output dir>/correlation_results.db), from the case's
    Target_Artifacts (given, else found from the engine's config or output
    folder). None, with a log line, when either is not known."""
    output = getattr(engine, "_output_dir", None) or getattr(getattr(engine, "config", None),
                                                              "output_directory", None)
    if not output:
        logger.info("File links: not built (the run has no output folder)")
        return None
    art = artifacts_dir or artifacts_dir_for(getattr(engine, "config", None), output)
    if not art or not os.path.isdir(art):
        logger.info("File links: not built (the case's Target_Artifacts folder is not known)")
        return None
    return build_into_output(output, art, rules=rules, cancel=cancel, progress=progress)


def artifacts_dir_for(config=None, output_dir: Optional[str] = None) -> Optional[str]:
    """The case's Target_Artifacts folder from a pipeline config (its
    case_directory) or a run's output folder (<case>/Correlation/...)."""
    case_dir = getattr(config, "case_directory", None) if config is not None else None
    if not case_dir:
        path = os.path.abspath(output_dir or getattr(config, "output_directory", "") or "")
        while path and os.path.basename(path).lower() != "correlation":
            parent = os.path.dirname(path)
            if parent == path:
                path = ""
                break
            path = parent
        case_dir = os.path.dirname(path) if path else None
    if not case_dir:
        return None
    art = os.path.join(case_dir, "Target_Artifacts")
    return art if os.path.isdir(art) else None


# ------------------------------------------------------------ the search
_RULES_CACHE: Dict[Tuple[str, str], Any] = {}


def _meta(con: sqlite3.Connection) -> Dict[str, str]:
    """file_app_meta's names and values; {} only when the table is not
    there (a lock or busy error raises, M2)."""
    if not _has_table(con, "file_app_meta"):
        return {}
    try:
        return {name: value for name, value in con.execute("SELECT name, value FROM file_app_meta")}
    except sqlite3.OperationalError as e:
        if "no such table" in str(e).lower():
            return {}
        raise


def _stored_rules(meta: Dict[str, str]):
    """The rules the keys were made with (the case's volume map)."""
    drive = meta.get("system_drive") or "c:"
    volumes = meta.get("volumes") or "{}"
    cache_key = (drive, volumes)
    if cache_key not in _RULES_CACHE:
        try:
            vols = json.loads(volumes)
        except ValueError:
            vols = {}
        if len(_RULES_CACHE) > 32:
            _RULES_CACHE.clear()
        _RULES_CACHE[cache_key] = _paths.load().for_case(drive, vols)
    return _RULES_CACHE[cache_key]


def stored_mask_names(results_db: str) -> List[str]:
    """The case's profile and account names stored at build time."""
    con = _open_ro(results_db)
    if con is None:
        return []
    try:
        try:
            return [str(n) for n in json.loads(_meta(con).get("mask_names") or "[]")]
        except ValueError:
            return []
    finally:
        con.close()


def has_links(results_db: str) -> bool:
    """Whether the results database holds the links (a run built them)."""
    con = _open_ro(results_db)
    if con is None:
        return False
    try:
        return _has_table(con, "file_app_links")
    finally:
        con.close()


def counts(results_db: str) -> Dict[str, int]:
    """What a run stored, cheaply: {"built", "proven", "runs", "changes"}, 1
    or 0 each (built 0 when the links were never built into this database).
    A results database another run holds locked raises
    sqlite3.OperationalError (is_busy_error): never "not built" (M2)."""
    out = {"built": 0, "proven": 0, "runs": 0, "changes": 0}
    con = _open_ro(results_db)
    if con is None:
        return out
    try:
        if not _has_table(con, "file_app_links"):
            return out
        out["built"] = 1
        for name, table in (("proven", "file_app_links"), ("runs", "file_app_runs"),
                            ("changes", "file_app_changes")):
            if _has_table(con, table):
                out[name] = 1 if con.execute("SELECT 1 FROM %s LIMIT 1" % table).fetchone() else 0
        return out
    finally:
        con.close()


def _window(window) -> Optional[Tuple[str, str]]:
    """A chosen window as naive UTC text, half-open [start, end) as the
    Time-Window engine's own windows are (the review's L1)."""
    if not window:
        return None
    start, end = naive_utc(window[0]), naive_utc(window[1])
    if not start or not end:
        return None
    return (start, end) if start <= end else (end, start)


def _mask(text, names) -> str:
    from correlation_engine.engine.behavioural_engine import mask_text
    return mask_text(str(text or ""), names)


def _known(con: sqlite3.Connection, key: str, kind: str) -> bool:
    return con.execute("SELECT 1 FROM file_app_subjects WHERE kind = ? AND key = ?",
                       (kind, key)).fetchone() is not None


def _typed_keys(text, rules) -> List[str]:
    """The keys a typed or opened path can be (CE48-ID-2's F1): file_key's,
    and when a segment ends in a dot or a space, first the unstripped one
    (file_key(text, rules, source="prefetch")): Prefetch, SRUM and the
    correlator keep 'report.docx.' as another file. [] for no path."""
    key = file_key(text, rules)
    if not key:
        return []
    kept = file_key(text, rules, source="prefetch")
    return [kept, key] if kept and kept != key else [key]


def _query_keys(con, query, direction, rules) -> Tuple[List[str], bool, bool]:
    """(subject keys, exact, more) of a query (ruling Q11): a query file_key
    places matches that key exactly (a folder gives the folder, not the files
    under it) - with a trailing dot or space, the unstripped key too, listed
    first (F1); anything else matches case-insensitively as a substring of the
    keys and shown names, SEARCH_LIMIT at most (`more`: others matched too)."""
    keys = _typed_keys(query, rules)
    if keys:
        return [k for k in keys if _known(con, k, direction)], True, False
    q = str(query or "").strip().strip('"').lower()
    if not q:
        return [], False, False
    rows = [r[0] for r in con.execute(
        "SELECT key FROM file_app_subjects WHERE kind = ? AND instr(match_text, ?) > 0 "
        "ORDER BY key LIMIT ?", (direction, q, SEARCH_LIMIT + 1))]
    return rows[:SEARCH_LIMIT], False, len(rows) > SEARCH_LIMIT


def _exact_name_keys(con, name: str, direction: str) -> List[str]:
    """The subjects whose base name is `name` exactly (case-insensitive)."""
    base = _base(str(name or "").strip().strip('"')).lower()
    if not base:
        return []
    tail = "\\" + base
    rows = con.execute(
        "SELECT key FROM file_app_subjects WHERE kind = ? AND (substr(key, -?) = ? OR key = ? OR key = ? "
        "OR key = ? OR lower(shown) = ?) ORDER BY key",
        (direction, len(tail), tail, _name_key("name", base), _name_key("office", base),
         _name_key("appid", base), base))
    return [r[0] for r in rows]


def _proven(con, key, direction, win, limit=None) -> List[Dict[str, Any]]:
    col = "file_key" if direction == "file" else "program_key"
    sql = ("SELECT source, file_key, file_shown, program_key, program_shown, ts, words, evidence "
           "FROM file_app_links WHERE link_kind = 'proven' AND %s = ?" % col)
    args: List[Any] = [key]
    if win:
        sql += " AND ts >= ? AND ts < ?"
        args += list(win)
    sql += " ORDER BY ts, id"
    if limit is not None:
        sql += " LIMIT %d" % max(0, int(limit))
    out = []
    for source, fkey, fshown, pkey, pshown, ts, words, ev in con.execute(sql, args):
        out.append({"link_kind": "proven", "source": source, "file_key": fkey, "file_shown": fshown or fkey,
                    "program_key": pkey, "program_shown": pshown or pkey, "ts": ts or None,
                    "words": words or "", "evidence": json.loads(ev)})
    return out


def _nearby_link(fkey, change_source, ts, change_ev, run):
    pkey, pshown = run[0], run[1]
    return {"link_kind": "nearby", "source": change_source, "file_key": fkey, "file_shown": fkey,
            "program_key": pkey, "program_shown": pshown or pkey, "ts": ts,
            "words": NEARBY_WORDS % program_name(pkey, pshown),
            "evidence": list(json.loads(change_ev))}


def _add_run(link, run_ev):
    for ref in json.loads(run_ev):
        if ref not in link["evidence"]:
            link["evidence"].append(ref)


def _shift(ts: str, seconds: float) -> str:
    t = _dt(ts)
    return _text(t + timedelta(seconds=seconds)) if t is not None else ts


def _nearby_for_file(con, key, win, reach_s, limit) -> Tuple[List[Dict[str, Any]], Dict[str, bool]]:
    """Nearby links of one file: each change, and the runs it fell in. A
    per-subject sweep (the review's H4): the file's changes are grouped
    where they lie within 24 h of each other, each group reads the runs that
    can hold it once (an index range on start_ts: a span starts at most
    24 h before a change, longer spans are never stored), then the changes
    and the runs are swept in time order.

    A Prefetch run (no recorded end) holds a change from its start to start
    + the reach setting; inside a window, to min(window end, start + reach),
    and only a run that starts inside the window counts (the review's M2). A
    span holds the changes inside it. A window is [start, end)."""
    caps = {"changes": False, "nearby": False}
    sql = "SELECT source, ts, evidence FROM file_app_changes WHERE file_key = ?"
    args: List[Any] = [key]
    if win:
        sql += " AND ts >= ? AND ts < ?"
        args += list(win)
    sql += " ORDER BY ts, source LIMIT %d" % (CHANGE_LIMIT + 1)
    changes = con.execute(sql, args).fetchall()
    if len(changes) > CHANGE_LIMIT:
        caps["changes"] = True
        changes = changes[:CHANGE_LIMIT]
    links: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    lookback = max(float(LONG_SPAN_SECONDS), float(reach_s))
    i = 0
    while i < len(changes):
        j = i
        while j + 1 < len(changes):
            a, b = _dt(changes[j][1]), _dt(changes[j + 1][1])
            if a is None or b is None or (b - a).total_seconds() > LONG_SPAN_SECONDS:
                break
            j += 1
        first, last = changes[i][1], changes[j][1]
        runs = con.execute(
            "SELECT start_ts, end_ts, program_key, program_shown, evidence FROM file_app_runs "
            "WHERE start_ts >= ? AND start_ts <= ? AND (end_ts = '' OR end_ts >= ?) "
            "ORDER BY start_ts, program_key", (_shift(first, -lookback), last, first)).fetchall()
        p, active = 0, []
        for source, ts, ev in changes[i:j + 1]:
            while p < len(runs) and runs[p][0] <= ts:
                active.append(runs[p])
                p += 1
            reach_from = _shift(ts, -reach_s)
            kept = []
            for run in active:
                start, end = run[0], run[1]
                if end:
                    if end < ts:
                        continue          # a span that ended: it holds no later change either
                elif start < reach_from or (win and start < win[0]):
                    continue              # a Prefetch run whose reach ended, or that started before the window
                kept.append(run)
                k = (ts, source, run[2])
                link = links.get(k)
                if link is None:
                    if len(links) >= limit:
                        caps["nearby"] = True
                        return list(links.values()), caps
                    link = links[k] = _nearby_link(key, source, ts, ev, run[2:])
                _add_run(link, run[4])
            active = kept
        i = j + 1
    return list(links.values()), caps


def _nearby_for_program(con, key, win, reach_s, limit) -> Tuple[List[Dict[str, Any]], Dict[str, bool]]:
    """Nearby links of one program: each of its runs, and the changes inside
    it (the same reading as _nearby_for_file, from the run's side)."""
    caps = {"changes": False, "nearby": False}
    runs = con.execute("SELECT program_key, program_shown, evidence, start_ts, end_ts FROM file_app_runs "
                       "WHERE program_key = ? ORDER BY start_ts", (key,)).fetchall()
    links: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for run in runs:
        start, end = run[3], run[4]
        if not end:
            if win and not (win[0] <= start < win[1]):
                continue
            a, b = start, _shift(start, reach_s)
        else:
            a, b = start, end
            if win and (end < win[0] or start >= win[1]):
                continue
        sql = "SELECT file_key, source, ts, evidence FROM file_app_changes WHERE ts >= ? AND ts <= ?"
        args: List[Any] = [max(a, win[0]) if win else a, b]
        if win:
            sql += " AND ts < ?"
            args.append(win[1])
        remaining = limit - len(links)
        if remaining <= 0:
            caps["nearby"] = True
            break
        sql += " ORDER BY ts, file_key LIMIT ?"
        args.append(remaining + 1)
        for fkey, source, ts, ev in con.execute(sql, args):
            k = (fkey, ts, source)
            link = links.get(k)
            if link is None:
                if len(links) >= limit:
                    caps["nearby"] = True
                    break
                link = links[k] = _nearby_link(fkey, source, ts, ev, run)
            _add_run(link, run[2])
    return list(links.values()), caps


def _order(link):
    return (link["ts"] is None, link["ts"] or "", 0 if link["link_kind"] == "proven" else 1,
            link["source"], link["program_key"], link["file_key"], json.dumps(link["evidence"], sort_keys=True))


def _shape(link, names) -> Dict[str, Any]:
    return {"file": _mask(link["file_shown"], names), "file_key": link["file_key"],
            "program": _mask(link["program_shown"], names), "program_key": link["program_key"],
            "link_kind": link["link_kind"], "source": link["source"], "ts": link["ts"],
            "evidence": link["evidence"], "words": _mask(link["words"], names)}


def _shown(con, key, direction) -> str:
    row = con.execute("SELECT shown FROM file_app_subjects WHERE kind = ? AND key = ?", (direction, key)).fetchone()
    return row[0] if row and row[0] else key


def _subject(con, key, direction, win, reach_s, names, limit=None) -> Dict[str, Any]:
    """One subject with its links (proven, then nearby, in time order).
    `limit` caps its links (the search's TOTAL_LINK_LIMIT left); nearby
    links stop at NEARBY_LIMIT. The caps hit are in "capped"."""
    budget = limit if limit is not None else None
    proven = _proven(con, key, direction, win, limit=None if budget is None else budget + 1)
    capped = {"changes": False, "nearby": False, "total": False}
    if budget is not None and len(proven) > budget:
        proven = proven[:budget]
        capped["total"] = True
    room = NEARBY_LIMIT if budget is None else max(0, min(NEARBY_LIMIT, budget - len(proven)))
    nearby: List[Dict[str, Any]] = []
    if room > 0:
        if direction == "file":
            nearby, caps = _nearby_for_file(con, key, win, reach_s, room)
        else:
            nearby, caps = _nearby_for_program(con, key, win, reach_s, room)
        capped["changes"] = caps["changes"]
        if caps["nearby"]:
            if room < NEARBY_LIMIT:
                capped["total"] = True
            else:
                capped["nearby"] = True
    elif budget is not None:
        capped["total"] = True
    links = proven + nearby
    links.sort(key=_order)
    shaped = [_shape(l, names) for l in links]
    return {"subject": _mask(_shown(con, key, direction), names), "subject_key": key, "direction": direction,
            "links": shaped, "links_loaded": True,
            "proven_count": sum(1 for l in shaped if l["link_kind"] == "proven"),
            "nearby_count": sum(1 for l in shaped if l["link_kind"] == "nearby"),
            "capped": capped}


def _subject_head(con, key, direction, win, names) -> Dict[str, Any]:
    """A subject listed with its links on demand (past TOTAL_LINK_LIMIT):
    its proven count only."""
    col = "file_key" if direction == "file" else "program_key"
    sql = "SELECT count(*) FROM file_app_links WHERE link_kind = 'proven' AND %s = ?" % col
    args: List[Any] = [key]
    if win:
        sql += " AND ts >= ? AND ts < ?"
        args += list(win)
    proven = con.execute(sql, args).fetchone()[0]
    return {"subject": _mask(_shown(con, key, direction), names), "subject_key": key, "direction": direction,
            "links": [], "links_loaded": False, "proven_count": proven, "nearby_count": None,
            "capped": {"changes": False, "nearby": False, "total": True}}


def _direction(direction) -> str:
    return "program" if str(direction or "").strip().lower().startswith("prog") else "file"


def search_info(results_db: str, query: str, direction: str = "file", window=None,
                mask_names: Iterable[str] = ()) -> Dict[str, Any]:
    """search(), with what it had to leave out: {"subjects", "caps"}, caps
    being {"subjects": SEARCH_LIMIT hit, "nearby": NEARBY_LIMIT hit for a
    subject, "changes": CHANGE_LIMIT hit, "total": TOTAL_LINK_LIMIT hit}.
    Past TOTAL_LINK_LIMIT the subjects are listed with their links on demand
    ("links_loaded" False, "links" [])."""
    direction = _direction(direction)
    info: Dict[str, Any] = {"subjects": [], "caps": {"subjects": False, "nearby": False, "changes": False,
                                                     "total": False}}
    con = _open_ro(results_db)
    if con is None:
        return info
    try:
        if not _has_table(con, "file_app_links") or not _has_table(con, "file_app_subjects"):
            return info
        meta = _meta(con)
        rules = _stored_rules(meta)
        keys, exact, more = _query_keys(con, query, direction, rules)
        info["caps"]["subjects"] = more
        win = _window(window)
        names = [str(n) for n in mask_names or ()]
        reach_s = run_reach_minutes() * 60
        total = 0
        for key in keys:
            left = TOTAL_LINK_LIMIT - total
            if left <= 0:
                info["subjects"].append(_subject_head(con, key, direction, win, names))
                info["caps"]["total"] = True
                continue
            found = _subject(con, key, direction, win, reach_s, names, limit=left)
            if not found["links"] and not exact and not found["capped"]["total"]:
                continue
            total += len(found["links"])
            for name in ("nearby", "changes", "total"):
                info["caps"][name] = info["caps"][name] or found["capped"][name]
            info["subjects"].append(found)
        return info
    finally:
        con.close()


def search(results_db: str, query: str, direction: str = "file", window=None,
           mask_names: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The subjects a query finds, each with its links in time order.

    direction "file": a file and every program that read or changed it;
    "program": a program and its files. `window` (start, end), half-open,
    keeps only the links inside it, and bounds a run with no recorded end
    (the review's M2). `mask_names` are the case's profile and account
    names: every shown field is masked (behavioural_engine.mask_text); the
    keys stay whole for joining and are not what is shown.

    Each subject: subject (shown), subject_key, direction, links,
    links_loaded, proven_count, nearby_count, capped. Each link: file,
    program (shown), file_key, program_key, link_kind, source, ts (naive
    UTC), evidence ([{db, table, rowid}] under Target_Artifacts), words.
    At most TOTAL_LINK_LIMIT links across the subjects; search_info says
    which caps were hit."""
    return search_info(results_db, query, direction, window, mask_names)["subjects"]


def subject(results_db: str, key: str, direction: str = "file", window=None,
            mask_names: Iterable[str] = ()) -> Optional[Dict[str, Any]]:
    """One subject by its key (the map's centre), with all its links (nearby
    ones up to NEARBY_LIMIT); None when the results database has no links."""
    direction = _direction(direction)
    con = _open_ro(results_db)
    if con is None:
        return None
    try:
        if not _has_table(con, "file_app_links") or not _has_table(con, "file_app_subjects"):
            return None
        return _subject(con, key, direction, _window(window), run_reach_minutes() * 60,
                        [str(n) for n in mask_names or ()])
    finally:
        con.close()


def resolve_subject(results_db: str, text: str) -> Tuple[Optional[str], str]:
    """(key, direction) a result's subject opens the map at (the review's
    M4): a path the case knows as a program opens the program (also when it
    is a file too); any other placed path the file. A path with a trailing
    dot or space opens the unstripped subject when the case knows it (F1),
    else the plain one. A name: an exact base
    name (or the program's identity_key) first, programs before files, then
    a substring; among several, a program known by its path, then the one
    with the most proven links."""
    con = _open_ro(results_db)
    if con is None:
        return None, "program"
    try:
        if not _has_table(con, "file_app_subjects"):
            return None, "program"
        rules = _stored_rules(_meta(con))
        keys = _typed_keys(text, rules)
        if keys:
            for key in keys:
                for direction in ("program", "file"):
                    if _known(con, key, direction):
                        return key, direction
            return keys[-1], "file"
        keys = _exact_name_keys(con, text, "program") or _identity_programs(con, text)
        if keys:
            return _best(con, keys, "program"), "program"
        keys = _exact_name_keys(con, text, "file")
        if keys:
            return _best(con, keys, "file"), "file"
        for direction in ("program", "file"):
            keys, _exact, _more = _query_keys(con, text, direction, rules)
            if keys:
                return _best(con, keys, direction), direction
        return None, "program"
    finally:
        con.close()


def _best(con, keys, direction) -> str:
    col = "program_key" if direction == "program" else "file_key"

    def rank(k):
        n = con.execute("SELECT count(*) FROM file_app_links WHERE %s = ?" % col, (k,)).fetchone()[0]
        return (0 if is_path_key(k) else 1, -n, k)
    return sorted(keys, key=rank)[0]


def _identity_programs(con, identity_name: str) -> List[str]:
    from correlation_engine.engine.identity_grouping import identity_key
    want = identity_key(str(identity_name or ""))
    if not want:
        return []
    return [k for k, shown in con.execute("SELECT key, shown FROM file_app_subjects WHERE kind = 'program'")
            if identity_key(program_name(k, shown)) == want]


def programs_for_identity(results_db: str, identity_name: str) -> List[str]:
    """The program keys whose base file name's identity_key is the
    Time-Window engine's identity (identity_grouping.identity_key: the one
    grouping, never a second), path programs first, then by link count."""
    con = _open_ro(results_db)
    if con is None:
        return []
    try:
        if not _has_table(con, "file_app_subjects"):
            return []
        keys = _identity_programs(con, identity_name)
        if not keys:
            return []
        best = _best(con, keys, "program")
        return [best] + sorted(k for k in keys if k != best)
    finally:
        con.close()


def files_for_identity(results_db: str, identity_name: str) -> List[str]:
    """The file keys whose base name is the identity's name (a Time-Window
    identity that names a file, the review's L5), the busiest first."""
    con = _open_ro(results_db)
    if con is None:
        return []
    try:
        if not _has_table(con, "file_app_subjects"):
            return []
        keys = _exact_name_keys(con, identity_name, "file")
        if not keys:
            return []
        best = _best(con, keys, "file")
        return [best] + sorted(k for k in keys if k != best)
    finally:
        con.close()


def read_evidence_row(artifacts_dir: str, ref: Dict[str, Any]) -> List[Tuple[str, Any]]:
    """One evidence row's (column, value) pairs, read only from the case's
    own database ([] when it cannot be read). Unmasked: the caller masks
    what it shows (behavioural_engine.mask_text)."""
    db = os.path.basename(str(ref.get("db") or ""))
    table = str(ref.get("table") or "")
    if not db or not table or not artifacts_dir:
        return []
    con = _open_ro(os.path.join(artifacts_dir, db))
    if con is None:
        return []
    try:
        if not _has_table(con, table):
            return []
        cur = con.execute('SELECT * FROM "%s" WHERE rowid = ?' % table.replace('"', ""), (int(ref.get("rowid")),))
        row = cur.fetchone()
        if row is None:
            return []
        return list(zip([d[0] for d in cur.description], row))
    except (sqlite3.Error, TypeError, ValueError):
        return []
    finally:
        con.close()


def stored_artifacts_dir(results_db: str) -> str:
    """The case's Target_Artifacts folder the links were built from."""
    con = _open_ro(results_db)
    if con is None:
        return ""
    try:
        return _meta(con).get("artifacts_dir") or ""
    finally:
        con.close()
