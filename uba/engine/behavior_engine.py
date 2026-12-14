"""
BehaviorEngine — orchestrates a full UBA analysis of one case.

Pipeline: load rules -> build user map + interactive sessions -> run each
extractor (rules sharing an extractor run together, e.g. the five file
rules over one USN pass) -> store BehaviorEvents in the derived in-memory
store -> compute the coverage report.

The analyst's own rules (user_rules.py, uba_user_rules.json) join the
built-in ones: table rules run after every built-in extractor and derived
rules last, over the store (extractors/declarative.py); their events carry
user_rule. Rules turned off in Settings (rule_switches) are not run; coverage
reports them as 'off'. ``run_or_load()`` is what the UBA window and Eye call: it
reuses ``<case>/UBA/uba_events.db`` while that is fresh (persisted_store) and
otherwise runs and stores the result, so the case has one stored answer.

The engine is GUI-free (usable headless in tests); the bridge runs it in a
QThread and forwards ``progress_cb(percent, phase_label)`` to React.
"""

import json
import logging
import os
import threading
import time
from typing import Callable, Optional

from uba import edition
from uba.engine import persisted_store, rule_switches
from uba.engine import user_rules as user_rules_mod
from uba.engine.attribution import ActorResolver
from uba.engine.coverage import CoverageAnalyzer
from uba.engine.event_store import UBAEventStore
from uba.engine.extractors import EXTRACTORS
from uba.engine.extractors import declarative
from uba.engine.extractors.context import ExtractorContext
from uba.engine.models import is_user_type
from uba.engine.rule_loader import load_rules
from uba.engine.sessions import SessionBuilder
from uba.utils.db_access import DatabaseBusy, DbPool, busy_words, data_status

try:
    from uba.engine import computer_own
except ImportError:         # the slim edition (uba/edition.py): no own-work pass
    computer_own = None

logger = logging.getLogger(__name__)


# The case databases case_of_folder reads by file, by their role
_CASE_ROLES = {"prefetch_data.db": "prefetch", "partition_analysis.db": "partitions",
               "registry_data.db": "registry", "amcache.db": "amcache", "authenticode.db": "authenticode"}


def _case_rows(path, sql, failed, wait=True):
    """The rows of one query of a case database, read only; [] where the
    file is not there, `failed` where the database or the query fails. A
    lock another parse holds is waited for (db_access.BUSY_TIMEOUT_SECONDS)
    and tried once more; still locked, it raises DatabaseBusy naming the
    database's role, never reads as missing or "no table" (round UBA-R3,
    revision 9, M1). With `wait` False (a read outside a run, uba47 LOW-1)
    a lock is not waited for: one try, then DatabaseBusy at once."""
    import sqlite3
    from uba.utils import db_access
    if not os.path.isfile(path):
        return []
    for _attempt in ((1, 2) if wait else (1,)):
        try:
            # read-only; no -wal or -shm made beside the evidence (D152-PERF2)
            conn = sqlite3.connect(db_access.evidence_uri(path), uri=True,
                                   timeout=db_access.BUSY_TIMEOUT_SECONDS if wait else 0)
        except sqlite3.Error:
            return failed
        try:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql)]
        except sqlite3.Error as e:
            if not db_access._is_lock(e):
                return failed
        finally:
            conn.close()
    raise DatabaseBusy([_CASE_ROLES.get(os.path.basename(path).lower(), "case")])


def _sources_state(artifacts_dir, stamp):
    """{logical db: what a committed write to it changes} for every source
    of `stamp` (utils/evidence_db.signature: size, mtime, -wal size, the
    header's change counter; size and mtime for the engine alone). Taken at
    the start and the end of a run: one that differs read a database while
    it was written (round D152-PERF2, review F2)."""
    from uba.utils import db_access
    out = {}
    for logical, val in sorted(((stamp or {}).get("sources") or {}).items()):
        rel = val[0] if isinstance(val, list) and val else None
        if not rel:
            out[logical] = None
            continue
        path = os.path.join(artifacts_dir, rel)
        if db_access._evidence_signature is not None:
            out[logical] = db_access._evidence_signature(path)
            continue
        try:
            st = os.stat(path)
            out[logical] = (st.st_size, st.st_mtime_ns)
        except OSError:
            out[logical] = None
    return out


def _rows_of(path, sql, wait=True):
    return _case_rows(path, sql, [], wait)


def _rows_checked(path, sql, wait=True):
    """_rows_of, but None where the database or the query fails (a table
    that is there and cannot be read), [] only where it holds no rows."""
    return _case_rows(path, sql, None, wait)


def _clock_change(row) -> bool:
    return "time_changed" in (str(row.get("activity") or ""), str(row.get("rule_id") or ""))


def slim_pass(store, pool) -> dict:
    """The slim edition's one pass over the stored rows (round D152-SLIM2),
    what the full edition's attribution pass also does and needs no
    attribution for:
      - each program activity's foreground or background (app_state), from
        time in front's input windows (input_windows.state_of, M2);
      - a clock change is notable, never suspicious: a check, not an alarm
        (the lead's ruling A10, M1).
    Returns {"app_state": rows given a state, "rerated": rows re-rated}."""
    from uba.engine.input_windows import InputWindows, state_of
    windows = InputWindows.load(pool)
    rows = [dict(r) for r in store.conn.execute(
        "SELECT event_id, rule_id, activity, app_name, ts_start, actor_sid, details_json, severity FROM events")]
    states, rerated = [], []
    for r in rows:
        state, basis = state_of(r, windows)
        if state or basis:
            states.append((state, basis, r["event_id"]))
        if _clock_change(r) and str(r.get("severity") or "").strip().lower() == "suspicious":
            rerated.append(("notable", r["event_id"]))
    if states:
        store.conn.executemany("UPDATE events SET app_state = ?, app_state_basis = ? WHERE event_id = ?", states)
    if rerated:
        store.conn.executemany("UPDATE events SET severity = ? WHERE event_id = ?", rerated)
    store.conn.commit()
    return {"app_state": len(states), "rerated": len(rerated)}


def _geometry_of_folder(artifacts_dir, wait=True):
    """The case's path geometry, the slim edition's case (round D152-SLIM2,
    H2): {"system_drive", "volumes", "known", "why"}. Prefetch and the
    partitions give the volume map; the recorded SystemRoot or windir gives
    the system drive (path_geometry.system_drive_of), and the map's pairs
    are placed by the one rule (path_geometry.placed_volumes), so a device
    path keys as its drive path as the full edition keys it."""
    from uba.engine import path_geometry
    folder = artifacts_dir or ""
    pf = _rows_of(os.path.join(folder, "prefetch_data.db"),
                  "SELECT executable_name, volumes, resources FROM prefetch_data", wait)
    parts = _rows_of(os.path.join(folder, "partition_analysis.db"), "SELECT * FROM partitions", wait)
    vm = path_geometry.volume_map(prefetch=pf, partitions=parts)
    registry = os.path.join(folder, "registry_data.db")
    table = bool(_rows_of(registry, "SELECT name FROM sqlite_master WHERE type = 'table' "
                                    "AND name = 'system_environment'", wait))
    rows = _rows_checked(registry, "SELECT * FROM system_environment", wait) if table else []
    env = path_geometry.environment_of(rows or [])
    drive, _problem = path_geometry.system_drive_of(vm, env, table, rows is not None)
    trust = path_geometry.volume_trust(vm, drive)
    volumes = path_geometry.placed_volumes(vm["volumes"], drive, trust,
                                           vm["system_drive"] if vm["determined"] else "")
    return {"system_drive": drive, "volumes": volumes, "known": vm["known"], "why": vm["why"]}


