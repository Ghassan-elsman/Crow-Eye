"""
Signal rows: "first seen on this machine" (Signal over noise step 2, round
CE48-2).

One extractor, two rules:

- ``program_first_seen``: a program a run or presence record names
  (Prefetch, SRUM's app usage, UserAssist, AmCache, the Compatibility
  Assistant, ShimCache) whose birth on this machine the evidence dates;
- ``persistence_first_seen``: a program set to start (a service install,
  System 7045; a scheduled task; a Run value), as old as its program.

A signal row is a fact, not a verdict (behavior_class "signal", severity
routine or notable): the Behaviour Wing default_signal_first_seen_program_001
grades it. Every row carries ``details.age_hours``, the hours from the item's
birth to the image's own time, and ``details.program_path``, the program the
row is about (path_geometry.subject_of places it). Every row also carries
``details.origin``, where the program came from (round CE48-5: the origin
section below), and a program row AmCache records carries ``details.sha1``,
AmCache's SHA-1 (its file_id without the '0000' prefix), never another hash.

A time is not a birth. Only these times mean one, the earliest of an item's
winning:

1. the file's own birth: its MFT $FN creation time (a $SI creation earlier
   than it is a timestomp sign, kept in the details, never the birth), and a
   USN record whose reason holds FILE_CREATE;
2. the Prefetch file's creation and its earliest kept run, only when its run
   count is no more than the runs it kept;
3. the program's first SRUM hour, unless it falls in the SRUM window's first
   SRUM_EDGE_HOURS (the program may have run before SRUM's records begin);
4. for an auto-start, also its registration: the service install (7045) and
   the task registration. A Run value's write - its transaction-log time or
   its key's last write - is never a birth (review H1, 12-10): the auto-start
   is as old as its program, whose births and bounds share its path key.

Older evidence limits a birth (review H1): each of these proves the program
was there at its time, so a birth later than the earliest of them is thrown
out (an in-place update's new $FN, a program first seen in SRUM after
Prefetch proved it older):

- Prefetch's oldest kept run when the run count is above the kept runs;
- a first SRUM hour in the window's first SRUM_EDGE_HOURS;
- the AmCache time;
- the Compatibility Assistant time, only by the transaction log's value time
  (time_basis "value (txn log)", round CE48-3, carried item 1): its key's
  last write is in the user's own NTUSER, so it, or no basis, bounds nothing.

ShimCache names a program but limits nothing (the lead's ruling, 12-10): its
time is the file's own modification time, which travels with a copied or
unpacked file and can be timestomped. UserAssist names who started a program
and limits nothing (re-review M1): its time is in the user's own key, which
the user can write. A birth within BOUND_SLACK of a bound is kept: two
records of one launch differ by seconds, and a SRUM hour is the end of its
hour. A birth a bound throws out does not vanish (re-review M2): when the
program is not new and the earliest thrown-out one (the new file's birth) is within NEW_FOR_HOURS, the
program gets one non-alerting row with details.kind "replaced" (a file at an
older program's path), naming both times and carrying no age.

The trusted anchor (review M1): the case's parse and correlation time (the
newest parsed_at or created_at the tables read hold). A time after it is not
the machine's: it is ignored and the coverage note names it. A newest time
standing more than OUTLIER_GAP_HOURS after the next one may be a clock set
ahead: with an anchor it is not taken as the image's time (re-review M3) and
the note names it; with no anchor the rules are not evaluable, and every note
that says so names every peeled outlier (round CE48-3, carried item 3).

The image's own time is the newest trusted time a system-clock store holds
(Prefetch runs, SRUM, USN, the 7045 install: round CE48-3, carried item 2),
never the examiner's clock and never a $FN time, which a copied or unpacked
file can bring with it: a newest $FN more than FN_CLOCK_GAP_HOURS after it is
named in the coverage note. With no system-clock store at all the newest $FN
time is the image's time and the note says "no system-clock record" (the
lead's ruling 6b, 12-10). An item born after the clock-based time (the
clock stores end before it, a server with Prefetch off) is 0 hours old, never
dropped, and its row says "born after the newest system-clock record" (review
M3); only an outlier birth gets no row. A file name the MFT keeps with a trailing dot or
space (Windows strips them) is the program without them (carried item 5).
Nothing is new
until the case holds LEARN_DAYS of trusted birth evidence (the earliest to
the newest birth-meaning time); below that no row is written and both rules'
coverage notes say "not evaluable". An item born more than NEW_FOR_HOURS
before the image's time is no longer new and gets no row; neither does an
item with no birth.
"""

import json
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from typing import Dict, List, Optional

from uba.engine import path_geometry

# a case's paths read by the one reading (path_geometry.reader)
_paths = path_geometry.reader()
from uba.engine import site_categories as _sc
from uba.engine.attribution import Actor
from uba.engine.extractors import artifacts as _artifacts
from uba.engine.extractors import browser as _browser
from uba.engine.extractors import logs as _logs
from uba.engine.models import BehaviorEvent, EvidenceRef, CONF_ARTIFACT_ONLY, CONF_LOG_ONLY
from uba.engine.workday import text_time
from uba.utils import timeparse as _timeparse

logger = logging.getLogger(__name__)

PROGRAM_RULE = "program_first_seen"
PERSISTENCE_RULE = "persistence_first_seen"

# Days of birth evidence a machine needs before anything on it is "new": the
# engine's own learning gate, the same 14 days as Sentinel's Drift (which is
# Sentinel's and is not imported here).
LEARN_DAYS = 14
# Beyond this many hours an item is no longer new (design 2.1, "Score").
NEW_FOR_HOURS = 720
# A first SRUM hour this close to the window's start is no birth: the
# program may have run before SRUM's records begin (review M3).
SRUM_EDGE_HOURS = 48
# With no trusted anchor, a newest time this far after every other one is
# an outlier (a clock set ahead): no age can be measured (review M1).
OUTLIER_GAP_HOURS = 168
# A birth this close after a bound is kept: two records of one launch differ
# by seconds; a SRUM hour is stamped at the end of its hour.
BOUND_SLACK = timedelta(minutes=2)
SRUM_BOUND_SLACK = timedelta(hours=1)
# A newest $FN time this many hours after the newest system-clock time is
# named in the coverage note (carried item 2): minutes apart is one machine's
# ordinary skew between stores; hours apart is a file brought in with its
# times, or a clock changed.
FN_CLOCK_GAP_HOURS = 3
# The one Compatibility Assistant time basis that bounds (carried item 1)
PCA_BOUND_BASIS = "value (txn log)"

_FMT = "%Y-%m-%d %H:%M:%S"
_PROGRAM_EXT = (".exe", ".com", ".scr")

# How each birth source is said ("born 14:02 by its MFT record"), in the
# order a tie is settled.
BIRTH_WORDS = {
    "mft_fn": "MFT record",
    "usn_create": "USN journal's create record",
    "prefetch_file": "Prefetch file",
    "prefetch_run": "first kept Prefetch run",
    "srum_hour": "first SRUM hour",
    "service_install": "service install (event 7045)",
    "task_registered": "scheduled task's registration",
}
# How each older-than bound is said.
BOUND_WORDS = {
    "prefetch_count": "Prefetch's oldest kept run (its run count is above the runs it kept)",
    "srum_edge": "its first SRUM hour, in the SRUM window's first %d hours" % SRUM_EDGE_HOURS,
    "amcache": "its AmCache record",
    "pca": "its Compatibility Assistant record",
}
_MECHANISM = {"service": "service", "task": "scheduled task", "run_value": "Run value"}
# The births and bounds a system-clock store wrote: Prefetch runs, SRUM, the
# USN journal, the 7045 install (carried item 2)
_CLOCK_SOURCES = frozenset(("prefetch_run", "prefetch_count", "srum_hour", "srum_edge",
                            "usn_create", "service_install"))


