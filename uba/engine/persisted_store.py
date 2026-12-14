"""
Persisted UBA event store — one stored answer per case.

``<case>/UBA/uba_events.db`` holds the events of the last full analysis plus
a ``meta`` table saying exactly what they were built from. The User Behavior
window, Eye's query_user_behavior and the Behavioural Engine all read it, so
they give one answer - and a case is analysed once, not once per window
opened (a full run reads every artifact database; up to about a minute on a
large case).

**Freshness.** The store is reused only while its stamp equals the stamp of
the case as it is now:

- ``format``          this module's layout version (bump with the schema)
- ``rules_version`` / ``rules_sha256`` / ``rules_count``  behavior_rules.json
- ``engine_code``     SHA-256 of the engine's own source, where readable
- ``sources``         every evidence database's size (a re-parse is
                      append-only, so it grows the file). mtime and the -wal
                      file are excluded: they churn when a loader merely reads
                      the case, which used to force a rebuild on every open
- ``disabled_hash``   the rules turned off in Settings (rule_switches)
- ``user_rules_hash`` analyst-created rules (uba_user_rules.json, as loaded):
                      adding, editing or deleting one rebuilds. '' when there
                      are none. A database only a user rule reads (a file
                      outside UBA's logical names) joins ``sources``

Anything different means rebuild; nothing is patched in place. Times are UTC.

**Threads.** Loading copies the file into a private ``:memory:`` database
(sqlite3's backup API), the same store class the in-memory run produces, so
every query path is unchanged and no on-disk connection outlives the call
that opened it. Writing goes to a temporary file that replaces the old one
in a single rename, so a reader never sees half a store.

Headless: stdlib only.
"""

import glob
import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
from typing import Dict, Optional

from uba.engine.event_store import UBAEventStore
from uba.utils.db_access import DB_CANDIDATES, resolve_db_path

logger = logging.getLogger(__name__)

# 2: events carry user_rule (analyst-created rules).
# 4 is NOT bumped for the size-only source signature: stamp_matches compares
# sources by size, tolerant of an older stamp whose values also carried mtime
# and -wal - so reading a case built by an older build does not force a rebuild.
FORMAT_VERSION = 7   # 7: the store's lane (actor) and label basis (own_basis) columns, a stale store rebuilt (round UA, round 7); 6: the store's own_kind column, the burst's drive, the re-review's rules (round UA); 3: operator columns; 4: app_state (foreground/background); 5: classes and file areas (round UA)
STORE_DIRNAME = "UBA"
STORE_FILENAME = "uba_events.db"

# One builder at a time per store file: the UBA window and Eye can ask for the
# same case together, and the second should wait and then reuse, not run twice.
_PATH_LOCKS: Dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()

_STAMP_KEYS = ("format", "rules_version", "rules_sha256", "rules_count",
               "engine_code", "sources", "disabled_hash", "user_rules_hash",
               # the slim edition's stores name it (uba/edition.py): a store the
               # full edition built is never read as the slim one's, nor back
               "edition",
               # the work-kind overrides, when there are any (round D152-UBATIME2)
               "work_kinds_hash")


def _utc_now_text() -> str:
    try:
        from utils.time_utils import get_current_utc, format_forensic_timestamp
        return format_forensic_timestamp(get_current_utc())
    except Exception:                        # pragma: no cover - headless host
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def store_path(artifacts_dir: str) -> str:
    """``<case>/UBA/uba_events.db`` for a case's Target_Artifacts folder.

    A folder not named Target_Artifacts is treated as the case itself (Eye
    falls back to the case directory when Target_Artifacts is missing).
    """
    base = os.path.abspath(artifacts_dir or ".")
    if os.path.basename(base.rstrip("\\/")).lower() == "target_artifacts":
        base = os.path.dirname(base.rstrip("\\/"))
    return os.path.join(base, STORE_DIRNAME, STORE_FILENAME)


def path_lock(path: str) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(path))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = _PATH_LOCKS[key] = threading.Lock()
        return lock


# --------------------------------------------------------------------- stamp
def _sha256_file(path: str) -> str:
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


_CODE_HASH: Optional[str] = None


