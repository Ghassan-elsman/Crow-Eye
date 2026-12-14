"""
Log-primary extractors: behaviors whose authoritative source is a Windows
event-log row (Log_Claw.db). Each returns a list of BehaviorEvents.

Common conventions:
- Timestamps in Log_Claw are already UTC 'YYYY-MM-DD HH:MM:SS' strings but
  are still normalized defensively.
- Attribution uses parsed Keywords payloads (see uba/utils/log_parser.py);
  a missing/unparseable payload leaves the actor EMPTY.
"""

import logging
import re
from collections import defaultdict
from typing import List

from uba.edition import private_module
from uba.engine import description
from uba.engine.attribution import Actor
from uba.engine.models import (BehaviorEvent, EvidenceRef, CONF_LOG_ONLY,
                               CONF_CORROBORATED, SEV_NOTABLE, SEV_ROUTINE,
                               SEV_SUSPICIOUS)
from uba.utils import log_parser, sid_utils
from uba.utils.timeparse import normalize_ts, epoch_seconds

logger = logging.getLogger(__name__)

# Windows Time's (Microsoft-Windows-Time-Service) records of a sync, and how
# near a kernel clock change one must be to explain it (round UBA-R4,
# revision 20, R3)
W32TIME_EVENT_IDS = (35, 36, 37, 129, 134, 138, 142, 143, 144, 158, 260, 261, 263, 264, 266)
W32TIME_NEAR_S = 60


def _parse_utc(ts):
    """A 'YYYY-MM-DD HH:MM:SS' UTC string as a datetime, None when it is not."""
    from datetime import datetime as _datetime
    try:
        return _datetime.strptime(str(ts or "")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _security_rows(ctx, eids):
    conn = ctx.pool.get("logs")
    if conn is None or not ctx.pool.has_table("logs", "SecurityLogs"):
        return []
    marks = ",".join("?" for _ in eids)
    # EventDescription is selected because it is where an OFFLINE-parsed case
    # keeps the EventData ("Name: value; ..."); on a live case it is only the
    # template sentence and log_parser falls back to splitting Keywords.
    return conn.execute(
        "SELECT rowid, EventID, EventTimestampUTC, User, Keywords, EventDescription "
        "FROM SecurityLogs WHERE EventID IN ({}) "
        "ORDER BY EventTimestampUTC".format(marks), list(eids)).fetchall()


def _system_rows(ctx, eids, source_like=None):
    conn = ctx.pool.get("logs")
    if conn is None or not ctx.pool.has_table("logs", "SystemLogs"):
        return []
    marks = ",".join("?" for _ in eids)
    sql = ("SELECT rowid, EventID, EventTimestampUTC, Source, User, Keywords, "
           "EventDescription FROM SystemLogs WHERE EventID IN ({})".format(marks))
    params = list(eids)
    if source_like:
        sql += " AND Source LIKE ?"
        params.append(source_like)
    sql += " ORDER BY EventTimestampUTC"
    return conn.execute(sql, params).fetchall()


def _app_rows(ctx, eids, source_like=None):
    conn = ctx.pool.get("logs")
    if conn is None or not ctx.pool.has_table("logs", "ApplicationLogs"):
        return []
    marks = ",".join("?" for _ in eids)
    sql = ("SELECT rowid, EventID, EventTimestampUTC, Source, User, Keywords, "
           "EventDescription FROM ApplicationLogs WHERE EventID IN ({})".format(marks))
    params = list(eids)
    if source_like:
        sql += " AND Source LIKE ?"
        params.append(source_like)
    sql += " ORDER BY EventTimestampUTC"
    return conn.execute(sql, params).fetchall()


def _mk(rule, ts, actor, description_text, evidence, confidence=CONF_LOG_ONLY,
        ctx=None, severity=None, details=None, count=1, caveat="", app_name=""):
    actor_type, actor_name, actor_basis = actor
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"],
        activity=rule["activity"], ts_start=ts, ts_end=ts,
        actor_type=actor_type, actor_name=actor_name, actor_basis=actor_basis,
        actor_sid=getattr(actor, "sid", ""),
        description=description_text, severity=severity or rule["severity"],
        confidence=confidence, caveat=caveat, app_name=app_name,
        session_context=ctx.session_context(ts) if ctx else "",
        aggregate_count=count, details=details or {}, evidence=evidence)



def _subject_actor(ctx, keywords, user, label):
    """Who an event names as its subject: the SID in the record first.

    4616 (system time changed) and 1102 (audit log cleared) carry
    SubjectUserSid as their first payload field. Reading it resolves the actor
    to a profile SID - or to LOCAL SERVICE, which is who changes the clock on
    most machines. The row's `User` column is the fallback: a display name
    ('analyst', or a Microsoft-account e-mail), resolved case-insensitively.
    """
    first = (str(keywords or "").split(",", 1)[0]).strip()
    if first.startswith("S-1-"):
        actor = ctx.resolver.from_sid(first, label)
        if actor[0]:
            return actor
    return ctx.resolver.from_account_name(user, label)

# --------------------------------------------------------------------- #
def _collapse_duplicates(entries):
    """Collapse rows Windows logged more than once for the same moment.

    Windows writes TWO 4624 rows for every interactive logon (and two 4634s per
    logoff), so one sign-in produced two identical cards one after the other at
    the same second. Rows sharing (actor, timestamp, variant) become a single
    activity whose evidence lists every contributing rowid, so nothing is lost
    from the proof — only the repetition goes.

    ``entries`` are (key, ts, actor, rowid) tuples; yields
    (key, ts, actor, rowids) in first-seen order.
    """
    merged = {}
    for key, ts, actor, rowid in entries:
        bucket = merged.setdefault((key, ts, actor), [])
        if rowid not in bucket:
            bucket.append(rowid)
    for (key, ts, actor), rowids in merged.items():
        yield key, ts, actor, rowids


def _session_evidence(rowids):
    return [EvidenceRef(db="logs", table="SecurityLogs",
                        rowids=rowids, count=len(rowids))]


def _sign_in_process(info):
    """(logon_process, process_name) a 4624 / 4625 record names: which
    Windows component made the sign-in and which program asked for it
    (round UA, round 12, R12-6). Empty strings when the record has neither."""
    return (str(info.get("logon_process") or "").strip(),
            str(info.get("process_name") or "").strip())


def _process_details(procs, rowids, normalised=False):
    """The sign-in process the rows behind one activity agree on.

    A field is carried only when every row names the same value; rows that
    disagree carry none of it (and list what they named), so a verdict that
    needs Windows' own sign-in process never reads it from one row of many.
    The lists are logon_processes and process_names (round UBA-R2, revision
    6, MEDIUM-1: rows stored before it carry the misspelled logon_processs,
    which the predicate still reads). With `normalised`, values that differ
    only in case or padding agree, and the field carries the first row's
    (revision 7, LOW-A).
    """
    out = {}
    for i, field, plural in ((0, "logon_process", "logon_processes"), (1, "process_name", "process_names")):
        values = [procs.get(r, ("", ""))[i] for r in rowids]
        if normalised and len(set(_submitter_key(v) for v in values)) == 1:
            if values and values[0]:
                out[field] = values[0]
            continue
        seen = sorted(set(values))
        if len(seen) == 1:
            if seen[0]:
                out[field] = seen[0]
        else:
            out[plural] = [v for v in seen if v]
    return out


def _submitter_key(value):
    """A logon process or a submitting program as one, whatever its case or
    padding ('User32' and 'user32 ', a ProcessName in upper case): round
    UBA-R2, revision 7, LOW-A."""
    return str(value or "").strip().lower()


def sessions_logon(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    rows = []
    labels = {}
    procs = {}
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4624]):
        info = log_parser.parse_payload(4624, keywords, desc)
        logon_type = info.get("logon_type")
        if logon_type not in ("2", "10", "11"):
            continue
        procs[rowid] = _sign_in_process(info)
        ts = normalize_ts(ts)
        actor = ctx.resolver.from_sid(info.get("target_sid"), "the logon event")
        if not actor[0]:
            actor = ctx.resolver.from_account_name(
                info.get("target_user"), "the Windows security log")
        if actor[0] != "User":
            continue                     # service noise, not a person signing in
        labels[logon_type] = info.get("logon_type_label", "logon")
        rows.append((logon_type, ts, actor, rowid))

    events = []
    for logon_type, ts, actor, rowids in _collapse_duplicates(rows):
        if logon_type == "10":
            text = "{} signed in remotely over Remote Desktop".format(actor[1])
            severity = SEV_NOTABLE
        else:
            text = "{} signed in to the computer ({})".format(
                actor[1], labels.get(logon_type, "logon"))
            severity = None
        details = {"logon_type": logon_type}
        details.update(_process_details(procs, rowids))
        events.append(_mk(
            rule, ts, actor, text, _session_evidence(rowids),
            ctx=ctx, severity=severity, count=len(rowids),
            details=details))
    return events


