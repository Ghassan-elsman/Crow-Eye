"""
UBABridge — QWebChannel bridge between the UBA React app and the Python
behavior engine.

All slots return JSON strings (the React ``callBridge`` helper JSON-parses
them). The heavy analysis runs once in a background QThread; interactive
slots serve the derived in-memory event store and never touch the evidence
databases except through the lazy EvidenceFetcher.

The analysis is ``BehaviorEngine.run_or_load()``: the case's stored analysis
(<case>/UBA/uba_events.db) is reused while it is fresh, so reopening the
window does not re-read every artifact database. The Rules view's switches
(getRuleSwitches / setRuleEnabled) write the same saved setting as Settings ->
User Behavior; a change takes effect when the analysis is run again
(rerunAnalysis), because the stored answer's stamp includes the switches.

The Rules view's "New behaviour rule" button (openRuleCreator) asks the
window to open the Behaviour Rule Creator (uba/ui/behaviour_rule_dialog.py);
when a rule is saved or deleted the window sends ``rulesChanged`` back, with
whether the analyst asked to analyse again now.

**Initial filter.** A window opened from elsewhere - the Behaviour Results
view's "Open in User Behavior" - can arrive filtered: one person (by SID, the
person key, or by name) and a UTC time range. The opener hands it to the
bridge (``set_initial_filter``); React reads it on load (``getInitialFilter``)
and applies it to its filter state, and ``initialFilterChanged`` re-applies a
new one to a window that is already open, so a second "Open in User Behavior"
narrows the window on screen rather than opening another.
"""

import json
import logging
import os
import re
import threading

from PyQt5.QtCore import pyqtSlot, pyqtSignal, QThread

from uba.engine import rule_switches
from visualizations.async_bridge import AsyncBridge
from uba.engine.behavior_engine import BehaviorEngine
from uba.engine.evidence import EvidenceFetcher
from uba.utils.db_access import data_status

logger = logging.getLogger(__name__)

# The store's own time shape (UTC, naive): 'YYYY-MM-DD HH:MM:SS'. A time given
# with a 'T', fractional seconds or a 'Z' is brought to it; anything else is
# dropped rather than sent to React as a filter it would compare as text.
_TS = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(:\d{2})?(?:\.\d+)?Z?$")


def _store_time(value):
    m = _TS.match(str(value or "").strip())
    if not m:
        return ""
    return "%s %s%s" % (m.group(1), m.group(2), m.group(3) or ":00")


def normalise_initial_filter(raw):
    """The initial filter in the shape React's filter state takes, or None.

    {"actor_sids": [...], "actors": [...], "start": UTC, "end": UTC,
    "label": "where it came from"}. Empty SIDs are dropped (an unresolved SID
    is not a person; the store refuses '' too). Names keep '' - it is the
    store's "unattributed". A filter that narrows nothing is None."""
    if not isinstance(raw, dict):
        return None
    sids = [str(s) for s in (raw.get("actor_sids") or []) if s]
    actors = [str(a) for a in (raw.get("actors") or []) if a is not None]
    start, end = _store_time(raw.get("start")), _store_time(raw.get("end"))
    if start and end and start > end:
        start, end = end, start
    if not (sids or actors or start or end):
        return None
    return {"actor_sids": sids, "actors": actors, "start": start, "end": end,
            "label": str(raw.get("label") or "")}


class AnalysisWorker(QThread):
    """Runs BehaviorEngine.run() off the GUI thread."""
    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, engine: BehaviorEngine, parent=None, force=False):
        super().__init__(parent)
        self.engine = engine
        self.force = force

    def run(self):
        try:
            # The stored analysis when it is still fresh; otherwise a full run
            # that is then stored for the next window and for Eye.
            self.engine.run_or_load(
                progress_cb=lambda p, l: self.progress.emit(p, l), force=self.force)
            self.finished_ok.emit()
        except Exception as e:
            # the log line names the exception's type only, with no
            # traceback: its text can quote a person's path (round UBA-R3,
            # revision 10, LOW-1). The window still shows the analyst what
            # went wrong
            logger.warning("UBA: analysis worker failed (%s)", type(e).__name__)
            self.failed.emit(str(e))
        finally:
            # Every evidence connection the analysis opened belongs to THIS
            # thread and cannot be closed from anywhere else, so hand them back
            # here rather than leaving them for the pool's own teardown. Same
            # contract as timeline/data/query_worker.py at the end of run().
            try:
                self.engine.db_pool.cleanup_thread_connections()
            except Exception:
                logger.debug("UBA: worker connection cleanup skipped", exc_info=True)


# Slots the page may run off the GUI thread (callAsync): the two that read the
# evidence databases (time in front and the AI agent sessions), and the event
# store's heavier readers. The store is one in-memory connection opened with
# check_same_thread=False; every slot that reads it holds its lock
# (_store_slot), so a worker and the GUI thread never use it at once.
# getSessions, getRowEvidence and getEvidence run off the GUI thread too now:
# getSessions hands this thread's pool connections back afterwards
# (_cleanup_worker_pool), and the two evidence slots read on a throwaway own
# pool (_on_own_pool), so a worker thread never shares a connection with the GUI
# thread (SQLite connections are thread-bound).
# Measured on a real case (38,611 activities): getSummary 0.39 s,
# a story page 0.24 s, getSessions/getEvidence
# 0.24-0.39 s - each a stall of the window when it runs on the GUI thread.
# getDayEvents (Replay the day) reads the store under its lock; getCaseTimeZone
# reads the registry on a throwaway own pool. getWorkday (the Workday panel)
# reads the store under its lock and the evidence on a throwaway own pool.
ASYNC_SLOTS = {"getInputLayer", "getAgentSessions", "getSummary",
               "getBehaviorEvents", "getDaySummary",
               "getSessions", "getRowEvidence", "getEvidence",
               "getDayEvents", "getCaseTimeZone", "getWorkday", "getEdition"}

# Crow-Eye Sentinel's own slots, where its modules are present (the slim
# edition, uba/edition.py, has none): mixed into the bridge, and the ones a
# worker thread may run added to ASYNC_SLOTS
try:
    from uba.engine.drivers_slots import ASYNC_SLOTS as _SENTINEL_ASYNC
    from uba.engine.drivers_slots import BridgeSlots as _SentinelSlots
except ImportError:
    _SENTINEL_ASYNC, _SentinelSlots = frozenset(), object
ASYNC_SLOTS |= set(_SENTINEL_ASYNC)