def case_of_folder(artifacts_dir, wait=True):
    """The case one machine's collected databases describe (an analysis
    folder's Target_Artifacts, or a desktop case's): {"system_drive",
    "volumes", "services", "packages", "files", "known", "why"}, read only.
    Prefetch and the partitions give the volume map; the Services key and
    AmCache's inventories the registrations a bare name resolves through.
    `wait` False: a locked database is not waited for (DatabaseBusy at
    once), for a read outside a run (uba47 LOW-1). The slim edition
    (uba/edition.py) reads the case's geometry alone (_geometry_of_folder):
    {"system_drive", "volumes", "known", "why"}."""
    if computer_own is None:
        return _geometry_of_folder(artifacts_dir, wait)
    folder = artifacts_dir or ""
    pf = _rows_of(os.path.join(folder, "prefetch_data.db"),
                  "SELECT executable_name, volumes, resources FROM prefetch_data", wait)
    parts = _rows_of(os.path.join(folder, "partition_analysis.db"), "SELECT * FROM partitions", wait)
    vm = computer_own.volume_map(prefetch=pf, partitions=parts)
    services = _rows_of(os.path.join(folder, "registry_data.db"), "SELECT * FROM SystemServices", wait)
    packages = _rows_of(os.path.join(folder, "amcache.db"),
                        "SELECT name, package_full_name, root_dir_path FROM InventoryApplication "
                        "WHERE package_full_name IS NOT NULL AND package_full_name != ''", wait)
    # AmCache's file inventory with its OS-component mark and publisher
    # (round 4, C2), each read only where the parser's table has it
    amcache = os.path.join(folder, "amcache.db")
    have = set(r.get("name") for r in _rows_of(amcache, "PRAGMA table_info(InventoryApplicationFile)", wait))
    picked = ", ".join(c if c in have else "'' AS %s" % c for c in ("publisher", "is_os_component"))
    files = _rows_of(amcache,
                     "SELECT name, lower_case_long_path, %s FROM InventoryApplicationFile "
                     "WHERE lower_case_long_path IS NOT NULL AND lower_case_long_path != ''" % picked, wait)
    # each verified file's Authenticode signer: `signer` on
    # its file record, only where the latest row's status is valid (and,
    # for a Windows name, with the component EKU and not Trusted Signing)
    signatures = _rows_of(os.path.join(folder, "authenticode.db"),
                          "SELECT file_path, status, signer_subject, has_windows_component_eku, root_subject, "
                          "file_modified, parsed_at FROM authenticode_signatures", wait)
    files = computer_own.with_signers(files, signatures)
    # the system drive by the one resolution every copy uses (round UBA-R3,
    # revisions 7 to 11): the first usable recorded SystemRoot or windir;
    # else the map's, only when the map determined one; else C:. Where the
    # map disagrees with the recorded drive, whose its letters are decides
    # its pairs (the full edition's volume_trust, applied by for_case): a planting
    # or a second install keeps them; a collector's moves only the map's
    # system volume to the recorded drive and drops the others
    registry = os.path.join(folder, "registry_data.db")
    table = bool(_rows_of(registry, "SELECT name FROM sqlite_master WHERE type = 'table' "
                                    "AND name = 'system_environment'", wait))
    # every column: an older table has no value_decoded and is read from its
    # raw value (revision 8, O1); a table that is there but cannot be read
    # is its own problem (revision 8, L1)
    rows = _rows_checked(registry, "SELECT * FROM system_environment", wait) if table else []
    env = computer_own.environment_of(rows or [])
    drive, problem = computer_own.system_drive_of(vm, env, table, rows is not None)
    # the case keeps the map's own pairs with whose letters they are
    # (volume_trust) and the map's system letter; for_case places them by
    # the one rule (the full edition's placed_volumes, revision 11, M-A): a
    # collector's letters move only the map's system volume to the recorded
    # drive and drop the others, a second install's or a planting's stay
    return {"system_drive": drive, "volumes": vm["volumes"], "services": services,
            "packages": packages, "files": files, "known": vm["known"], "why": vm["why"],
            "determined": vm["determined"], "drive_problem": problem,
            # the recorded value outranked a map that named another drive
            # (revision 9, M2)
            "map_disagrees": computer_own.map_disagrees(vm, drive),
            "volume_trust": computer_own.volume_trust(vm, drive),
            "map_system": vm["system_drive"] if vm["determined"] else ""}


# The coverage report's plain note when the volume map disagreed with the
# recorded system drive (round UBA-R3, revision 10, LOW-2)
DRIVE_DISAGREEMENT_NOTE = ("The drive Windows ran from, as seen in program runs, differs from the recorded system "
                           "drive; the recorded one is used.")


def drive_note(case):
    """The one note a case gets when its volume map named another system
    drive than its recorded SystemRoot or windir, which outranks the map
    (round UBA-R3, revision 9, M2): the kind only, never a path or a
    drive's name; '' when they agree."""
    if not (case or {}).get("map_disagrees"):
        return ""
    return ("UBA: the case's volume map and its recorded SystemRoot or windir disagree on the system drive; "
            "the recorded value is used")


def drive_warning(case):
    """The one warning a case whose system drive fell back to C: gets
    (round UBA-R3, revisions 6 and 7), '' for a case whose drive was found:
    the kind of problem only, never the recorded value, which can carry a
    person's name (the server's analysis child writes this line to its log)."""
    problem = str((case or {}).get("drive_problem") or "")
    if not problem:
        return ""
    where = "the volume map saw no Windows program" if (case or {}).get("known") else "no volume map"
    return "UBA: the case's system drive is not known (%s, and %s); C: is used" % (
        where, computer_own.DRIVE_PROBLEMS.get(problem, "its recorded SystemRoot or windir is not usable"))


def case_rules(system_root=None, volumes=None, case=None):
    """the case's path rules for one case: its system drive, volume map and
    registrations (case_of_folder). The own-work pass and the full edition's attribution judge
    with the same rules (round 4, A4). A case from case_of_folder carries
    its resolved system drive (revision 7); `system_root` serves only a
    case that was not resolved."""
    case = dict(case or {})
    if volumes:
        case["volumes"] = volumes
    if "drive_problem" not in case and not case.get("known") and system_root:
        case["system_drive"] = system_root
    if computer_own is None:
        # the slim edition: the case's geometry only (its drive and volumes)
        from uba.engine import path_geometry
        return path_geometry.for_case(**case) if case else path_geometry.load(system_drive=system_root)
    return computer_own.for_case(**case) if case else computer_own.load(system_drive=system_root)


def _class_of(event, kind):
    """the full edition's class for a given label: Windows' own work
    system (or system_app), an application's application, anything else the
    row's own class."""
    cls = str(event.get("behavior_class") or "")
    if kind == "windows":
        return cls if cls in ("system", "system_app") else "system"
    if kind == "app":
        return "application"
    return cls