def _dt(ts) -> Optional[datetime]:
    """A normalised time ('YYYY-MM-DD HH:MM:SS') as a datetime, or None."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts)[:19])
    except ValueError:
        return None


def _ts(value) -> Optional[str]:
    """normalize_ts, with a fast path for a time already written as
    'YYYY-MM-DD HH:MM:SS' (or with 'T' and a fraction): the MFT holds
    millions, and normalize_ts tries format after format (review L6)."""
    if isinstance(value, str) and len(value) >= 19 and value[4] == "-" and value[10] in " T" \
            and (len(value) == 19 or (value[19] == "." and value[20:].isdigit())):
        text = value[:10] + " " + value[11:19]
        try:
            year = datetime.fromisoformat(text).year
        except ValueError:
            return None
        if _timeparse._MIN_YEAR <= year <= _timeparse._MAX_YEAR:
            return text
        return None
    return _timeparse.normalize_ts(value)


def _int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _has(ctx, db, table, column) -> bool:
    return bool(ctx.pool.has_column(db, table, column))


def _cursor(ctx, db, sql, params=()):
    """The query's rows as they come (no list held: the MFT is millions)."""
    conn = ctx.pool.get(db)
    if conn is None:
        return iter(())
    try:
        return conn.execute(sql, params)
    except Exception as e:
        from uba.utils.db_access import role_of
        logger.warning("UBA: signals: query failed on the %s database (%s)", role_of(db), type(e).__name__)
        return iter(())


def _rows(ctx, db, sql, params=()):
    return list(_cursor(ctx, db, sql, params))


class _Item(object):
    """One program or one auto-start, by its path key."""

    def __init__(self, key, path):
        self.key = key
        self.path = path
        self.rank = 5             # how well the shown path is spelt (_Case.item)
        self.births = []          # its own: (ts, source, EvidenceRef) - registrations
        self.runs = []            # (ts, EvidenceRef)
        self.prefetch = []        # (run count or None, [kept run times])
        self.started_by = []      # (sid, EvidenceRef)
        self.refs = []            # what set it to start (auto-starts)
        self.details = {}


class _File(object):
    """What the evidence says of the file at one path key: its births and
    the times that prove it older (bounds)."""

    __slots__ = ("births", "bounds", "si_before_fn")

    def __init__(self):
        self.births = []          # (ts, source, EvidenceRef)
        self.bounds = []          # (ts, source, EvidenceRef or None)
        self.si_before_fn = False


class _Case(object):
    """What the extractor read of one case."""

    def __init__(self, ctx, anchor):
        self.ctx = ctx
        self.rules = getattr(ctx, "case_rules", None)
        self.anchor = anchor
        self.programs: Dict[str, _Item] = {}
        self.persistence: Dict[str, _Item] = {}
        self.files: Dict[str, _File] = {}
        self.birth_times: List[str] = []
        self.times: List[str] = []
        self.clock: List[str] = []        # times a system-clock store wrote
        self.fn_times: List[str] = []     # $FN creation times
        self.fn_files: Dict[str, List[str]] = {}   # a file (its MFT path) -> its $FN times
        self.ignored: List[str] = []      # times after the anchor
        self.odd = frozenset()            # outlier times (first_seen sets them)
        self.fn_newest = None             # the newest trusted $FN time (first_seen sets it)
        self.clocked = False              # a trusted system-clock time exists (first_seen)
        self.stale = False                # the clock records end early (_stale_clock)
        self.records: Dict[str, set] = {}  # a program's key -> its MFT records (volume, number, sequence)
        self.downloads: Dict[str, list] = {}    # a target's key -> its browser downloads (_origins)
        self.zone_marked = None           # MFT records with a Zone.Identifier stream (_origins)
        self.file_births = False          # the case's MFT/USN parse was read (_mft)

    def key(self, path):
        if not path:
            return None
        try:
            return _paths.path_key(path, self.rules)
        except Exception:
            return None

    def item(self, pool, path, rank=5):
        """The item a path names (None for a path no key places). Its shown
        path is the best-spelt one seen: the file system's own (MFT) first,
        Prefetch's upper-case copy last (`rank`, lower is better)."""
        key = self.key(path)
        if not key:
            return None
        if key not in pool:
            pool[key] = _Item(key, str(path))
            pool[key].rank = rank
        elif rank < pool[key].rank:
            pool[key].path, pool[key].rank = str(path), rank
        return pool[key]

    def file(self, key):
        if key not in self.files:
            self.files[key] = _File()
        return self.files[key]

    def trusted(self, ts):
        """The time as text when it is the machine's (not after the anchor),
        else None (the time is kept to be named)."""
        ts = _ts(ts)
        if not ts:
            return None
        if self.anchor and ts > self.anchor:
            self.ignored.append(ts)
            return None
        return ts

    def seen(self, ts, clock=False):
        """A trusted time read; `clock` when a system-clock store wrote it
        (the image's own time comes only from those: carried item 2)."""
        ts = self.trusted(ts)
        if ts:
            self.times.append(ts)
            if clock:
                self.clock.append(ts)
        return ts

    def born(self, key, ts, source, ref, item=None, file_id=None):
        """A birth: of the file at `key`, or of `item`'s registration.
        `file_id` names the file a $FN time belongs to (keyed or not)."""
        ts = self.seen(ts, clock=source in _CLOCK_SOURCES)
        if not ts:
            return
        if source == "mft_fn":
            self.fn_times.append(ts)
            if file_id or key:
                self.fn_files.setdefault(file_id or key, []).append(ts)
        self.birth_times.append(ts)
        if item is not None:
            item.births.append((ts, source, ref))
        elif key:
            self.file(key).births.append((ts, source, ref))

    def bound(self, key, ts, source, ref=None):
        ts = self.seen(ts, clock=source in _CLOCK_SOURCES)
        if ts and key:
            self.file(key).bounds.append((ts, source, ref))


# ------------------------------------------------------------ the anchor --

_ANCHOR_COLUMNS = (
    ("registry", "UserAssist", "parsed_at"),
    ("registry", "CompatibilityAssistant", "parsed_at"),
    ("registry", "AutoStartPrograms", "parsed_at"),
    ("registry", "ScheduledTasks", "parsed_at"),
    ("amcache", "InventoryApplicationFile", "parsed_at"),
    ("mft_usn_correlated", "mft_usn_correlated", "created_at"),
)


def _anchor(ctx) -> Optional[str]:
    """The case's parse and correlation time: the newest parsed_at or
    created_at of the tables this extractor reads, None when none holds one."""
    found = []
    for db, table, col in _ANCHOR_COLUMNS:
        if not _has(ctx, db, table, col):
            continue
        for (value,) in _rows(ctx, db, "SELECT MAX(%s) FROM %s" % (col, table)):
            ts = _ts(value)
            if ts:
                found.append(ts)
    return max(found) if found else None


# ------------------------------------------------------------ the sources --

def _prefetch(case):
    ctx = case.ctx
    if not ctx.pool.has_table("prefetch", "prefetch_data"):
        return
    res = "resources" if _has(ctx, "prefetch", "prefetch_data", "resources") else "NULL"
    created = "created_on" if _has(ctx, "prefetch", "prefetch_data", "created_on") else "NULL"
    for rowid, exe, run_count, last_exec, run_times, resources, created_on in _cursor(
            ctx, "prefetch", "SELECT rowid, executable_name, run_count, last_executed, run_times, %s, %s "
                             "FROM prefetch_data" % (res, created)):
        path = _artifacts._prefetch_path(exe, resources)
        item = case.item(case.programs, path, rank=9)
        runs = []
        try:
            parsed = json.loads(run_times) if run_times else []
        except (TypeError, ValueError):
            parsed = []
        for t in parsed if isinstance(parsed, list) else []:
            t = case.seen(t, clock=True)
            if t:
                runs.append(t)
        if not runs:
            single = case.seen(last_exec, clock=True)
            if single:
                runs = [single]
        runs = sorted(set(runs))
        if item is None or not runs:
            continue
        ref = EvidenceRef(db="prefetch", table="prefetch_data", rowids=[rowid], count=1)
        item.runs.extend((t, ref) for t in runs)
        count = _int(run_count)
        item.prefetch.append((count, runs))
        # a run count above the kept runs proves the program older than its
        # oldest kept run: a bound, never a birth
        if count is None or count > len(runs):
            case.bound(item.key, runs[0], "prefetch_count", ref)
            continue
        case.born(item.key, runs[0], "prefetch_run", ref)
        # the Prefetch file's own creation, only where it does not come after
        # its first kept run (a collector's copy is created when it copies),
        # and never one made in a start-up of the computer: Windows recreates
        # Prefetch files then, and on rotation, so the file's birth is not the
        # program's (round D152-UBANOISE, #12)
        made = _ts(created_on)
        boot = getattr(ctx, "boot_before", None)
        if made and made <= runs[0] and not (callable(boot) and boot(made) is not None):
            case.born(item.key, made, "prefetch_file", ref)


