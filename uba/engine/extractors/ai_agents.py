"""AI agent sessions in the Activity Story (ai_agents.db, AI_Agent_Claw.py).

Two rules:
  ai_agent_session  one activity per session: which agent worked for whom, in
                    which folder, from when to when, and how much it did
  ai_agent_turn     one activity per request: what the person asked, and the
                    commands the agent ran and the files it changed to answer
                    it - every command row is the evidence

The session record is the agent's own, written as it worked, so a command in
it is proof that the agent ran it, not a person at the keyboard. The turn's
details name the agent (`agent_transcript`), which the full edition reads as
automation; Crow-Eye Sentinel names it an AI agent.

Prompts and commands are quoted as the parser kept them (secrets masked at
parse time) and cut short in the sentence; the full text is in the rows.
"""

import logging
import re
from collections import defaultdict
from typing import Dict, List

from uba.engine.models import BehaviorEvent, EvidenceRef
from uba.engine.extractors.artifacts import _mk, _rows, _hive_actor
from uba.utils.db_access import table_columns
from uba.utils.timeparse import _CANONICAL_RE, normalize_ts

logger = logging.getLogger(__name__)

PROMPT_WORDS = 140        # characters of a request quoted in a sentence
COMMANDS_SHOWN = 3        # commands named in a sentence
CAVEAT_TRANSCRIPT = (
    "Taken from the agent's own session record. A command in it was run by the "
    "agent with this account's rights; whether the person approved each one "
    "depends on the approval mode the session ran in.")


def _short(text, n=PROMPT_WORDS):
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n - 3].rstrip() + "..."


# `cd "<folder>" && ...` - the folder is already in the sentence.
_CD_PREFIX = re.compile(r"""^\s*cd\s+(?:"[^"]*"|'[^']*'|\S+)\s*(?:&&|;)\s*""")


def _cmd(text, n=80):
    t = str(text or "")
    while True:
        u = _CD_PREFIX.sub("", t, count=1)
        if u == t:
            break
        t = u
    return _short(t, n)


def _span(first, last):
    """'at 14:02', 'between 14:02 and 14:09', or with dates across midnight."""
    a, b = str(first or ""), str(last or "")
    if not b or a[:16] == b[:16]:
        return "at {}".format(a[11:16])
    if a[:10] == b[:10]:
        return "between {} and {}".format(a[11:16], b[11:16])
    return "between {} and {}".format(a[:16], b[:16])


def _folder(path):
    p = str(path or "").rstrip("\\/")
    return p or "an unknown folder"


def _plural(n, word):
    return "{} {}{}".format(n, word, "" if n == 1 else "s")