def sessions_logoff(ctx, rules) -> List[BehaviorEvent]:
    """4634 (session logoff) + 4647 (user-initiated logoff)."""
    rule = rules[0]
    rows = []
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4634, 4647]):
        # Parse per EventID: a 4647 payload has FOUR fields and no LogonType,
        # so reading it with the 4634 layout returned {} and dropped every one.
        info = log_parser.parse_payload(eid, keywords, desc)
        actor = ctx.resolver.from_sid(info.get("target_sid"), "the logoff event")
        if not actor[0]:
            actor = ctx.resolver.from_account_name(
                info.get("target_user"), "the Windows security log")
        if actor[0] != "User":
            continue
        rows.append((eid, normalize_ts(ts), actor, rowid))

    events = []
    for eid, ts, actor, rowids in _collapse_duplicates(rows):
        verb = "signed out" if eid == 4634 else "signed out (chose Sign Out)"
        events.append(_mk(
            rule, ts, actor, "{} {}".format(actor[1], verb),
            _session_evidence(rowids), ctx=ctx, count=len(rowids)))
    return events


def sessions_unlock(ctx, rules) -> List[BehaviorEvent]:
    """Explicit 4800/4801 auditing is normally off; logon type 7 events are
    the reliable unlock signal that IS captured by default."""
    rule = rules[0]
    rows = []
    procs = {}
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4624]):
        info = log_parser.parse_payload(4624, keywords, desc)
        if info.get("logon_type") != "7":
            continue
        procs[rowid] = _sign_in_process(info)
        actor = ctx.resolver.from_sid(info.get("target_sid"), "the unlock event")
        if not actor[0]:
            actor = ctx.resolver.from_account_name(
                info.get("target_user"), "the Windows security log")
        if actor[0] != "User":
            continue
        rows.append(("unlock", normalize_ts(ts), actor, rowid))

    events = []
    for _key, ts, actor, rowids in _collapse_duplicates(rows):
        events.append(_mk(
            rule, ts, actor,
            "{} unlocked the computer (was present at the keyboard)".format(actor[1]),
            _session_evidence(rowids), ctx=ctx, count=len(rowids),
            details=dict({"logon_type": "7"}, **_process_details(procs, rowids))))
    return events


# --------------------------------------------------------------------- #
def process_creation_4688(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4688]):
        info = log_parser.parse_payload(4688, keywords, desc)
        proc = info.get("new_process_name", "")
        if not proc or proc == "-":
            continue
        ts = normalize_ts(ts)
        actor = ctx.resolver.from_sid(info.get("subject_sid"), "the process event")
        app = description.app_display_name(proc)
        parent = info.get("parent_process_name", "")
        text = "The program '{}' started".format(app)
        if parent and parent != "-":
            text += " (launched by '{}')".format(description.app_display_name(parent))
        details = {"process_path": proc, "parent_process": parent}
        if info.get("command_line"):
            details["command_line"] = info["command_line"]
        events.append(_mk(rule, ts, actor, text,
                          [EvidenceRef(db="logs", table="SecurityLogs",
                                       rowids=[rowid], count=1)],
                          ctx=ctx, details=details, app_name=app))
    return events


# --------------------------------------------------------------------- #
_SERVICE_INSTALLED = re.compile(r"Service name:\s*(.+?)\.\s+Service file:\s*(.+?)(?:\.\s+(?:Service )?[Tt]ype:|$)", re.S)
_START_TYPE_CHANGED = re.compile(r"The start type of the (.+?) service was changed from (.+?) to (.+?)\.")


def service_installed(ctx, rules) -> List[BehaviorEvent]:
    """System 7045. The parsed SystemLogs rows carry no payload (Keywords
    'N/A'), so the service name is unknown; the registry SystemServices
    table is attached as corroborating state evidence."""
    rule = rules[0]
    events = []
    reg_conn = ctx.pool.get("registry")
    has_services = ctx.pool.has_table("registry", "SystemServices")
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(
            ctx, [7045], source_like="%Service Control Manager%"):
        ts = normalize_ts(ts)
        evidence = [EvidenceRef(db="logs", table="SystemLogs", rowids=[rowid], count=1)]
        confidence = CONF_LOG_ONLY
        if has_services and reg_conn is not None:
            confidence = CONF_CORROBORATED
            evidence.append(EvidenceRef(
                db="registry", table="SystemServices", role="corroborating",
                rowids=[], count=0))
        m = _SERVICE_INSTALLED.search(str(desc or ""))
        if m:
            kind = str(keywords or "").lower()
            noun = "driver" if "kernel mode driver" in kind or "file system driver" in kind \
                else "background service"
            text = "A new {} '{}' was installed (file {})".format(
                noun, m.group(1).strip(), m.group(2).strip().rstrip("."))
            details = {"service": m.group(1).strip(), "file": m.group(2).strip().rstrip(".")}
        else:
            text = "A new background service was installed on the computer"
            details = {}
        events.append(_mk(
            rule, ts, ("System", "Windows", "recorded by the Service Control Manager"),
            text, evidence, confidence=confidence, ctx=ctx, details=details))
    return events


def boot_shutdown(ctx, rules) -> List[BehaviorEvent]:
    """Power transitions: 6005 event-log started (boot), 6006 event-log stopped
    (clean shutdown), 1074 initiated shutdown/restart, 6008 dirty shutdown.

    6005/6006 were not read before, so a rule titled "Computer started or shut
    down" only ever reported shutdowns — a case with 29 boot records showed
    zero moments where the machine came on, and the session view had nothing to
    anchor uptime to.
    """
    rule = rules[0]
    text_for = {
        6005: ("The computer started up (Windows began logging)", SEV_ROUTINE),
        6006: ("The computer was shut down cleanly (Windows stopped logging)",
               SEV_ROUTINE),
        1074: ("The computer was shut down or restarted", SEV_ROUTINE),
        6008: ("The computer shut down unexpectedly (power loss, crash "
               "or forced power-off)", SEV_NOTABLE),
    }
    events = []
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(
            ctx, [1074, 6005, 6006, 6008]):
        ts = normalize_ts(ts)
        text, severity = text_for.get(
            eid, ("The computer changed power state", SEV_ROUTINE))
        # the record's writer as a key (round UA's third review, S1): only
        # EventLog's own 6005, 6006 and 6008 are Windows' by it
        details = {"event_id": eid, "provider": str(source or ""),
                   "transition": "start" if eid == 6005 else "stop"}
        if eid == 1074:
            # who asked for it and through which program (round UBA-R4,
            # revision 20, R11)
            details.update(log_parser.parse_1074(keywords, desc, user))
        events.append(_mk(
            rule, ts, ("System", "Windows", "recorded in the system log"),
            text, [EvidenceRef(db="logs", table="SystemLogs", rowids=[rowid], count=1)],
            ctx=ctx, severity=severity, details=details))
    return events


# A clock change smaller than this is a correction (Windows Time's sync, the
# hardware clock's read at start-up), routine; the rule's
# "routine_change_seconds" says otherwise (round D152-UBANOISE, #8)
ROUTINE_CHANGE_SECONDS = 120
# How near a power transition must be to the moment a hardware-clock jump
# starts or ends for the jump to be the time the computer was off or asleep
POWER_NEAR_S = 300
# A start or resume explains a jump only when it is recorded no later than
# this long after the jump's new time (the re-review, #8): a start minutes
# after a change is a restart after it, not the start the clock caught up at
START_AFTER_S = 10