def _srum(case):
    ctx = case.ctx
    table = "srum_application_usage"
    if not ctx.pool.has_table("srum", table) or not _has(ctx, "srum", table, "app_path"):
        return
    window = _rows(ctx, "srum", "SELECT MIN(timestamp), MAX(timestamp) FROM %s" % table)
    if not window:
        return
    first = _dt(_ts(window[0][0]))
    case.seen(window[0][1], clock=True)
    edge = first + timedelta(hours=SRUM_EDGE_HOURS) if first else None
    # SQLite gives the bare rowid of the row MIN() picked
    for rowid, app_path, ts in _cursor(
            ctx, "srum", "SELECT rowid, app_path, MIN(timestamp) FROM %s "
                         "WHERE app_path IS NOT NULL AND app_path != '' GROUP BY app_path" % table):
        item = case.item(case.programs, app_path, rank=2)
        ts = _ts(ts)
        if item is None or not ts:
            continue
        ref = EvidenceRef(db="srum", table=table, rowids=[rowid], count=1)
        item.runs.append((ts, ref))
        # the window's first hours: the program may have run before SRUM's
        # records begin, so its first hour proves it older, never born
        if edge is not None and _dt(ts) is not None and _dt(ts) <= edge:
            case.bound(item.key, ts, "srum_edge", ref)
            continue
        case.born(item.key, ts, "srum_hour", ref)


def _userassist(case):
    """Who started a program: UserAssist names the person whose Explorer
    launched it. Its time is neither a birth nor a bound (re-review M1,
    12-10): the value lives in the user's own key, which the user can write
    with no extra rights, so a forged date must not hide a new program."""
    ctx = case.ctx
    if not ctx.pool.has_table("registry", "UserAssist"):
        return
    for rowid, path, sid in _cursor(ctx, "registry",
                                    "SELECT rowid, program_path, user_sid FROM UserAssist"):
        item = case.item(case.programs, path, rank=3)
        if item is None:
            continue
        item.started_by.append((sid, EvidenceRef(db="registry", table="UserAssist", rowids=[rowid], count=1)))


def _presence(case):
    """AmCache and the Compatibility Assistant: Windows saw the file then (a
    bound). ShimCache: the program is named, its time limits nothing."""
    ctx = case.ctx
    if ctx.pool.has_table("amcache", "InventoryApplicationFile"):
        # the file's SHA-1 AmCache records (its file_id, '0000' + the SHA-1:
        # round CE48-5, the lead's ruling Q6), the only hash a row carries
        file_id = "file_id" if _has(ctx, "amcache", "InventoryApplicationFile", "file_id") else "NULL"
        for rowid, path, written, fid in _cursor(
                ctx, "amcache", "SELECT rowid, lower_case_long_path, key_last_write, %s "
                                "FROM InventoryApplicationFile" % file_id):
            item = case.item(case.programs, path, rank=6)
            if item is not None:
                case.bound(item.key, written, "amcache", EvidenceRef(
                    db="amcache", table="InventoryApplicationFile", rowids=[rowid], count=1))
                sha1 = _amcache_sha1(fid)
                if sha1:
                    item.details.setdefault("sha1", sha1)
    if ctx.pool.has_table("registry", "CompatibilityAssistant"):
        # a bound only by the transaction log's value time (round CE48-3,
        # carried item 1): the key's last write is in the user's own NTUSER,
        # which the user can set, so it (or no basis) bounds nothing
        basis_col = ("time_basis" if _has(ctx, "registry", "CompatibilityAssistant", "time_basis")
                     else "NULL")
        for rowid, path, written, basis in _cursor(
                ctx, "registry", "SELECT rowid, program_path, last_written, %s "
                                 "FROM CompatibilityAssistant" % basis_col):
            item = case.item(case.programs, path, rank=4)
            if item is not None and str(basis or "").strip().lower() == PCA_BOUND_BASIS:
                case.bound(item.key, written, "pca", EvidenceRef(
                    db="registry", table="CompatibilityAssistant", rowids=[rowid], count=1))
    if ctx.pool.has_table("shimcache", "shimcache_entries"):
        for (path,) in _cursor(ctx, "shimcache", "SELECT path FROM shimcache_entries"):
            if path and "\t" not in str(path):
                case.item(case.programs, path, rank=7)


_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")


def _amcache_sha1(file_id):
    """AmCache's file_id as the file's SHA-1: '0000' + 40 hex digits, the
    prefix dropped, lower case; None for anything else."""
    text = str(file_id or "").strip().lower()
    if text.startswith("0000") and len(text) == 44:
        text = text[4:]
    return text if _SHA1_RE.match(text) else None


def _mft(case):
    """One pass over the correlated MFT's program files: each $FN creation
    and USN create record is a birth (and counts towards the learning gate);
    a file whose name no item has is not keyed at all."""
    ctx = case.ctx
    table = "mft_usn_correlated"
    if not ctx.pool.has_table(table, table):
        return
    have = {c: _has(ctx, table, table, c) for c in (
        "volume_letter", "reconstructed_path", "fn_creation_time", "si_creation_time",
        "usn_timestamp", "usn_reason", "is_directory", "mft_record_number", "mft_sequence_number")}
    if not have["reconstructed_path"] or not (have["fn_creation_time"] or have["usn_timestamp"]):
        return
    case.file_births = True
    col = lambda c: c if have[c] else "NULL"
    where = []
    if have["is_directory"]:
        where.append("(is_directory IS NULL OR is_directory = 0)")
    # a trailing dot or space the MFT keeps and Windows strips (carried item
    # 5): 'update.exe.' is update.exe
    where.append("(" + " OR ".join("rtrim(lower(reconstructed_path), '. ') LIKE ?"
                                   for _ in _PROGRAM_EXT) + ")")
    params = ["%" + e for e in _PROGRAM_EXT]
    select = ["rowid", col("volume_letter"), "reconstructed_path", col("fn_creation_time"),
              col("si_creation_time"), col("usn_timestamp"), col("usn_reason"),
              col("mft_record_number"), col("mft_sequence_number")]
    sql = "SELECT {} FROM {} WHERE {}".format(", ".join(select), table, " AND ".join(where))
    # The same rows in the same order, the program names found in the path
    # index alone (D152-PERF2: 2.4 GB read -> 0.7 GB on a 3.9-million-row
    # case). The same test: LIKE and lower() both fold ASCII case only, and
    # '%.exe' is the last four characters.
    by_length = {}
    for e in _PROGRAM_EXT:
        by_length.setdefault(len(e), []).append("'{}'".format(e.lower().replace("'", "''")))
    by_name = " OR ".join("lower(substr(rtrim(reconstructed_path, '. '), -{})) IN ({})".format(
        n, ", ".join(exts)) for n, exts in sorted(by_length.items()))
    from uba.utils.plan_order import through_index
    conn = ctx.pool.get(table)
    rows = through_index(conn, sql, table, select, "(" + by_name + ")", "idx_corr_path",
                         "(t.is_directory IS NULL OR t.is_directory = 0)" if have["is_directory"] else "",
                         old_params=params) if conn is not None else None
    if rows is None:
        rows = _cursor(ctx, table, sql, params)
    drive = str(getattr(ctx, "system_drive", "") or "c:").strip().rstrip(":\\")[:1] or "c"
    # the names the items carry: a file by another name is never keyed
    names = {k.rsplit("\\", 1)[-1] for k in list(case.programs) + list(case.persistence)}
    for rowid, volume, rel, fn_created, si_created, usn_ts, usn_reason, record, sequence in rows:
        rel = _windows_name(rel)
        name = str(rel or "").replace("/", "\\").rsplit("\\", 1)[-1].lower()
        key = None
        if name in names:
            path = _mft_path(volume, rel, drive)
            key = case.key(path)
            if key in case.programs:
                case.item(case.programs, path, rank=0)
            if key in case.persistence:
                case.item(case.persistence, path, rank=0)
            if key not in case.programs and key not in case.persistence:
                key = None
            if key and _int(record) is not None:
                # its MFT record, for the Zone.Identifier stream (_origins)
                case.records.setdefault(key, set()).add(
                    (str(volume or "").strip().rstrip(":\\")[:1].upper(), _int(record), _int(sequence)))
        ref = EvidenceRef(db=table, table=table, rowids=[rowid], count=1)
        fn = _ts(fn_created)
        if fn:
            case.born(key, fn, "mft_fn", ref, file_id=_mft_path(volume, rel, drive).lower())
            si = _ts(si_created)
            # $SI earlier than $FN: the creation time was set back by hand
            if key and si and si < fn:
                case.file(key).si_before_fn = True
        if usn_ts and "FILE_CREATE" in str(usn_reason or "").upper().replace(" ", "_"):
            case.born(key, usn_ts, "usn_create", ref)