def classify_own_work(store, system_root=None, volumes=None, case=None, rules=None) -> dict:
    """Set every stored event's class from the evidence, and the area key of
    every file row that names a folder (round UA).

    The class came from the rule alone, so most of Windows' own work was
    stored as 'user' or 'application' and every reader that trusts the class
    (the story, the Workday) showed it as the person's: 149 of 609 activities
    on one laptop's day. And a grouped file row kept only words in
    details.folder ('an application data area'), so nothing could tell
    AppData churn from the person's own folders by a key. Returns the counts
    of the two labels."""
    # the severity among them: flagged churn where anyone may write takes no
    # label (round 9, R9-5), so every copy that judges a row reads it
    rows = store.conn.execute(
        "SELECT event_id, rule_id, behavior_class, activity, actor_type, actor_name, actor_sid, actor_basis, "
        "app_name, description, operator, operator_kind, details_json, severity FROM events").fetchall()
    cols = ("event_id", "rule_id", "behavior_class", "activity", "actor_type", "actor_name", "actor_sid",
            "actor_basis", "app_name", "description", "operator", "operator_kind", "details_json", "severity")
    # the case's own system drive (its recorded SystemRoot) and volume map:
    # a home or a target counts only on that drive (the full edition's predicate F1)
    if rules is None:
        rules = case_rules(system_root, volumes, case)
    updates, counts = [], {"windows": 0, "app": 0}
    for raw in rows:
        r = dict(zip(cols, raw))
        try:
            d = json.loads(r["details_json"] or "{}")
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        new_json = r["details_json"]
        if str(r["activity"] or "").startswith("file_") and "folder" in d and d.get("area") not in computer_own.AREAS[:-1]:
            # The engine's own words name the area (description.folder_label);
            # a folder it could only give as a path is read as a path.
            d["area"] = computer_own.area_of(d.get("folder"), rules)
            new_json = json.dumps(d, default=str)
            r["details_json"] = new_json
        kind = computer_own.own_kind(r, rules)
        # a SRUM row that records its program's path is labelled by the paths
        # (the full edition's reading of the paths, round AUD-E revision 1, R1-E1a)
        srum = computer_own.srum_paths_label(r, rules)
        if srum is not None:
            kind = srum[0]
        if kind:
            counts[kind] += 1
        cls = computer_own.class_for(r, rules) if srum is None else _class_of(r, kind)
        # what the label rests on and the row's one lane, stored with it
        # (round 6): the full edition's attribution sets the lane again with its verdict
        basis = (srum[1] if srum is not None else computer_own.basis(r, rules)) if kind else ""
        actor = computer_own.actor_of(r, rules, kind=kind)
        updates.append((cls, new_json, kind, basis, actor, r["event_id"]))
    if updates:
        store.conn.executemany(
            "UPDATE events SET behavior_class = ?, details_json = ?, own_kind = ?, own_basis = ?, actor = ? "
            "WHERE event_id = ?", updates)
        store.conn.commit()
    return counts


class _StoredSessions:
    """The sign-in sessions of a stored analysis.

    ``to_list()`` answers from what was stored. Anything else a caller asks of
    a SessionIndex (``user_at``, ``context_for``...) rebuilds the real index
    from the evidence on first use - never an empty stand-in answer.

    A list stored before round D152-UBAFACTS (no "reauths" on its sessions)
    chained across restarts and kept re-authentications as sessions: its
    sessions are rebuilt from the evidence (``prepare``), once per stored
    analysis (``key``, the store's fingerprint: _REBUILT keeps the rebuild in
    memory), and never while this thread holds the store's lock
    (``lock_held``): there ``to_list`` answers from what was stored, and the
    bridge calls ``prepare`` before it takes the lock.
    """

    def __init__(self, stored_list, rebuild, key=None, lock_held=None):
        self._list = list(stored_list or [])
        self._rebuild = rebuild
        self._real = None
        self._key = key
        self._lock_held = lock_held or (lambda: False)

    def outdated(self) -> bool:
        """Whether the stored list predates round D152-UBAFACTS."""
        return bool(self._list) and any("reauths" not in s for s in self._list)

    def _cached(self):
        if self._real is None and self._key is not None:
            with _REBUILT_LOCK:
                self._real = _REBUILT.get(self._key)
        return self._real

    def needs_rebuild(self) -> bool:
        """Whether to_list would rebuild: an outdated list not rebuilt yet."""
        return self.outdated() and self._cached() is None

    def prepare(self) -> bool:
        """Rebuild an outdated list now, once per store fingerprint. True
        when this call rebuilt (its pool connections are then the caller's
        to hand back)."""
        if not self.needs_rebuild():
            return False
        # one rebuild per fingerprint: two slots starting together wait on
        # this lock (never the store's), and the second reads the first's
        # (round D152-UBAFACTS re-review, 4)
        with _rebuild_lock(self._key, self):
            if self._cached() is not None:
                return False
            self._real = self._rebuild()
            if self._key is not None:
                with _REBUILT_LOCK:
                    _REBUILT[self._key] = self._real
                    while len(_REBUILT) > REBUILT_MAX:
                        _REBUILT.pop(next(iter(_REBUILT)))
        return True

    def to_list(self):
        if self.outdated():
            if self._cached() is None and not self._lock_held():
                self.prepare()
            if self._real is not None:
                return self._real.to_list()
        return [dict(s) for s in self._list]

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if self._cached() is None:
            self._real = self._rebuild()
        return getattr(self._real, name)


# The sessions rebuilt from an outdated stored list, by store fingerprint
# (_StoredSessions), at most REBUILT_MAX of them, oldest out first.
REBUILT_MAX = 4
_REBUILT: dict = {}
_REBUILT_LOCK = threading.Lock()
# One lock per fingerprint (or per stored list with none), held while its
# sessions are rebuilt; separate from the store's lock.
_REBUILD_LOCKS: dict = {}


def _rebuild_lock(key, owner):
    """The lock that one fingerprint's rebuild runs under."""
    with _REBUILT_LOCK:
        lock = _REBUILD_LOCKS.get(key if key is not None else id(owner))
        if lock is None:
            lock = _REBUILD_LOCKS[key if key is not None else id(owner)] = threading.Lock()
        return lock


def _lock_owned(lock) -> bool:
    """Whether this thread holds `lock` (an RLock); False when unknown."""
    owned = getattr(lock, "_is_owned", None)
    try:
        return bool(owned()) if callable(owned) else False
    except Exception:
        return False


class AnalysisStopped(Exception):
    """The caller's `cancel` said stop: the analysis ended at a stage
    boundary, nothing of it kept or stored (the Correlation Engine's Stop,
    D152-FREEZE)."""


def _cancel_asked(cancel) -> bool:
    """What a cancel callable says; a broken one never stops the analysis."""
    try:
        return bool(cancel())
    except Exception:
        return False