def _iso_utc(value):
    """'2026-12-12T06:01:32.1175466Z' -> (datetime to the microsecond) or None."""
    from datetime import datetime as _datetime
    text = str(value or "").strip().rstrip("Zz").replace("T", " ")
    if not text:
        return None
    head, _, frac = text.partition(".")
    try:
        base = _datetime.strptime(head[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    digits = "".join(c for c in frac if c.isdigit())[:6].ljust(6, "0")
    return base.replace(microsecond=int(digits))


def _change_key(new_time, old_time):
    """One clock change as both records name it: (new, old) to the
    microsecond, or None when either time is not recorded."""
    new, old = _iso_utc(new_time), _iso_utc(old_time)
    return (new, old) if new is not None and old is not None else None


def _4616_times(keywords):
    """(PreviousTime, NewTime) of a 4616 payload: its fifth and sixth
    fields, '' when not recorded (log_parser.parse_4616 names the layout)."""
    parts = log_parser._split(keywords)
    if len(parts) > 5:
        return parts[4], parts[5]
    return "", ""


def _size_words(ms) -> str:
    """A clock change's size: '1.8 s', '3 min', '7 h 15 min'."""
    s = abs(float(ms)) / 1000.0
    if s < 60:
        return "{:g} s".format(round(s, 1)) if s >= 0.1 else "{} ms".format(int(round(abs(float(ms)))))
    if s < 3600:
        return "{} min".format(int(round(s / 60)))
    h, m = int(s // 3600), int(round((s % 3600) / 60))
    return "{} h {} min".format(h, m) if m else "{} h".format(h)


# The accounts Windows Time sets the clock as: SYSTEM and LOCAL SERVICE
CLOCK_SERVICE_SIDS = frozenset(("s-1-5-18", "s-1-5-19"))


def _no_process(path) -> bool:
    return str(path or "").strip() in ("", "-")


def _clock_service(ctx, path) -> bool:
    """Windows Time's host: svchost.exe in the case's own System32."""
    return ntpath_base(path) == "svchost.exe" and _in_system32(ctx, path)


def _trusted_4616(ctx, record) -> bool:
    """A 4616 Windows Time wrote: its subject SYSTEM or LOCAL SERVICE, and
    its process svchost.exe in System32 (or none recorded). Any other
    program or account changing the clock is never Windows' own work (round
    D152-UBANOISE review, #8)."""
    sid = str(record.get("subject_sid") or "").strip().lower()
    proc = record.get("process_path")
    return sid in CLOCK_SERVICE_SIDS and (_no_process(proc) or _clock_service(ctx, proc))


def _power_gap(ctx, change, security=()):
    """True when a forward jump of the clock is the time the computer was off
    or asleep: the kernel's hardware-clock read at start or resume (reason 2,
    or a record with no reason) naming no program, with the computer
    stopping, sleeping or hibernating within POWER_NEAR_S of the jump's OLD
    time, or starting or resuming up to POWER_NEAR_S before its NEW time and
    no more than START_AFTER_S after it. A 4616
    of the same change naming another program or account than Windows Time
    rules it out (round D152-UBANOISE review, #8): a jump nothing in the
    power records explains stays a clock change."""
    if change.get("delta_ms") is None or int(change["delta_ms"]) <= 0:
        return False
    if change.get("reason_code") not in (None, 2) or not _no_process(change.get("process_path")):
        return False
    if any(not _trusted_4616(ctx, s) for s in security or ()):
        return False
    marks = getattr(ctx, "power_marks", None)
    marks = marks() if callable(marks) else []
    key = change.get("key")
    if not marks or not key:
        return False
    from calendar import timegm
    new_e, old_e = timegm(key[0].timetuple()), timegm(key[1].timetuple())
    return any((kind == "stop" and abs(epoch - old_e) <= POWER_NEAR_S)
               or (kind == "start" and -POWER_NEAR_S <= epoch - new_e <= START_AFTER_S)
               for epoch, kind in marks)


def _routine_correction(ctx, change, security=()) -> bool:
    """A small change Windows itself made: the kernel's hardware-clock read
    (reason 2), or Windows Time - svchost.exe in System32 named by the
    kernel record or by a 4616 of SYSTEM or LOCAL SERVICE, or, with no
    program recorded anywhere, Windows Time's own records beside it. Any
    other program's change, forward or back, keeps the rule's severity
    (round D152-UBANOISE review, #8)."""
    if any(not _trusted_4616(ctx, s) for s in security or ()):
        return False
    proc = change.get("process_path")
    if change.get("reason_code") == 2 and _no_process(proc):
        return True
    if _clock_service(ctx, proc):
        return True
    if not _no_process(proc):
        return False
    if any(_clock_service(ctx, s.get("process_path")) for s in security or ()):
        return True
    return bool(change.get("details", {}).get("w32time_near"))


def time_changed(ctx, rules) -> List[BehaviorEvent]:
    """Kernel-General EID 1 = system time changed, and Security 4616 (when
    auditing is on). Round D152-UBANOISE (#8) reads them as clock CHANGES:

    - a kernel record and a 4616 that name the same change (its old and new
      times) are one event, carrying both records;
    - the records one program writes in one second are one event (Windows
      Time sets the clock in steps);
    - a change smaller than ROUTINE_CHANGE_SECONDS is a correction: routine;
    - a forward jump at a start or resume that the power records explain is
      the time the computer was off or asleep, routine, and never said to be
      a clock change;
    - anything else keeps the rule's severity, so a reviewer looks at it.

    The kernel record names no account; a 4616 names its subject."""
    rule = rules[0]
    try:
        routine_ms = float(rule.get("routine_change_seconds", ROUTINE_CHANGE_SECONDS)) * 1000.0
    except (TypeError, ValueError):
        routine_ms = ROUTINE_CHANGE_SECONDS * 1000.0
    events = []
    # The machine's configured time zone (registry) — context for a reviewer
    # judging whether a clock change is benign. Attached as evidence.
    tz_evidence = []
    tz_name = None
    if ctx.pool.has_table("registry", "TimeZoneInfo"):
        try:
            row = ctx.pool.get("registry").execute(
                "SELECT rowid, time_zone_name, bias FROM TimeZoneInfo LIMIT 1").fetchone()
            if row:
                tz_name = row["time_zone_name"] if hasattr(row, "keys") else row[1]
                tz_evidence = [EvidenceRef(db="registry", table="TimeZoneInfo",
                                           role="corroborating",
                                           rowids=[row[0]], count=1)]
        except Exception:
            tz_evidence = []
    tz_ctx = " (this computer's time zone is {})".format(tz_name) if tz_name else ""

    # Windows Time's own records, for a kernel clock change W32Time made
    # (round UBA-R4, revision 20, R3): their times, sorted
    sync_times = []
    for _r in _system_rows(ctx, list(W32TIME_EVENT_IDS), source_like="%Time-Service%"):
        _t = _parse_utc(normalize_ts(_r[2]))
        if _t is not None:
            sync_times.append(_t)
    sync_times.sort()
    kernel_changes = []
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(
            ctx, [1], source_like="%Kernel-General%"):
        ts = normalize_ts(ts)
        # the record's writer, its Reason and, on current builds, the process
        # that changed the clock (round UBA-R2, R2-2): Reason 2 is the kernel
        # synchronising with the hardware clock at start and resume
        kernel = log_parser.parse_kernel_time_change(keywords, desc)
        details = {"provider": str(source or ""), "event_id": 1}
        details.update({"reason": kernel["reason"]} if "reason" in kernel else {})
        # the record's four fields (round UBA-R4, revision 20, R3)
        for key in ("reason_code", "delta_ms", "new_time", "old_time"):
            if key in kernel:
                details[key] = kernel[key]
        sid = str(user or "").strip()
        if sid and sid.upper() not in ("N/A", "-"):
            details["user_sid"] = sid
        _t = _parse_utc(ts)
        if _t is not None and any(abs((s - _t).total_seconds()) <= W32TIME_NEAR_S for s in sync_times):
            details["w32time_near"] = True
        if kernel.get("process_name"):
            details["process_path"] = kernel["process_name"]
        kernel_changes.append({
            "ts": ts, "rowid": rowid, "details": details, "delta_ms": kernel.get("delta_ms"),
            "reason_code": kernel.get("reason_code"), "process_path": details.get("process_path", ""),
            "key": _change_key(kernel.get("new_time"), kernel.get("old_time")), "security": []})

    # 4616: the same change as the kernel's record when both name its old and
    # new times (or, with no times, a kernel record of that second): one
    # event, never two (round D152-UBANOISE, #8)
    by_key = defaultdict(list)
    by_second = defaultdict(list)
    for change in kernel_changes:
        if change["key"]:
            by_key[change["key"]].append(change)
        by_second[change["ts"]].append(change)
    security_only = []
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4616]):
        ts = normalize_ts(ts)
        actor = _subject_actor(ctx, keywords, user, "the security log")
        info = log_parser.parse_payload(4616, keywords, desc)
        previous, new = _4616_times(keywords)
        key = _change_key(new, previous)
        # the program that changed the clock (R2-1): Windows' record of which
        # program asked, beside the subject, which account asked
        proc = str(info.get("process_name") or "").strip()
        record = {"ts": ts, "rowid": rowid, "actor": actor, "process_path": proc, "key": key,
                  "subject_sid": str(info.get("subject_sid") or "")}
        twin = next((c for c in by_key.get(key, []) if not c["security"]), None) if key else None
        if twin is None and not key:
            twin = next((c for c in by_second.get(ts, []) if not c["security"]
                         and (not proc or not c["process_path"]
                              or ntpath_base(proc) == ntpath_base(c["process_path"]))), None)
        if twin is not None:
            twin["security"].append(record)
            continue
        details = {"provider": "Microsoft-Windows-Security-Auditing", "event_id": 4616}
        if proc:
            details["process_path"] = proc
        if key:
            details["new_time"], details["old_time"] = new, previous
            details["delta_ms"] = int(round((key[0] - key[1]).total_seconds() * 1000))
        record.update({"details": details, "delta_ms": details.get("delta_ms")})
        security_only.append(record)

    # the records one program wrote in one second are one change (Windows
    # Time sets the clock in steps): one event, its largest step said
    groups = defaultdict(list)
    for change in kernel_changes:
        groups[(change["ts"], ntpath_base(change["process_path"]), change["reason_code"])].append(change)
    for (ts, _proc, code), changes in groups.items():
        lead = max(changes, key=lambda c: abs(int(c["delta_ms"] or 0)))
        details = dict(lead["details"])
        security = [s for c in changes for s in c["security"]]
        actor = ("", "", "")
        if security:
            # the 4616 names who asked; the kernel record names no one
            actor = security[0]["actor"]
            details["security_event_id"] = 4616
            details["security_rowids"] = [s["rowid"] for s in security]
            if not details.get("process_path") and security[0]["process_path"]:
                details["process_path"] = security[0]["process_path"]
        if len(changes) > 1:
            details["changes"] = len(changes)
        if any(c["details"].get("w32time_near") for c in changes):
            details["w32time_near"] = True
        text, severity = _clock_words(ctx, rule, lead, details, len(changes), routine_ms, security)
        evidence = [EvidenceRef(db="logs", table="SystemLogs", rowids=[c["rowid"] for c in changes],
                                count=len(changes))]
        if security:
            evidence.append(EvidenceRef(db="logs", table="SecurityLogs", rowids=[s["rowid"] for s in security],
                                        count=len(security)))
        events.append(_mk(
            rule, ts, actor, text + tz_ctx, evidence + tz_evidence,
            ctx=ctx, details=details, severity=severity, count=len(changes)))
    groups = defaultdict(list)
    for record in security_only:
        groups[(record["ts"], ntpath_base(record["process_path"]), tuple(record["actor"]))].append(record)
    for (ts, _proc, _actor), records in groups.items():
        lead = max(records, key=lambda r: abs(int(r["delta_ms"] or 0)))
        details = dict(lead["details"])
        if len(records) > 1:
            details["changes"] = len(records)
        text, severity = "The system clock was changed", None
        if lead["delta_ms"] is not None and abs(int(lead["delta_ms"])) < routine_ms \
                and all(_trusted_4616(ctx, r) for r in records):
            text += " - a correction of {}{}".format(_size_words(lead["delta_ms"]), _steps_words(len(records)))
            severity = SEV_ROUTINE
        events.append(_mk(
            rule, ts, lead["actor"], text,
            [EvidenceRef(db="logs", table="SecurityLogs", rowids=[r["rowid"] for r in records],
                         count=len(records))],
            ctx=ctx, details=details, severity=severity, count=len(records)))
    return events


def ntpath_base(path) -> str:
    """A program path's file name, lower case ('' for none)."""
    return str(path or "").replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1].strip().lower()