def _windows_name(rel):
    """The path as Windows names it: a trailing dot or space the MFT keeps
    is stripped ('update.exe.' is update.exe, carried item 5)."""
    s = str(rel or "")
    return s.rstrip(". ") if s[-1:] in (".", " ") else s


def _mft_path(volume, rel, drive):
    """A correlated MFT row's full path: its volume letter and its path from
    the volume root ('./Users/...' -> 'C:\\Users\\...')."""
    s = str(rel or "").strip().replace("/", "\\")
    if re.match(r"^[A-Za-z]:\\", s):
        return s
    if s.startswith(".\\"):
        s = s[1:]
    if not s.startswith("\\"):
        s = "\\" + s
    letter = str(volume or "").strip().rstrip(":\\")[:1] or drive
    return letter.upper() + ":" + s


def _services(case):
    ctx = case.ctx
    for rowid, _eid, ts, _source, _user, _kw, desc in _logs._system_rows(
            ctx, [7045], source_like="%Service Control Manager%"):
        m = _logs._SERVICE_INSTALLED.search(str(desc or ""))
        if not m:
            continue
        name, image = m.group(1).strip(), m.group(2).strip().rstrip(".")
        path = _paths.command_program(image) or image
        item = case.item(case.persistence, path)
        if item is None:
            continue
        item.details.setdefault("mechanism", _MECHANISM["service"])
        item.details.setdefault("service", name)
        ref = EvidenceRef(db="logs", table="SystemLogs", rowids=[rowid], count=1)
        item.refs.append(ref)
        case.born(None, ts, "service_install", ref, item=item)


def _tasks(case):
    ctx = case.ctx
    if not ctx.pool.has_table("registry", "ScheduledTasks"):
        return
    for rowid, task_path, command, registered in _cursor(
            ctx, "registry", "SELECT rowid, task_path, command, task_registered FROM ScheduledTasks"):
        shown = _artifacts._expanded(ctx, command)
        item = case.item(case.persistence, _paths.command_program(shown))
        if item is None:
            continue
        item.details.setdefault("mechanism", _MECHANISM["task"])
        item.details.setdefault("task_path", task_path or "")
        ref = EvidenceRef(db="registry", table="ScheduledTasks", rowids=[rowid], count=1)
        item.refs.append(ref)
        case.born(None, registered, "task_registered", ref, item=item)


def _run_values(case):
    """A Run value names its program; its write (the transaction log's or the
    key's) is never a birth (review H1): the auto-start is its program's age.
    A per-user folder is placed only with one profile (review L1)."""
    ctx = case.ctx
    table = "AutoStartPrograms"
    if not ctx.pool.has_table("registry", table):
        return
    written = "last_written" if _has(ctx, "registry", table, "last_written") else "NULL"
    basis_col = "time_basis" if _has(ctx, "registry", table, "time_basis") else "NULL"
    for rowid, location, name, command, last, basis in _cursor(
            ctx, "registry", "SELECT rowid, location, program_name, command, %s, %s FROM %s"
                             % (written, basis_col, table)):
        if not _artifacts._starts_programs(location, name, command):
            continue
        # a system or service account's hive is that account's folder, never
        # a person's (round CE48-3, carried item 4)
        program = (_artifacts._run_value_program(ctx, location, command)[0]
                   if _artifacts._PER_USER_VAR.search(str(command or ""))
                   else _paths.command_program(command))
        item = case.item(case.persistence, program)
        if item is None:
            continue
        item.details.setdefault("mechanism", _MECHANISM["run_value"])
        item.details.setdefault("location", location or "")
        item.refs.append(EvidenceRef(db="registry", table=table, rowids=[rowid], count=1))
        case.seen(last)


# ------------------------------------------------------------ the origin --
#
# Where a new program came from (round CE48-5, design 2.4): details.origin
# on its program_first_seen row, {"kind", "risky", "host", "words"}, read
# from fields Crow-Eye parses today and nothing else:
#
# - browser_download: a browser_downloads / browser_gecko_downloads row whose
#   target is the program (by path_key; a local file: URL is its file) and
#   whose time holds the program's birth: between its start and its end,
#   give or take DOWNLOAD_SKEW (review of b25e5b4, M-1). An older or later
#   download of the same path names nothing: the other origins are tried.
#   The origin keeps the URL's host only (_download_host).
# - mail_attachment: born in Outlook's attachment cache (Content.Outlook).
# - mark_of_the_web: a Zone.Identifier stream on the program's MFT record
#   (MFT_Claw's mft_data_attributes.data_type), with no browser record. The
#   stream's content (the zone, the URL) is not parsed: its presence only.
# - archive_extraction: born in Temp\Rar$EX*, Temp\7z* or Temp\*.zip\.
# - installer: born in Temp\{GUID}\ (or its .be folder); set_to_start when
#   the same program is set to start (the engine then does not lower it).
# - unknown: none of these.
#
# Risky, which moves a first-seen hit one step up, is real risk only (the
# review of b25e5b4, M-2 and H-1): a download from a raw public IP, a Chrome
# danger_type that is a verdict (DANGER_VERDICTS), a source on UBA's
# known-bad site lists (KNOWN_BAD_DOWNLOAD_CATEGORIES: paste, anonymiser,
# hacking resource, throwaway host), or a mail attachment. Mainstream
# storage (the rest of file_sharing), plain http from a host name, the
# other danger types, an interrupted record and a web mark are noted in the
# words, never risky. A raw IP is public by ipaddress.is_global, an
# IPv4-mapped address read as its IPv4 address (browser._ip_scope). The engine's
# chain lift still takes a web mark as an arrival. ORIGIN_KINDS reserves
# usb_copy and mounted_image (deferred, ruling Q7).

ORIGIN_KINDS = ("browser_download", "mark_of_the_web", "mail_attachment", "usb_copy",
                "archive_extraction", "installer", "mounted_image", "unknown")
# Chrome's danger types (download_danger_type.h) that are a verdict on the
# download (review M-2, final check L-2): dangerous file, URL, content,
# host, a deep scan's dangerous file the person opened, and a file that
# steals account details.
DANGER_VERDICTS = {1: "a dangerous file", 2: "a dangerous URL", 3: "dangerous content",
                   7: "a dangerous host", 16: "a dangerous file, found by a deep scan",
                   19: "a file that steals account details"}
# Danger types the origin names in words, never risky. Any other code is
# said by its number only ("danger type 4"): the engine does not know it.
DANGER_NOTED = {5: "uncommon", 6: "validated by the person", 8: "potentially unwanted"}
# Mainstream storage, for the origin's words only (round CE48-6, L-a and the
# lead's ruling Q1): Google Drive, Dropbox, OneDrive, Box, iCloud and MEGA,
# each host and its subdomains. Never risky, and never a site category:
# iCloud is in none, so UBA's risky-source rule does not widen.
MAINSTREAM_STORAGE = ("drive.google.com", "drive.usercontent.google.com", "dropbox.com",
                      "dropboxusercontent.com", "db.tt", "onedrive.live.com", "1drv.ms",
                      "box.com", "icloud.com", "icloud-content.com", "mega.nz", "mega.io",
                      # the hosts that serve the bytes (review L6): OneDrive's
                      # files hosts, Box's download host, MEGA's user storage
                      "files.1drv.com", "dl.boxcloud.com", "userstorage.mega.co.nz")
