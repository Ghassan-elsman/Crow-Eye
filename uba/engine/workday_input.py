"""The desktop's day_input for the Workday (uba/engine/workday.py), from a case.

workday.py is pure and is copied into Crow-Eye Sentinel's server, so whatever
it needs from the case is gathered here: the day's stored events, the sign-in
sessions, the SRUM input windows, the machine's time zone, the Behaviour
Results' correlation matches and the administrator's work kinds. Crow-Eye
Sentinel's server builds the same input from its own tables.

Every database is read read-only, on the pool handed in (the bridge's own pool
on a worker thread: SQLite connections are thread-bound).
"""

import json
import logging
import math
import os
import sqlite3
from datetime import datetime, timedelta

from uba.engine import workday
from uba.engine.models import is_user_type

logger = logging.getLogger(__name__)

TS = "%Y-%m-%d %H:%M:%S"
EVENTS_MAX = 50000
CORRELATION_DB = "correlation_results.db"


def read_overrides() -> dict:
    """The administrator's work-kind overrides (global setting uba_work_kinds)."""
    try:
        from config.case_history_manager import read_global_setting
        raw = read_global_setting(workday.SETTING_KEY, {})
    except Exception:                       # pragma: no cover - headless host
        raw = {}
    return raw if isinstance(raw, dict) and not workday.validate_overrides(raw) else {}


# read_overrides' answer kept for the hot paths (each hourly record's label,
# Time in front's calls): [settings file signature, overrides, last check]
_KEPT = [None, None, 0.0]
CHECK_SECONDS = 1.0               # the settings file is looked at no more often


def _settings_sig():
    try:
        from config.case_history_manager import default_config_dir
        st = os.stat(os.path.join(default_config_dir(), "global_config.json"))
        return (st.st_size, st.st_mtime_ns)
    except Exception:                       # pragma: no cover - headless host
        return None


def current_overrides() -> dict:
    """The administrator's work-kind overrides, read again whenever the
    settings file changes (or save_overrides saves): an app added to
    Messaging is the same in the Workday, Time in front, the labels and the
    day card (round D152-UBATIME2)."""
    import time
    now = time.monotonic()
    if _KEPT[1] is not None and now - _KEPT[2] < CHECK_SECONDS:
        return _KEPT[1]
    sig = _settings_sig()
    if _KEPT[1] is None or sig != _KEPT[0]:
        _KEPT[0], _KEPT[1] = sig, read_overrides()
    _KEPT[2] = now
    return _KEPT[1]


def save_overrides(overrides: dict) -> dict:
    """Validate and save; {"saved", "problems", "overrides"}."""
    problems = workday.validate_overrides(overrides)
    if problems:
        return {"saved": False, "problems": problems, "overrides": read_overrides()}
    clean = {"apps": [{"name": str(a.get("name") or "").strip(), "kind": a.get("kind"),
                       "programs": [str(p).strip() for p in a.get("programs") or [] if str(p or "").strip()]}
                      for a in (overrides or {}).get("apps") or []]}
    try:
        from config.case_history_manager import write_global_setting
        saved = bool(write_global_setting(workday.SETTING_KEY, clean))
    except Exception as e:                  # pragma: no cover - headless host
        logger.warning("UBA: the work kinds cannot be saved here (%s)", type(e).__name__)
        saved = False
    if saved:
        _KEPT[1] = None                     # read again at the next use
        logger.info("UBA: work-kind overrides saved (%d apps)", len(clean["apps"]))
    return {"saved": saved, "problems": [], "overrides": clean if saved else read_overrides()}


MAX_OFFSET_MINUTES = 1080           # UTC-18:00 to UTC+18:00, the widest zone offsets


def _offset(value):
    """A zone offset in minutes, or None for one that is not: not a number,
    not finite, or past +-18 hours."""
    try:
        m = float(value)
    except (TypeError, ValueError):
        return None
    return m if math.isfinite(m) and abs(m) <= MAX_OFFSET_MINUTES else None


def _mine_zone(request: dict):
    """The reader's own zone: the page's offset at the day's midnight and each
    change of it within the day (a daylight-saving day), as Time in front's
    day reads it (round D152-UBATIME3, L3). None when any of it is not a real
    offset or time, so the caller reads the machine's zone instead."""
    off = _offset(request.get("offset_minutes"))
    changes = request.get("offset_changes") or []
    if off is None or not isinstance(changes, list) or len(changes) > 4:
        return None
    good = []
    for c in changes:
        m = _offset(c.get("minutes")) if isinstance(c, dict) else None
        try:
            at = datetime.strptime(str(c.get("at"))[:19], TS) if m is not None else None
        except (TypeError, ValueError):
            at = None
        if at is None:
            return None
        good.append({"at": at.strftime(TS), "minutes": m})
    out = {"kind": "mine", "known": True, "offset_minutes": off}
    if good:
        out["changes"] = good
    return out