# The time preference (the filter bar's Time segments): which zone a time is
# read in and on which clock. Display only - stored and sent times stay UTC.
# Saved in Crow-Eye's global settings, like the rule switches. It is the UBA
# window's one zone, for every view of it (the story, Replay, the Workday,
# Time in front and the AI agent page), and its default is the evidence
# machine's own time (round D152-UBATIME3). It is kept under a new key: the
# old key's zone (UTC by default before this round) is never read, so a
# window from an older version starts at machine time; only its clock is kept.
TIME_PREF_KEY = "uba_view_time_pref"
OLD_TIME_PREF_KEY = "uba_time_pref"
TIME_PREF_DEFAULT = {"zone": "machine", "clock": "24"}


def normalise_time_pref(raw):
    """{"zone": "utc"|"machine"|"mine", "clock": "24"|"12"}; anything else is
    the default, so a hand-edited setting can never pick a zone that is not one."""
    raw = raw if isinstance(raw, dict) else {}
    zone = raw.get("zone") if raw.get("zone") in ("utc", "machine", "mine") else TIME_PREF_DEFAULT["zone"]
    clock = str(raw.get("clock")) if str(raw.get("clock")) in ("24", "12") else "24"
    return {"zone": zone, "clock": clock}


# Replay the day: the activities sent at most per answer, besides the notable
# ones and the input windows, which are always sent. A busier day's routine
# activities are thinned evenly across its hours (round D152-UBAFACTS, #7).
DAY_EVENTS_MAX = 2000
# ... and never more than this many in all, whatever the day holds (round
# D152-UBAFACTS review, 4), filled in this order of classes: suspicious and
# critical, notable, the input windows, routine.
DAY_EVENTS_CEILING = 5000
DAY_CLASSES = ("flagged", "notable", "input", "routine")
DAY_CLASS_SQL = ("(CASE WHEN lower(coalesce(severity, '')) IN ('suspicious', 'critical') THEN 0 "
                 "WHEN lower(coalesce(severity, '')) = 'notable' THEN 1 "
                 "WHEN activity = 'input' THEN 2 ELSE 3 END)")


# The input windows always keep this many places within the ceiling (or all
# of them, when fewer), so the keyboard and mouse band never disappears
# (round D152-UBAFACTS re-review, 2).
DAY_INPUT_RESERVE = 200