def ai_agent_sessions(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    if not ctx.pool.has_table("ai_agents", "ai_agent_sessions"):
        return []
    rows = _rows(ctx, "ai_agents",
                 "SELECT rowid, agent, user_name, session_id, parent_session_id, title, "
                 "project_path, model, agent_version, approval_mode, first_ts, last_ts, "
                 "prompts, commands, file_changes, tool_calls FROM ai_agent_sessions")
    # A sub-agent's work is part of the session that started it.
    sub = defaultdict(lambda: [0, 0, 0])
    for r in rows:
        if r[4]:
            s = sub[(r[1], r[2], r[4])]
            s[0] += 1
            s[1] += int(r[13] or 0)
            s[2] += int(r[14] or 0)
    days = _session_days(ctx, rows)
    events = []
    for (rowid, agent, user, sid, parent, title, project, model, version, approval,
         first, last, prompts, commands, changes, tools) in rows:
        if parent:
            continue
        ts = normalize_ts(first)
        if not ts:
            continue
        n_sub, sub_cmd, sub_chg = sub.get((agent, user, sid), (0, 0, 0))
        commands = int(commands or 0) + sub_cmd
        changes = int(changes or 0) + sub_chg
        actor = _hive_actor(ctx, "the AI agent's session record", owner=user or None)
        who = actor[1] or user or "A user"
        details = {"agent": agent, "session_id": sid, "project": project or "",
                   "title": title or "", "model": model or "", "agent_version": version or "",
                   "approval_mode": approval or "", "prompts": int(prompts or 0),
                   "commands": commands, "file_changes": changes, "sub_agents": n_sub,
                   "tool_calls": int(tools or 0), "user": user or ""}
        evidence = [EvidenceRef(db="ai_agents", table="ai_agent_sessions", rowids=[rowid], count=1)]
        per_day = days.get((agent, user, sid))
        # whenever the session's record spans more than the day its steps
        # are on, one day too (revision 5, ruling 10); a session within one
        # day keeps its own line, already inside that day
        spans_days = str(normalize_ts(last) or ts)[:10] != ts[:10]
        if per_day and (len(per_day) > 1 or spans_days):
            # one line per day the session has steps, clipped to that day,
            # with that day's counts (round UBA-R4, revision 2, C; the
            # lead's Q6): a day of its span with no step gets no line
            multi = True
            for day in sorted(per_day):
                d = per_day[day]
                text = _session_text(who, agent, project, d["first"], d["last"], title, d["prompts"],
                                     d["commands"], d["changes"], 0)
                if multi:
                    text += " (one day of a session from {} to {})".format(
                        str(normalize_ts(first) or first)[:10], str(normalize_ts(last) or last)[:10])
                events.append(_mk(
                    rule, ctx, d["first"], actor, text, evidence, ts_end=d["last"], caveat=CAVEAT_TRANSCRIPT,
                    app_name=agent,
                    details=dict(details, day=day, day_prompts=d["prompts"], day_commands=d["commands"],
                                 day_file_changes=d["changes"], day_sub_agents=0,
                                 quarters=d.get("quarters") or {},
                                 session_first=str(normalize_ts(first) or first or ""),
                                 session_last=str(normalize_ts(last) or last or ""))))
            continue
        text = _session_text(who, agent, project, first, last, title, int(prompts or 0), commands, changes, n_sub)
        quarters = {}
        for d in (per_day or {}).values():
            quarters.update(d.get("quarters") or {})
        events.append(_mk(
            rule, ctx, ts, actor, text, evidence,
            ts_end=normalize_ts(last) or ts, caveat=CAVEAT_TRANSCRIPT, app_name=agent,
            details=dict(details, quarters=quarters, session_first=ts,
                         session_last=str(normalize_ts(last) or ts))))
    return events


def _session_text(who, agent, project, first, last, title, prompts, commands, changes, n_sub):
    parts = []
    if prompts:
        parts.append("made {}".format(_plural(int(prompts), "request")))
    if commands:
        parts.append("ran {}".format(_plural(int(commands), "command")))
    if changes:
        parts.append("changed files {}".format(_plural(int(changes), "time")))
    if n_sub:
        parts.append("started {}".format(_plural(n_sub, "sub-agent")))
    text = "{} worked with {} in {} {}".format(who, agent, _folder(project), _span(first, last))
    if title:
        text += " ('{}')".format(_short(title, 80))
    if parts:
        text += ": " + ", ".join(parts)
    return text


def _session_days(ctx, sessions):
    """{(agent, user, top session id): {day: {"first", "last", "prompts",
    "commands", "changes"}}} from the steps (a sub-agent's under the session
    that started it), one grouped read of ai_agent_steps."""
    out = {}
    if not ctx.pool.has_table("ai_agents", "ai_agent_steps"):
        return out
    top = {}
    for r in sessions:
        agent, user, sid, parent = r[1], r[2], r[3], r[4]
        top[(agent, user, sid)] = parent or sid
    rows = _rows(ctx, "ai_agents",
                 "SELECT agent, user_name, session_id, ts, role, kind FROM ai_agent_steps "
                 "WHERE kind IN ('prompt', 'command', 'file_write', 'file_edit')")
    for agent, user, sid, ts, role, kind in rows:
        t = normalize_ts(ts)
        if not t:
            continue
        key = (agent, user, top.get((agent, user, sid), sid))
        day = out.setdefault(key, {}).setdefault(t[:10], {"first": t, "last": t, "prompts": 0, "commands": 0,
                                                          "changes": 0, "quarters": {}})
        if t < day["first"]:
            day["first"] = t
        if t > day["last"]:
            day["last"] = t
        # per 15 minutes (every zone's offset is a whole quarter hour): the
        # counts and the first and last step, so a view in any zone regroups
        # the session by its own day (round UBA-R4, revision 6, ruling 2)
        q = "{}{:02d}".format(t[:14], (int(t[14:16]) // 15) * 15) if len(t) >= 16 and t[14:16].isdigit() else t[:16]
        quarter = day["quarters"].setdefault(q, [0, 0, 0, t, t])
        quarter[3], quarter[4] = min(quarter[3], t), max(quarter[4], t)
        if kind == "prompt" and role == "user":
            day["prompts"] += 1
            quarter[0] += 1
        elif kind == "command":
            day["commands"] += 1
            quarter[1] += 1
        elif kind in ("file_write", "file_edit"):
            day["changes"] += 1
            quarter[2] += 1
    return out


def _flush(rule, ctx, turn, events):
    cmds, files = turn["commands"], turn["files"]
    if not cmds and not files:
        return
    first, last = turn["first"], turn["last"]
    ts = normalize_ts(first)
    if not ts:
        return
    actor = _hive_actor(ctx, "the AI agent's session record", owner=turn["user"] or None)
    who = actor[1] or turn["user"] or "the user"
    agent = turn["agent"]
    side = turn["sidechain"]
    doer = "A {} sub-agent".format(agent) if side else agent
    did = []
    if cmds:
        shown = "; ".join("`{}`".format(_cmd(c)) for c, _ in cmds[:COMMANDS_SHOWN])
        more = len(cmds) - COMMANDS_SHOWN
        did.append("ran {} ({}{})".format(
            _plural(len(cmds), "command"), shown,
            "; and {} more".format(more) if more > 0 else ""))
    if files:
        names = sorted({f for f, _ in files})
        did.append("changed {}{}".format(
            _plural(len(names), "file"),
            " ({})".format(", ".join(n.replace("\\", "/").rsplit("/", 1)[-1] for n in names[:3]))
            if names else ""))
    text = "{} {} in {} {}".format(doer, " and ".join(did), _folder(turn["cwd"]), _span(first, last))
    if turn.get("session_name"):
        # Which session was ordered to do it, by name.
        text += " (session '{}')".format(_short(turn["session_name"], 80))
    sender = _sender(turn)
    if turn["prompt"] and sender:
        # Not the person: a scheduled task, another agent session, a program.
        text += ", after {} sent: \"{}\"".format(sender, _short(turn["prompt"]))
    elif turn["prompt"]:
        asker = "the main agent" if side else who
        text += ", after {} asked: \"{}\"".format(asker, _short(turn["prompt"]))
    elif turn.get("woken"):
        text += ", on its own after a background task it started had finished (no new request)"
    rowids = [r for _, r in cmds] + [r for _, r in files]
    if turn["prompt_rowid"]:
        rowids.insert(0, turn["prompt_rowid"])
    events.append(_mk(
        rule, ctx, ts, actor, text,
        [EvidenceRef(db="ai_agents", table="ai_agent_steps", rowids=rowids[:100], count=len(rowids))],
        ts_end=normalize_ts(last) or ts, caveat=CAVEAT_TRANSCRIPT, app_name=agent,
        count=len(cmds) + len(files),
        details={"agent": agent, "agent_transcript": agent, "session_id": turn["session"],
                 "sub_agent": bool(side), "cwd": turn["cwd"] or "",
                 "started_by": (sender or "request") if turn["prompt"] else (
                     "background task" if turn.get("woken") else ""),
                 "origin": turn.get("origin") or "",
                 "session_name": turn.get("session_name") or "",
                 "prompt": _short(turn["prompt"], 500),
                 "commands": [_short(c, 300) for c, _ in cmds[:20]],
                 "files": sorted({f for f, _ in files})[:20],
                 "command_count": len(cmds), "file_count": len({f for f, _ in files}),
                 "user": turn["user"] or ""}))


def _sender(turn) -> str:
    """Who sent the prompt that started a turn, when it was not the person
    (nor the main agent instructing its own sub-agent): '' otherwise."""
    role, origin = turn.get("prompt_role") or "", turn.get("origin") or ""
    if role == "system":
        o = origin.lower()
        if o.startswith("scheduled task"):
            return "a " + origin                    # "a scheduled task 7d874395"
        if o.startswith("a program"):
            return "a program through claude -p (not known to be the person)"
        if o.startswith("automatic continuation"):
            return "the program itself, resuming the agent"
        return "the program (not the person)"
    if role == "agent" and not turn.get("sidechain"):
        return origin or "another agent session"
    return ""


TURN_GAP_SECONDS = 10 * 60


def _ts_epoch(ts):
    from uba.utils.timeparse import epoch_seconds
    return epoch_seconds(normalize_ts(ts) or "")


class _FastEpoch:
    """_ts_epoch, with the app-wide 'YYYY-MM-DD HH:MM:SS' form (every step
    time AI_Agent_Claw writes) read as its day's midnight - parsed once per
    day, by _ts_epoch itself - plus the time of day. Any other value, a field
    out of range, or a day _ts_epoch does not read, takes _ts_epoch's path
    (D152-PERF2: 343,000 parses were 3.5 s of the turns)."""

    __slots__ = ("_days",)

    def __init__(self):
        self._days = {}

    def __call__(self, ts):
        if type(ts) is str and len(ts) == 19:
            if _CANONICAL_RE.match(ts):
                h, m, s = int(ts[11:13]), int(ts[14:16]), int(ts[17:19])
                if h < 24 and m < 60 and s < 60:
                    day = ts[:10]
                    midnight = self._days.get(day, False)
                    if midnight is False:
                        midnight = self._days[day] = _ts_epoch(day + " 00:00:00")
                    if midnight is not None:
                        return midnight + (h * 3600 + m * 60 + s)
        return _ts_epoch(ts)


def _gap(last, ts) -> float:
    """Seconds from a turn's last step to this one (0 when either is unread)."""
    a, b = _ts_epoch(last), _ts_epoch(ts)
    return (b - a) if a is not None and b is not None else 0.0


class _Epochs:
    """_ts_epoch of the step times in the order they are read, each string
    parsed once while it repeats: the steps come sorted by session and time,
    so a turn's last step and the next one are mostly the same few strings,
    and _gap parsed both for every step (D152-PERF)."""

    __slots__ = ("_last", "_prev", "parsed", "_epoch")

    def __init__(self):
        self._last = self._prev = (object(), None)
        self.parsed = 0
        self._epoch = _FastEpoch()

    def __call__(self, ts):
        last = self._last
        if last[0] == ts and type(last[0]) is type(ts):
            return last[1]
        prev = self._prev
        if prev[0] == ts and type(prev[0]) is type(ts):
            self._prev, self._last = last, prev        # the most recent first
            return prev[1]
        value = self._epoch(ts)
        self.parsed += 1
        self._prev, self._last = last, (ts, value)
        return value

    def gap(self, last, ts) -> float:
        """_gap(last, ts), from the kept epochs."""
        a, b = self(last), self(ts)
        return (b - a) if a is not None and b is not None else 0.0



# The columns a turn reads only from the step that opens it (who sent the
# prompt, its text, sub-agent or not, the session's name). They sit after
# `text` and `output` in the row, so reading them walks every overflow page of
# both: asked for every step, they were 2.4 GB of a 2.9 GB case's reads
# (D152-PERF2). They are asked for the steps that open a turn that is told.
HEAVY_CHUNK = 500


def _heavy(ctx, rowids, has_origin, has_session_name):
    """{rowid: (is_sidechain, text[:600], origin, session_name)} of the steps."""
    out = {}
    ids = sorted(rowids)
    sql = ("SELECT rowid, is_sidechain, substr(text, 1, 600), {}, {} FROM ai_agent_steps "
           "WHERE rowid IN ({{}})".format("origin" if has_origin else "''",
                                          "session_name" if has_session_name else "''"))
    for i in range(0, len(ids), HEAVY_CHUNK):
        part = ids[i:i + HEAVY_CHUNK]
        for rowid, side, text, origin, session_name in _rows(
                ctx, "ai_agents", sql.format(",".join("?" * len(part))), part):
            out[rowid] = (side, text, origin, session_name)
    return out


def ai_agent_turns(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    if not ctx.pool.has_table("ai_agents", "ai_agent_steps"):
        return []
    # `origin` (who sent a prompt) exists in cases parsed since 2026-11-04.
    conn = ctx.pool.get("ai_agents")
    have = {c.lower() for c in table_columns(conn, "ai_agent_steps")} if conn is not None else set()
    has_origin = "origin" in have
    # The steps in the order the turns are cut, with the columns every step
    # needs (all before `text` in the row); the ones only a turn's first step
    # needs are read after, for the turns that are told (_heavy). The table
    # is read in its own order (NOT INDEXED), its pages forward, then sorted:
    # found through the acts index, each step was a read of its own page at
    # random, 40 s on a 2.9 GB case not yet in memory against 10 s forward
    # (D152-PERF2). The ORDER BY is the whole order, so the plan changes
    # nothing in it.
    rows = _rows(ctx, "ai_agents",
                 "SELECT rowid, agent, user_name, session_id, step_id, ts, role, kind, command, "
                 "target, cwd FROM ai_agent_steps NOT INDEXED "
                 "WHERE kind IN ('prompt', 'notice', 'command', 'file_write', 'file_edit') "
                 "ORDER BY agent, user_name, session_id, ts, rowid")
    turns = []
    seen: Dict[str, set] = defaultdict(set)   # a resumed or forked session repeats steps
    turn = None
    epochs = _Epochs()
    for (rowid, agent, user, session, step_id, ts, role, kind, command, target, cwd) in rows:
        key = (agent, user, session)
        # A prompt starts a turn whoever sent it: the person, the main agent
        # (to its sub-agent), another agent session, a scheduled task or a
        # program (role system). Who it was is told with the turn.
        starts = kind == "prompt" and role in ("user", "agent", "system")
        # A background task's notice wakes the agent with no new request: what
        # it does next is its own continuation, told apart from a request.
        woken = kind == "notice"
        # A resumed or forked session repeats earlier steps. A repeated request
        # still ends the turn before it - skipped, it let one turn run on for
        # weeks and take in every command until the next new request - and
        # what follows it is repeated too, so it adds nothing.
        repeat = step_id in seen[agent]
        seen[agent].add(step_id)
        if repeat and not (starts or woken):
            continue
        # a step more than TURN_GAP_SECONDS after the turn's last is a new
        # turn of its own (round UBA-R4, revision 2, C), as a new request is
        gap = turn is not None and turn["key"] == key and epochs.gap(turn["last"], ts) > TURN_GAP_SECONDS
        if turn is None or turn["key"] != key or starts or woken or gap:
            # its first step's own columns are filled in below (_heavy)
            turn = {"key": key, "agent": agent, "user": user, "session": session,
                    "opened_by": (rowid, starts, repeat),
                    "cwd": cwd or "", "first": ts, "last": ts,
                    "prompt_rowid": rowid if starts and not repeat else None,
                    "prompt_role": role if starts else "",
                    "woken": woken, "commands": [], "files": []}
            turns.append(turn)
            if starts or woken:
                continue
        if role != "assistant":
            continue
        if ts and (not turn["first"] or ts < turn["first"]):
            turn["first"] = ts
        # A turn whose first step had no time starts with last = None: the
        # comparison raised TypeError and the case lost every AI turn.
        if ts and (not turn["last"] or ts > turn["last"]):
            turn["last"] = ts
        if cwd and not turn["cwd"]:
            turn["cwd"] = cwd
        if kind == "command" and command:
            turn["commands"].append((command, rowid))
        elif kind in ("file_write", "file_edit") and target:
            turn["files"].append((target, rowid))
    # Only a turn that ran a command or changed a file is told (_flush).
    told = [t for t in turns if t["commands"] or t["files"]]
    heavy = _heavy(ctx, {t["opened_by"][0] for t in told}, has_origin, "session_name" in have)
    events: List[BehaviorEvent] = []
    for t in told:
        rowid, starts, repeat = t.pop("opened_by")
        side, text, origin, session_name = heavy.get(rowid, (None, None, None, None))
        t["sidechain"] = int(side or 0)
        t["prompt"] = text if starts and not repeat else ""
        t["origin"] = origin if starts else ""
        t["session_name"] = session_name or ""
        _flush(rule, ctx, t, events)
    return events