def zone_of(request: dict, case_zone: dict) -> dict:
    """The zone the Workday is read in. Its default is the machine's (the
    Workday's own default, whatever the story's setting); 'utc', or 'mine' with
    the page's offset at that day, when the reader switches."""
    kind = str(request.get("zone") or "machine")
    if kind == "utc":
        return {"kind": "utc", "known": True, "offset_minutes": 0}
    if kind == "mine":
        out = _mine_zone(request)
        if out is not None:
            return out
    # the machine's zone: the default, and the reader's own when the page sent
    # an offset that is not one (round D152-UBATIME3, re-review L3)
    z = case_zone if isinstance(case_zone, dict) else {}
    if not z.get("known"):
        return {"kind": "machine", "known": False}
    return {"kind": "machine", "known": True, "offset_minutes": z.get("offset_minutes"),
            "name": z.get("name") or "", "dst": z.get("dst"), "years": z.get("years")}


def profile_users(engine) -> dict:
    """{SID: profile name} of the case's accounts, from memory (the
    resolver's known users; engine.users() where there is none)."""
    try:
        resolver = getattr(engine, "resolver", None)
        if resolver is not None:
            return {str(s): str(n or "") for s, n in resolver.known_users.items()}
        return {str(u["sid"]): str(u.get("username") or "") for u in engine.users()}
    except Exception:
        logger.debug("UBA: Workday users not read", exc_info=True)
        return {}


def resolve_person(users: dict, person) -> tuple:
    """(name, sids) of the person asked for, the one way the Workday and Time
    in front both read it (round D152-UBATIME3, re-review N1 and L1). A SID,
    in any case, is that SID: its profile's name and SID when it has a
    profile, else the SID as asked with no name (a deleted profile, or a SID
    only the events name); never every account. A name is every profile of
    that name (with or without its domain): one SID, several (two profiles
    of one name, read together and said as "N accounts named ..."), or none
    (then the rows are matched by the name)."""
    p = str(person or "").strip()
    if not p:
        return "", []
    if _is_sid(p):
        hit = next(((s, n) for s, n in (users or {}).items() if str(s).strip().lower() == p.lower()), None)
        return (hit[1], [hit[0]]) if hit else ("", [p])
    want = account_name(p)
    return p, sorted(s for s, n in (users or {}).items() if want and account_name(n) == want)


def _events_name(engine, sids) -> str:
    """The name the events give a SID with no profile (the most used)."""
    want = sorted(_sids(sids))
    if not want:
        return ""
    try:
        row = engine.store.conn.execute(
            "SELECT actor_name, COUNT(*) AS n FROM events WHERE lower(actor_sid) IN (%s) AND actor_name != '' "
            "GROUP BY actor_name ORDER BY n DESC LIMIT 1" % ",".join("?" for _ in want), want).fetchone()
    except Exception:
        logger.debug("UBA: Workday account name not read from events", exc_info=True)
        return ""
    return str(row[0]) if row and row[0] else ""


def _account(engine, person: str, lo: str, hi: str):
    """(name, sid) of the account the Workday is about: the one asked for, else
    the person with the most activities that day. A SID asked for is always
    that SID, in any case and with no profile too (resolve_person)."""
    if person:
        name, sids = resolve_person(profile_users(engine), person)
        if sids and not name and _is_sid(person):
            name = _events_name(engine, sids)
        return name, (sids[0] if sids else "")
    # actor_type is read by is_user_type in Python, not by SQL's trim(),
    # which trims spaces only: a tab, a newline or an NBSP around 'user' is
    # the same User (round UBA-R2, revision 12, ruling 4)
    counts = {}
    for name, sid, atype, n in engine.store.conn.execute(
            "SELECT actor_name, actor_sid, actor_type, COUNT(*) AS n FROM events "
            "WHERE actor_name != '' AND ts_start >= ? AND ts_start < ? "
            "GROUP BY actor_name, actor_sid, actor_type", (lo, hi)):
        if is_user_type(atype):
            key = (name, sid or "")
            counts[key] = counts.get(key, 0) + int(n or 0)
    if counts:
        # the most events, as the SQL's ORDER BY n DESC LIMIT 1 chose
        return max(counts.items(), key=lambda kv: kv[1])[0]
    return "", ""