# Google Drive's download hosts (review L6), doc-<x>-<y>-docs under
# googleusercontent.com; no other googleusercontent host is Drive's.
_DRIVE_SERVING_RE = re.compile(r"doc-[a-z0-9]+-[a-z0-9]+-docs\.googleusercontent\.com")
# A download names the origin of a program born within its time, give or
# take this (review M-1): the clocks of the browser and the file system
DOWNLOAD_SKEW = timedelta(minutes=5)
_WEB_SCHEMES = ("http", "https", "ftp")
_MAIL_FOLDERS = ("\\content.outlook\\",)
_ARCHIVE_RE = re.compile(r"\\temp\\(?:rar\$ex[^\\]*|7z[^\\]*|[^\\]+\.zip)\\")
_INSTALLER_RE = re.compile(r"\\temp\\\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}"
                           r"\\(?:\.be\\)?[^\\]+$")


def _download_host(url):
    """A download URL's host (review L-1): '\\' read as '/', split by
    urlsplit as a browser reads it, kept only for http, https and ftp (and a
    blob: URL's inner URL), never its account, port, path, query or
    fragment; '' for anything else (a UNC or file: path, data:), so no
    folder or account name reaches an origin."""
    text = str(url or "").strip().replace("\\", "/")
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        if scheme == "blob":
            inner = urlsplit(parts.path)
            if inner.scheme.lower() not in _WEB_SCHEMES:
                return ""
            parts = inner
        elif scheme not in _WEB_SCHEMES:
            return ""
        return (parts.hostname or "").strip()
    except ValueError:
        return ""


def _mainstream_storage(url):
    """Whether a download's host is mainstream storage (MAINSTREAM_STORAGE,
    or a Google Drive download host)."""
    host = _download_host(url).lower().rstrip(".")
    return (any(host == d or host.endswith("." + d) for d in MAINSTREAM_STORAGE)
            or bool(_DRIVE_SERVING_RE.fullmatch(host)))


def _download_reading(url, danger, interrupted):
    """(risky, what the record says) of a download that names a program's
    origin (review M-2, final check M-1, L-1, L-2): risky for a raw public
    IP, a Chrome verdict, a known-bad site (paste, anonymiser, hacking
    resource, throwaway host); anything else the browser recorded is said,
    not risky: mainstream storage (MAINSTREAM_STORAGE) as "a mainstream
    file-sharing site", any other file-sharing host as "a file-sharing site"
    (round CE48-6, L-a)."""
    risky, said = [], []
    if _browser._ip_scope(url) == "public":
        risky.append("a raw public IP address")
    if danger in DANGER_VERDICTS:
        risky.append("the browser's verdict: %s" % DANGER_VERDICTS[danger])
    elif danger in DANGER_NOTED:
        said.append("the browser's danger type %s, %s" % (danger, DANGER_NOTED[danger]))
    elif danger:
        said.append("the browser's danger type %s" % danger)
    category = _sc.categorize(url, own=True)
    if category in _browser.KNOWN_BAD_DOWNLOAD_CATEGORIES:
        risky.append("a %s site" % _sc.category_label(category))
    elif _mainstream_storage(url):
        said.append("a mainstream file-sharing site")
    elif _sc.parent_of(category) in _browser.RISKY_DOWNLOAD_CATEGORIES:
        said.append("a %s site" % _sc.category_label(_sc.parent_of(category)))
    if str(url or "").strip().lower().startswith("http://") and not risky:
        said.append("plain http")
    if interrupted:
        said.append("the download did not complete")
    return bool(risky), risky or said


def _origins(case):
    """The browser downloads whose target is a program the case names (each
    with its start and end) and the MFT records with a Zone.Identifier
    stream: what _origin reads."""
    ctx = case.ctx
    for table, url_col, flags in (("browser_downloads", "source_url", True),
                                  ("browser_gecko_downloads", "url", False)):
        if not ctx.pool.has_table("browser", table):
            continue
        cols = ["target_path", url_col, "start_time", "browser"]
        if flags:
            cols += ["danger_type", "interrupt_reason"]
        if not all(_has(ctx, "browser", table, c) for c in cols):
            continue
        cols.append("end_time" if _has(ctx, "browser", table, "end_time") else "NULL")
        for row in _cursor(ctx, "browser", "SELECT %s FROM %s" % (", ".join(cols), table)):
            key = case.key(_paths.local_file_path(row[0]))
            if not key or (key not in case.programs and key not in case.persistence):
                continue
            start = _dt(_ts(row[2]))
            if start is None:
                continue
            danger = (_int(row[4]) or 0) if flags else 0
            interrupted = bool(flags and str(row[5] or "").strip() not in ("", "0"))
            end = _dt(_ts(row[-1])) or start
            case.downloads.setdefault(key, []).append(
                (start, max(start, end), row[1], str(row[3] or ""), danger, interrupted))
    case.zone_marked = set()
    if not case.records or not ctx.pool.has_table("mft", "mft_data_attributes") or \
            not _has(ctx, "mft", "mft_data_attributes", "data_type"):
        return
    seq = ("r.mft_sequence_number" if ctx.pool.has_table("mft", "mft_records")
           and _has(ctx, "mft", "mft_records", "mft_sequence_number") else None)
    sql = ("SELECT a.volume_letter, a.record_number, {} FROM mft_data_attributes a {} "
           "WHERE a.data_type = 'Zone.Identifier'").format(
        seq or "NULL", "LEFT JOIN mft_records r ON r.record_number = a.record_number "
                       "AND r.volume_letter = a.volume_letter" if seq else "")
    for volume, record, sequence in _cursor(ctx, "mft", sql):
        if _int(record) is not None:
            case.zone_marked.add((str(volume or "").strip().rstrip(":\\")[:1].upper(), _int(record),
                                  _int(sequence)))


def _zone_marked(case, key):
    """Whether one of the program's MFT records has a Zone.Identifier stream
    (joined on volume, record number and, where both know it, sequence)."""
    marked = case.zone_marked or set()
    for volume, record, sequence in case.records.get(key, ()):
        if (volume, record, sequence) in marked or (volume, record, None) in marked:
            return True
        if sequence is None and any(m[0] == volume and m[1] == record for m in marked):
            return True
    return False


def _download_at(case, key, birth_ts):
    """The browser download of the program at `key` whose time holds its
    birth (start - DOWNLOAD_SKEW to end + DOWNLOAD_SKEW; review M-1), the
    latest started; None when none does or the birth is not known."""
    born = _dt(birth_ts)
    if born is None:
        return None
    held = [d for d in case.downloads.get(key, ())
            if d[0] - DOWNLOAD_SKEW <= born <= d[1] + DOWNLOAD_SKEW]
    return max(held, key=lambda d: d[0]) if held else None


def _origin(case, item, birth_ts=None):
    """The program's details.origin (the section note above); `birth_ts`
    is the birth its row dates."""
    low = str(item.path or "").lower().replace("/", "\\")
    found = _download_at(case, item.key, birth_ts)
    if found is not None:
        _start, _end, url, browser, danger, interrupted = found
        host = _download_host(url)
        by = "Downloaded by %s from %s" % (browser or "a browser", host or "an unknown host")
        risky, reasons = _download_reading(url, danger, interrupted)
        words = by + (" (%s)." % "; ".join(reasons) if reasons else ".")
        return {"kind": "browser_download", "risky": risky, "host": host, "words": words}
    if any(f in low for f in _MAIL_FOLDERS):
        return {"kind": "mail_attachment", "risky": True,
                "words": "Opened from an Outlook attachment (Outlook's attachment cache, Content.Outlook)."}
    if _zone_marked(case, item.key):
        return {"kind": "mark_of_the_web", "risky": False,
                "words": ("Marked as from the internet (a Zone.Identifier stream on its MFT record) with "
                          "no browser record of the download: noted, not risky, as Windows marks files "
                          "from many places and the zone itself is not read.")}
    if _ARCHIVE_RE.search(low):
        return {"kind": "archive_extraction", "risky": False,
                "words": "Extracted from an archive (a Rar$EX, 7z or .zip folder under Temp)."}
    if _INSTALLER_RE.search(low):
        origin = {"kind": "installer", "risky": False,
                  "words": "Unpacked by an installer (a Temp\\{GUID} folder)."}
        if item.key in case.persistence:
            origin["set_to_start"] = True
            origin["words"] += " The same program is set to start."
        return origin
    area = _paths.subject_area(item.path, case.rules)
    if area == "downloads":
        words = ("Not recorded: no browser record and no web mark (Zone.Identifier) for this file in "
                 "Downloads; it may have arrived by a tool (curl, BITS, certutil), not a browser.")
    else:
        words = "Not recorded: no browser record, no web mark and no folder that tells how it arrived."
    return {"kind": "unknown", "risky": False, "words": words}