def _steps_words(n) -> str:
    return " ({} steps in one second)".format(n) if n > 1 else ""


def _clock_words(ctx, rule, change, details, n, routine_ms, security=()):
    """(text, severity or None for the rule's) of one kernel clock change
    (round D152-UBANOISE, #8): a power gap is never called a clock change,
    Windows' own correction under the threshold is routine, and the rest
    keep the rule's severity with the words they had."""
    delta = change["delta_ms"]
    code = change["reason_code"]
    if delta is not None and abs(int(delta)) >= routine_ms and _power_gap(ctx, change, security):
        details["power_gap"] = True
        return (("The computer was off or asleep for {}: the clock caught up when it started or resumed "
                 "(recorded by the kernel; not a clock change)".format(_size_words(delta))), SEV_ROUTINE)
    jump = abs(int(delta or 0)) // 3600000
    if code == 2 and jump >= 1:
        text = ("The clock jumped {} hour{} when synchronised with the hardware clock (start-up or "
                "resume)".format(jump, "" if jump == 1 else "s"))
    elif code == 2:
        text = ("The system clock was synchronised with the computer's hardware "
                "clock (recorded by the kernel)")
    elif details.get("process_path"):
        text = "The system clock was changed by '{}' (recorded by the kernel)".format(
            description.app_display_name(details["process_path"]))
    elif code == 3:
        text = "The system clock was adjusted to a new time zone (recorded by the kernel)"
    else:
        text = ("The system clock was changed (the kernel log does not record "
                "who changed it — this can be routine time sync or deliberate "
                "tampering)")
    if code != 3 and delta is not None and abs(int(delta)) < routine_ms \
            and _routine_correction(ctx, change, security):
        details["correction"] = True
        return text + " - a correction of {}{}".format(_size_words(delta), _steps_words(n)), SEV_ROUTINE
    return text, None


def log_cleared(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [1102]):
        ts = normalize_ts(ts)
        actor = _subject_actor(ctx, keywords, user, "the security log")
        events.append(_mk(
            rule, ts, actor,
            "The Windows security event log was erased — activity records "
            "before this moment were deliberately removed",
            [EvidenceRef(db="logs", table="SecurityLogs", rowids=[rowid], count=1)],
            ctx=ctx))
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(ctx, [104]):
        ts = normalize_ts(ts)
        # 104's payload is SubjectUserName, SubjectDomainName, Channel,
        # BackupPath (Microsoft-Windows-Eventlog's manifest); the live parser
        # stores it comma-joined in Keywords. A clear Windows setup made has
        # none, and stays unattributed - never guessed.
        fields = [f.strip() for f in str(keywords or "").split(",")]
        subject = fields[0] if fields and fields[0] not in ("", "N/A", "-") else ""
        channel = fields[2] if len(fields) > 2 and fields[2] not in ("", "N/A") else ""
        actor = (ctx.resolver.from_account_name(subject, "the System log")
                 if subject else ("", "", ""))
        events.append(_mk(
            rule, ts, actor,
            "The Windows event log '{}' was erased".format(channel) if channel
            else "A Windows event log was erased",
            [EvidenceRef(db="logs", table="SystemLogs", rowids=[rowid], count=1)],
            ctx=ctx))
    return events


# --------------------------------------------------------------------- #
def _burst_by_user_hour(rows_with_actor):
    """Group (rowid, ts, actor) tuples into per-user-per-hour buckets."""
    buckets = defaultdict(list)
    for rowid, ts, actor in rows_with_actor:
        hour = (ts or "")[:13]
        buckets[(actor, hour)].append((rowid, ts))
    return buckets


def privileged_logon(ctx, rules) -> List[BehaviorEvent]:
    """4672 fires for every SYSTEM logon constantly; only human accounts are
    reported, aggregated per hour."""
    rule = rules[0]
    rows = []
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4672]):
        info = log_parser.parse_payload(4672, keywords, desc)
        actor = ctx.resolver.from_sid(info.get("subject_sid"), "the privilege event")
        if actor[0] != "User":
            continue
        rows.append((rowid, normalize_ts(ts), actor))
    events = []
    for (actor, hour), items in _burst_by_user_hour(rows).items():
        rowids = [r for r, _ in items]
        ts = items[0][1]
        events.append(_mk(
            rule, ts, actor,
            "{} signed in with administrator-level rights ({} time{})".format(
                actor[1], len(items), "s" if len(items) != 1 else ""),
            [EvidenceRef(db="logs", table="SecurityLogs",
                         rowids=rowids[:50], count=len(rowids))],
            ctx=ctx, count=len(items)))
    return events