def _events(engine, lo: str, hi: str, name: str, sid: str):
    rows = engine.store.conn.execute(
        "SELECT * FROM events WHERE ts_start >= ? AND ts_start < ? ORDER BY ts_start, event_id LIMIT ?",
        (lo, hi, EVENTS_MAX)).fetchall()
    # the rows without a time (auto-starts, installs): the Workday counts them
    # apart, "Without a time: N", never in a lane of the day (round UBA-R4,
    # revision 25, H4)
    rows += engine.store.conn.execute(
        "SELECT * FROM events WHERE ts_start IS NULL ORDER BY event_id LIMIT ?", (EVENTS_MAX,)).fetchall()
    out = []
    want = _sids(sid)
    for r in rows:
        d = dict(r)
        # the account's by its SID (any case, one or several) or its name; a
        # SID with no name still keeps only its own (round D152-UBATIME3)
        if (name or want) and is_user_type(d.get("actor_type")):
            mine = (str(d.get("actor_sid") or "").strip().lower() in want) \
                or (bool(name) and str(d.get("actor_name") or "").lower() == name.lower())
            if not mine:
                continue
        try:
            d["details"] = json.loads(d.pop("details_json") or "{}")
        except (TypeError, ValueError):
            d["details"] = {}
        d.pop("evidence_json", None)
        out.append(d)
    return out


def session_is_mine(s: dict, name: str, sids=()) -> bool:
    """Whether a sign-in session (or its locks) is the account's (round
    D152-UBATIME3, final review): by its SID where the session carries one
    and the account's SIDs are known; else by its user name, with or without
    its domain (account_name, as both views match rows). With no account
    asked, every session; with SIDs but no name, a session with no SID is
    nobody's, never every account's."""
    want_sids, want = _sids(sids), account_name(name)
    if not want_sids and not want:
        return True
    ss = str(s.get("sid") or "").strip().lower()
    if want_sids and ss:
        return ss in want_sids
    return bool(want) and account_name(s.get("username")) == want


def _sessions(engine, name: str, sids=()):
    try:
        listed = engine.sessions.to_list() if engine.sessions is not None else []
    except Exception:
        logger.debug("UBA: Workday sessions not read", exc_info=True)
        listed = []
    out = []
    for s in listed:
        if not session_is_mine(s, name, sids):
            continue
        failed = 0
        try:
            failed = engine._failed_logons_before(s.get("username"), s.get("start_ts"), 600)
        except Exception:
            pass
        pauses = []
        for p in s.get("pauses") or []:
            n = 0
            try:
                n = engine._failed_logons_before(s.get("username"), p.get("end"), 600)
            except Exception:
                pass
            pauses.append(dict(p, failed=n))
        out.append({"account": s.get("username") or "", "start": s.get("start_ts"), "end": s.get("end_ts"),
                    "end_basis": s.get("end_basis"), "is_open": bool(s.get("is_open")),
                    "failed_before": failed, "logon_type": str(s.get("logon_type") or ""),
                    "pauses": pauses,
                    # the re-authentications inside the sitting (round D152-UBAFACTS, #3)
                    "reauths": [{"ts": r.get("ts")} for r in s.get("reauths") or [] if r.get("ts")],
                    # what proves an open sitting was over: a start-up, a
                    # shutdown or the account's next sign-in
                    "bound": s.get("context_end_ts")})
    return out


def _power(engine, lo_dt, hi_dt):
    """The machine's start and stop rows (the boot_shutdown rule's) from a
    day before the day to a day after it: the Workday cuts a sitting at a
    restart, shutdown or crash and names them (round D152-UBAFACTS, #2)."""
    try:
        rows = engine.store.conn.execute(
            "SELECT event_id, ts_start, activity, details_json FROM events "
            "WHERE activity = 'boot_shutdown' AND ts_start >= ? AND ts_start < ? ORDER BY ts_start LIMIT ?",
            ((lo_dt - timedelta(days=1)).strftime(TS), (hi_dt + timedelta(days=1)).strftime(TS),
             EVENTS_MAX)).fetchall()
    except Exception:
        logger.debug("UBA: Workday power records not read", exc_info=True)
        return []
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["details"] = json.loads(d.pop("details_json") or "{}")
        except (TypeError, ValueError):
            d["details"] = {}
        out.append(d)
    return out