# ------------------------------------------------------------- the rows --

def _note(span_days):
    return ("Not evaluable: the case's birth evidence (the earliest to the newest time that dates a "
            "program's or an auto-start's birth) spans %s, under the %d days this needs before anything "
            "can be called new on this machine." % (_days_words(span_days), LEARN_DAYS))


def _days_words(days):
    if days is None:
        return "no time at all"
    whole = int(days)
    return "less than a day" if whole < 1 else "%d day%s" % (whole, "" if whole == 1 else "s")


def _say_coverage(ctx, rules, said):
    """A note alone: not evaluable; a (None, note) pair: a note beside the
    rule's own status (uba.engine.behavior_engine, _say_coverage)."""
    notes = getattr(ctx, "coverage_notes", None)
    if isinstance(notes, dict):
        for rule in rules:
            notes[rule["id"]] = said


def _outliers(times):
    """The newest times that each stand more than OUTLIER_GAP_HOURS after the
    next one (newest first peeled off, then the next, while the gap holds):
    none of them is the image's own time. [] when the newest is in line."""
    distinct = sorted(set(times))
    out = []
    while len(distinct) >= 2:
        newest, before = _dt(distinct[-1]), _dt(distinct[-2])
        if not (newest and before and (newest - before).total_seconds() > OUTLIER_GAP_HOURS * 3600):
            break
        out.append(distinct.pop())
    return out


def _outlier_note(odd):
    shown = sorted(odd)
    return ("%s %s more than %d days after the next time the case holds - a clock set ahead or a bad "
            "record - so %s not taken as this machine's newest time: ages are measured to %s."
            % (", ".join(shown), "stands" if len(shown) == 1 else "stand", OUTLIER_GAP_HOURS // 24,
               "it is" if len(shown) == 1 else "they are",
               "the newest time before it" if len(shown) == 1 else "the newest time before them"))


def _listed(times):
    """'a, b and c', newest first."""
    shown = sorted(set(times), reverse=True)
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def _image_time(case, odd_set):
    """(the image's own time, a note or ''): the newest trusted time a
    system-clock store holds (carried item 2), never a $FN time; a newest
    $FN more than FN_CLOCK_GAP_HOURS after it is named. With no system-clock
    store the newest $FN time is taken, and the note says so (ruling 6b)."""
    clock = [t for t in case.clock if t not in odd_set]
    fn = [t for t in case.fn_times if t not in odd_set]
    if clock:
        image = max(clock)
        newest_fn = max(fn) if fn else None
        if newest_fn and _dt(newest_fn) and _dt(image) and \
                (_dt(newest_fn) - _dt(image)).total_seconds() > FN_CLOCK_GAP_HOURS * 3600:
            hours = (_dt(newest_fn) - _dt(image)).total_seconds() / 3600.0
            return image, (
                "A file's $FN creation time, %s, is %s after the newest time a system-clock store "
                "holds (%s; Prefetch runs, SRUM, the USN journal, service installs) - a file brought "
                "in with its own times, or a clock changed - so it is not taken as this machine's "
                "time: ages are measured to %s." % (newest_fn[:16], _hours_words(hours), image[:16],
                                                    image[:16]))
        return image, ""
    if fn:
        image = max(fn)
        return image, (
            "The case holds no system-clock record (no Prefetch run, SRUM, USN journal or service "
            "install time): ages are measured to its newest $FN creation time, %s." % image[:16])
    return max(t for t in case.times if t not in odd_set), ""


def _ignored_note(case):
    shown = sorted(set(case.ignored))
    listed = ", ".join(shown[:5]) + (" and %d more" % (len(shown) - 5) if len(shown) > 5 else "")
    return ("%d time%s after the case was parsed (%s) %s ignored as not this machine's - a clock set "
            "ahead or a bad record: %s. Ages are measured to the newest time not after it."
            % (len(case.ignored), "" if len(case.ignored) == 1 else "s", case.anchor,
               "was" if len(case.ignored) == 1 else "were", listed))