def failed_logon(ctx, rules) -> List[BehaviorEvent]:
    """4625 — an account failed to sign in.

    TargetUserSid is S-1-0-0 on a failure (nothing was logged on), so the
    record's SID says nothing; the account is named from the payload, and that
    name is matched to a profile (and its SID) only when exactly one fits. A
    handful of failures is a typed password; a run of them in one hour is worth
    a look, so the burst escalates instead of reporting each attempt.
    """
    rule = rules[0]
    rows = []
    reasons = {}
    procs = {}
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4625]):
        info = log_parser.parse_payload(4625, keywords, desc)
        if not info:
            continue
        account = (info.get("target_user") or "").strip()
        if not account or not sid_utils.is_human_account_name(account):
            continue
        ts = normalize_ts(ts)
        # The account is named by the log but was NOT signed in; attribute the
        # attempt to the named account with that as the explicit basis. The
        # name is matched to a profile the way every other log name is
        # (case-insensitive, DOMAIN\name, the e-mail a Microsoft account
        # signs in with), so 'alice' and 'Alice' are one person with one SID.
        # A name that matches no profile keeps the name as typed and no SID.
        named = ctx.resolver.from_account_name(account, "the failed sign-in")
        sid = getattr(named, "sid", "") if named[0] == "User" else ""
        shown = named[1] if sid else account
        basis = ("the Windows security log recorded the failed sign-in for "
                 "account '{}'".format(account))
        if sid:
            basis += " (the user profile '{}', SID {})".format(shown, sid)
        actor = Actor("User", shown, basis, sid)
        # the logon type the record names, with log_parser's own label (round
        # UA, round 11, R11-4): a burst is one account's failures of one type
        logon_type = str(info.get("logon_type") or "").strip()
        reasons[(shown, logon_type)] = info.get("logon_type_label", "sign-in")
        procs[rowid] = _sign_in_process(info)
        rows.append((rowid, ts, (actor, logon_type)))

    events = []
    sign_ins = None
    for ((actor, logon_type), hour), items in _burst_by_user_hour(rows).items():
        # a run of failures in the hour is flagged as a whole (R12-6)
        severity = SEV_SUSPICIOUS if len(items) >= 5 else None
        label = reasons.get((actor[1], logon_type), "sign-in")
        # her own sign-in right after a mistyped password (round UBA-R2,
        # R2-7 b), per attempt (revision 3, M-3): each attempt the same
        # account's interactive sign-in follows within _FOLLOW_SECONDS, no
        # other person's sign-in between, carries that sign-in; the burst is
        # split where the mark changes, so no attempt borrows another's
        sid = str(getattr(actor, "sid", "") or "").strip()
        marks = [None] * len(items)
        if sid and logon_type in _FOLLOW_TYPES:
            if sign_ins is None:
                sign_ins = _interactive_sign_ins(ctx)
                failure_hosts = _computers(ctx, "SecurityLogs", [4625])
            # her sign-in on the same computer as the attempt (revision 4,
            # register item 5)
            marks = [_followed_by(sign_ins, sid, t, failure_hosts.get(r, "")) for r, t in items]
        # and by the logon process and the submitting program (revision 6,
        # MEDIUM-1): a program's attempt never shares a row with Windows' own.
        # Within one run of the same mark the attempts group by the
        # normalised (logon process, program), neighbours or not (revision 7,
        # LOW-A): the mark runs in order, then their groups in order
        runs = []
        for item, mark in zip(items, marks):
            ts_key = (mark or {}).get("ts")
            if runs and runs[-1][0] == ts_key:
                runs[-1][2].append(item)
            else:
                runs.append((ts_key, mark, [item]))
        groups = []
        for _ts, mark, run in runs:
            by_submitter = {}
            for item in run:
                lp, proc = procs.get(item[0], ("", ""))
                key = (_submitter_key(lp), _submitter_key(proc))
                if key not in by_submitter:
                    by_submitter[key] = []
                    groups.append((key, by_submitter[key], mark))
                by_submitter[key].append(item)
        for _key, part, mark in groups:
            rowids = [r for r, _ in part]
            n = len(part)
            text = "{} failed to sign in ({} attempt{}, {})".format(
                actor[1], n, "s" if n != 1 else "", label)
            if severity is not None:
                text += " — repeated failures within the hour"
            details = ({"logon_type": logon_type, "logon_type_label": label}
                       if logon_type else {"logon_type_label": label})
            # which Windows component submitted the attempt (R12-6)
            details.update(_process_details(procs, rowids, normalised=True))
            if mark:
                details["followed_by_sign_in"] = mark
            events.append(_mk(
                rule, part[0][1], actor, text,
                [EvidenceRef(db="logs", table="SecurityLogs",
                             rowids=rowids[:50], count=len(rowids))],
                ctx=ctx, severity=severity, count=n,
                caveat=("A failed sign-in does not prove who was at the keyboard — "
                        "only that this account name was submitted."),
                details=details))
    return events


_FOLLOW_TYPES = ("2", "7", "11")
_FOLLOW_SECONDS = 120


def _winlogon_at_home(proc, rules=None) -> bool:
    """winlogon.exe recorded in Windows\\System32 on the CASE's own system
    drive (round UBA-R2, revision 3, M-2; revision 4, L-B and L-E): the
    predicate's own reading (the full edition's test for a sign-in at home) through the
    case's rules, the one resolution the own-work pass and the full edition's attribution use
    (the engine hands them to the extractors as ctx.case_rules). The slim
    edition (uba/edition.py) has no such reading: never, so no row carries
    the follow mark."""
    computer_own = private_module("computer_own")
    if computer_own is None:
        return False
    return computer_own.winlogon_at_home(proc, rules)


def _case_rules_of(ctx):
    """The case's rules the engine resolved once for this run
    (BehaviorEngine._case_rules), or None (the shipped rules: C:)."""
    return getattr(ctx, "case_rules", None)


def _person_sid(sid) -> bool:
    return bool(re.match(r"^S-1-(5-21|12-1)-", str(sid or "").strip(), re.IGNORECASE))


def _computers(ctx, table, eids):
    """{rowid: the record's ComputerName, lower case} of a log table's rows
    of these event IDs; {} where the table records none (revision 4,
    register item 5: the following sign-in must be the same computer)."""
    conn = ctx.pool.get("logs")
    if conn is None or not ctx.pool.has_table("logs", table) \
            or not ctx.pool.has_column("logs", table, "ComputerName"):
        return {}
    marks = ",".join("?" for _ in eids)
    try:
        return dict((r[0], str(r[1] or "").strip().lower()) for r in conn.execute(
            "SELECT rowid, ComputerName FROM {} WHERE EventID IN ({})".format(table, marks), list(eids)))
    except Exception:                                  # pragma: no cover
        return {}


def _interactive_sign_ins(ctx):
    """[(epoch, ts, SID, logon type, computer)] of every successful
    interactive sign-in a person's account made, oldest first: 4624 of type
    2, 7 or 11 (the target SID), a 4801 unlock (its target SID, type 7) and
    Winlogon's 7001 (its user SID, no logon type recorded), each with the
    computer that recorded it."""
    out = []
    hosts = _computers(ctx, "SecurityLogs", [4624, 4801])
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4624, 4801]):
        info = log_parser.parse_payload(eid, keywords, desc)
        lt = "7" if eid == 4801 else str(info.get("logon_type") or "").strip()
        if lt not in _FOLLOW_TYPES:
            continue
        sid = str(info.get("target_sid") or "").strip().upper()
        ts = normalize_ts(ts)
        epoch = epoch_seconds(ts)
        if _person_sid(sid) and epoch is not None:
            out.append((epoch, ts, sid, lt, hosts.get(rowid, "")))
    hosts = _computers(ctx, "SystemLogs", [7001])
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(ctx, [7001], source_like="%Winlogon%"):
        sid = _winlogon_user_sid(keywords, desc).upper()
        ts = normalize_ts(ts)
        epoch = epoch_seconds(ts)
        if _person_sid(sid) and epoch is not None:
            out.append((epoch, ts, sid, "", hosts.get(rowid, "")))
    out.sort()
    return out


def _followed_by(sign_ins, sid, last_ts, computer=None):
    """{"sid", "ts", "logon_type"} of the account's own interactive sign-in
    that follows `last_ts` within _FOLLOW_SECONDS on the same computer
    (revision 4, register item 5), with no other person's sign-in there from
    `last_ts` up to it; None otherwise."""
    last = epoch_seconds(last_ts)
    if last is None:
        return None
    want = str(sid).strip().upper()
    host = str(computer or "").strip().lower()
    near = [x for x in sign_ins if last <= x[0] <= last + _FOLLOW_SECONDS
            and (computer is None or x[4] == host)]
    for epoch, ts, who, lt, _host in near:
        if who != want:
            continue
        # another person's sign-in from the last attempt up to hers (the same
        # second included) leaves the attempt unnamed
        if any(o[2] != want and o[0] <= epoch for o in near):
            return None
        return {"sid": who, "ts": ts, "logon_type": lt}
    return None