def _locks(engine, name: str, sids=()):
    """The account's locks and unlocks (Security 4800 / 4801, and the type-7
    unlocks of 4624) from the sessions, for the Workday's "locked" pauses:
    [{"ts", "kind": "lock" | "unlock"}], oldest first."""
    try:
        listed = engine.sessions.to_list() if engine.sessions is not None else []
    except Exception:
        logger.debug("UBA: Workday locks not read", exc_info=True)
        return []
    out = set()
    for s in listed:
        if not session_is_mine(s, name, sids):
            continue
        for lk in s.get("locks") or []:
            if lk.get("ts") and lk.get("kind") in ("lock", "unlock"):
                out.add((lk["ts"], lk["kind"]))
        for ts in s.get("unlocks") or []:
            out.add((ts, "unlock"))
    return [{"ts": ts, "kind": kind} for ts, kind in sorted(out)]


def account_name(name) -> str:
    """An account's own name, lower case, without its domain or machine:
    'DESKTOP-1\\Analyst' and 'analyst' are the same account; a SID is no name."""
    s = str(name or "").strip().lower()
    if not s or s.startswith("s-1-"):
        return ""
    return s.replace("/", "\\").rsplit("\\", 1)[-1].split("@", 1)[0]


def _is_sid(s) -> bool:
    return str(s or "").strip().lower().startswith("s-1-")


def _sids(sid) -> set:
    """The SIDs asked, lower case: one SID or several (a name two profiles share)."""
    items = sid if isinstance(sid, (list, tuple, set)) else [sid]
    return {str(s).strip().lower() for s in items if _is_sid(s)}


def same_account(row_sid, row_user, sid="", name="") -> bool:
    """Whether an App Timeline row is the account's, by the one rule the
    Workday and Time in front share (round D152-UBATIME3, M1): no account
    asked keeps every row; a row's SID matches the account's SID (or one of
    its SIDs) whatever its case; a row with no SID, or an account known by
    its name only, matches by the row's user name (with or without its
    domain)."""
    if isinstance(sid, str) and sid.strip() and not _is_sid(sid):
        name = name or sid
    want_sids = _sids(sid)
    want_name = account_name(name)
    if not want_sids and not want_name:
        return True
    rs = str(row_sid or "").strip().lower()
    if rs and want_sids:
        return rs in want_sids
    return bool(want_name) and want_name == account_name(row_user)


def rows_name(rows, sid, fallback="") -> str:
    """The name an account asked by its SID(s) has on the App Timeline: the
    user name its own rows carry, else `fallback` (its profile's name), so a
    row with no SID is matched alike in both views (re-review L2)."""
    want = _sids(sid)
    for w in rows if want else ():
        if str(w.get("sid") or "").strip().lower() in want and w.get("user"):
            return str(w["user"])
    return fallback


def account_count(sid, rows) -> int:
    """How many accounts a view reads for the person asked: its SIDs, or
    where the name has none, the SIDs among its rows."""
    want = _sids(sid)
    return len(want) if want else len({str(r.get("sid") or "").strip().lower() for r in rows if r.get("sid")})


def _input(pool, lo_dt, hi_dt, sid, name: str = ""):
    """The account's App Timeline windows (same_account: the rule Time in
    front reads one account by; `sid` one SID or several), uncut: the
    Workday clips them to its day. A row with no SID is the account's by
    the name its own rows carry, else `name` (rows_name)."""
    from uba.engine.input_windows import InputWindows
    windows = InputWindows.load(pool, start=lo_dt - timedelta(hours=2), end=hi_dt + timedelta(hours=2))
    match = rows_name(windows.rows, sid, name) if _sids(sid) else name
    out = []
    for w in windows.rows:
        if not same_account(w.get("sid"), w.get("user"), sid, match):
            continue
        out.append({"app": w["app"] or w["app_label"], "label": w["app_label"] or "",
                    "start": w["start"].strftime(TS),
                    "end": w["end"].strftime(TS), "keyboard_s": w["keyboard"], "mouse_s": w["mouse"],
                    "focus_s": w["focus"], "fg": bool(w["fg"]), "rowid": w["rowid"],
                    # the input total and the account, so the Workday counts
                    # time in front and active use as Time in front does
                    # (round D152-UBATIME3)
                    "input_s": w["input"], "sid": w["sid"], "user": w.get("user") or "",
                    # a call (microphone input), sound out, and the SRUM write
                    # the window came in (round D152-UBATIME)
                    "audio_in_s": w.get("audio_in") or 0.0, "audio_out_s": w.get("audio_out") or 0.0,
                    "record": w["record"].strftime(TS) if w.get("record") else "",
                    # SRUM's full path of the window's program (round UBA-R3, L3):
                    # the Workday judges the program by it, never by the name alone
                    "paths": [w["app_path"]] if w.get("app_path") else []})
    return out