def build_fingerprint(executable: Optional[str] = None, frozen: Optional[bool] = None) -> str:
    """A frozen build's own fingerprint: its executable's size and build
    time, which change with every build (the engine's code is inside it).
    '' when running from source."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return ""
    try:
        st = os.stat(executable or sys.executable)
    except OSError:
        return ""
    return "build:{}:{}".format(st.st_size, int(st.st_mtime))


def engine_code_hash() -> str:
    """SHA-256 over the UBA engine's Python source, so a changed extractor
    rebuilds stores made by the old one. '' where the source is not on disk
    (a frozen build): then the build's own fingerprint (build_fingerprint)
    carries it, with rules_sha256 and format."""
    global _CODE_HASH
    if _CODE_HASH is not None:
        return _CODE_HASH
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # uba/
    files = []
    # the rules and list files the engine's verdicts read (round UA): an edit
    # to one changes what a stored analysis says, so it rebuilds it
    for pattern in ("engine/*.py", "engine/extractors/*.py", "utils/*.py",
                    "config/*.json"):
        files.extend(sorted(glob.glob(os.path.join(root, *pattern.split("/")))))
    # a frozen build carries no engine source: its own build is folded in
    # instead, so a new build re-reads a stored analysis once and a stored
    # label never outlives the engine that wrote it (round D152-UBATIME)
    build = "" if any(f.endswith(".py") for f in files) else build_fingerprint()
    if not files and not build:
        _CODE_HASH = ""
        return _CODE_HASH
    digest = hashlib.sha256()
    if build:
        digest.update(build.encode("utf-8"))
    for path in files:
        digest.update(os.path.relpath(path, root).replace("\\", "/").encode("utf-8"))
        try:
            with open(path, "rb") as handle:
                digest.update(handle.read())
        except OSError:
            continue
    _CODE_HASH = digest.hexdigest()
    return _CODE_HASH


def _file_sig(path: str) -> Optional[list]:
    # Size only. A re-parse is append-only (dedupe_insert), so it grows the
    # file; merely reading the case never changes its size. mtime and the -wal
    # file churn when a loader opens the DB read-write and its connection
    # checkpoints the WAL on close - keying on them rebuilt the whole store
    # (~1 min) on every open with no new data.
    try:
        return [os.stat(path).st_size]
    except OSError:
        return None


def source_signatures(artifacts_dir: str, extra=()) -> dict:
    """{logical db: [relpath, size]} for every evidence database present. A
    database that appears or disappears changes it too; a re-parse grows it.
    ``extra``: databases named by path that a user rule reads."""
    out = {}
    for logical in sorted(set(DB_CANDIDATES) | set(extra or ())):
        path = resolve_db_path(artifacts_dir, logical)
        if not path:
            continue
        sig = _file_sig(path) or [None]
        out[logical] = [os.path.relpath(path, artifacts_dir).replace("\\", "/")] + sig
    return out


def compute_stamp(artifacts_dir: str, rules_config: dict, disabled_ids=(),
                  user_rules_hash: Optional[str] = None, extra_sources=()) -> dict:
    """What a store built now would be built from. ``rules_config`` may be
    the merged config (user_rules.merged_rules_config); its user rules are
    then read from it when ``user_rules_hash`` is not given."""
    from uba.engine import rule_switches
    from uba import edition
    rules_path = rules_config.get("path") or ""
    stamp = {
        "format": FORMAT_VERSION,
        "rules_version": str(rules_config.get("version") or ""),
        "rules_sha256": _sha256_file(rules_path) if rules_path else "",
        "rules_count": len(rules_config.get("rules") or []),
        "engine_code": engine_code_hash(),
        "sources": source_signatures(artifacts_dir, extra_sources),
        "disabled_hash": rule_switches.disabled_hash(disabled_ids),
        "user_rules_hash": (rules_config.get("user_rules_hash") or ""
                            if user_rules_hash is None else user_rules_hash),
    }
    if edition.is_slim():
        stamp["edition"] = edition.SLIM
    # the administrator's work-kind overrides decide which app's microphone
    # input is a call in a stored label: an edit re-reads the store. Named
    # only when there are any, so a store with none is not rebuilt for it
    # (round D152-UBATIME2)
    kinds = work_kinds_hash()
    if kinds:
        stamp["work_kinds_hash"] = kinds
    return stamp


def work_kinds_hash() -> str:
    """SHA-256 of the work-kind overrides as saved now; '' when there are none."""
    try:
        from uba.engine.workday_input import current_overrides
        overrides = current_overrides()
    except Exception:                       # pragma: no cover - headless host
        return ""
    if not (overrides or {}).get("apps"):
        return ""
    return hashlib.sha256(json.dumps(overrides, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _source_sizes(sources) -> dict:
    """{logical: size} from a sources dict in any version. The value is
    [relpath, size, ...]; older builds appended mtime and the -wal file. Keyed
    by size only, so a mere read (which bumps mtime) never looks like a change,
    while a re-parse (which grows the file) does."""
    out = {}
    for logical, val in (sources or {}).items():
        out[logical] = val[1] if isinstance(val, (list, tuple)) and len(val) > 1 else None
    return out


def stamp_matches(stored: Optional[dict], current: dict) -> bool:
    if not stored:
        return False
    for k in _STAMP_KEYS:
        if k == "sources":
            if _source_sizes(stored.get(k)) != _source_sizes(current.get(k)):
                return False
        elif _jsonable(stored.get(k)) != _jsonable(current.get(k)):
            return False
    return True


def stamp_differences(stored: Optional[dict], current: dict) -> list:
    """Which stamp keys differ - logged, so a rebuild says why it happened."""
    if not stored:
        return ["no store"]
    return [k for k in _STAMP_KEYS
            if _jsonable(stored.get(k)) != _jsonable(current.get(k))]


def _of_this_format(stored) -> bool:
    """Whether a stored stamp names this module's FORMAT_VERSION. A format
    below it (or above, from another build), a missing one or one that is no
    number (a test's "test") is not this format: never an exception."""
    fmt = stored.get("format") if isinstance(stored, dict) else None
    if isinstance(fmt, bool):
        return False
    try:
        return int(fmt) == FORMAT_VERSION and float(fmt) == FORMAT_VERSION
    except (TypeError, ValueError):
        return False


def _jsonable(value):
    # JSON round-trips tuples to lists; compare in the stored shape.
    return json.loads(json.dumps(value, default=str))


# --------------------------------------------------------------------- store
class PersistedStore:
    """Read and write one case's ``uba_events.db``."""

    def __init__(self, artifacts_dir: str, path: Optional[str] = None):
        self.artifacts_dir = artifacts_dir
        self.path = path or store_path(artifacts_dir)

    # ------------------------------------------------------------------ #
    def read_meta(self) -> Optional[dict]:
        """The stored meta (stamp, built_at, coverage, stats, sessions...), or
        None when there is no readable store."""
        if not os.path.isfile(self.path):
            return None
        try:
            conn = sqlite3.connect("file:{}?mode=ro".format(
                self.path.replace("\\", "/")), uri=True, timeout=10)
        except sqlite3.Error:
            return None
        try:
            rows = conn.execute("SELECT key, value FROM meta").fetchall()
            return {k: json.loads(v) for k, v in rows}
        except (sqlite3.Error, ValueError) as e:
            # "the store" and the error's type only: the path is under the
            # case's folder, which can carry a person's name (round UBA-R3,
            # revision 9, L3)
            logger.warning("UBA: the store (the stored analysis) is unreadable (%s)", type(e).__name__)
            return None
        finally:
            conn.close()

    def is_fresh(self, stamp: dict) -> bool:
        meta = self.read_meta()
        return bool(meta) and stamp_matches(meta.get("stamp"), stamp)

    def load(self, stamp: Optional[dict] = None):
        """(UBAEventStore, meta) copied into memory, or (None, meta/None) when
        the store is missing, unreadable or - given ``stamp`` - stale.

        With no ``stamp`` (the rule editor reads the case's analysis "whatever
        its age") a store of another format still loads, but flagged:
        ``meta["stale"]`` is True and every lane it stored is emptied in the
        copy, so each row reads not decided (round 11, R11-8). Its lanes were
        set by a predicate older than this build's - the audit's pre-split
        store gave the full edition's person to Windows' and the apps' own work -
        and no person is read from it until the engine rebuilds it. The AI
        tool's own session record keeps the AI lane, which rests on the
        record alone (R11-9)."""
        meta = self.read_meta()
        if not meta:
            return None, None
        if stamp is not None and not stamp_matches(meta.get("stamp"), stamp):
            logger.info("UBA: the store (the stored analysis) is stale (%s)",
                        ", ".join(stamp_differences(meta.get("stamp"), stamp)))
            return None, meta
        stale = stamp is None and not _of_this_format(meta.get("stamp"))
        store = UBAEventStore(create_schema=False)
        try:
            src = sqlite3.connect("file:{}?mode=ro".format(
                self.path.replace("\\", "/")), uri=True, timeout=10)
            try:
                src.backup(store.conn)
            finally:
                src.close()
            store.conn.execute("DROP TABLE IF EXISTS meta")
            store.conn.commit()
            store.ensure_indexes()
            if stale:
                store.conn.execute(
                    "UPDATE events SET actor = '' WHERE NOT (actor = 'ai' AND substr(rule_id, 1, 8) = 'ai_agent')")
                store.conn.commit()
        except sqlite3.Error as e:
            logger.warning("UBA: the store (the stored analysis) could not be loaded (%s)", type(e).__name__)
            store.conn.close()
            return None, meta
        if stale:
            logger.info("UBA: stored analysis of format %r loaded flagged, its lanes not decided - %s",
                        (meta.get("stamp") or {}).get("format") if isinstance(meta.get("stamp"), dict) else None,
                        self.path)
            meta = dict(meta, stale=True)
        return store, meta

    def _event_count(self):
        try:
            conn = sqlite3.connect("file:" + os.path.abspath(self.path).replace("\\", "/") + "?mode=ro", uri=True)
            try:
                return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def _record_custody(self, stamp: dict, extra: dict):
        """The stored analysis in the case's custody ledger: its SHA-256, what
        it was built from (the stamp's sources and rule versions). Behaviour
        Wings, behaviour context and Eye read it, so the version they read has
        to be provable."""
        try:
            from utils import custody
            case_dir = os.path.dirname(os.path.dirname(os.path.abspath(self.path)))
            custody.ledger(case_dir, "user behaviour analysis built",
                           path=os.path.abspath(self.path),
                           sha256=custody.sha256_file(self.path)[0],
                           rules_version=(stamp or {}).get("rules_version"),
                           rules_sha256=(stamp or {}).get("rules_sha256"),
                           sources=sorted(((stamp or {}).get("sources") or {}).keys()),
                           events=self._event_count())
        except Exception as e:
            logger.debug("UBA: custody entry not written: %s", e)

    def save(self, store: UBAEventStore, stamp: dict, **extra) -> bool:
        """Write ``store`` plus meta (stamp, built_at_utc, and every ``extra``
        value as JSON) to the file, replacing any older one atomically."""
        folder = os.path.dirname(self.path)
        tmp = self.path + ".tmp"
        try:
            os.makedirs(folder, exist_ok=True)
            if os.path.exists(tmp):
                os.remove(tmp)
            dst = sqlite3.connect(tmp)
            try:
                store.conn.backup(dst)
                dst.execute("CREATE TABLE IF NOT EXISTS meta "
                            "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                meta = {"stamp": stamp, "built_at_utc": _utc_now_text()}
                meta.update(extra)
                dst.executemany(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    [(k, json.dumps(v, default=str)) for k, v in meta.items()])
                dst.commit()
            finally:
                dst.close()
            os.replace(tmp, self.path)
            logger.info("UBA: the analysis was stored (the store)")
            self._record_custody(stamp, extra)
            return True
        except (sqlite3.Error, OSError) as e:
            # A case folder that cannot be written (read-only media) still gets
            # its answer - from memory, every time.
            logger.warning("UBA: the analysis could not be stored (the store; %s)", type(e).__name__)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False