def spread_quota(per_hour, budget: int) -> dict:
    """{hour: how many to keep} spreading `budget` over the hours of
    `per_hour` ({hour: count}) as evenly as the counts allow: each hour an
    equal share, an hour with fewer gives its rest to the others, and what
    is left over goes one each to hours spread evenly across the day (never
    only the morning's)."""
    hours = sorted(h for h, n in per_hour.items() if n)
    if sum(per_hour[h] for h in hours) <= budget:
        return {h: per_hour[h] for h in hours}
    quota = {h: 0 for h in hours}
    left, open_hours = max(0, budget), list(hours)
    while open_hours and left > 0:
        share = left // len(open_hours)
        if share == 0:
            # fewer places than hours: one each, spread evenly over the day
            k = len(open_hours)
            for j in range(left):
                quota[open_hours[(j * k) // left]] += 1
            break
        full = [h for h in open_hours if per_hour[h] - quota[h] <= share]
        if not full:
            for h in open_hours:
                quota[h] += share
            left -= share * len(open_hours)
            continue
        for h in full:
            left -= per_hour[h] - quota[h]
            quota[h] = per_hour[h]
        open_hours = [h for h in open_hours if h not in full]
    return quota


def day_plan(per, ceiling: int = DAY_EVENTS_CEILING, routine_max: int = DAY_EVENTS_MAX,
             input_reserve: int = DAY_INPUT_RESERVE) -> dict:
    """How many of each class (DAY_CLASSES) of one day to send, hour by
    hour: {class: {hour: count}} from `per` ({class: {hour: count}}). The
    input windows keep `input_reserve` places (all of them when fewer); the
    classes then fill the ceiling in order, each spread evenly over the
    day's hours (spread_quota); the routine ones take about `routine_max`
    less what came before (a quarter of it at least), never past the
    ceiling."""
    reserve = min(input_reserve, sum((per.get("input") or {}).values()))
    left, out = ceiling - reserve, {}
    for name in DAY_CLASSES:
        hours = per.get(name) or {}
        if name == "input":
            left += reserve
            budget = left
        elif name == "routine":
            budget = min(left, max(routine_max - (ceiling - left), routine_max // 4))
        else:
            budget = left
        out[name] = spread_quota(hours, max(0, budget))
        left -= sum(out[name].values())
    return out


def keep_evenly(i: int, n: int, q: int) -> bool:
    """Whether the i-th (from 0) of an hour's n rows is one of the q kept,
    spread evenly over the hour (the first always, when any)."""
    return q > 0 and ((i + 1) * q + n - 1) // n > (i * q + n - 1) // n


def thin_step(per_bucket, budget: int) -> int:
    """The smallest step s such that keeping every s-th routine activity of
    each bucket (the first, then every s-th) keeps at most `budget`."""
    total = sum(per_bucket)
    budget = max(1, int(budget))
    if total <= budget:
        return 1
    step = max(1, total // budget)
    most = max(per_bucket)
    while step < most and sum(-(-n // step) for n in per_bucket) > budget:
        step += 1
    return step
# The columns the replay reads; the evidence and details stay with the story.
DAY_EVENT_FIELDS = ("event_id", "rule_id", "behavior_class", "activity", "ts_start", "ts_end",
                    "actor_type", "actor_name", "actor_sid", "session_user", "description",
                    "severity", "confidence", "app_name", "operator", "operator_kind",
                    "app_state", "user_rule", "aggregate_count",
                    # who it was (round 7): the row's lane, its label and
                    # what the label rests on
                    "actor", "own_kind", "own_basis")


def _store_slot(fn):
    """Run a slot that reads the engine's event store under the store's lock."""
    import functools

    @functools.wraps(fn)
    def run(self, *args):
        engine = self.engine
        lock = getattr(getattr(engine, "store", None), "lock", None)
        if lock is None:
            return fn(self, *args)
        with lock:
            return fn(self, *args)
    return run


def _sessions_first(fn):
    """Before a slot takes the store's lock: rebuild a stored analysis's
    outdated sessions (behavior_engine._StoredSessions), never under the
    lock (round D152-UBAFACTS review, 7)."""
    import functools

    @functools.wraps(fn)
    def run(self, *args):
        _prepare_sessions(self)
        return fn(self, *args)
    return run


def _prepare_sessions(bridge):
    """Rebuild a stored analysis's outdated sessions once, outside the
    store's lock, and hand back the pool connections the rebuild opened
    (as getSessions does)."""
    if not bridge._ensure_ready():
        return
    prepare = getattr(getattr(bridge.engine, "sessions", None), "prepare", None)
    if not callable(prepare):
        return
    try:
        if prepare():
            bridge._cleanup_worker_pool()
    except Exception as e:
        logger.warning("UBA: rebuilding the stored sessions failed (%s)", type(e).__name__)
# Tables the Who drove it tab may open a row of (getRowEvidence).
ROW_TABLES = {("ai_agents", "ai_agent_steps"), ("ai_agents", "ai_agent_sessions"),
              ("srum", "srum_app_timeline")}
# the day card's Time in front figures kept per day, zone, person and SRUM file
FRONT_CACHE_MAX = 16
_FRONT_LOCK = threading.Lock()


# getSummary's answers kept for the window's next open (round D152-UBA6B): the
# whole case's summary is ten passes over every stored activity (0.9 s on a
# real case of 157,000), the first thing a window waits for, and it is the
# same answer every time the same stored analysis is opened. Kept per stored
# analysis (its file, when it was built, its stamp) and filter, and only for
# a store nothing has written to since it was loaded or built (the
# connection's total_changes then and now); never for an analysis that is not
# current (no stamp: the case changed while it ran). Each answer is the JSON
# the page gets, so a reopen costs no work.
SUMMARY_CACHE_MAX = 8
_SUMMARY_CACHE = {}
_SUMMARY_LOCK = threading.Lock()


def _summary_key(bridge, filters):
    """The key of a kept summary for ``filters``, or None when it may not be kept."""
    engine = getattr(bridge, "engine", None)
    store = getattr(engine, "store", None)
    conn = getattr(store, "conn", None)
    if conn is None or getattr(engine, "stamp", None) is None or not getattr(engine, "built_at_utc", None):
        return None
    changes = getattr(bridge, "_store_changes", None)
    try:
        if changes is None or conn.total_changes != changes:
            return None
        return (os.path.abspath(str(engine.store_path)), str(engine.built_at_utc),
                json.dumps(engine.stamp, sort_keys=True, default=str),
                json.dumps(filters, sort_keys=True, default=str))
    except Exception:
        return None


def _file_sig(path):
    """(size, mtime_ns) of a file, or None when there is none."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return (st.st_size, st.st_mtime_ns)


class UBABridge(AsyncBridge, _SentinelSlots):
    analysisProgress = pyqtSignal(int, str)
    analysisComplete = pyqtSignal(str)
    analysisError = pyqtSignal(str)
    show_evidence_detail = pyqtSignal(str)
    # To the window: open the Behaviour Rule Creator ({"rule_id"?, "kind"?}).
    open_rule_creator = pyqtSignal(str)
    # To React: an analyst rule was saved or deleted ({"rerun": bool, ...}).
    rulesChanged = pyqtSignal(str)
    # To React: apply this filter now (the window was already open when
    # "Open in User Behavior" asked again). Same JSON as getInitialFilter.
    initialFilterChanged = pyqtSignal(str)
    # To the window: save the Workday's one-page view as a PDF, or print it
    # ({"html", "mode", "name"}).
    print_workday = pyqtSignal(str)

    def __init__(self, artifacts_dir: str, parent=None, initial_filter=None):
        super().__init__(parent)
        self.artifacts_dir = artifacts_dir
        self.engine = None
        self.worker = None
        self.fetcher = None
        self._analysis_done = False
        self._store_changes = None
        # Bumped on every set, so React applies each request once even when
        # two in a row are identical (the analyst cleared it in between).
        self._initial_filter = normalise_initial_filter(initial_filter)
        self._initial_filter_seq = 1 if self._initial_filter else 0

    # ------------------------------------------------------------------ #
    def set_initial_filter(self, initial_filter) -> dict:
        """Store a new initial filter and tell React to apply it. Returns
        what getInitialFilter now answers."""
        self._initial_filter = normalise_initial_filter(initial_filter)
        self._initial_filter_seq += 1
        payload = self._initial_filter_payload()
        self.initialFilterChanged.emit(self._dumps(payload))
        return payload

    def _initial_filter_payload(self) -> dict:
        return {"filter": self._initial_filter, "seq": self._initial_filter_seq}

    @pyqtSlot(result=str)
    def getInitialFilter(self) -> str:
        """{"filter": {actor_sids, actors, start, end, label} or null, "seq": n}.
        Read by React on load; a filter is applied once per seq."""
        return self._dumps(self._initial_filter_payload())

    # ------------------------------------------------------------------ #
    def _dumps(self, obj) -> str:
        try:
            return json.dumps(obj, default=str)
        except Exception as e:
            logger.error("UBA: JSON encode failed (%s)", type(e).__name__)
            return json.dumps({"error": str(e)})

    # ------------------------------------------------------------------ #
    @pyqtSlot(result=str)
    def getStatus(self) -> str:
        """Which parsed databases exist and whether analysis has run.

        Drives the React gate: empty-state vs progress vs main UI.
        """
        status = data_status(self.artifacts_dir)
        status["analysis_done"] = self._analysis_done
        status["case_dir"] = self.artifacts_dir
        return self._dumps(status)

    @pyqtSlot(result=str)
    def startAnalysis(self) -> str:
        if self._analysis_done:
            return self._dumps({"started": False, "already_done": True})
        return self._start(force=False)

    @pyqtSlot(result=str)
    def rerunAnalysis(self) -> str:
        """Analyse again with the switches as they are now saved.

        Not forced: when nothing but the switches changed, the store's stamp
        no longer matches and a full run happens; when the switches were put
        back the way the store was built, the stored answer is the right one
        and is loaded."""
        if self.worker is not None and self.worker.isRunning():
            return self._dumps({"started": False, "running": True})
        old = self.engine
        self._analysis_done = False
        self.fetcher = None
        result = self._start(force=False)
        if old is not None:
            try:
                old.close()
            except Exception:
                logger.debug("UBA: closing the previous engine failed", exc_info=True)
        return result

    def _start(self, force=False) -> str:
        if self.worker is not None and self.worker.isRunning():
            return self._dumps({"started": False, "running": True})
        try:
            self.engine = BehaviorEngine(self.artifacts_dir)
        except Exception as e:
            # the type only, no traceback: its text can quote a person's path
            # (round UBA-R3, revision 11, L-A); the window keeps the message
            logger.warning("UBA: engine init failed (%s)", type(e).__name__)
            self.analysisError.emit(str(e))
            return self._dumps({"started": False, "error": str(e)})

        self.worker = AnalysisWorker(self.engine, force=force)
        self.worker.progress.connect(
            lambda p, l: self.analysisProgress.emit(p, l))
        self.worker.finished_ok.connect(self._on_analysis_done)
        self.worker.failed.connect(lambda e: self.analysisError.emit(e))
        self.worker.start()
        return self._dumps({"started": True})

    def _on_analysis_done(self):
        self._analysis_done = True
        # The engine's DbPool now opens a connection per thread, so the fetcher
        # can share it: asking for one on the GUI thread gets a GUI-thread
        # connection. This used to be a second pool built here by hand, because
        # the pool was keyed on the database name alone and handing the fetcher
        # the engine's pool meant handing it the worker's connections. That
        # workaround covered evidence only - getSessions took the same route
        # and crashed. See DbPool's docstring.
        self.fetcher = EvidenceFetcher(self.engine.db_pool)
        # what the store held when it came in, so a kept summary is used only
        # while nothing has written to it (_summary_key)
        try:
            self._store_changes = self.engine.store.conn.total_changes
        except Exception:
            self._store_changes = None
        summary = {
            "total_events": self.engine.stats.get("total_events", 0),
            "elapsed_seconds": self.engine.stats.get("elapsed_seconds", 0),
            "users": self.engine.users(),
            "coverage_counts": self.engine.coverage_report.get("counts", {}),
            "loaded_from_store": self.engine.loaded_from_store,
            "built_at_utc": self.engine.built_at_utc,
            "host": self.engine.host,
        }
        self.analysisComplete.emit(self._dumps(summary))

    # ------------------------------------------------------------------ #
    def _ensure_ready(self):
        return self._analysis_done and self.engine is not None

    @pyqtSlot(result=str)
    @_store_slot
    def getUsers(self) -> str:
        if not self._ensure_ready():
            return self._dumps({"pending": True, "users": []})
        return self._dumps({"users": self.engine.users()})

    @pyqtSlot(result=str)
    @_store_slot
    def getApps(self) -> str:
        if not self._ensure_ready():
            return self._dumps({"pending": True, "apps": []})
        return self._dumps({"apps": self.engine.apps()})

    @pyqtSlot(result=str)
    def getRules(self) -> str:
        """Every rule with its status and event count — drives the rule picker."""
        if not self._ensure_ready():
            return self._dumps({"pending": True, "rules": []})
        return self._dumps({"rules": self.engine.rules_catalog()})

    @pyqtSlot(result=str)
    def getRuleSwitches(self) -> str:
        """Every rule with its on/off switch (the Rules view).

        Answers before the analysis has run too: switches are a setting, not
        a result. ``needs_rerun`` is true when the saved switches differ from
        the ones the analysis on screen was built with."""
        try:
            # Read from the files now, not from the engine: a rule saved in
            # the Behaviour Rule Creator since the analysis ran is listed too.
            rows = rule_switches.switch_rows()
        except Exception as e:
            logger.warning("UBA: rule switches unavailable (%s)", type(e).__name__)
            return self._dumps({"error": str(e), "rules": []})
        status, counts = {}, {}
        if self._ensure_ready():
            for entry in self.engine.rules_catalog():
                status[entry["rule_id"]] = entry["status"]
                counts[entry["rule_id"]] = entry["event_count"]
        for row in rows:
            row["status"] = status.get(row["rule_id"])
            row["event_count"] = counts.get(row["rule_id"])
        saved_off = {r["rule_id"] for r in rows if not r["enabled"]}
        ran_off = set(self.engine.disabled_rules) if self.engine is not None else saved_off
        rules_changed = False
        if self.engine is not None and self._analysis_done:
            try:
                rules_changed = self.engine.user_rules_changed()
            except Exception:
                logger.debug("UBA: user-rule change check failed", exc_info=True)
        return self._dumps({
            "rules": rows,
            "off_count": len(saved_off),
            "user_rule_count": sum(1 for r in rows if r.get("user_rule")),
            "analysis_done": self._analysis_done,
            "rules_changed": bool(rules_changed),
            "needs_rerun": bool(self._analysis_done and (saved_off != ran_off or rules_changed)),
        })

    @pyqtSlot(str, result=str)
    def openRuleCreator(self, request_json: str) -> str:
        """{"rule_id": id to edit (optional), "kind": "table"|"derived"} -> the
        window opens the Behaviour Rule Creator. Returns at once; the editor
        is modal in the window, and its outcome comes back as rulesChanged."""
        request = self._parse(request_json)
        self.open_rule_creator.emit(json.dumps({
            "rule_id": str(request.get("rule_id") or ""),
            "kind": str(request.get("kind") or "")}))
        return self._dumps({"opening": True})

    def current_store(self):
        """The analysis on screen (a derived rule's test reads it), or None."""
        return self.engine.store if self._ensure_ready() else None

    @pyqtSlot(str, result=str)
    def setRuleEnabled(self, request_json: str) -> str:
        """{"rule_id": id, "enabled": bool} -> the switch list after the change.

        Saved at once to the same setting Settings -> User Behavior edits.
        {"all_on": true} turns every rule back on."""
        request = self._parse(request_json)
        if request.get("all_on"):
            saved = rule_switches.set_disabled_rules([])
        else:
            rule_id = str(request.get("rule_id") or "")
            if not rule_id:
                return self._dumps({"error": "rule_id is required"})
            saved = rule_switches.set_rule_enabled(rule_id, bool(request.get("enabled")))
        out = json.loads(self.getRuleSwitches())
        out["saved"] = bool(saved)
        return self._dumps(out)

    @pyqtSlot(result=str)
    @_sessions_first
    @_store_slot
    def getSessions(self) -> str:
        """Sign-in sessions, accounts, machine uptime and the auditing note."""
        if not self._ensure_ready():
            return self._dumps({"pending": True, "sessions": []})
        try:
            return self._dumps(self.engine.sessions_report())
        finally:
            # sessions_report reads the registry/logs through the engine's
            # shared thread-local pool; when this runs on an async worker thread
            # those connections belong to that thread, so hand them back rather
            # than leaving them on the async thread pool.
            self._cleanup_worker_pool()

    @pyqtSlot(result=str)
    def getCoverage(self) -> str:
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        return self._dumps(self.engine.coverage_report)

    @pyqtSlot(str, result=str)
    @_store_slot
    def getSummary(self, filters_json: str) -> str:
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        filters = self._parse(filters_json)
        key = _summary_key(self, filters)
        if key is not None:
            with _SUMMARY_LOCK:
                kept = _SUMMARY_CACHE.get(key)
            if kept is not None:
                return kept
        out = self._dumps(self.engine.store.summary(filters))
        if key is not None:
            with _SUMMARY_LOCK:
                while len(_SUMMARY_CACHE) >= SUMMARY_CACHE_MAX:
                    _SUMMARY_CACHE.pop(next(iter(_SUMMARY_CACHE)))
                _SUMMARY_CACHE[key] = out
        return out

    # ---------------------------------------------------------------- #
    # The evidence views (uba/engine/drivers.py)
    @pyqtSlot(str, str, str)
    def callAsync(self, method, request_id, args_json):
        if method not in ASYNC_SLOTS:
            self.asyncResult.emit(request_id, json.dumps(
                {"__asyncError": "not callable off the GUI thread: %r" % method}))
            return
        super().callAsync(method, request_id, args_json)

    @pyqtSlot(str, result=str)
    def getEdition(self, _args_json: str = "") -> str:
        """Which edition this is (uba/edition.py): {"edition": "full" or
        "slim", "note": the slim edition's one line about Crow-Eye Sentinel,
        "lanes": the slim edition's two lanes or None}."""
        from uba import edition
        return self._dumps(edition.describe())

    def _cleanup_worker_pool(self):
        """Close this thread's engine-pool connections, but only when we are NOT
        on the GUI thread (an async worker) - the GUI thread's connections are
        reused by other reads and must be left in place."""
        try:
            from PyQt5.QtCore import QThread
            from PyQt5.QtWidgets import QApplication
            app = QApplication.instance()
            if app is not None and QThread.currentThread() is not app.thread():
                self.engine.db_pool.cleanup_thread_connections()
        except Exception:
            logger.debug("UBA: worker pool cleanup skipped", exc_info=True)

    def _on_own_pool(self, fn):
        """fn(pool) on a DbPool of this thread's own, closed after: the slot
        runs on a worker thread, and SQLite connections are thread-bound."""
        from uba.utils.db_access import DbPool
        pool = DbPool(self.artifacts_dir)
        try:
            return fn(pool)
        finally:
            try:
                pool.cleanup_thread_connections()
                pool.close()
            except Exception:
                logger.debug("UBA: Who drove it pool cleanup skipped", exc_info=True)

    @pyqtSlot(str, result=str)
    def getInputLayer(self, request_json: str) -> str:
        """One day of SRUM's App Timeline per program ({"day"}, and the
        chosen zone's day as UTC {"start", "end"} when the window reads times
        in another zone; "person", a SID or an account name, for one account's
        rows, as the Workday reads them: round D152-UBATIME3, M1)."""
        from uba.engine import drivers
        req = self._parse(request_json)
        day = str(req.get("day") or "")[:10]
        start, end = str(req.get("start") or ""), str(req.get("end") or "")
        person = str(req.get("person") or "")
        account = None
        if person.strip() and getattr(self, "engine", None) is not None:
            # the person as the Workday resolves them (re-review N1, L1, L2)
            from uba.engine import workday_input
            name, sids = workday_input.resolve_person(workday_input.profile_users(self.engine), person)
            account = {"name": name, "sids": sids}
        return self._dumps(self._on_own_pool(
            lambda pool: drivers.input_layer(pool, day, start, end, person, account=account)))

    @pyqtSlot(str, result=str)
    def getAgentSessions(self, request_json: str) -> str:
        """AI agent sessions overlapping {"start", "end"}, with their marks."""
        from uba.engine import drivers
        req = self._parse(request_json)
        start, end = str(req.get("start") or ""), str(req.get("end") or "")
        if not start or not end:
            return self._dumps({"available": False, "sessions": [], "reason": "No time range was chosen."})
        return self._dumps(self._on_own_pool(lambda pool: drivers.agent_sessions(pool, start, end)))

    @pyqtSlot(str, result=str)
    def getRowEvidence(self, request_json: str) -> str:
        """Rows of one source table by rowid ({"db", "table", "rowids", "title"}),
        in the shape getEvidence answers - for a mark or a program row."""
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        req = self._parse(request_json)
        db, table = str(req.get("db") or ""), str(req.get("table") or "")
        if (db, table) not in ROW_TABLES:
            return self._dumps({"error": "rows of %s/%s are not opened here" % (db, table)})
        rowids = [int(r) for r in (req.get("rowids") or []) if str(r).lstrip("-").isdigit()][:500]
        ref = {"db": db, "table": table, "rowids": rowids, "count": len(rowids), "role": "primary"}
        # On its own thread-local pool (cleaned up after) so this slot is safe to
        # run off the GUI thread: SQLite connections are thread-bound.
        from uba.engine.evidence import EvidenceFetcher
        result = self._on_own_pool(lambda pool: EvidenceFetcher(pool).fetch(
            [ref], offset=int(req.get("offset", 0) or 0),
            page_size=int(req.get("page_size", 50) or 50)))
        result["event"] = {"description": str(req.get("title") or ""), "activity": "", "severity": "routine",
                           "confidence": "", "actor_type": "", "actor_name": "", "event_id": ""}
        result["details"] = {}
        return self._dumps(result)

    @pyqtSlot(str, result=str)
    @_store_slot
    def getBehaviorEvents(self, query_json: str) -> str:
        if not self._ensure_ready():
            return self._dumps({"pending": True, "events": []})
        query = self._parse(query_json)
        cursor = query.pop("cursor", None)
        page_size = int(query.pop("page_size", 200) or 200)
        page_size = max(1, min(page_size, 500))
        grouped = bool(query.pop("grouped", False))
        # the view's zone, never a filter: the page's IANA zone name reaches
        # the named zone (round UBA-R4, revision 6, ruling 4)
        view = {k: query.pop(k) for k in ("zone", "offset_minutes", "tz_name", "timezone") if k in query}
        # the view's chosen clock for the sentences' times, never a filter
        # (round UBA-R4, revision 17, H)
        clock = str(query.pop("clock", "") or "24")
        page = self.engine.store.query_events(
            filters=query, cursor=cursor, page_size=page_size)
        if grouped and page.get("events"):
            # Alike activity in a run folds into one line that keeps its members
            # (story_digest.group_repeats); the page's cursor is unchanged.
            from uba.engine import story_digest
            by_id = {e.get("event_id"): e for e in page["events"]}
            # the case's rules label a row that stores only a path (round
            # UBA-R2, revision 8, LOW-2), read on this thread's own pool
            rules = self._on_own_pool(lambda pool: self.engine.reading_rules(pool))
            # the sentences' hours and days in the view's chosen zone, as the
            # cards' clocks (round UBA-R4, R4-9)
            zone = self._view_zone(view)
            items = story_digest.group_repeats(page["events"], rules=rules, zone=zone, clock=clock)
            for item in items:
                if item.get("kind") == "group":
                    # each member's own sentence in the view's zone too: the
                    # folded card lists them (round D152-UBA6A review, #4)
                    item["members"] = story_digest.in_zone(
                        [by_id[i] for i in item["event_ids"] if i in by_id], zone, clock)
            page["events"] = items
        elif page.get("events"):
            # the rows the story does not fold (the rows without a time among
            # them) say their times in the view's zone too (round D152-UBA6A, #2)
            from uba.engine import story_digest
            page["events"] = story_digest.in_zone(page["events"], self._view_zone(view), clock)
        return self._dumps(page)

    def _text_zone(self, request=None):
        """(zone, clock) a sentence's times are said in: the view's chosen
        zone (_view_zone) and the request's clock, else the saved time
        preference's (round D152-UBA6A, #2)."""
        request = request if isinstance(request, dict) else {}
        clock = str(request.get("clock") or "")
        if clock not in ("12", "24"):
            try:
                clock = str(json.loads(self.getTimePref()).get("clock") or "24")
            except Exception:
                clock = "24"
        return self._view_zone(request), clock

    @pyqtSlot(str, result=str)
    def getDaySummary(self, request_json: str) -> str:
        """The opening card of one day of the Activity Story (story_digest).
        Time in front's figures for the card are read first, outside the
        store's lock: they read the App Timeline, not the store (round
        D152-UBATIME)."""
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        request = self._parse(request_json)
        day = str(request.get("day") or "")[:10]
        if len(day) != 10:
            return self._dumps({"lines": []})
        # the day and its hours in the view's chosen zone (round UBA-R4,
        # R4-9): the zone's day can reach into the UTC days either side
        zone = self._view_zone(request)
        person = request.get("person") or None
        # a person named by name whose rows that day carry one account's SID
        # is read by that SID (round D152-UBATIME2)
        who = self._person_sid(day, zone, person) if person else None
        _prepare_sessions(self)
        return self._day_summary(day, zone, person, self._front_layer(day, zone, who or person))

    @_store_slot
    def _person_sid(self, day, zone, person):
        """The one actor_sid of the day's rows the person's name matches, or
        None (a SID given, no row, or more than one account of that name)."""
        if not self._ensure_ready() or str(person).upper().startswith("S-1-"):
            return None
        from uba.engine import story_digest
        rows = self._day_rows(day, zone)
        sids = {str(r.get("actor_sid") or "") for r in rows
                if story_digest._day(r.get("ts_start"), zone) == day and r.get("actor_name") == person}
        sids.discard("")
        return sids.pop() if len(sids) == 1 else None

    def _day_rows(self, day, zone):
        """The store's rows of a day, with the UTC days either side for a zone's day."""
        rows = self.engine.store.events_for_day(day)
        if zone is not None:
            from datetime import datetime, timedelta
            try:
                at = datetime.strptime(day, "%Y-%m-%d")
                before = (at - timedelta(days=1)).strftime("%Y-%m-%d")
                after = (at + timedelta(days=1)).strftime("%Y-%m-%d")
                rows = self.engine.store.events_for_day(before) + rows + self.engine.store.events_for_day(after)
            except ValueError:
                pass
        return rows

    @_store_slot
    def _day_summary(self, day, zone, person, front_layer) -> str:
        """getDaySummary's reads of the event store, under the store's lock."""
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        from uba.engine import story_digest
        rows = self._day_rows(day, zone)
        # the Sign-ins view's own sessions: the card's sign-in line tells
        # the same sittings (round D152-UBAFACTS, #4)
        try:
            sessions = self.engine.sessions.to_list() if self.engine.sessions is not None else None
        except Exception:
            logger.debug("UBA: day card sessions not read", exc_info=True)
            sessions = None
        return self._dumps(story_digest.day_summary(rows, day, person, zone=zone, front_layer=front_layer,
                                                    sessions=sessions))

    def _front_layer(self, day, zone, person):
        """Time in front's programs for the day in the view's zone, and for
        one person's account when the card is limited to them (the "In front"
        line of the day's card says the same minutes, round D152-UBATIME), or
        None when the case has no App Timeline. Kept per day, zone, person and
        the SRUM database's size and time, so a card opened again reads it
        once."""
        try:
            from uba.engine import drivers
            start = end = ""
            if zone is not None:
                lo, hi = zone.day_bounds(day)
                start, end = lo.strftime("%Y-%m-%d %H:%M:%S"), hi.strftime("%Y-%m-%d %H:%M:%S")
            path = self._on_own_pool(lambda pool: pool.path("srum")) or ""
            from uba.engine.workday_input import current_overrides
            # the database and its -wal file when there is one (a write may
            # sit in the WAL with the main file unchanged), and the work-kind
            # overrides that decide which app is in a call
            key = (day, start, end, str(person or ""), path, _file_sig(path),
                   _file_sig(path + "-wal") if path else None,
                   json.dumps(current_overrides(), sort_keys=True, default=str))
            with _FRONT_LOCK:
                cache = self.__dict__.setdefault("_front_cache", {})
                if key in cache:
                    return cache[key]
            layer = self._on_own_pool(lambda pool: drivers.input_layer(pool, day, start, end,
                                                                       person=str(person or "")))
            programs = layer.get("programs") if layer.get("available") else None
            with _FRONT_LOCK:
                while len(cache) >= FRONT_CACHE_MAX:
                    cache.pop(next(iter(cache), None), None)
                cache[key] = programs
            return programs
        except Exception:
            logger.debug("UBA: the day card's Time in front figures skipped", exc_info=True)
            return None

    def _view_zone(self, request):
        """The view's chosen zone as a workday.Zone, or None for UTC (round
        UBA-R4, R4-9): the request's "zone" ("utc", "machine" with the case's
        own time zone, "mine" with its "offset_minutes"), else the saved time
        preference, whose default is machine time (round D152-UBATIME3)."""
        request = request if isinstance(request, dict) else {}
        kind = request.get("zone")
        if kind not in ("utc", "machine", "mine"):
            try:
                kind = json.loads(self.getTimePref()).get("zone")
            except Exception:
                kind = "utc"
        if kind not in ("machine", "mine"):
            return None
        from uba.engine import workday
        if kind == "mine":
            # each date's own offset (round UBA-R4, revision 5, ruling 13):
            # the IANA zone the page names (Intl...timeZone), else this
            # computer's own zone; never one fixed offset for every date
            from uba.engine.named_zone import NamedZone
            return NamedZone(request.get("tz_name") or request.get("timezone") or None)
        try:
            from uba.engine import case_time_zone
            case_zone = self._on_own_pool(case_time_zone.case_time_zone)
        except Exception:
            return None
        if not isinstance(case_zone, dict) or not case_zone.get("known"):
            return None
        return workday.Zone(dict(case_zone, kind="machine"))

    @pyqtSlot(str, result=str)
    @_store_slot
    def getWorkday(self, request_json: str) -> str:
        """The Workday of one account and one day (uba/engine/workday.py):
        {"day": a day of the zone, "person": SID or name (optional), "zone":
        "machine" (the default) | "utc" | "mine", "offset_minutes" (for mine),
        "clock": "12" (the default) | "24"}. The machine's zone and its
        daylight-saving rule come from the case's registry (getCaseTimeZone)."""
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        request = self._parse(request_json)
        if len(str(request.get("day") or "")[:10]) != 10:
            return self._dumps({"error": "a day is required", "lines": []})
        from uba.engine import case_time_zone, workday, workday_input

        def build(pool):
            case_zone = case_time_zone.case_time_zone(pool)
            inp = workday_input.build_day_input(self.engine, pool, self.artifacts_dir, request, case_zone)
            out = workday.build_workday(inp, workday.load_work_kinds(workday_input.read_overrides()))
            # whose day it is: the account asked for, or the busiest one the
            # Workday chose by itself (round D152-UBATIME3, M1)
            out["account_sid"] = inp.get("account_sid") or ""
            out["account_count"] = inp.get("account_count") or 0
            out["account_picked"] = not str(request.get("person") or "").strip()
            from uba import edition
            # the slim edition (uba/edition.py) says whose records plainly
            out["generated_by"] = ("Generated by Crow-Eye from the machine's records" if edition.is_slim()
                                   else "Generated by Crow-Eye from the computer's own records")
            # what its times measure, shown beside them (revision 7, R7-10)
            out["measure"] = workday.MEASURE_WORDS
            return out
        # the sessions it reads, rebuilt first when stored before round
        # D152-UBAFACTS (the rebuild reads the engine's pool, handed back)
        _prepare_sessions(self)
        return self._dumps(self._on_own_pool(build))

    @pyqtSlot(str, result=str)
    def copyWorkdayText(self, request_json: str) -> str:
        """Put the Workday's plain text on the clipboard ({"text"}). Runs on
        the GUI thread (callBridge), where the clipboard lives."""
        text = str(self._parse(request_json).get("text") or "")
        try:
            from PyQt5.QtWidgets import QApplication
            QApplication.clipboard().setText(text)
            return self._dumps({"copied": bool(text)})
        except Exception as e:
            logger.warning("UBA: the Workday text was not copied (%s)", type(e).__name__)
            return self._dumps({"copied": False})

    @pyqtSlot(str, result=str)
    def printWorkday(self, request_json: str) -> str:
        """Ask the window to save the Workday's one-page view as a PDF or to
        print it ({"html", "mode": "pdf"|"print", "name"}). Returns at once."""
        req = self._parse(request_json)
        if not str(req.get("html") or "").strip():
            return self._dumps({"opening": False, "error": "nothing to print"})
        self.print_workday.emit(json.dumps({"html": str(req.get("html")),
                                            "mode": "print" if req.get("mode") == "print" else "pdf",
                                            "name": str(req.get("name") or "Workday")}))
        return self._dumps({"opening": True})

    @pyqtSlot(result=str)
    def getWorkKinds(self) -> str:
        """The work kinds: the shipped list, the administrator's overrides
        (setting uba_work_kinds) and the merged list the Workday uses."""
        from uba.engine import workday, workday_input
        overrides = workday_input.read_overrides()
        return self._dumps({"shipped": workday.load_work_kinds(), "overrides": overrides,
                            "merged": workday.load_work_kinds(overrides)})

    @pyqtSlot(str, result=str)
    def setWorkKinds(self, request_json: str) -> str:
        """Save {"overrides": {"apps": [{"name", "kind", "programs"}]}};
        answers {"saved", "problems", "overrides", "merged"}."""
        from uba.engine import workday, workday_input
        req = self._parse(request_json)
        out = workday_input.save_overrides(req.get("overrides") or {})
        out["merged"] = workday.load_work_kinds(out["overrides"])
        return self._dumps(out)

    @pyqtSlot(str, result=str)
    @_store_slot
    def getDayEvents(self, request_json: str) -> str:
        """One day of the Activity Story for Replay the day, oldest first.

        {"day": "YYYY-MM-DD", "start": UTC, "end": UTC, "filters": {...}}.
        The day is the window's chosen zone's midnight to midnight, so the page
        sends its UTC bounds (start inclusive, end exclusive); without them it
        is the UTC day. The story's filters apply exactly as they do to the
        story (event_store._build_where), so the replay draws what the story
        lists. Answers {"day", "start", "end", "events", "total", "cut",
        "ceiling", and per class (DAY_CLASSES) "<class>_total" and
        "<class>_sent", "step" (the routine ones' thinning)}: at most
        DAY_EVENTS_CEILING activities (day_plan), with how many there were."""
        if not self._ensure_ready():
            return self._dumps({"pending": True, "events": []})
        request = self._parse(request_json)
        day = str(request.get("day") or "")[:10]
        start = _store_time(request.get("start")) or (day + " 00:00:00" if len(day) == 10 else "")
        end = _store_time(request.get("end"))
        if not end and len(day) == 10:
            from datetime import datetime, timedelta
            try:
                end = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
            except ValueError:
                end = ""
        if not start or not end or end <= start:
            return self._dumps({"day": day, "start": start, "end": end, "events": [], "total": 0,
                                "cut": False, "error": "a day, or its start and end, is required"})
        filters = request.get("filters")
        filters = filters if isinstance(filters, dict) else {}
        store = self.engine.store
        where, params = store._build_where(filters)
        # every event that overlaps the day, not only one starting in it: a
        # run across midnight is in both days (round UBA-R4, revision 8, ruling 1)
        from uba.engine.event_store import overlap_where
        # looking back as far as the longest stored event reaches (revision 8c)
        lookback = store.lookback_s() if hasattr(store, "lookback_s") else None
        day_sql, day_params = overlap_where(start, end, lookback)
        where.append(day_sql)
        params.extend(day_params)
        where_sql = " AND ".join(where)
        total = store.conn.execute(
            "SELECT COUNT(*) FROM events WHERE {}".format(where_sql), params).fetchone()[0]
        # each event's driver as Python reads it (event_store.DRIVER_SQL),
        # which Replay reads whenever present (round UBA-R4, revision 6,
        # ruling 6)
        from uba.engine.event_store import stored_lane, DRIVER_SQL
        # The whole day, never its first hours (round D152-UBAFACTS, #7, and
        # its review, 4): at most DAY_EVENTS_CEILING rows, filled class by
        # class (DAY_CLASSES): every suspicious and critical one, then the
        # notable ones, then the input windows, then the routine ones (to
        # about DAY_EVENTS_MAX in all), the input windows keeping
        # DAY_INPUT_RESERVE places. A class that does not fit is spread
        # evenly over the day's hours (day_plan) and within each hour.
        hour_sql = "substr(CASE WHEN ts_start < ? THEN ? ELSE ts_start END, 1, 13)"
        per = {name: {} for name in DAY_CLASSES}
        for cls, hour, n in store.conn.execute(
                "SELECT {} AS c, {} AS b, COUNT(*) FROM events WHERE {} GROUP BY c, b".format(
                    DAY_CLASS_SQL, hour_sql, where_sql), [start, start] + params):
            per[DAY_CLASSES[int(cls)]][hour] = int(n or 0)
        plan = day_plan(per)
        # the details too, read only for the times a sentence names (round
        # D152-UBA6A, #2), never sent
        cur = store.conn.execute(
            "SELECT {}, details_json, {} AS driver, {} AS class_, {} AS hour_ FROM events WHERE {} "
            "ORDER BY ts_start, event_id".format(", ".join(DAY_EVENT_FIELDS), DRIVER_SQL, DAY_CLASS_SQL,
                                                 hour_sql, where_sql), [start, start] + params)
        # each event's lane as Python reads it (the lane SQL's stored_lane),
        # which Replay draws as it is (round UBA-R4, revision 5, ruling 2)
        events, seen = [], {}
        sent = {name: 0 for name in DAY_CLASSES}
        for r in cur:
            name, hour = DAY_CLASSES[int(r["class_"])], r["hour_"]
            i = seen.get((name, hour), 0)
            seen[(name, hour)] = i + 1
            if not keep_evenly(i, per[name].get(hour, 0), plan[name].get(hour, 0)):
                continue
            sent[name] += 1
            e = dict(r)
            e.pop("class_")
            e.pop("hour_")
            e["user_rule"] = bool(e.get("user_rule"))
            e["lane"] = stored_lane(e)
            events.append(e)
        # each sentence's times in the view's zone (round D152-UBA6A, #2)
        from uba.engine import story_digest
        zone, clock = self._text_zone(request)
        events = story_digest.in_zone(events, zone, clock)
        for e in events:
            e.pop("details_json", None)
        totals = {name: sum(per[name].values()) for name in DAY_CLASSES}
        return self._dumps({"day": day, "start": start, "end": end, "events": events,
                            "total": total, "cut": total > len(events), "ceiling": DAY_EVENTS_CEILING,
                            "flagged_total": totals["flagged"], "flagged_sent": sent["flagged"],
                            "notable_total": totals["notable"], "notable_sent": sent["notable"],
                            "input_total": totals["input"], "input_sent": sent["input"],
                            "routine_total": totals["routine"], "routine_sent": sent["routine"],
                            "step": -(-totals["routine"] // sent["routine"]) if sent["routine"] else 1})

    @pyqtSlot(result=str)
    def getCaseTimeZone(self) -> str:
        """The evidence machine's time zone (uba/engine/case_time_zone.py):
        {"known": true, "name", "offset_minutes", "dst", ...}, or {"known":
        false, "reason"} - the window then shows UTC and says why."""
        from uba.engine import case_time_zone
        return self._dumps(self._on_own_pool(case_time_zone.case_time_zone))

    @pyqtSlot(result=str)
    def getTimePref(self) -> str:
        """The saved time preference (normalise_time_pref's shape); with
        none saved under this round's key, machine time on the clock an older
        version saved (round D152-UBATIME3)."""
        try:
            from config.case_history_manager import read_global_setting
            raw = read_global_setting(TIME_PREF_KEY, None)
            if not isinstance(raw, dict):
                old = read_global_setting(OLD_TIME_PREF_KEY, None)
                raw = dict(TIME_PREF_DEFAULT, clock=old.get("clock")) if isinstance(old, dict) \
                    else TIME_PREF_DEFAULT
        except Exception:                   # pragma: no cover - headless host
            raw = TIME_PREF_DEFAULT
        return self._dumps(normalise_time_pref(raw))

    @pyqtSlot(str, result=str)
    def setTimePref(self, request_json: str) -> str:
        """Save {"zone", "clock"}; answers what was saved and whether it was."""
        pref = normalise_time_pref(self._parse(request_json))
        try:
            from config.case_history_manager import write_global_setting
            saved = bool(write_global_setting(TIME_PREF_KEY, pref))
        except Exception as e:
            logger.warning("UBA: the time preference cannot be saved here (%s)", type(e).__name__)
            saved = False
        return self._dumps({**pref, "saved": saved})

    @pyqtSlot(str, result=str)
    @_store_slot
    def getEvidence(self, request_json: str) -> str:
        if not self._ensure_ready():
            return self._dumps({"pending": True})
        request = self._parse(request_json)
        event = self.engine.store.get_event(request.get("event_id", ""))
        if not event:
            return self._dumps({"error": "event not found"})
        # Own thread-local pool (cleaned up after) so this is safe off the GUI
        # thread; the store read above is already guarded by @_store_slot.
        from uba.engine.evidence import EvidenceFetcher
        result = self._on_own_pool(lambda pool: EvidenceFetcher(pool).fetch(
            event["evidence"], offset=int(request.get("offset", 0) or 0),
            page_size=int(request.get("page_size", 50) or 50)))
        result["event"] = {k: event[k] for k in (
            "event_id", "description", "actor_type", "actor_name",
            "actor_basis", "severity", "confidence", "activity",
            "behavior_class", "ts_start", "session_context", "caveat",
            "session_user", "user_rule")}
        # its sentence's times in the view's zone (round D152-UBA6A, #2)
        from uba.engine import story_digest
        zone, clock = self._text_zone(request)
        result["event"]["description"] = story_digest.in_zone([event], zone, clock)[0].get("description")
        result["details"] = event.get("details", {})
        return self._dumps(result)

    @pyqtSlot(str)
    def openEvidenceDetail(self, row_json: str):
        """Ask the dialog to open the native RowDetailDialog for one record."""
        self.show_evidence_detail.emit(row_json)

    @pyqtSlot(str)
    def log(self, message: str):
        # DEBUG only: the page's console text can carry evidence paths or
        # names, and the app logs at INFO (round UBA-R3, revision 12)
        logger.debug("[UBA React] %s", message)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse(text: str) -> dict:
        if not text:
            return {}
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}

    def cleanup(self):
        if self.worker is not None and self.worker.isRunning():
            self.worker.wait(3000)
        if self.engine is not None:
            # Closes this thread's connections and drops any the worker left;
            # DbPool.close() will not try to close another thread's.
            self.engine.close()
