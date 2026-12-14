"""The User Behavior's evidence views: time in front per program and the AI
agent sessions.

Two read-only views over what the parsers wrote:

  input_layer    one day's SRUM App Timeline per program: seconds of focus,
                 keyboard and mouse input, in front or in the background, and
                 the 4-second runs the bitmaps record (input_windows.input_runs)
  agent_sessions the AI agent sessions that overlap a range, with a mark for
                 each request, command, file change and background-task notice,
                 and the programs its commands ran (ai_agents.db,
                 AI_Agent_Claw.py)

Facts only. The desktop names an AI agent only from the agent's own session
record (event_store.DRIVER_SQL).

input_layer and agent_sessions read the evidence databases and run on a worker
thread (uba_bridge callAsync): each opens its own DbPool, read-only, and closes
it, because SQLite connections belong to the thread that opened them.
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, Optional


logger = logging.getLogger(__name__)

AGENT_SESSIONS_MAX = 80
AGENT_MARKS_MAX = 6000
# Every program of the day, so Time in front can list and find each one (round
# D152-UBA6B: at 60, a day of 340 programs left 280 out of reach); the cap only
# guards against a runaway list.
INPUT_PROGRAMS_MAX = 2000


def _secs(day_start: datetime, t: datetime, limit: float = 86400.0) -> float:
    return max(0.0, min(limit, (t - day_start).total_seconds()))


# ---------------------------------------------------------------- input layer
def _hours_of_use(p: dict) -> None:
    """A program's time in front, in a call and playing sound, counted per
    SRUM write (workday.hours_of_use, round D152-UBATIME): two instances in
    one write never count its hour twice. focus_s becomes that capped time in
    front, with active_s and idle_s scaled to it; call_s is its microphone
    input when it is a meetings or messaging app (a call, in front or not),
    mic_s any other program's microphone input (used the microphone, never
    use), sound_s its sound out with no call, and used_s each hour once, in
    front or in a call. calls says when each call was, [{"start", "end"
    (UTC), "seconds"}], placed as the Workday places them (workday.call_spans
    on the writes' hours, round D152-UBATIME3): calls in writes that follow
    one another are one call, and calls apart are listed apart."""
    from uba.engine.workday import call_spans, hours_of_use
    windows = p.pop("_windows")
    buckets = hours_of_use(windows)
    p["calls"] = [{"start": a.strftime("%Y-%m-%d %H:%M:%S"), "end": b.strftime("%Y-%m-%d %H:%M:%S"),
                   "seconds": round(s, 1)}
                  for a, b, s in call_spans(hours_of_use([
                      {"start": w["start"], "end": w["end"], "focus": 0.0, "call": w["call"],
                       "record": w["record"], "sid": w["sid"]} for w in windows if w["call"] > 0]))]
    front = sum(b["front"] for b in buckets)
    raw = p["active_s"] + p["idle_s"]
    if raw > front:
        scale = front / raw if raw else 0.0
        p["active_s"], p["idle_s"] = p["active_s"] * scale, p["idle_s"] * scale
    p["focus_s"] = front
    p["call_s"] = sum(b["call"] for b in buckets)
    p["mic_s"] = sum(b["mic"] for b in buckets)
    p["sound_s"] = sum(b["sound"] for b in buckets)
    p["used_s"] = sum(b["used"] for b in buckets)


def _account_name(name) -> str:
    """An account's own name, lower case, without its domain or machine:
    'DESKTOP-1\\Analyst' and 'analyst' are the same account; a SID is no name
    (workday_input.account_name, the rule the Workday shares)."""
    from uba.engine.workday_input import account_name
    return account_name(name)


def input_layer(pool, day: str, start: str = "", end: str = "", person: str = "",
                account: Optional[dict] = None) -> dict:
    """One day of SRUM App Timeline per program, with the decoded 4-second runs.

    The day is UTC midnight to midnight, or [start, end) in UTC when given -
    the window's chosen zone's day (23 or 25 hours on a daylight-saving day);
    every second in the answer counts from its start. A stretch that crosses
    the day's start or end counts its seconds only for its share inside the
    day (round D152-UBATIME). `person` (an account's SID or name) keeps only
    that account's rows; an account name matches with or without its
    domain (DOMAIN\\user and user), and a person with no row that day gives
    an answer that is not available, so a caller falls back to its own rows
    (round D152-UBATIME2). `account` is the person as the Workday resolves
    it (workday_input.resolve_person: {"name", "sids"}), so the two views
    read the same rows: a name two profiles share is both of them, a SID
    with no profile is that SID (round D152-UBATIME3)."""
    from uba.engine.input_windows import InputWindows, SLOT_SECONDS, active
    from uba.engine.workday import call_kind, kind_index
    from uba.engine.workday_input import account_count, current_overrides, rows_name, same_account
    kinds = kind_index(current_overrides())        # with the overrides (round D152-UBATIME2)
    who = str(person or "").strip().lower()
    calls = {}
    try:
        day_start = datetime.strptime(day, "%Y-%m-%d")
    except (TypeError, ValueError):
        return {"available": False, "reason": "No day was chosen.", "programs": []}
    span = None
    try:
        if start and end:
            a = datetime.strptime(str(start)[:19], "%Y-%m-%d %H:%M:%S")
            b = datetime.strptime(str(end)[:19], "%Y-%m-%d %H:%M:%S")
            if timedelta(hours=20) <= b - a <= timedelta(hours=28):
                day_start, span = a, b - a
    except (TypeError, ValueError):
        span = None
    if pool is None or not pool.has_table("srum", "srum_app_timeline"):
        return {"available": False, "day": day, "programs": [],
                "reason": "This case has no SRUM App Timeline: SRUM was not parsed, or "
                          "Windows was not recording it (the Diagnostic Policy Service off)."}
    day_end = day_start + (span or timedelta(days=1))
    lim = (day_end - day_start).total_seconds()
    windows = InputWindows.load(pool, start=day_start - timedelta(days=1), end=day_end + timedelta(days=1))
    # the person's SIDs and the name a row with no SID is theirs by, as the
    # Workday reads them: the name their own rows carry, else the profile's
    # (workday_input.rows_name; round D152-UBATIME3, M1 and re-review L2)
    acct = account if isinstance(account, dict) else {}
    sids = list(acct.get("sids") or []) or ([who] if who.startswith("s-1-") else [])
    fallback = str(acct.get("name") or "") if acct.get("sids") else ("" if who.startswith("s-1-") else who)
    who_name = rows_name(windows.rows, sids, fallback) if sids else fallback
    kept = []
    progs: Dict[str, dict] = {}
    for w in windows.rows:
        # whole seconds, as the Workday reads the same rows (its input is
        # whole-second times), so the two count the same (round D152-UBATIME3)
        ws, we = w["start"].replace(microsecond=0), w["end"].replace(microsecond=0)
        if we < day_start or ws >= day_end:
            continue
        # one account by the Workday's own rule (workday_input.same_account,
        # round D152-UBATIME3): its SID in any case, or its name
        if who and not same_account(w.get("sid"), w.get("user"), sids, who_name):
            continue
        kept.append(w)
        p = progs.get(w["app"])
        if p is None:
            p = progs[w["app"]] = {
                "app": w["app"], "label": w["app_label"] or w["app"], "users": set(),
                "focus_s": 0.0, "keyboard_s": 0.0, "mouse_s": 0.0, "input_s": 0.0,
                "active_s": 0.0, "idle_s": 0.0,
                "stretches": [], "focus_runs": [], "keyboard_runs": [], "input_runs": [],
                "rowids": [], "paths": [], "_windows": []}
        # every full path SRUM recorded for the program that day (round
        # UBA-R3, b): the grouping is by file name, and Sentinel's child
        # judges the program's label by these, so a svchost.exe in a
        # temporary folder is never folded into Windows itself by its name
        path = str(w.get("app_path") or "").strip()
        if path and path not in p["paths"]:
            p["paths"].append(path)
        if w["user"]:
            p["users"].add(w["user"])
        # a stretch that crosses the day's midnight (in the chosen zone) counts
        # only for its share inside the day, as the Workday cuts it: the
        # record gives its seconds, not when they fell (round D152-UBATIME)
        ca, cb = max(ws, day_start), min(we, day_end)
        whole = (we - ws).total_seconds()
        frac = max(0.0, (cb - ca).total_seconds()) / whole if whole > 0 else 1.0
        for k_out, k_in in (("focus_s", "focus"), ("keyboard_s", "keyboard"),
                            ("mouse_s", "mouse"), ("input_s", "input")):
            p[k_out] += w[k_in] * frac
        # time in front, active or idle, by the engine's own definition
        # (input_windows.active): a window used enough is active for its whole
        # time in front, any other is idle (round D152-SLIM2, L2)
        p["active_s" if active(w) else "idle_s"] += w["focus"] * frac
        p["stretches"].append([_secs(day_start, ws, lim), _secs(day_start, we, lim),
                               bool(w["fg"])])
        for k_out, k_in in (("focus_runs", "focus_runs"), ("keyboard_runs", "keyboard_runs"),
                            ("input_runs", "runs")):
            for a, b in w.get(k_in) or []:
                if b >= day_start and a < day_end:
                    p[k_out].append([_secs(day_start, a, lim), _secs(day_start, b, lim)])
        p["rowids"].append(w["rowid"])
        in_call = calls.get(w["app"])
        if in_call is None:
            in_call = calls[w["app"]] = call_kind(w["app_label"] or w["app"], idx=kinds)
        p["_windows"].append({"start": ca, "end": max(ca, cb), "focus": w["focus"] * frac,
                              # a call only in a meetings or messaging app
                              "call": (w.get("audio_in") or 0.0) * frac if in_call else 0.0,
                              "mic": 0.0 if in_call else (w.get("audio_in") or 0.0) * frac,
                              "sound": (w.get("audio_out") or 0.0) * frac,
                              "record": w.get("record"), "sid": w.get("sid") or ""})
    if who and not progs:
        return {"available": False, "day": day, "programs": [],
                "reason": "SRUM's App Timeline holds no row of this account on this day."}
    out = []
    for p in progs.values():
        p["users"] = sorted(p["users"])
        p["in_front"] = any(s[2] for s in p["stretches"])
        p["rowids"] = p["rowids"][:200]
        _hours_of_use(p)
        out.append(p)
    out.sort(key=lambda p: -(p["used_s"] + p["input_s"]))
    total = len(out)
    return {"available": True, "day": day, "start": day_start.strftime("%Y-%m-%d %H:%M:%S"),
            # whose rows these are: the account asked for, or every account,
            # and how many accounts that is (a name two profiles share)
            "person": str(person or "").strip(),
            "account_count": account_count(sids, kept) if who else 0,
            "accounts": sorted({u for p in out for u in p["users"]}),
            "span_s": (day_end - day_start).total_seconds(), "programs": out[:INPUT_PROGRAMS_MAX],
            "total_programs": total, "slot_seconds": SLOT_SECONDS,
            "reason": "" if out else "SRUM recorded no program on this day."}


# ---------------------------------------------------------------- agent sessions
# ("system", "prompt"): a prompt nobody typed - a scheduled task, a program
# through claude -p, the program resuming; an "instruction" outside a
# sub-agent's transcript is another agent session's message ("peer").
_MARK_KIND = {("user", "prompt"): "request", ("agent", "prompt"): "instruction",
              ("system", "prompt"): "sent",
              ("assistant", "command"): "command", ("user", "command"): "own_command",
              ("assistant", "file_write"): "file", ("assistant", "file_edit"): "file",
              ("system", "notice"): "notice"}


def agent_sessions(pool, start: str, end: str) -> dict:
    """AI agent sessions overlapping [start, end], each with its marks."""
    if pool is None or not pool.has_table("ai_agents", "ai_agent_sessions"):
        return {"available": False, "sessions": [],
                "reason": "No AI agent session records in this case: no Claude Code, Gemini CLI or "
                          "Codex sessions were found in any user profile, or AI agents were not parsed."}
    conn = pool.get("ai_agents")
    total = conn.execute("SELECT COUNT(*) FROM ai_agent_sessions WHERE last_ts >= ? AND first_ts <= ?",
                         (start, end)).fetchone()[0]
    rows = conn.execute(
        "SELECT rowid, agent, user_name, session_id, parent_session_id, title, project_path, model, "
        "approval_mode, first_ts, last_ts, prompts, commands, file_changes FROM ai_agent_sessions "
        "WHERE last_ts >= ? AND first_ts <= ? ORDER BY (commands + file_changes) DESC, first_ts "
        "LIMIT ?", (start, end, AGENT_SESSIONS_MAX)).fetchall()
    sessions = {}
    for r in rows:
        sessions[r[3]] = {
            "rowid": r[0], "agent": r[1], "user": r[2], "session_id": r[3], "parent": r[4] or "",
            "title": r[5] or "", "project": r[6] or "", "model": r[7] or "", "approval_mode": r[8] or "",
            "first_ts": r[9], "last_ts": r[10], "prompts": r[11] or 0, "commands": r[12] or 0,
            "file_changes": r[13] or 0, "marks": [], "marks_total": 0, "programs": [],
            # the session's requests, commands and file changes inside
            # [start, end] (round D152-UBAFACTS, #6); the columns above are
            # the session's whole life
            "day": {"prompts": 0, "commands": 0, "file_changes": 0}}
    if sessions:
        ids = list(sessions)
        # a resumed session repeats its steps: each step counted once
        day_q = ("SELECT session_id, CASE WHEN kind = 'prompt' THEN 'prompts' WHEN kind = 'command' "
                 "THEN 'commands' ELSE 'file_changes' END AS k, COUNT(DISTINCT ts || '|' || kind || '|' || "
                 "COALESCE(command, '') || '|' || COALESCE(target, '') || '|' || COALESCE(substr(text, 1, 160), '')) "
                 "FROM ai_agent_steps WHERE ts >= ? AND ts < ? AND session_id IN ({}) "
                 "AND ((kind = 'prompt' AND role = 'user') OR (kind = 'command' AND role = 'assistant') "
                 "OR kind IN ('file_write', 'file_edit')) GROUP BY session_id, k").format(
                     ",".join("?" for _ in ids))
        try:
            for sid, k, n in conn.execute(day_q, [start, end] + ids):
                s = sessions.get(sid)
                if s is not None:
                    s["day"][k] = int(n or 0)
        except Exception:
            logger.debug("UBA: agent day figures not read", exc_info=True)
            for s in sessions.values():
                s["day"] = None
        # the programs the session's commands ran: its own record's program
        # column, each once, first run first
        if pool.has_column("ai_agents", "ai_agent_steps", "program"):
            progs_q = ("SELECT session_id, program FROM ai_agent_steps WHERE session_id IN ({}) "
                       "AND COALESCE(program, '') != '' GROUP BY session_id, program "
                       "ORDER BY session_id, MIN(ts)").format(",".join("?" for _ in ids))
            for sid, program in conn.execute(progs_q, ids):
                s = sessions.get(sid)
                if s is not None:
                    s["programs"].append(str(program))
        marks_q = (
            "SELECT rowid, session_id, ts, role, kind, substr(command, 1, 160), substr(target, 1, 160), "
            "substr(text, 1, 160), is_sidechain FROM ai_agent_steps WHERE ts >= ? AND ts <= ? "
            "AND session_id IN ({}) AND (kind IN ('command', 'file_write', 'file_edit', 'notice') "
            "OR (kind = 'prompt' AND role IN ('user', 'agent', 'system'))) ORDER BY ts").format(
                ",".join("?" for _ in ids))
        seen = set()
        kept = 0
        for rowid, sid, ts, role, kind, command, target, text, side in conn.execute(marks_q, [start, end] + ids):
            mk = _MARK_KIND.get((role, kind))
            if mk == "instruction" and not side:
                mk = "peer"
            s = sessions.get(sid)
            if not mk or s is None:
                continue
            s["marks_total"] += 1
            if kept >= AGENT_MARKS_MAX:
                continue
            words = command if mk in ("command", "own_command") else (target if mk == "file" else text)
            key = (sid, ts, mk, words)
            if key in seen:                        # a resumed session repeats its steps
                continue
            seen.add(key)
            s["marks"].append({"rowid": rowid, "ts": ts, "kind": mk, "words": " ".join(str(words or "").split())})
            kept += 1
    out = sorted(sessions.values(), key=lambda s: (s["parent"] != "", s["first_ts"] or ""))
    return {"available": True, "sessions": out, "total_sessions": total,
            "shown_sessions": len(out), "marks_cap": AGENT_MARKS_MAX,
            "reason": "" if out else "No AI agent session overlaps this time."}


# Crow-Eye Sentinel's per-person view of the same store, where it is present
try:
    from uba.engine.drivers_private import by_person  # noqa: F401
except ImportError:
    pass