def winlogon_session_notification(ctx, rules) -> List[BehaviorEvent]:
    """Winlogon's own sign-in / sign-out notifications (System 7001 / 7002).

    These are written on every Windows machine with no auditing configured, and
    the System log is usually retained far longer than Security — on the case
    this was built against they reach back five weeks further than the oldest
    4624. That is the point of reading them: they cover the period where the
    Security log has already rolled over.

    The record's payload is TSId, UserSid: the current live parser keeps it in
    Keywords ("1,S-1-5-21-...") and an offline import as named EventData in the
    description ("UserSid: S-1-5-21-..."). That SID names the account through
    the profile list (2026-11-12; until then every one of them was left
    unnamed). A row whose payload was not kept (an older parse: User and
    Keywords both 'N/A') carries no SID, so its ACTOR IS LEFT EMPTY and the
    caveat says so - naming the only profile on the machine would be a guess
    dressed as evidence. A SID no profile has names nobody. The User Profile
    Service rows for the same moment are attached as corroboration when present.
    """
    # One extractor, two rules (logon / logoff) - the scheduled_tasks shape.
    # Each rule declares the EID it covers in its own `requires`, so the mapping
    # comes from the rule file rather than from guessing at its activity name.
    by_eid = {}
    for rule in rules:
        for eid in (rule.get("requires", {})
                    .get("log_eids", {})
                    .get("SystemLogs", [])):
            by_eid[int(eid)] = rule
    if not by_eid:
        logger.error("UBA: winlogon rules declare no SystemLogs event IDs")
        return []

    profile_rows = _profile_service_index(ctx)
    events = []
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(
            ctx, sorted(by_eid), source_like="%Winlogon%"):
        rule = by_eid.get(eid)
        if rule is None:
            continue
        ts = normalize_ts(ts)
        sid = _winlogon_user_sid(keywords, desc)
        actor = (ctx.resolver.from_sid(sid, "the Windows sign-in record's user SID")
                 if sid else Actor())
        if actor[0] == "User":
            text = "{} {} this computer (recorded by Windows sign-in)".format(
                actor[1], "signed in to" if eid == 7001 else "signed out of")
            caveat = ""
        else:
            text = ("A user signed {} this computer (recorded by Windows sign-in, "
                    "account not named in the record)".format(
                        "in to" if eid == 7001 else "out of"))
            caveat = ("Windows does not record which account this was, so no user "
                      "is named. It proves a sign-in happened at this time."
                      if not sid else
                      "The record's account SID matches no profile on this computer, "
                      "so no user is named. It proves a sign-in happened at this time.")
        evidence = [EvidenceRef(db="logs", table="SystemLogs",
                                rowids=[rowid], count=1)]
        corroborating = _near_profile_rows(profile_rows, ts)
        confidence = CONF_LOG_ONLY
        if corroborating:
            evidence.append(EvidenceRef(
                db="logs", table="ApplicationLogs", role="corroborating",
                rowids=corroborating, count=len(corroborating)))
            confidence = CONF_CORROBORATED
        events.append(_mk(
            rule, ts, actor, text, evidence,
            confidence=confidence, ctx=ctx,
            details={"event_id": eid, "user_sid": sid},
            caveat=caveat))
    return events


_WINLOGON_SID_RE = re.compile(r"\bS-1-(?:5-21|12-1)-[\d-]+\d")


def _winlogon_user_sid(keywords, desc) -> str:
    """The UserSid of a Winlogon 7001/7002 payload, or ''.

    Keywords holds the live parser's positional payload (TSId, UserSid); an
    offline import holds a bitmask there and the named EventData in the
    description. Only an account-shaped SID is taken: the row's User column is
    the logging service (S-1-5-18), never the person."""
    for text in (keywords, desc):
        found = _WINLOGON_SID_RE.search(str(text or ""))
        if found:
            return found.group(0)
    return ""


_PROFILE_SERVICE_EIDS = (1531, 1532)
_PROFILE_DELTA_SECONDS = 120


def _profile_service_index(ctx):
    """(epoch, rowid) of User Profile Service profile load/unload rows.

    Same moments as Winlogon 7001/7002, from a different provider — used only
    to corroborate, never as a source of its own.
    """
    index = []
    for rowid, eid, ts, source, user, keywords, desc in _app_rows(
            ctx, list(_PROFILE_SERVICE_EIDS), source_like="%User Profile%"):
        epoch = epoch_seconds(normalize_ts(ts))
        if epoch is not None:
            index.append((epoch, rowid))
    index.sort()
    return index


def _near_profile_rows(index, ts):
    epoch = epoch_seconds(ts)
    if epoch is None or not index:
        return []
    return [rowid for e, rowid in index
            if abs(e - epoch) <= _PROFILE_DELTA_SECONDS]


def explicit_credentials(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []
    sign_ins = None
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4648]):
        info = log_parser.parse_payload(4648, keywords, desc)
        ts = normalize_ts(ts)
        actor = ctx.resolver.from_sid(info.get("subject_sid"), "the credential event")
        if not actor[0]:
            actor = ctx.resolver.from_account_name(
                info.get("subject_user"), "the security log")
        target = info.get("target_user", "another account")
        if actor[0] == "System" and sid_utils.is_system_account_name(target):
            continue                     # OS talking to itself — noise
        # the program that asked for the credentials (round UBA-R2, R2-1);
        # the row's account stays the record's subject
        details = {"provider": "Microsoft-Windows-Security-Auditing", "event_id": 4648,
                   "target_user": target}
        proc = str(info.get("process_name") or "").strip()
        if proc:
            details["process_path"] = proc
        # the target's account resolved to a profile (revision 2, L3): with
        # winlogon.exe asking, Windows' sign-in writes this record a moment
        # before her own sign-in, which the mark names when it follows
        named = ctx.resolver.from_account_name(target, "the credential event's target") \
            if target and target != "another account" else ("", "", "")
        target_sid = str(getattr(named, "sid", "") or "") if named[0] == "User" else ""
        followed = False
        if _person_sid(target_sid):
            details["target_sid"] = target_sid
            # only Windows' own winlogon.exe at its home is Windows' sign-in
            # (revision 3, M-2): one anywhere else gets no follow verdict.
            # Its home is the case's own System32 (revision 4, L-B, L-E)
            if _winlogon_at_home(proc, _case_rules_of(ctx)):
                if sign_ins is None:
                    sign_ins = _interactive_sign_ins(ctx)
                    run_as_hosts = _computers(ctx, "SecurityLogs", [4648])
                # her sign-in on the same computer (revision 4, register 5)
                follow = _followed_by(sign_ins, target_sid, ts, run_as_hosts.get(rowid, ""))
                if follow:
                    details["followed_by_sign_in"] = follow
                    followed = True
        # booleans the server's rendering keeps (revision 3, M-1): a SID
        # there becomes a viewer's name or a pseudonym's label
        details["target_is_person"] = _person_sid(target_sid)
        details["followed_by_target_sign_in"] = followed
        text = "{} used the credentials of account '{}' to perform an action".format(
            actor[1] or "Someone", target)
        severity = None
        # Windows' own work, routine (round D152-UBANOISE, #13): a Hyper-V or
        # WSL virtual machine's own account, and Windows' sign-in using the
        # account that signs in a moment later (its logon chain)
        program = description.app_display_name(proc) if proc else "Windows"
        if _virtual_machine_account(ctx, rule, info, actor):
            details["virtual_machine_account"] = True
            severity = SEV_ROUTINE
            text = ("'{}' signed in a virtual machine's own account ('{}', {}): Hyper-V or WSL starting a "
                    "virtual machine".format(program, target, info.get("target_domain") or "NT VIRTUAL MACHINE"))
        elif actor[0] == "System" and _sign_in_program(ctx, rule, proc):
            if sign_ins is None:
                sign_ins = _interactive_sign_ins(ctx)
                run_as_hosts = _computers(ctx, "SecurityLogs", [4648])
            chain = (_followed_by(sign_ins, target_sid, ts, run_as_hosts.get(rowid, ""))
                     if _person_sid(target_sid) else None)
            if chain:
                details["sign_in_chain"] = chain
                severity = SEV_ROUTINE
                text = ("Windows' sign-in ('{}') used the credentials of '{}' for that account's own sign-in "
                        "a moment later".format(program, target))
        events.append(_mk(
            rule, ts, actor, text,
            [EvidenceRef(db="logs", table="SecurityLogs", rowids=[rowid], count=1)],
            ctx=ctx, details=details, severity=severity))
    return events


_GUID_RE = re.compile(r"^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$", re.I)


def _virtual_machine_account(ctx, rule, info, actor=None) -> bool:
    """A 4648 whose target is a Hyper-V or WSL virtual machine's own account
    (round D152-UBANOISE, #13, and its review): all of its domain one the
    rule names (routine_target_domains, "NT VIRTUAL MACHINE"), its account a
    GUID, the subject SYSTEM, and the program asking a Hyper-V or WSL host
    (the rule's vm_host_programs) in the case's own System32."""
    domains = {str(d).strip().upper() for d in rule.get("routine_target_domains") or ["NT VIRTUAL MACHINE"]}
    domain = str(info.get("target_domain") or "").strip().upper()
    if not domain or domain not in domains:
        return False
    if not _GUID_RE.match(str(info.get("target_user") or "").strip()):
        return False
    sid = str(info.get("subject_sid") or "").strip().upper()
    if sid != "S-1-5-18" and not (actor and actor[0] == "System" and not sid):
        return False
    hosts = {str(n).strip().lower() for n in rule.get("vm_host_programs")
             or ("vmcompute.exe", "vmms.exe", "vmwp.exe", "wslservice.exe")}
    proc = str(info.get("process_name") or "")
    return ntpath_base(proc) in hosts and _in_system32(ctx, proc)