def first_seen(ctx, rules) -> List[BehaviorEvent]:
    """program_first_seen and persistence_first_seen rows (module docstring)."""
    by_id = {r["id"]: r for r in rules}
    case = _Case(ctx, _anchor(ctx))
    if PROGRAM_RULE in by_id:
        _prefetch(case)
        _srum(case)
        _userassist(case)
        _presence(case)
    if PERSISTENCE_RULE in by_id:
        _services(case)
        _tasks(case)
        _run_values(case)
    _mft(case)
    _origins(case)

    odd = _outliers(case.times)
    if odd and not case.anchor:
        # every peeled outlier is named (carried item 3), newest first
        note = ("Not evaluable: the case records no parse or correlation time to trust, and its "
                "newest %s, %s, %s more than %d days after the next time it holds - a clock set "
                "ahead or a bad record - so no age can be measured to %s."
                % ("time" if len(odd) == 1 else "times", _listed(odd),
                   "stands" if len(odd) == 1 else "each stand", OUTLIER_GAP_HOURS // 24,
                   "it" if len(odd) == 1 else "them"))
        _say_coverage(ctx, rules, note)
        ctx.stats["signals_learning"] = "not evaluable (no anchor, an outlier time)"
        return []
    # with an anchor, an outlier is not the image's time and no birth
    # (re-review M3): an item born then gets no row (_age)
    odd_set = set(odd)
    births = sorted(t for t in case.birth_times if t not in odd_set)
    span = None
    if births:
        span = (_dt(births[-1]) - _dt(births[0])).total_seconds() / 86400.0
    if span is None or span < LEARN_DAYS:
        note = _note(span)
        if odd:
            # the span was measured without them (carried item 3)
            note += (" The span leaves out %s, %s more than %d days after the next time the case "
                     "holds - a clock set ahead or a bad record."
                     % (_listed(odd), "which stands" if len(odd) == 1 else "each standing",
                        OUTLIER_GAP_HOURS // 24))
        _say_coverage(ctx, rules, note)
        ctx.stats["signals_learning"] = "not evaluable (%s of birth evidence)" % _days_words(span)
        return []
    case.odd = frozenset(odd_set)
    fn = [t for t in case.fn_times if t not in odd_set]
    case.fn_newest = max(fn) if fn else None
    image, clock_note = _image_time(case, odd_set)
    image_dt = _dt(image)
    case.clocked = any(t not in odd_set for t in case.clock)
    stale_note = _stale_clock(case, by_id, image, image_dt)
    said = []
    if case.ignored:
        said.append(_ignored_note(case))
    if odd:
        said.append(_outlier_note(odd))
    if stale_note:
        said.append(stale_note)      # it says the $FN gap K2's note would
    elif clock_note:
        said.append(clock_note)
    events = []
    if PROGRAM_RULE in by_id:
        for item in case.programs.values():
            ev = _program_row(ctx, case, by_id[PROGRAM_RULE], item, image, image_dt)
            if ev is not None:
                events.append(ev)
    if PERSISTENCE_RULE in by_id:
        for item in case.persistence.values():
            ev = _persistence_row(ctx, case, by_id[PERSISTENCE_RULE], item, image, image_dt)
            if ev is not None:
                events.append(ev)
    # each rule's note names its items born after the newest system-clock
    # record (round CE48-3, re-review M-1)
    for rule in rules:
        after = [ev for ev in events if ev.rule_id == rule["id"]
                 and (ev.details or {}).get("clock_time")]
        parts = said + _after_clock_note(after)
        if parts:
            _say_coverage(ctx, [rule], (None, " ".join(parts)))
    return events


STALE_CLOCK_FILES = 2


def _stale_clock(case, by_id, image, image_dt):
    """Sets case.stale and returns its coverage note ('' when not stale).
    The lead's revised ruling (last check of f50f101): the system-clock
    records end early (Prefetch off, a store cleared) only when at least
    STALE_CLOCK_FILES distinct files have a $FN creation time more than
    FN_CLOCK_GAP_HOURS after the image's clock-based time (a $FN after the
    parse time is ignored, never counted). Then every item, born before or
    after the clock, is measured to the newest $FN time. A lone late $FN,
    however late (one forged time), and files unpacked minutes after the
    clock leave it as K2 has it: measured to the clock, K2's note naming the
    late time."""
    case.stale = False
    fn_dt = _dt(case.fn_newest) if case.fn_newest else None
    if not case.clocked or fn_dt is None or image_dt is None:
        return ""
    late_after = timedelta(hours=FN_CLOCK_GAP_HOURS)
    late = [f for f, times in case.fn_files.items()
            if any(t not in case.odd and _dt(t) is not None and _dt(t) - image_dt > late_after
                   for t in times)]
    if len(late) < STALE_CLOCK_FILES:
        return ""
    case.stale = True
    items = []
    if PROGRAM_RULE in by_id:
        items += list(case.programs.values())
    if PERSISTENCE_RULE in by_id:
        items += list(case.persistence.values())
    after = set()
    for item in items:
        birth = _birth(case, item)[0]
        if birth is not None and birth[0] not in case.odd and _after_clock(birth, image_dt):
            after.add(item.key)
    gap = (fn_dt - image_dt).total_seconds() / 3600.0
    born = ""
    if after:
        born = ", and %d %s born after it" % (
            len(after), "program or start entry was" if len(after) == 1
            else "programs or start entries were")
    return ("The system-clock records end early: the newest time a system-clock store holds (Prefetch "
            "runs, SRUM, the USN journal, service installs) is %s, %s before the newest $FN creation "
            "time (%s); %d files have a $FN creation time more than %d hours after it%s - Prefetch "
            "turned off, or a store cleared - so every age is measured to %s."
            % (image[:16], _gap_words(max(gap, 0.0)), case.fn_newest[:16], len(late),
               FN_CLOCK_GAP_HOURS, born, case.fn_newest[:16]))


AFTER_CLOCK_NAMED = 5


def _after_clock_note(events):
    """The coverage sentences for rows born after the newest system-clock
    record: each says when it was born and that the clock cannot measure its
    age (the first AFTER_CLOCK_NAMED by birth, then a count)."""
    if not events:
        return []
    shown = sorted(events, key=lambda ev: (str(ev.details.get("birth_ts") or ""), ev.app_name or ""))
    out = []
    for ev in shown[:AFTER_CLOCK_NAMED]:
        d = ev.details
        said = ("'%s' was born %s, after the newest system-clock record (%s); its age cannot be "
                "measured from the clock" % (ev.app_name, str(d.get("birth_ts"))[:16],
                                             str(d.get("clock_time"))[:16]))
        if d.get("fn_age_hours") is not None:
            said += (", so it is aged by its distance to the newest $FN creation time (%s): %s"
                     % (str(d.get("fn_time"))[:16], _gap_words(d.get("fn_age_hours"))))
        out.append(said + ".")
    if len(shown) > AFTER_CLOCK_NAMED:
        more = len(shown) - AFTER_CLOCK_NAMED
        out.append("%d more %s born after it too." % (more, "was" if more == 1 else "were"))
    return out


def _birth(case, item):
    """(birth, bound, thrown): the item's earliest birth no older evidence
    rules out (None when none is left), the earliest bound, and the births
    the bound threw out."""
    facts = case.files.get(item.key)
    births = list(item.births) + (list(facts.births) if facts else [])
    bounds = sorted(facts.bounds, key=lambda b: (b[0], b[1])) if facts else []
    bound = bounds[0] if bounds else None
    kept, thrown = [], []
    for b in births:
        when = _dt(b[0])
        if when is None:
            continue
        if bound is not None:
            slack = SRUM_BOUND_SLACK if b[1] == "srum_hour" else BOUND_SLACK
            if when > _dt(bound[0]) + slack:
                thrown.append(b)    # later than evidence it was already there
                continue
        kept.append(b)
    if not kept:
        return None, bound, thrown
    order = list(BIRTH_WORDS)
    return (min(kept, key=lambda b: (b[0], order.index(b[1]) if b[1] in order else len(order))),
            bound, thrown)


def _measured_to_fn(case, birth, image_dt):
    """True when the item's age is its distance to the newest $FN time: the
    clock records end early (case.stale, final check H-1), or it is born
    after the newest system-clock record (re-review M-2)."""
    return case.stale or (case.clocked and _after_clock(birth, image_dt))


def _age(birth, image_dt, case):
    """Hours from the birth to the image's time; None past NEW_FOR_HOURS or
    for an outlier birth (re-review M3). An item measured to the newest $FN
    (_measured_to_fn) is aged by that distance (the lead's ruling on the
    final check: details.age_hours is fn_age_hours whenever it is known),
    new while it is within NEW_FOR_HOURS; a birth after the clock is never
    dropped for being after it (review M3)."""
    if birth[0] in case.odd:
        return None
    if _measured_to_fn(case, birth, image_dt):
        fn_age = _fn_age(birth, case.fn_newest)
        if fn_age is None:
            return 0.0               # no $FN time: after the clock, nothing to measure to
        return None if fn_age > NEW_FOR_HOURS else fn_age
    hours = (image_dt - _dt(birth[0])).total_seconds() / 3600.0
    if hours > NEW_FOR_HOURS:
        return None
    return round(max(hours, 0.0), 2)


BORN_AFTER_CLOCK = "born after the newest system-clock record"


def _after_clock(birth, image_dt):
    """True for a birth later than the image's clock-based time."""
    born = _dt(birth[0])
    return born is not None and image_dt is not None and born > image_dt


def _fn_age(birth, fn_newest):
    """Hours from a birth to the newest trusted $FN time (0 for a birth after
    it), or None with no $FN time: what an item born after the newest
    system-clock record is graded by (re-review M-2)."""
    newest, born = _dt(fn_newest) if fn_newest else None, _dt(birth[0])
    if newest is None or born is None:
        return None
    return round(max((newest - born).total_seconds() / 3600.0, 0.0), 2)


def _gap_words(hours):
    """A distance to the newest $FN time: in minutes under an hour (never
    'less than an hour', which reads as an age), else _hours_words."""
    if hours is None:
        return "not known"
    if hours < 1:
        n = int(round(hours * 60))
        return "%d minute%s" % (n, "" if n == 1 else "s")
    return _hours_words(hours)


# The births that are a file's own on disk (#12)
FILE_BIRTHS = frozenset(("mft_fn", "usn_create"))
# The births that stand in for them on a case with no MFT/USN parse at all
# (round D152-UBANOISE review, #12) - never one inside a boot window
STAND_IN_BIRTHS = frozenset(("service_install", "task_registered", "srum_hour"))


def _replaced_row(ctx, rule, item, bound, thrown, image, image_dt, case):
    """A program whose every birth an older record threw out, its new
    file recent: a new file at an older program's path (an in-place update, a
    reused name). One row, never an alert (re-review M2, 12-10): it carries
    details.kind "replaced" and no age, so no signal Wing condition takes it,
    and it stays visible in UBA, the Timeline and Eye."""
    # only a FILE's own birth (the MFT's $FN, the USN journal's create
    # record) shows a new file at the path (round D152-UBANOISE, #12): a
    # Prefetch file is recreated at start-up and on rotation, and its first
    # kept run restarts with it, so neither is a replacement
    # On a case with no MFT/USN parse at all, a service install, a task's
    # registration or a first SRUM hour stands in - except one inside a boot
    # window, which Windows rewrites at every start (review, #12).
    in_boot = getattr(ctx, "boot_before", None)
    thrown = [b for b in thrown or () if b[1] in FILE_BIRTHS or (
        not getattr(case, "file_births", False) and b[1] in STAND_IN_BIRTHS
        and not (callable(in_boot) and in_boot(b[0]) is not None))]
    if not thrown or bound is None:
        return None
    # the replacement's birth: the earliest thrown-out birth, as a new row's
    order = list(BIRTH_WORDS)
    ts, source, ref = min(thrown, key=lambda b: (b[0], order.index(b[1]) if b[1] in order else len(order)))
    if _age((ts, source, ref), image_dt, case) is None:
        return None
    app = _app(item.path)
    by = BOUND_WORDS.get(bound[1], bound[1])
    details = {"kind": "replaced", "program_path": item.path, "replaced_ts": ts,
               "birth_source": source, "birth_words": BIRTH_WORDS.get(source, source),
               "older_than": bound[0], "older_than_by": by, "image_time": image}
    # the other time the sentence says, said in the view's zone (round D152-UBA6A, #2)
    text_time(details, bound[0])
    text = ("'{}' was replaced, not new: a file at this path dates from {} (its {}), but {} shows a "
            "program there by {}".format(app, ts, BIRTH_WORDS.get(source, source), by, bound[0]))
    return _event(ctx, dict(rule, severity="routine"), ts, Actor(), text, _refs(ref, bound[2]), details,
                  app, CONF_ARTIFACT_ONLY)


def _base_details(case, item, birth, bound, age, image):
    ts, source, _ref = birth
    details = {"program_path": item.path, "age_hours": age, "birth_ts": ts,
               "birth_source": source, "birth_words": BIRTH_WORDS.get(source, source),
               "image_time": image}
    if bound is not None:
        details["older_than"] = bound[0]
        details["older_than_by"] = BOUND_WORDS.get(bound[1], bound[1])
    facts = case.files.get(item.key)
    if facts is not None and facts.si_before_fn:
        details["si_before_fn"] = True
    image_dt = _dt(image)
    fn_age = _fn_age(birth, case.fn_newest) if _measured_to_fn(case, birth, image_dt) else None
    if fn_age is not None:
        # aged by its distance to the newest $FN: age_hours is it (the
        # lead's ruling on the final check)
        details["fn_time"] = case.fn_newest
        details["fn_age_hours"] = fn_age
        if case.stale:
            details["image_time"] = case.fn_newest
    if case.clocked and _after_clock(birth, image_dt):
        # its age cannot be measured from the clock (re-review M-1)
        details["clock_time"] = image
        note = "%s (%s): its age cannot be measured from the clock" % (BORN_AFTER_CLOCK, image[:16])
        if fn_age is not None:
            note += "; it is aged by its distance to the newest $FN creation time (%s): %s" % (
                case.fn_newest[:16], _gap_words(fn_age))
        details["note"] = note
    return details


def _after_clock_words(app, details, lead):
    """A row's text for an item born after the newest system-clock record:
    "born <ts>, after the newest system-clock record (<clock time>); its age
    cannot be measured from the clock" (re-review M-1), never an age."""
    # the other times the sentence says, said in the view's zone (round D152-UBA6A, #2)
    text = ("'{}' {} - born {}, after the newest system-clock record ({}); its age cannot be measured "
            "from the clock (born by its {}".format(app, lead, str(details["birth_ts"])[:16],
                                                   text_time(details, details["clock_time"],
                                                             str(details["clock_time"])[:16]),
                                                   details["birth_words"]))
    if details.get("fn_age_hours") is not None:
        text += "; {} before the newest $FN creation time, {}".format(
            _gap_words(details["fn_age_hours"]),
            text_time(details, details["fn_time"], str(details["fn_time"])[:16]))
    return text + ")"


def _refs(*refs):
    out, seen = [], set()
    for ref in refs:
        if ref is None:
            continue
        key = (ref.db, ref.table, tuple(ref.rowids))
        if key not in seen:
            seen.add(key)
            out.append(ref)
    return out


def _app(path):
    return str(path or "").replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]


def _runs_since(item, birth_ts):
    """The runs at or after the birth: Prefetch's kept runs from it on, and a
    count above the kept runs (those runs are older than the oldest kept one,
    which the birth is not after)."""
    since = _dt(birth_ts) - BOUND_SLACK
    total = 0
    for count, runs in item.prefetch:
        after = [t for t in runs if _dt(t) and _dt(t) >= since]
        total += len(after)
        if count is not None and count > len(runs) and len(after) == len(runs):
            total += count - len(runs)
    return total


def _program_row(ctx, case, rule, item, image, image_dt):
    birth, bound, thrown = _birth(case, item)
    age = _age(birth, image_dt, case) if birth is not None else None
    if age is None:
        # not new: a recent birth an older record threw out is said once
        return _replaced_row(ctx, rule, item, bound, thrown, image, image_dt,
                             case) if thrown else None
    ts, source, ref = birth
    details = _base_details(case, item, birth, bound, age, image)
    after = sorted((r for r in item.runs if r[0] >= ts), key=lambda r: r[0])
    first_run = after[0] if after else None
    if first_run is not None:
        details["first_run_ts"] = first_run[0]
    runs = _runs_since(item, ts)
    if runs:
        details["runs"] = runs
    details["origin"] = _origin(case, item, ts)
    if item.details.get("sha1"):
        details["sha1"] = item.details["sha1"]
    actor = Actor()
    started = None
    for sid, ua_ref in item.started_by:
        found = ctx.resolver.from_user_hive("the UserAssist record", sid) if ctx.resolver else Actor()
        if found and found[0] == "User":
            actor, started = found, ua_ref
            details["started_by"] = found[1]
            break
    app = _app(item.path)
    if details.get("clock_time"):
        text = _after_clock_words(app, details, "was first seen on this machine")
    else:
        text = ("'{}' was first seen on this machine {} before the newest record in the case (born {} by its {})"
                .format(app, _hours_words(age), ts, BIRTH_WORDS.get(source, source)))
    evidence = _refs(ref, first_run[1] if first_run else None, started)
    return _event(ctx, rule, ts, actor, text, evidence, details, app,
                  CONF_ARTIFACT_ONLY)


def _persistence_row(ctx, case, rule, item, image, image_dt):
    # (a replaced program is said once, by its program_first_seen row)
    birth, bound, _thrown = _birth(case, item)
    if birth is None:
        return None
    age = _age(birth, image_dt, case)
    if age is None:
        return None
    ts, source, ref = birth
    details = _base_details(case, item, birth, bound, age, image)
    for k in ("mechanism", "service", "task_path", "location"):
        if item.details.get(k):
            details[k] = item.details[k]
    # the program's origin too (round CE48-5): a hit on this row alone
    # still says where the program came from
    details["origin"] = _origin(case, item, ts)
    app = _app(item.path)
    how = details.get("mechanism") or "auto-start"
    if details.get("clock_time"):
        text = _after_clock_words(app, details, "was set to start on this machine ({})".format(how))
    else:
        text = ("'{}' was set to start on this machine ({}) and is {} old by the newest record in the case "
                "(born {} by its {})".format(app, how, _hours_words(age), ts, BIRTH_WORDS.get(source, source)))
    return _event(ctx, rule, ts, Actor(), text, _refs(ref, *item.refs), details, app,
                  CONF_LOG_ONLY if source == "service_install" else CONF_ARTIFACT_ONLY)


def _event(ctx, rule, ts, actor, text, evidence, details, app, confidence):
    actor_type, actor_name, actor_basis = actor if actor else ("", "", "")
    sid = getattr(actor, "sid", "") or ""
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"], activity=rule["activity"],
        ts_start=ts, ts_end=ts, actor_type=actor_type or "", actor_name=actor_name or "",
        actor_basis=actor_basis or "", actor_sid=sid, description=text, severity=rule["severity"],
        confidence=confidence, app_name=app,
        session_context=ctx.session_context(ts, sid) if ts and getattr(ctx, "sessions", None) else "",
        details=details, evidence=evidence)


def _hours_words(hours):
    """'5 hours', '4 days': under 48 hours in hours, else in days."""
    if hours is None:
        return ""
    if hours < 1:
        return "less than an hour"
    if hours < 48:
        n = int(round(hours))
        return "%d hour%s" % (n, "" if n == 1 else "s")
    n = int(round(hours / 24.0))
    return "%d day%s" % (n, "" if n == 1 else "s")