class BehaviorEngine:
    def __init__(self, artifacts_dir: str, rules_path: Optional[str] = None,
                 disabled_rules=None, store_path: Optional[str] = None,
                 user_rules=None, user_rules_path: Optional[str] = None):
        """``user_rules``: analyst rules to use instead of the global file (a
        list of rule dicts; [] for none); ``user_rules_path``: another file."""
        self.artifacts_dir = artifacts_dir
        builtin = load_rules(rules_path)
        self.builtin_rules_config = builtin
        self.user_rules_path = user_rules_path
        self._fixed_user_rules = user_rules is not None
        if user_rules is None:
            loaded, self.user_rule_problems = user_rules_mod.load_user_rules(
                {r["id"] for r in builtin["rules"]}, path=user_rules_path)
        else:
            from uba.engine.rule_loader import validate_user_rule
            loaded, self.user_rule_problems = [], {}
            builtin_ids = {r["id"] for r in builtin["rules"]}
            for raw in user_rules:
                rule = dict(raw)
                found = validate_user_rule(rule, builtin_ids)
                if found:
                    rule["_problems"] = found
                    self.user_rule_problems[str(rule.get("id"))] = found
                loaded.append(rule)
        # Built-in rules followed by the analyst's (user_rules.merged_rules_config):
        # coverage, the catalog, the switches and the stamp all see both.
        self.rules_config = user_rules_mod.merged_rules_config(builtin, loaded)
        self.user_rules = loaded
        self.user_rules_hash = self.rules_config["user_rules_hash"]
        self.extra_sources = user_rules_mod.extra_sources(user_rules_mod.valid_rules(loaded))
        self.db_pool = DbPool(artifacts_dir)
        self.store: Optional[UBAEventStore] = None
        self.coverage_report: Optional[dict] = None
        self.sessions = None
        self.resolver: Optional[ActorResolver] = None
        self.stats = {}
        # Rules turned off in Settings; None reads the saved setting now.
        self.disabled_rules = frozenset(
            rule_switches.disabled_rule_ids() if disabled_rules is None
            else (str(r) for r in disabled_rules))
        self.store_path = store_path or persisted_store.store_path(artifacts_dir)
        self.stamp: Optional[dict] = None       # what the current store was built from
        self.loaded_from_store = False
        self.built_at_utc: Optional[str] = None
        self.host = ""
        # the case this run resolved (case_of_folder, its system drive
        # resolved once): the Workday judges with it (round UBA-R3, revision
        # 7, Low B)
        self.case: Optional[dict] = None

    # ------------------------------------------------------------------ #
    def data_available(self) -> dict:
        return data_status(self.artifacts_dir)

    def _stop_if_busy(self):
        """Stop the run when another parse held one of the case's databases
        locked (DbPool.busy, round UBA-R3, revisions 8 and 9, M1), at any
        point of this run: said plainly once per database, nothing kept or
        stored, so no answer is given without its source (for the registry,
        with a wrong system drive). The analyst runs UBA again once the parse
        has finished (revision 9, L4)."""
        busy = sorted(getattr(self.db_pool, "busy", None) or ())
        if not busy:
            return
        for role in busy:
            logger.warning("UBA: %s", busy_words(role))
        self.store = None
        self.case = None
        self._case_rules_cache = None
        raise DatabaseBusy(busy)

    # How long a failed read outside a run is kept before it is tried again
    # (uba47 LOW-1: the negative cache of the read mode)
    READ_RETRY_SECONDS = 30.0

    def _case_rules_read(self):
        """_case_rules' read mode: (rules, None) or (None, the error), with
        no wait, no busy mark and no write but the rules cache itself."""
        failed_at = getattr(self, "_case_rules_failed_at", None)
        now = time.monotonic()
        if failed_at is not None and now - failed_at < self.READ_RETRY_SECONDS:
            return None, None
        try:
            case = case_of_folder(self.artifacts_dir, wait=False)
            rules = case_rules(None, None, case)
        except Exception as e:
            # the exception's type only: its text can quote a path; a lock
            # (DatabaseBusy) included, which marks nothing outside a run
            logger.info("UBA: the case's rules were not read for the story (%s); the shipped rules are used",
                        type(e).__name__)
            self._case_rules_failed_at = now
            return None, e
        self._case_rules_failed_at = None
        self._case_rules_cache = rules
        return rules, None

    def _case_rules(self, ctx, read=False):
        """(the case's path rules for this run's case, None) or (None, the
        error): the case as the machine's own records give it - the volume
        map from Prefetch and the partitions, the Services key and AmCache
        (round UA, the lead's rulings 1 and 2) - with its system drive by the
        one resolution (the full edition's system_drive_of): the first usable
        recorded SystemRoot or windir, else the map's when the map determined
        one, else C: (round UBA-R3, revisions 6 to 9). Resolved once per run,
        for the extractors, the own-work pass, the full edition's attribution and the Workday
        (self.case) alike. A fall back to C: is said in one warning naming the
        kind of problem only (drive_warning); a map the recorded value
        outranked, in one note (drive_note). A case database another parse
        holds locked makes the run busy (revision 9, M1).

        The one resolution UBA-R2's readers take too: the engine hands the
        rules to the extractors as ctx.case_rules, and reading_rules returns
        the run's (kept in _case_rules_cache) for the Activity Story's fold
        (round UBA-R2, revisions 4 and 8).

        `read` True is the read mode reading_rules uses outside a run (uba47
        LOW-1, the lead's ruling): a locked case database is not waited for
        (one try, no busy timeout), the engine's pool is never marked busy,
        case, stats and coverage are never written, and a failure is kept for
        READ_RETRY_SECONDS (a short negative cache), so a lock costs one
        quick None per page, not a wait on each.

        The slim edition (uba/edition.py) resolves the case's geometry alone
        (case_of_folder: its system drive and volume map) the same way, and
        its rules are path_geometry's (case_rules), so a recorded path is
        placed on the case's own drive in both editions (round D152-SLIM2,
        H2)."""
        if read:
            return self._case_rules_read()
        self.case = None
        self._case_rules_cache = None
        self._case_rules_failed_at = None
        try:
            case = case_of_folder(self.artifacts_dir)
            rules = case_rules(None, None, case)
        except DatabaseBusy as e:
            # busy, never missing: the run stops at the next check
            for role in e.roles:
                self.db_pool.mark_busy(role)
            return None, e
        except Exception as e:
            # the exception's type only: its text can quote a path
            logger.warning("UBA: the case's system drive is not known: its records could not be read (%s); "
                           "C: is used", type(e).__name__)
            return None, e
        self.case = case
        self._case_rules_cache = rules
        said = drive_warning(case)
        if said:
            logger.warning("%s", said)
        note = drive_note(case)
        if note:
            logger.info("%s", note)
            # surfaced to the investigator: a stat naming the kind, and a
            # plain coverage note; never a path (round UBA-R3, revision 10,
            # LOW-2)
            self.stats["drive_disagreement"] = "map"
            if isinstance(self.coverage_report, dict):
                self.coverage_report["drive_note"] = DRIVE_DISAGREEMENT_NOTE
        return rules, None

    def _event_log_time(self):
        """Detect an event log an old build wrote in local time (uba/engine/
        log_time.py) and read it as UTC through the pool from here on; the
        stats say so (event_log_local_time, event_log_note). A case of today's
        UTC log is read as it is."""
        from uba.engine import case_time_zone, log_time
        if not hasattr(self.db_pool, "set_log_time"):
            return
        try:
            self.db_pool.set_log_time(None)
            found = log_time.detect(self.db_pool, lambda: case_time_zone.case_time_zone(self.db_pool))
        except Exception as e:
            logger.warning("UBA: the event log's time basis was not checked (%s)", type(e).__name__)
            return
        if not found:
            return
        self.db_pool.set_log_time(log_time.converter(found["zone"]))
        self.stats["event_log_local_time"] = True
        self.stats["event_log_note"] = log_time.note(found)
        logger.info("UBA: %s", self.stats["event_log_note"])

    # ------------------------------------------------------------------ #
    def run(self, progress_cb: Optional[Callable[[int, str], None]] = None,
            cancel: Optional[Callable[[], bool]] = None) -> UBAEventStore:
        """The analysis. `cancel`, asked at every stage it reports, raises
        AnalysisStopped when it says stop."""
        def report(percent, label):
            if progress_cb:
                try:
                    progress_cb(percent, label)
                except Exception:
                    pass
            if cancel is not None and _cancel_asked(cancel):
                raise AnalysisStopped()

        started = time.time()
        self.loaded_from_store = False
        # this run's statistics only: nothing an earlier run said (its drive
        # disagreement among them) carries over (round UBA-R3, revision 11,
        # L-D). Cleared in place: the extractors' context shares the dict
        self.stats.clear()
        # busy is for this run: a lock seen anywhere in it stops it (revision 9)
        busy = getattr(self.db_pool, "busy", None)
        if busy is not None:
            busy.clear()
        # an old build's local-time event log, read as UTC from here on, and
        # said so (round UBA-R4, R4-8)
        self._event_log_time()
        report(2, "Loading user profiles")
        self.resolver = ActorResolver(self.db_pool)
        self.host = self._case_host()

        report(6, "Reconstructing sign-in sessions")
        self.sessions = SessionBuilder(self.db_pool, self.resolver).build()

        report(10, "Checking detection coverage")
        coverage = CoverageAnalyzer(self.db_pool, self.rules_config,
                                    disabled=self.disabled_rules)
        self.coverage_report = coverage.report()
        # the profiles (registry), the sessions (logs) and coverage (every
        # database) have each opened their sources: one another parse holds
        # locked stops the run here, before anything is stored (revision 8,
        # M1)
        self._stop_if_busy()
        status_by_rule = {s["rule_id"]: s["status"]
                          for s in self.coverage_report["rules"]}

        # Group runnable rules by extractor (shared extractors run once). A
        # rule turned off in Settings is not handed to its extractor, so an
        # extractor serving several rules still runs for the ones left on.
        by_extractor = {}
        table_rules, derived_rules = [], []
        for rule in self.rules_config["rules"]:
            if status_by_rule.get(rule["id"]) in ("unavailable", "off"):
                continue
            if rule.get("extractor") == user_rules_mod.EXTRACTOR_TABLE:
                table_rules.append(rule)
                continue
            if rule.get("extractor") == user_rules_mod.EXTRACTOR_DERIVED:
                derived_rules.append(rule)
                continue
            by_extractor.setdefault(rule["extractor"], []).append(rule)

        self.store = UBAEventStore()
        ctx = ExtractorContext(self.db_pool, self.resolver, self.sessions,
                               stats=self.stats)
        # Rules over what the other rules found (usb_file_copy, files_collected)
        # read the store, so they run after every other extractor.
        ctx.store = self.store
        # An extractor that could look and found its rule cannot say anything
        # on this case (the first-seen signals' learning gate, round CE48-2)
        # says so here, {rule id: note}: the rule is reported not evaluable
        # with the reason, never a quiet zero
        ctx.coverage_notes = {}
        # The case's own-work rules, resolved once (round UBA-R3, revision 6,
        # Low 1): the extractors' system drive and volume map are these
        # rules' own, so a device path in a Prefetch list matches a 4688
        # event's file exactly as the own-work pass and the full edition's attribution place it
        own_rules, own_rules_error = self._case_rules(ctx)
        # a case database its own reads found locked stops the run (revision 9)
        self._stop_if_busy()
        ctx.own_rules = own_rules
        # the same one resolution, read by the extractors that judge a
        # recorded path (round UBA-R2, revision 4, L-B: winlogon.exe on the
        # case's own system drive; artifacts, files, logs, aggregation): the
        # rules, or None
        ctx.case_rules = own_rules
        ctx.system_drive = own_rules.system_drive if own_rules is not None else "c:"
        ctx.volumes = dict(own_rules.volumes) if own_rules is not None else {}
        after = {r["extractor"] for r in self.rules_config["rules"] if r.get("after_extractors")}
        by_extractor = dict(sorted(by_extractor.items(), key=lambda kv: kv[0] in after))

        total = (len(by_extractor) + (1 if table_rules else 0)
                 + (1 if derived_rules else 0)) or 1
        done = 0
        for name, rules in by_extractor.items():
            extractor = EXTRACTORS.get(name)
            label = rules[0].get("title", name)
            report(10 + int(85 * done / total), "Analyzing: {}".format(label))
            if extractor is None:
                logger.error("UBA: unknown extractor %r", name)
                done += 1
                continue
            try:
                events = extractor(ctx, rules)
                # An extractor serving several rules may emit for all of them;
                # one that is off contributes nothing.
                if self.disabled_rules:
                    events = [e for e in events if e.rule_id not in self.disabled_rules]
                self._label_session_user(events)
                self._stamp_person_key(events)
                added = self.store.add_events(events)
                self.stats["events_{}".format(name)] = added
                logger.info("UBA: %s - %d event(s) from %d rule(s)", name, added or 0, len(rules))
                said = dict(ctx.coverage_notes)
                ctx.coverage_notes.clear()
                for rule in rules:
                    if rule["id"] in said:
                        self._say_coverage(rule["id"], said[rule["id"]])
            except Exception as e:
                # the exception's type only, in the line, the stat and the
                # coverage note: its text can quote a person's path (round
                # UBA-R3, revision 9, L3)
                failed = type(e).__name__
                logger.warning("UBA: extractor %s failed (%s)", name, failed)
                self.stats["failed_{}".format(name)] = failed
                for rule in rules:
                    for entry in self.coverage_report["rules"]:
                        if entry["rule_id"] == rule["id"]:
                            entry["status"] = "unavailable"
                            entry["note"] = ("Analysis failed: {} — see the "
                                             "application log.".format(failed))
            done += 1
            self._stop_if_busy()

        # The analyst's rules: table rules after every built-in extractor,
        # then derived rules over everything found so far (declarative.py).
        if table_rules:
            report(10 + int(85 * done / total), "Analyzing: your rules")
            for rule in table_rules:
                self._run_user_rule(rule, lambda spec: declarative.table_rule_events(ctx, spec))
            done += 1
        if derived_rules:
            report(10 + int(85 * done / total), "Analyzing: your rules built on behaviours")
            for rule in derived_rules:
                self._run_user_rule(rule, lambda spec: declarative.derived_rule_events(
                    self.store, spec))
            done += 1

        # Windows' own work and an application's own work, by the one
        # predicate (the full edition's): grouped file rows get their area key,
        # and the class follows the evidence rather than the rule alone.
        # Before the full edition's attribution, which reads the class.
        self._stop_if_busy()
        # the rules resolved before the extractors ran (revision 6, Low 1);
        # the full edition's attribution judges with the same rules (round 4, A4). A failure is
        # said by the exception's type only, with no traceback: its text can
        # quote a person's path (revision 8, L6)
        # The slim edition (uba/edition.py) stores each row's lane by its
        # rule alone (AI agent or Other) and runs neither pass
        if not edition.is_slim():
            if own_rules is None:
                failed = type(own_rules_error).__name__ if own_rules_error is not None else "RuntimeError"
                logger.warning("UBA: own-work pass not run: the case's records could not be read (%s)", failed)
                self.stats["failed_own_work"] = failed
            else:
                try:
                    self.stats["own_work"] = classify_own_work(self.store, rules=own_rules)
                except Exception as e:
                    logger.warning("UBA: own-work pass failed (%s)", type(e).__name__)
                    self.stats["failed_own_work"] = type(e).__name__

            # Who drove each activity (person / remote person / program /
            # automation), from input, session and lineage evidence (the full edition).
            report(96, "Analyzing: who was driving")
            try:
                from uba.engine import who_drove
                self.stats["operators"] = who_drove.apply(self.store, self.db_pool, self.sessions,
                                                          rules=own_rules, stats=self.stats)
                logger.info("UBA: who drove each activity - %s", self.stats["operators"])
            except Exception as e:
                # the exception's type only (revision 9, L3)
                logger.warning("UBA: who-drove pass failed (%s)", type(e).__name__)
                self.stats["failed_who_drove"] = type(e).__name__
            # consecutive alike hourly SRUM records stored as one event, after
            # their per-record decisions (round UBA-R4, revision 7, ruling 9)
            if "failed_who_drove" not in self.stats:
                try:
                    from uba.engine import who_drove, case_time_zone, workday
                    zone = None
                    try:
                        case_zone = case_time_zone.case_time_zone(self.db_pool)
                        if isinstance(case_zone, dict) and case_zone.get("known"):
                            zone = workday.Zone(dict(case_zone, kind="machine"))
                    except Exception:
                        zone = None
                    self.stats["srum_hours_merged"] = who_drove.merge_hourly(self.store, zone)
                except Exception as e:
                    logger.warning("UBA: hourly SRUM records not merged (%s)", type(e).__name__)
                    self.stats["failed_srum_merge"] = type(e).__name__
        else:
            # the slim edition's own pass: foreground or background, and a
            # clock change re-rated notable (slim_pass)
            try:
                slim_pass(self.store, self.db_pool)
            except Exception as e:
                # the exception's type only, as every pass says it
                logger.warning("UBA: the foreground pass failed (%s)", type(e).__name__)
        self._stop_if_busy()

        self.stats["elapsed_seconds"] = round(time.time() - started, 2)
        total_events = self.store.conn.execute(
            "SELECT COUNT(*) FROM events").fetchone()[0]
        self.stats["total_events"] = total_events
        logger.info("UBA: analysis complete — %d events in %.1fs",
                    total_events, self.stats["elapsed_seconds"])
        # The rest of the run's statistics (per-extractor counts, failures,
        # skipped rows), which reached the dashboard but never the case log.
        # (the drive disagreement was said once already, as its note)
        for key in sorted(k for k in self.stats
                          if k not in ("elapsed_seconds", "total_events", "drive_disagreement")
                          and not k.startswith("events_")):
            value = self.stats[key]
            (logger.warning if key.startswith("failed_") else logger.info)(
                "UBA: %s = %s", key, value)
        try:
            states = {}
            for entry in self.coverage_report.get("rules", []):
                states[entry.get("status") or "?"] = states.get(entry.get("status") or "?", 0) + 1
            if states:
                logger.info("UBA: rule coverage - %s",
                            ", ".join("%s %d" % kv for kv in sorted(states.items())))
        except Exception:
            pass
        report(100, "Analysis complete")
        return self.store

    def _run_user_rule(self, rule, produce):
        """One analyst rule: its events into the store, or - when the case
        cannot run it - its coverage entry set to unavailable with the reason,
        in the log as well. One rule failing never stops the others."""
        spec = rule.get("spec") or {}
        key = "events_user:{}".format(rule["id"])
        try:
            events, info = produce(spec)
            if self.disabled_rules:
                events = [e for e in events if e.rule_id not in self.disabled_rules]
            self._label_session_user(events)
            self._stamp_person_key(events)
            added = self.store.add_events(events)
            self.stats[key] = added
            logger.info("UBA: your rule %s - %d event(s) from %d matching row(s)",
                        rule["id"], added or 0, info.get("matched_rows", 0))
            if info.get("capped"):
                self._set_rule_status(
                    rule["id"], None,
                    "Stopped at {:,} events: the conditions match more than can be read. "
                    "Narrow them, or aggregate per person per day.".format(len(events)))
        except declarative.RuleRefused as e:
            logger.warning("UBA: your rule %s was not run: %s", rule["id"], e)
            self.stats["refused_user:{}".format(rule["id"])] = str(e)
            self._set_rule_status(rule["id"], "unavailable", "Not run - {}".format(e))
        except Exception as e:
            # the exception's type only (round UBA-R3, revision 9, L3)
            failed = type(e).__name__
            logger.warning("UBA: your rule %s failed (%s)", rule["id"], failed)
            self.stats["failed_user:{}".format(rule["id"])] = failed
            self._set_rule_status(rule["id"], "unavailable",
                                  "Analysis failed: {} — see the application log.".format(failed))

    def _say_coverage(self, rule_id, said):
        """What an extractor said of a rule's coverage (ctx.coverage_notes,
        round CE48-2): a note alone makes the rule unavailable (it could not
        be evaluated); a (status, note) pair sets that status, and a None
        status keeps the rule's own and adds the note to it."""
        status, note = said if isinstance(said, tuple) else ("unavailable", said)
        if status is None:
            for entry in self.coverage_report["rules"]:
                if entry["rule_id"] == rule_id:
                    entry["note"] = " ".join(n for n in (entry.get("note") or "", note) if n)
            return
        self._set_rule_status(rule_id, status, note)

    def _set_rule_status(self, rule_id, status, note):
        counts = self.coverage_report.get("counts", {})
        for entry in self.coverage_report["rules"]:
            if entry["rule_id"] != rule_id:
                continue
            if status and status != entry["status"]:
                if entry["status"] in counts:
                    counts[entry["status"]] = max(0, counts[entry["status"]] - 1)
                counts[status] = counts.get(status, 0) + 1
                entry["status"] = status
            entry["note"] = note

    # ------------------------------------------------------------------ #
    def current_stamp(self) -> dict:
        """What a store built now would be built from (persisted_store)."""
        return persisted_store.compute_stamp(
            self.artifacts_dir, self.rules_config, self.disabled_rules,
            user_rules_hash=self.user_rules_hash, extra_sources=self.extra_sources)

    def _live_user_rules(self):
        """(hash, extra sources) of the analyst's rules as saved now."""
        if self._fixed_user_rules:
            return self.user_rules_hash, self.extra_sources
        loaded, _problems = user_rules_mod.load_user_rules(
            {r["id"] for r in self.builtin_rules_config["rules"]}, path=self.user_rules_path)
        return (user_rules_mod.user_rules_hash(loaded),
                user_rules_mod.extra_sources(user_rules_mod.valid_rules(loaded)))

    def run_or_load(self, progress_cb: Optional[Callable[[int, str], None]] = None,
                    force: bool = False,
                    cancel: Optional[Callable[[], bool]] = None) -> UBAEventStore:
        """The case's stored analysis when it is fresh, else a run that is
        then stored. One builder at a time per store file: a second caller
        waits, then finds the first one's result fresh and loads it.

        `cancel` (a callable, True to stop) is asked before the stored
        analysis is read and at every stage of a run: AnalysisStopped is
        raised, and a stopped run keeps and stores nothing."""
        def report(percent, label):
            if progress_cb:
                try:
                    progress_cb(percent, label)
                except Exception:
                    pass
            if cancel is not None and _cancel_asked(cancel):
                raise AnalysisStopped()

        lock = persisted_store.path_lock(self.store_path)
        with lock:
            stamp = self.current_stamp()
            saved = persisted_store.PersistedStore(self.artifacts_dir, self.store_path)
            if not force:
                report(2, "Reading the stored analysis")
                store, meta = saved.load(stamp)
                if store is not None:
                    self._adopt_stored(store, meta, stamp)
                    report(100, "Analysis loaded")
                    return self.store
            before = _sources_state(self.artifacts_dir, stamp)
            if cancel is None:
                self.run(progress_cb=progress_cb)
            else:
                try:
                    self.run(progress_cb=progress_cb, cancel=cancel)
                except AnalysisStopped:
                    # nothing of a stopped run is kept (as a busy database's)
                    self.store = None
                    self.case = None
                    self._case_rules_cache = None
                    raise
            # once more right before saving: a run that saw a lock anywhere
            # stores nothing (round UBA-R3, revision 9, M1)
            self._stop_if_busy()
            self.stamp = stamp
            if _sources_state(self.artifacts_dir, stamp) != before:
                # A database was written while the analysis read it (a parse):
                # what it read may mix both states. Kept, but never as
                # current - the next open analyses again (D152-PERF2 F2).
                logger.warning("UBA: the case changed during the analysis; "
                               "the next open analyses it again")
                self.stats["case_changed_during_run"] = True
                self.stamp = None
                stamp = dict(stamp, sources={"case changed during the analysis": [None]})
            sessions = self.sessions.to_list() if self.sessions is not None else []
            if saved.save(self.store, stamp,
                          coverage_report=self.coverage_report,
                          stats=self.stats, sessions=sessions, host=self.host,
                          disabled_rules=sorted(self.disabled_rules),
                          artifacts_dir=os.path.abspath(self.artifacts_dir)):
                meta = saved.read_meta() or {}
                self.built_at_utc = meta.get("built_at_utc")
            return self.store

    def is_current(self) -> bool:
        """Whether the store in hand still matches the case and the switches
        as they are now (Eye asks before reusing its cached engine)."""
        if self.store is None or self.stamp is None:
            return False
        live_hash, live_extra = self._live_user_rules()
        live = persisted_store.compute_stamp(
            self.artifacts_dir, self.rules_config, rule_switches.disabled_rule_ids(),
            user_rules_hash=live_hash, extra_sources=live_extra)
        # rules_count follows the rules as loaded at start; a changed set of
        # user rules is caught by its hash.
        live["rules_count"] = self.stamp.get("rules_count")
        return persisted_store.stamp_matches(self.stamp, live)

    def user_rules_changed(self) -> bool:
        """Whether the analyst's rules were saved, edited or deleted since this
        engine loaded them (the window then offers "Re-run analysis")."""
        return self._live_user_rules()[0] != self.user_rules_hash

    def _adopt_stored(self, store, meta, stamp):
        self.store = store
        self.stamp = stamp
        self.loaded_from_store = True
        self.built_at_utc = meta.get("built_at_utc")
        self.coverage_report = meta.get("coverage_report") or {"rules": [], "counts": {}}
        self.stats = dict(meta.get("stats") or {})
        self.stats["loaded_from_store"] = True
        self.host = meta.get("host") or ""
        # the stored run read an old build's local-time event log as UTC
        # (round UBA-R4, R4-8): the sessions rebuilt from it read it so too
        if self.stats.get("event_log_local_time"):
            note = self.stats.get("event_log_note")
            self._event_log_time()
            if note and not self.stats.get("event_log_note"):
                self.stats["event_log_note"] = note
        # Cheap (one UserProfiles read) and needed by users()/sessions_report().
        self.resolver = ActorResolver(self.db_pool)
        # an outdated stored list is rebuilt once per store fingerprint, never
        # under the store's lock (round D152-UBAFACTS review, 7)
        key = (os.path.abspath(str(self.store_path)), str(self.built_at_utc),
               json.dumps(stamp, sort_keys=True, default=str))
        self.sessions = _StoredSessions(
            meta.get("sessions"),
            lambda: SessionBuilder(self.db_pool, self.resolver).build(),
            key=key, lock_held=lambda: _lock_owned(getattr(self.store, "lock", None)))
        logger.info("UBA: reused the stored analysis built %s (%s events) from %s",
                    self.built_at_utc, self.stats.get("total_events"), self.store_path)

    # ------------------------------------------------------------------ #
    def reading_rules(self, pool=None):
        """The case's rules for reading its stored rows (the
        Activity Story's fold, story_digest.group_repeats): the run's own
        resolution (_case_rules, the one the extractors, the own-work pass
        and the full edition's attribution read), else resolved once from the case's records. None
        when they cannot be read (round UBA-R2, revision 8, LOW-2). `pool` (a
        DbPool of the calling thread's own) is kept for the callers; the one
        resolution reads the case folder itself (round UBA-R3).

        Outside a run it resolves in _case_rules' read mode (uba47 LOW-1): no
        busy wait, no busy mark on the engine's pool, no write to case, stats
        or coverage, and a short negative cache after a failure. After a run
        it is the run's own rules object."""
        if getattr(self, "_case_rules_cache", None) is not None:
            return self._case_rules_cache
        rules, _error = self._case_rules(ExtractorContext(pool or self.db_pool, self.resolver,
                                                          self.sessions, stats={}), read=True)
        return rules

    def _case_host(self) -> str:
        """The case's computer name: the registry's ComputerName, else the
        name the machine's own System log records most often."""
        conn = self.db_pool.get("registry")
        if conn is not None and self.db_pool.has_column(
                "registry", "ComputerNameInfo", "computer_name"):
            try:
                for (name,) in conn.execute(
                        "SELECT computer_name FROM ComputerNameInfo "
                        "WHERE computer_name IS NOT NULL AND computer_name != ''"):
                    if str(name).strip() and str(name).strip().lower() != "none":
                        return str(name).strip()
            except Exception as e:
                logger.debug("UBA: ComputerNameInfo read failed (%s)", type(e).__name__)
        conn = self.db_pool.get("logs")
        if conn is not None and self.db_pool.has_column("logs", "SystemLogs", "ComputerName"):
            try:
                row = conn.execute(
                    "SELECT ComputerName, COUNT(*) AS n FROM SystemLogs "
                    "WHERE ComputerName IS NOT NULL AND ComputerName NOT IN ('', 'N/A') "
                    "GROUP BY ComputerName ORDER BY n DESC LIMIT 1").fetchone()
                if row and row[0]:
                    return str(row[0]).strip()
            except Exception as e:
                logger.debug("UBA: SystemLogs ComputerName read failed (%s)", type(e).__name__)
        return ""

    def _stamp_person_key(self, events):
        """Give every event the case's host, and every User event whose actor
        is a profile the SID of that profile.

        Extractors set ``actor_sid`` from the attribution ladder. This fills
        the ones that named a User without one - a profile name read from a
        path, say - through the same rule: the name must match exactly one
        profile (case-insensitive) or the SID stays empty."""
        for ev in events:
            if not ev.host:
                ev.host = self.host
            # actor_type in any spelling (models.is_user_type; round UBA-R2,
            # revision 12, ruling 3)
            if is_user_type(ev.actor_type) and not ev.actor_sid and ev.actor_name:
                ev.actor_sid = self.resolver.sid_for_account(ev.actor_name)

    def _label_session_user(self, events):
        """Attach the interactive user logged on at each timed event's time.

        This is a *label* (who was signed in), never attribution — it is kept
        in its own field and is only surfaced as "logged-in user". Events that
        already resolve to a definitive User keep that; we never overwrite the
        forensic actor with the session user."""
        from uba.utils.timeparse import epoch_seconds
        for ev in events:
            if not ev.session_user and ev.ts_start:
                # The event's own account's session first: with two accounts
                # signed in at once the latest session is not the one whose
                # account the event names (sessions.SessionIndex.session_at).
                ev.session_user = self.sessions.user_at(epoch_seconds(ev.ts_start),
                                                        sid=getattr(ev, "actor_sid", "") or None)

    def users(self) -> list:
        resolver = self.resolver or ActorResolver(self.db_pool)
        out = []
        for sid, username in resolver.known_users.items():
            entry = {"sid": sid, "username": username, "source": "UserProfiles"}
            if self.store is not None:
                # By SID, the person key: one person under several names is
                # still one row here.
                row = self.store.conn.execute(
                    "SELECT COUNT(*), MIN(ts_start), MAX(ts_end) FROM events "
                    "WHERE (actor_sid = ? OR (actor_sid = '' AND actor_name = ?)) "
                    "AND ts_start IS NOT NULL",
                    (sid, username)).fetchone()
                entry.update({"event_count": row[0], "first_seen": row[1],
                              "last_seen": row[2]})
            out.append(entry)
        return out

    def apps(self) -> list:
        """Distinct application names seen, with event counts (for the app
        filter). Mirrors users()."""
        if self.store is None:
            return []
        rows = self.store.conn.execute(
            "SELECT app_name, COUNT(*) AS n, SUM(aggregate_count) AS total "
            "FROM events WHERE app_name != '' GROUP BY app_name ORDER BY n DESC")
        return [{"app": r[0], "event_count": r[1], "records": r[2] or 0}
                for r in rows]

    def rules_catalog(self) -> list:
        """Every rule with its coverage status and its event count.

        Counts are deliberately UNFILTERED: they drive the rule picker, and an
        option that disappeared as soon as it was deselected would be unusable.

        A rule that is 'active' and still has a count of 0 is worth seeing — it
        means the data was there and the rule found nothing in it, which is a
        different statement from "no data" and the only place it shows up.
        """
        counts = {}
        if self.store is not None:
            for rule_id, n, recs in self.store.conn.execute(
                    "SELECT rule_id, COUNT(*), SUM(aggregate_count) "
                    "FROM events GROUP BY rule_id"):
                counts[rule_id] = (n, recs or 0)

        severity_of = {r["id"]: r.get("severity", "routine")
                       for r in self.rules_config["rules"]}
        disabled = self.disabled_rules
        out = []
        for entry in (self.coverage_report or {}).get("rules", []):
            n, recs = counts.get(entry["rule_id"], (0, 0))
            out.append({
                "rule_id": entry["rule_id"],
                "title": entry["title"],
                "activity": entry["activity"],
                "behavior_class": entry["behavior_class"],
                "severity": severity_of.get(entry["rule_id"], "routine"),
                "status": entry["status"],
                "how": entry.get("how", ""),
                "artifacts": entry.get("artifacts", []),
                "note": entry.get("note", ""),
                "event_count": n,
                "records": recs,
                "enabled": entry["rule_id"] not in disabled,
                "user_rule": bool(entry.get("user_rule")),
            })
        out.sort(key=lambda r: (-r["event_count"], r["title"]))
        return out

    def sessions_report(self) -> dict:
        """Sign-in sessions, the accounts behind them, and machine uptime.

        Everything the Sign-ins view needs in one call. Sessions carry their own
        honesty flags (``end_basis``, ``duration_seconds`` of None when no
        sign-out was recorded) — see uba/engine/sessions.py.
        """
        sessions = self.sessions.to_list() if self.sessions is not None else []
        for session in sessions:
            session["event_count"] = self._events_in_window(
                session["start_ts"], session["end_ts"] or session["context_end_ts"])
            session["failed_before"] = self._failed_logons_before(
                session["username"], session["start_ts"])
        return {
            "sessions": sessions,
            "accounts": self._accounts(),
            "uptime": self._uptime_windows(),
            "auditing": self._auditing_note(),
        }

    # ------------------------------------------------------------------ #
    def _events_in_window(self, start, end) -> int:
        if self.store is None or not start:
            return 0
        if end:
            row = self.store.conn.execute(
                "SELECT COUNT(*) FROM events WHERE ts_start IS NOT NULL "
                "AND ts_start >= ? AND ts_start <= ?", (start, end)).fetchone()
        else:
            row = self.store.conn.execute(
                "SELECT COUNT(*) FROM events WHERE ts_start IS NOT NULL "
                "AND ts_start >= ?", (start,)).fetchone()
        return row[0] if row else 0

    def _failed_logons_before(self, username, start, window_seconds=3600) -> int:
        """Failed sign-ins for this account in the hour before it succeeded."""
        if self.store is None or not username or not start:
            return 0
        from uba.utils.timeparse import epoch_seconds
        start_epoch = epoch_seconds(start)
        if start_epoch is None:
            return 0
        total = 0
        for ts, count in self.store.conn.execute(
                "SELECT ts_start, aggregate_count FROM events "
                "WHERE activity = 'failed_logon' AND actor_name = ? "
                "AND ts_start IS NOT NULL", (username,)):
            epoch = epoch_seconds(ts)
            if epoch is not None and 0 <= start_epoch - epoch <= window_seconds:
                total += count or 1
        return total

    def _accounts(self) -> list:
        """Per-account sign-in history from the SAM/ProfileList UserAccounts table.

        This survives a Security log that has already rolled over, so it is often
        the only record that an account ever signed in at all. apply_identity()
        rewrites SID columns to "SID (MACHINE\\username)", so never match on a
        bare SID here — the values are read, not joined on.
        """
        if not self.db_pool.has_table("registry", "UserAccounts"):
            return []
        wanted = ["user_sid", "username", "account_type", "account_enabled",
                  "last_logon", "login_count", "bad_password_count",
                  "last_incorrect_password", "password_last_set", "source"]
        columns = [c for c in wanted
                   if self.db_pool.has_column("registry", "UserAccounts", c)]
        if "username" not in columns:
            return []
        conn = self.db_pool.get("registry")
        try:
            rows = conn.execute("SELECT {} FROM UserAccounts".format(
                ",".join('"{}"'.format(c) for c in columns))).fetchall()
        except Exception as e:
            logger.warning("UBA: UserAccounts read failed (%s)", type(e).__name__)
            return []
        known = set((self.resolver.known_users if self.resolver else {}).values())
        out = []
        for row in rows:
            entry = {c: row[i] for i, c in enumerate(columns)}
            entry["has_profile"] = entry.get("username") in known
            out.append(entry)
        out.sort(key=lambda a: (a.get("last_logon") or "", a.get("username") or ""),
                 reverse=True)
        return out

    def _uptime_windows(self) -> list:
        """Pair machine start events with the next stop to give uptime spans.

        An unmatched start is reported with end=None rather than being closed at
        a guess — the same rule the sessions follow.
        """
        if self.store is None:
            return []
        rows = self.store.conn.execute(
            "SELECT ts_start, details_json FROM events "
            "WHERE activity = 'boot_shutdown' AND ts_start IS NOT NULL "
            "ORDER BY ts_start").fetchall()
        import json as _json
        windows, open_start = [], None
        for ts, details_json in rows:
            try:
                transition = (_json.loads(details_json or "{}")
                              .get("transition", "stop"))
            except ValueError:
                transition = "stop"
            if transition == "start":
                if open_start is not None:
                    windows.append({"start_ts": open_start, "end_ts": None})
                open_start = ts
            elif open_start is not None:
                windows.append({"start_ts": open_start, "end_ts": ts})
                open_start = None
        if open_start is not None:
            windows.append({"start_ts": open_start, "end_ts": None})
        return windows

    def _auditing_note(self) -> dict:
        """Whether logon/logoff auditing was configured on this machine.

        A thin session list must be readable as "auditing was off", not as
        "nobody signed in".
        """
        note = {"audit_policy_available": False, "entries": []}
        if not self.db_pool.has_table("registry", "audit_policy"):
            return note
        conn = self.db_pool.get("registry")
        try:
            rows = conn.execute(
                "SELECT name, decoded FROM audit_policy "
                "WHERE name LIKE '%ogon%' OR name LIKE '%ogoff%' "
                "OR name LIKE '%ccount%'").fetchall()
        except Exception as e:
            logger.debug("UBA: audit_policy read failed (%s)", type(e).__name__)
            return note
        note["audit_policy_available"] = True
        note["entries"] = [{"name": r[0], "decoded": r[1]} for r in rows]
        return note

    def close(self):
        self.db_pool.close()