def _system_drive(ctx) -> str:
    return str(getattr(ctx, "system_drive", "") or "c:").strip().lower().rstrip("\\")[:2]


def _placed(ctx, path) -> str:
    """A program path as '<drive>:\\...' (lower case): a drive path as it
    is, a device path (\\Device\\HarddiskVolumeN\\...) by the case's volume
    map; '' for anything else - a bare name, a relative path, a device the
    map does not name, or a path with a '.' or '..' folder (the re-review:
    neither can ever be placed in System32 or a program's install folder)."""
    p = str(path or "").strip().strip('"').replace("/", "\\").lower()
    for prefix in ("\\\\?\\", "\\??\\"):
        if p.startswith(prefix):
            p = p[len(prefix):]
    placed = ""
    if len(p) > 2 and p[1] == ":" and p[2] == "\\" and p[0].isalpha():
        placed = p
    else:
        m = re.match(r"^\\device\\(harddiskvolume\d+)(\\.*)$", p)
        if m:
            volumes = {str(k).strip().lower(): str(v).strip().lower()[:2]
                       for k, v in (getattr(ctx, "volumes", None) or {}).items()}
            drive = volumes.get(m.group(1))
            placed = drive + m.group(2) if drive else ""
    if any(part.strip() in (".", "..") for part in placed.split("\\")[1:]):
        return ""
    return placed


def _in_system32(ctx, path) -> bool:
    """A program in Windows' own System32 on the case's system drive (a
    device path placed by the case's volume map)."""
    p = _placed(ctx, path)
    drive = _system_drive(ctx)
    return p.startswith(drive + "\\windows\\system32\\") and p.count("\\") == 3


def _sign_in_program(ctx, rule, proc) -> bool:
    """Windows' sign-in components (the rule's sign_in_programs: winlogon,
    lsass, svchost...) in the case's own System32."""
    names = {str(n).strip().lower() for n in rule.get("sign_in_programs")
             or ("winlogon.exe", "lsass.exe", "svchost.exe")}
    return ntpath_base(proc) in names and _in_system32(ctx, proc)


def _caller_pattern(ctx, pattern):
    """A caller pattern of the rule as a regular expression, or None.

    A pattern is a full path, lower case, with backslashes, anchored at both
    ends; in it '{sysdrive}' is the case's system drive ('c:'), '{system32}'
    its Windows\\System32, '{a|b}' one of the listed spellings, and '*' any
    characters within one folder name, never '.' or '..'. A pattern with no
    backslash is a file name, matched anywhere (round D152-UBANOISE review,
    #9). There is no placeholder for a user's profile: a folder a user can
    write to is never a known program's home (the re-review)."""
    pat = str(pattern or "").strip().lower().replace("/", "\\")
    if not pat:
        return None
    drive = _system_drive(ctx)
    out = []
    for tok in re.split(r"(\{[^}]*\}|\*)", pat):
        if tok == "*":
            out.append(r"(?!\.\.?(?:\\|$))[^\\]*")
        elif tok.startswith("{") and tok.endswith("}"):
            name = tok[1:-1]
            if name == "sysdrive":
                out.append(re.escape(drive))
            elif name == "system32":
                out.append(re.escape(drive + "\\windows\\system32"))
            elif "|" in name:
                out.append("(?:" + "|".join(re.escape(x) for x in name.split("|")) + ")")
            else:
                return None              # a placeholder this reading does not know: never matches
        elif tok:
            out.append(re.escape(tok))
    return re.compile("^" + "".join(out) + "$")


def _caller_kind(ctx, rule, caller) -> str:
    """'enumeration' for a program that lists accounts (the rule's
    enumeration_callers: net, whoami, PowerShell - by file name, anywhere),
    'benign' for a known program at its real install path that resolves
    names for its own work (benign_callers: Git for Windows' shell, esentutl,
    the browsers, Windows' services, each anchored to the case's system
    drive), else '' (round D152-UBANOISE, #9, and its review)."""
    raw = str(caller or "").strip().strip('"')
    if not raw or raw == "-":
        return ""
    name = ntpath_base(raw)
    path = _placed(ctx, raw)
    for kind, key in (("enumeration", "enumeration_callers"), ("benign", "benign_callers")):
        for pattern in rule.get(key) or ():
            rx = _caller_pattern(ctx, pattern)
            target = path if "\\" in str(pattern) or "/" in str(pattern) else name
            if rx is not None and target and rx.match(target):
                return kind
    return ""


def account_enumeration(ctx, rules) -> List[BehaviorEvent]:
    """4798 / 4799: an account's group membership was looked up. One row per
    subject, caller and hour (round UBA-R2, R2-1): the caller
    (CallerProcessName) is Windows' record of which program asked, the
    subject which account asked, so two callers in one hour are two rows,
    each keeping its own (details.process_path).

    Round D152-UBANOISE (#9): the sentence names the calling program, never
    the person (the subject is the account it ran as). A known program
    resolving names for its own work (the rule's benign_callers) is routine;
    a program that lists accounts (enumeration_callers: net, whoami,
    PowerShell) is notable; any other caller is notable past 20 lookups by
    its subject in the hour, counted across the callers that are not
    benign. A benign caller is anchored to its real install path on the
    case's system drive (the review), so its lookups are the program's own
    work however many there are: always routine, never counted."""
    rule = rules[0]
    rows = []
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4798, 4799]):
        info = log_parser.parse_payload(eid, keywords, desc)
        actor = ctx.resolver.from_sid(info.get("subject_sid"), "the lookup event")
        if not actor[0]:
            actor = ("", "", "")
        caller = str(info.get("caller_process") or "").strip()
        rows.append((rowid, normalize_ts(ts), (actor, caller, int(eid))))
    by = defaultdict(list)
    for rowid, ts, (actor, caller, eid) in rows:
        by[((actor, caller), (ts or "")[:13])].append((rowid, ts, eid))
    kinds = {caller: _caller_kind(ctx, rule, caller) for (_a, caller), _h in by}
    threshold = 20
    # the notable count is the subject's in the hour, across its callers
    # (revision 2, L6): the rows stay one per caller
    per_subject = defaultdict(int)
    for (actor, caller), hour in by:
        if kinds[caller] != "benign":
            per_subject[(actor, hour)] += len(by[((actor, caller), hour)])
    events = []
    for ((actor, caller), hour), items in by.items():
        rowids = [r for r, _, _ in items]
        kind = kinds[caller]
        if kind == "benign":
            severity = SEV_ROUTINE
        elif kind == "enumeration":
            severity = SEV_NOTABLE
        else:
            severity = SEV_NOTABLE if per_subject[(actor, hour)] > threshold else rule["severity"]
        program = "'{}'".format(ntpath_base(caller)) if caller and caller != "-" else "A program"
        details = {"provider": "Microsoft-Windows-Security-Auditing",
                   "event_ids": sorted(set(e for _, _, e in items))}
        if caller:
            details["process_path"] = caller
        if kind == "benign":
            details["caller_kind"] = kind
        text = "{} looked up user-account and group information ({} time{}{})".format(
            program, len(items), "s" if len(items) != 1 else "",
            ", running as {}".format(actor[1]) if actor[0] and actor[1] else "")
        if kind == "benign":
            text += " - a program resolving account names for its own work"
        events.append(_mk(
            rule, items[0][1], actor, text,
            [EvidenceRef(db="logs", table="SecurityLogs",
                         rowids=rowids[:50], count=len(rowids))],
            ctx=ctx, severity=severity, count=len(items), details=details))
    return events


_ACCOUNT_EVENT_VERB = {
    4720: "created the user account",
    4722: "enabled the user account",
    4724: "reset the password of",
    4725: "disabled the user account",
    4726: "deleted the user account",
    4738: "changed the user account",
}