def _correlation(artifacts_dir: str, lo: str, hi: str):
    """The Behaviour Results' matches overlapping the day, from every
    correlation_results.db in the case (read-only); [] when none was run."""
    case_dir = os.path.dirname(os.path.abspath(artifacts_dir))
    found = []
    for root, dirs, files in os.walk(case_dir):
        if root[len(case_dir):].count(os.sep) >= 4:
            dirs[:] = []
            continue
        if CORRELATION_DB in files:
            found.append(os.path.join(root, CORRELATION_DB))
    out = []
    for path in found[:10]:
        try:
            from uba.utils.db_access import evidence_uri    # read-only (D152-PERF2)
            conn = sqlite3.connect(evidence_uri(path), uri=True)
            try:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='behaviour_hits'").fetchone():
                    continue
                for wing, ids, first in conn.execute(
                        "SELECT wing_name, event_ids, first_ts FROM behaviour_hits "
                        "WHERE last_ts >= ? AND first_ts < ?", (lo, hi)):
                    try:
                        ids = json.loads(ids or "[]")
                    except ValueError:
                        ids = []
                    out.append({"wing_name": wing or "", "event_ids": [str(i) for i in ids], "first_ts": first})
            finally:
                conn.close()
        except sqlite3.Error as e:
            logger.debug("UBA: correlation results not read (%s)", type(e).__name__)
    return out


def _browser_reason(pool) -> str:
    try:
        if pool is None:
            return ""
        if not (pool.has_table("browser", "browser_history") or pool.has_table("browser", "browser_gecko_history")):
            return "the browsers were not parsed for this case"
    except Exception:
        return ""
    return ""


def build_day_input(engine, pool, artifacts_dir: str, request: dict, case_zone: dict) -> dict:
    """day_input for workday.build_workday from the open case."""
    zone = zone_of(request, case_zone)
    day = str(request.get("day") or "")[:10]
    z = workday.Zone(zone)
    lo_dt, hi_dt = z.day_bounds(day)
    lo, hi = lo_dt.strftime(TS), hi_dt.strftime(TS)
    person = str(request.get("person") or "").strip()
    if person:
        # the person asked, as Time in front reads them (resolve_person): a
        # SID with no profile is still that SID, a name is every profile of it
        name, sids = resolve_person(profile_users(engine), person)
        if sids and not name:
            name = _events_name(engine, sids)
    else:
        name, sid = _account(engine, "", lo, hi)
        sids = [sid] if sid else []
    rows = _input(pool, lo_dt, hi_dt, sids, name)
    if sids and not name:
        name = rows_name([{"sid": r["sid"], "user": r["user"]} for r in rows], sids, "")
    clock = "24" if str(request.get("clock")) == "24" else "12"
    return {
        "day": day, "machine": getattr(engine, "host", "") or "", "account": name, "zone": zone,
        # the account's SID(s), and how many accounts the day reads (a name
        # two profiles share is both), so the page says whose figures these
        # are and Time in front reads the same (round D152-UBATIME3, M1)
        "account_sid": sids[0] if sids else "",
        "account_count": account_count(sids, rows) if person else (1 if name else 0),
        "sessions": _sessions(engine, name, sids),
        # the engine's sessions, the Sign-ins view's own: the Workday reads
        # them as they are (round D152-UBAFACTS, #2)
        "sessions_built": True,
        "power": _power(engine, lo_dt, hi_dt),
        "locks": _locks(engine, name, sids),
        "input": rows,
        "events": _events(engine, lo, hi, name, sids),
        "correlation": _correlation(artifacts_dir, lo, hi),
        "drift": [],
        "browser_reason": _browser_reason(pool),
        # "to review" counts what the Needs review tile counts and opens
        # (filters.js: suspicious and critical)
        "settings": {"clock": clock, "review_severities": list(workday.TILE_REVIEW_SEVERITIES)},
        # the machine's case (round 6, R7): its volume map and registrations,
        # so a row the store holds no label for is judged as the engine and
        # the server judge it, with the system drive the engine's run
        # resolved (round UBA-R3, revision 7, Low B)
        "case": _case(artifacts_dir, engine),
    }


def _case(artifacts_dir: str, engine=None) -> dict:
    """The case the engine's run resolved (BehaviorEngine.case), else the
    analysis folder's (behavior_engine.case_of_folder, the same resolution:
    an engine loaded from its store did not run); {} when it cannot be
    read."""
    case = getattr(engine, "case", None)
    if isinstance(case, dict) and case:
        return dict(case)
    try:
        from uba.engine.behavior_engine import case_of_folder
        return case_of_folder(artifacts_dir)
    except Exception:
        logger.debug("UBA: the Workday's case not read", exc_info=True)
        return {}