def account_management(ctx, rules) -> List[BehaviorEvent]:
    """Account administration from the security log (authoritative): who
    created / enabled / disabled / deleted / changed accounts, and who was
    added to a group. Names both the target account affected and the subject
    who performed the action.

    Privilege escalation (added to Administrators) and account deletion are
    escalated to 'suspicious' for HR/manager review."""
    rule = rules[0]

    def _clean(name):
        return None if name in ("-", "", None) else name

    def _subject(info):
        actor = ctx.resolver.from_sid(info.get("subject_sid"), "the security log")
        if not actor[0]:
            actor = ctx.resolver.from_account_name(
                info.get("subject_user"), "the security log")
        return actor

    # Aggregate identical administrative actions (setup produces many repeats)
    # into one event: key = (verb/kind, subject_name, target, group, severity).
    groups = {}

    def _add(key, ts, rowid, make_desc, actor, severity):
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"rowids": [], "first_ts": ts, "actor": actor,
                               "severity": severity, "desc": make_desc}
        g["rowids"].append(rowid)
        if ts and (g["first_ts"] is None or ts < g["first_ts"]):
            g["first_ts"] = ts

    # Target-account events (create / enable / disable / delete / change / pwd)
    for rowid, eid, ts, user, keywords, desc in _security_rows(
            ctx, list(_ACCOUNT_EVENT_VERB)):
        info = log_parser.parse_payload(eid, keywords, desc)
        if not info:
            continue
        ts = normalize_ts(ts)
        actor = _subject(info)
        target = (ctx.resolver.username_for_sid(info.get("target_sid"))
                  or _clean(info.get("target_user")) or "an account")
        verb = _ACCOUNT_EVENT_VERB[eid]
        severity = SEV_SUSPICIOUS if eid == 4726 else SEV_NOTABLE
        key = ("acct", eid, actor[1], target)
        _add(key, ts, rowid,
             "{} {} '{}'".format(actor[1] or "Someone", verb, target),
             actor, severity)

    # Group-membership additions (4732 local, 4728 global)
    for rowid, eid, ts, user, keywords, desc in _security_rows(ctx, [4728, 4732]):
        info = log_parser.parse_payload(eid, keywords, desc)
        if not info:
            continue
        ts = normalize_ts(ts)
        actor = _subject(info)
        member = (ctx.resolver.username_for_sid(info.get("member_sid"))
                  or _clean(info.get("member_name")) or "an account")
        group = info.get("group_name") or "a group"
        admin = "admin" in group.lower()
        severity = SEV_SUSPICIOUS if admin else SEV_NOTABLE
        key = ("group", actor[1], member, group)
        _add(key, ts, rowid,
             "{} added '{}' to the '{}' group{}".format(
                 actor[1] or "Someone", member, group,
                 " — this grants administrator rights" if admin else ""),
             actor, severity)

    events = []
    for key, g in groups.items():
        n = len(g["rowids"])
        desc = g["desc"]
        if n > 1:
            desc += " ({} times)".format(n)
        events.append(_mk(
            rule, g["first_ts"], g["actor"], desc,
            [EvidenceRef(db="logs", table="SecurityLogs",
                         rowids=g["rowids"][:50], count=n)],
            ctx=ctx, severity=g["severity"], count=n,
            details={"kind": key[0]}))
    return events


import ntpath as _ntpath


def _wer_app(keywords):
    """Best-effort app / problem name from a WER 1001 payload."""
    if not keywords or keywords in ("N/A", "-"):
        return None, None
    parts = [p.strip() for p in str(keywords).split(",")]
    exe = next((p for p in parts if p.lower().endswith(".exe")), None)
    app = _ntpath.basename(exe) if exe else None
    problem = parts[2] if len(parts) > 2 and parts[2] not in ("", "-") else None
    return app, problem


def app_error(ctx, rules) -> List[BehaviorEvent]:
    """Application error / crash reports (Windows Error Reporting, App EID 1001),
    aggregated by app/problem."""
    rule = rules[0]
    buckets = defaultdict(lambda: {"rowids": [], "first_ts": None})
    for rowid, eid, ts, source, user, keywords, desc in _app_rows(ctx, [1001]):
        app, problem = _wer_app(keywords)
        label = app or problem or "an application"
        ts = normalize_ts(ts)
        b = buckets[label]
        b["rowids"].append(rowid)
        if b["first_ts"] is None or (ts and ts < b["first_ts"]):
            b["first_ts"] = ts
    events = []
    for label, b in buckets.items():
        n = len(b["rowids"])
        events.append(_mk(
            rule, b["first_ts"],
            ("Application", label, "recorded by Windows Error Reporting"),
            "An application error was reported for '{}'{}".format(
                label, " ({} times)".format(n) if n > 1 else ""),
            [EvidenceRef(db="logs", table="ApplicationLogs",
                         rowids=b["rowids"][:50], count=n)],
            ctx=ctx, count=n, app_name=label))
    return events


def _start_words(kind) -> str:
    k = str(kind or "").strip().lower()
    return {"auto start": "automatically with Windows", "demand start": "only when asked for",
            "disabled": "never (disabled)", "boot start": "with the boot loader",
            "system start": "with the system"}.get(k, k or "differently")


_SID_SHAPE = re.compile(r"^S-1-\d+(-\d+)+$", re.IGNORECASE)


def _start_type_params(keywords, desc):
    """(service, from, to, key) of a 7040 payload: the live parser's
    comma-joined param1..param4 in Keywords, or the offline parser's named
    'param1: ...; param4: ...'; '' for any not recorded. param4 is the
    service's key name (BITS), param1 its display name."""
    text = str(desc or "")
    if " | " in text:
        text = text.split(" | ", 1)[1]
    named = {}
    for chunk in text.split(";"):
        name, sep, value = chunk.partition(":")
        if sep and name.strip().lower() in ("param1", "param2", "param3", "param4"):
            named[name.strip().lower()] = value.strip()
    if named:
        return tuple(named.get("param%d" % i, "") for i in (1, 2, 3, 4))
    parts = [p.strip() for p in str(keywords or "").split(",")]
    if len(parts) == 4 and all(parts) and str(keywords).strip() not in ("N/A", "-"):
        return tuple(parts)
    return "", "", "", ""


def service_state_changed(ctx, rules) -> List[BehaviorEvent]:
    """A service's start type was changed (System EID 7040). The record's
    fourth parameter is the service's key name (BITS) and its user the SID
    of the account that asked for the change (round UBA-R2, R2-3): the row's
    account is that requester (alice's SID is her row); with none recorded,
    the Service Control Manager's record as before."""
    rule = rules[0]
    events = []
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(
            ctx, [7040], source_like="%Service Control Manager%"):
        ts = normalize_ts(ts)
        service, before, after, key = _start_type_params(keywords, desc)
        m = _START_TYPE_CHANGED.search(str(desc or ""))
        if m:
            service, before, after = m.group(1), m.group(2), m.group(3)
        if service and after:
            noun = "" if service.lower().endswith("service") else " service"
            if after.strip().lower() == "disabled":
                text = "The {}{} was disabled (it started {} before)".format(
                    service, noun, _start_words(before))
            else:
                text = "The {}{} was set to start {} (it started {} before)".format(
                    service, noun, _start_words(after), _start_words(before))
            details = {"service": service, "from": before, "to": after}
        else:
            text = "A Windows service's start type was changed"
            details = {}
        details.update({"provider": str(source or ""), "event_id": 7040})
        if key:
            details["service_key"] = key
        requester = str(user or "").strip()
        actor = ("System", "Windows", "recorded by the Service Control Manager")
        if _SID_SHAPE.match(requester):
            details["requester_sid"] = requester.upper()
            named = ctx.resolver.from_sid(requester.upper(), "the service change's requester")
            if named[0]:
                actor = named
        events.append(_mk(
            rule, ts, actor,
            text, [EvidenceRef(db="logs", table="SystemLogs", rowids=[rowid], count=1)],
            ctx=ctx, details=details))
    return events


def windows_update(ctx, rules) -> List[BehaviorEvent]:
    """WindowsUpdateClient 19 (installed) / 43 (started) / 44 (downloading),
    aggregated per day."""
    rule = rules[0]
    # per day and per writer: the source is matched by its words, so a row
    # another provider wrote never shares the Update client's (round UA's
    # third review, S1: details.provider and details.event_ids say which)
    by_day = defaultdict(list)
    for rowid, eid, ts, source, user, keywords, desc in _system_rows(
            ctx, [19, 43, 44], source_like="%WindowsUpdateClient%"):
        ts = normalize_ts(ts)
        if ts:
            by_day[(ts[:10], str(source or ""))].append((rowid, ts, eid))
    events = []
    for (day, source), items in sorted(by_day.items()):
        rowids = [r for r, _, _ in items]
        eids = sorted(set(int(e) for _, _, e in items if str(e).strip().lstrip("-").isdigit()))
        events.append(_mk(
            rule, items[0][1],
            ("System", "Windows", "recorded by the Windows Update client"),
            "Windows downloaded or installed updates ({} update event{})".format(
                len(items), "s" if len(items) != 1 else ""),
            [EvidenceRef(db="logs", table="SystemLogs",
                         rowids=rowids[:50], count=len(rowids))],
            ctx=ctx, count=len(items),
            details={"provider": source, "event_ids": eids}))
    return events
