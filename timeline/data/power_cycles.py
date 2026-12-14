"""Power cycles from the System log: sleep, hibernation, Modern Standby, Fast
Startup, shutdown and crash, each with its start, end and duration in UTC.

ONE RULE TABLE FOR TWO PRODUCTS. The desktop timeline's session lane
(timeline_bridge.getSessionData) and Crow-Eye Sentinel (its power band and
session lane) both read this module. Sentinel holds a generated copy of
this file, checked for drift, so a sleep is a sleep in both. Standard
library only, no Qt: the server imports it as it is.

WHAT THE EVENTS SAY, PROVEN ON A LIVE SYSTEM LOG (2026-11-12, a laptop with
S0 Low Power Idle, hibernation and Fast Startup; `powercfg /a`):

  Kernel-Power 42   written as the machine goes down. TargetState and
                    EffectiveState are SYSTEM_POWER_STATE (wdm.h): 1 S0, 2 S1,
                    3 S2, 4 S3, 5 S4, 6 S5. TargetState 5 was a hibernation:
                    the next Kernel-Boot 27 said BootType 2. TargetState 6
                    with EffectiveState 5 was a Fast Startup shut-down (a
                    hybrid shut-down that hibernates the kernel): the next
                    Kernel-Boot 27 said BootType 1, and no 13 or 6006 was
                    written. 2 to 4 are sleep S1 to S3 (S3 is not supported
                    on that laptop, so this one comes from the enum alone).
  Kernel-Power 107  "resumed": stamped 3 to 9 seconds after the 42 on every
                    one of 12 cycles, when the true wake was hours later; the
                    clock is not yet resynchronised when it is written. It is
                    never a wake time here, only a sign that a resume came.
  Power-Troubleshooter 1   SleepTime and WakeTime (UTC), and TargetState: the
                    true span of the cycle, written a second after the resume.
  Kernel-Boot 27    BootType 0 a cold boot, 1 a Fast Startup boot, 2 a resume
                    from hibernation.
  Kernel-Power 506 / 507   Modern Standby (S0 low power idle) entered and
                    left; 507's DurationInUs is the span.
  Kernel-Power 109, Kernel-General 13, EventLog 6006   a shut-down (6006 is
                    stamped first, 109 and 13 seconds later); the boot that
                    ends it is Kernel-General 12 and Kernel-Boot 27 at the
                    same second, EventLog 6005 tens of seconds after.
  Kernel-Power 41, EventLog 6008   written at the boot after a crash or power
                    loss. When the machine went down is not recorded (6008's
                    time is the EventLog service's last heartbeat, in local
                    time), so a crash has an end and no start. 41's
                    SleepInProgress is the S-state a sleep was in when it
                    happened.

Event ID 1 and 27 are written by many providers (Kernel-General 1 is a clock
change, 437 of them in five months on that laptop, and the desktop drew each
as a wake); every rule here names its provider and a row is taken only with it.

THE FIELDS. A live parse (WinLog_Claw) keeps the event's inserts in Keywords,
comma-joined in their declared order; an offline parse (offline_WinLog_Claw)
keeps them in EventDescription as "Name: value; ..." after the catalogue text.
`field` reads the named form first and the position second.

THE ANSWER (`read`): {"cycles": [...], "boots": [...], "orphans": [...]}. A
cycle is {kind, state, start, end, seconds, power_state, boot_type,
start_event, end_event, end_exact, ended_by, reason}; times are epoch seconds
(UTC), None when not recorded. Cycles never overlap and one cycle is one entry
however many events describe it.
"""

import datetime as _dt
import re as _re

POWER_STATES = {1: "S0", 2: "S1", 3: "S2", 4: "S3", 5: "S4", 6: "S5"}
BOOT_TYPES = {0: "cold", 1: "fast_startup", 2: "hibernate_resume"}

SLEEP, HIBERNATE, STANDBY = "sleep", "hibernate", "modern_standby"
FAST_STARTUP, SHUTDOWN, CRASH = "fast_startup", "shutdown", "crash"
KINDS = (SLEEP, HIBERNATE, STANDBY, FAST_STARTUP, SHUTDOWN, CRASH)
# What each kind leaves the machine in while it lasts.
STATE = {SLEEP: "asleep", HIBERNATE: "asleep", STANDBY: "asleep",
         FAST_STARTUP: "off", SHUTDOWN: "off", CRASH: "off"}
LABELS = {SLEEP: "Sleep", HIBERNATE: "Hibernation", STANDBY: "Modern Standby",
          FAST_STARTUP: "Fast Startup shut-down", SHUTDOWN: "Shut down",
          CRASH: "Crash or power loss"}
# The words of a cycle's start and end, for a tick or a dot.
ENTER_WORDS = {SLEEP: "went to sleep", HIBERNATE: "hibernated",
               STANDBY: "went into Modern Standby",
               FAST_STARTUP: "shut down with Fast Startup",
               SHUTDOWN: "shut down", CRASH: "stopped without a shut-down"}
EXIT_WORDS = {SLEEP: "woke from sleep", HIBERNATE: "resumed from hibernation",
              STANDBY: "left Modern Standby",
              FAST_STARTUP: "started (Fast Startup)", SHUTDOWN: "started",
              CRASH: "started after a crash or power loss"}

# The rule table: (provider, event id) -> (role, {field: insert position}).
# The provider is the event's provider name without "Microsoft-Windows-".
RULES = {
    ("Kernel-Power", 42): ("enter", {"TargetState": 0, "EffectiveState": 1,
                                     "Reason": 2}),
    ("Kernel-Power", 107): ("resume", {"TargetState": 0,
                                       "EffectiveState": 1}),
    ("Power-Troubleshooter", 1): ("wake_record", {
        "SleepTime": 0, "WakeTime": 1, "TargetState": 10,
        "EffectiveState": 11}),
    ("Kernel-Power", 506): ("standby_enter", {"Reason": 0}),
    ("Kernel-Power", 507): ("standby_exit", {"DurationInUs": 5}),
    ("Kernel-Boot", 27): ("boot", {"BootType": 0}),
    ("Kernel-General", 12): ("boot", {}),
    ("EventLog", 6005): ("boot", {}),
    ("Kernel-Power", 109): ("shutdown", {}),
    ("Kernel-General", 13): ("shutdown", {}),
    ("EventLog", 6006): ("shutdown", {}),
    ("Kernel-Power", 41): ("crash", {"SleepInProgress": 5}),
    ("EventLog", 6008): ("crash", {}),
}
EVENT_IDS = sorted(set(i for _p, i in RULES))

# Events of one moment: a boot writes 27 and 12 at one second and 6005 up to
# a minute later; a shut-down 6006, 109 and 13 within seconds.
CLUSTER_SECONDS = 300
# How far a wake record's SleepTime may sit from the 42 it belongs to (the
# live log: 0.2 to 6 seconds before it).
PAIR_SECONDS = 300


def provider_key(source):
    """'Microsoft-Windows-Kernel-Power' -> 'kernel-power'; '' for none."""
    text = str(source or "").strip().lower()
    if text.startswith("microsoft-windows-"):
        text = text[len("microsoft-windows-"):]
    return text


_RULE_BY_KEY = dict(((p.lower(), i), (p, r)) for (p, i), r in RULES.items())


def rule(source, event_id):
    """((provider, id), (role, fields)) for a row, or (None, None)."""
    try:
        eid = int(event_id)
    except (TypeError, ValueError):
        return None, None
    got = _RULE_BY_KEY.get((provider_key(source), eid))
    if got is None:
        return None, None
    return (got[0], eid), got[1]


def epoch(value):
    """Epoch seconds (UTC) from the parsers' times: "2026-06-12 08:35:08",
    with a T, a fraction of up to 7 digits, a Z or an offset; a naive time is
    UTC. None for anything else, and for FILETIME zero (1601)."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.timestamp()
    # the classic API puts direction marks (U+200E) inside some inserts
    text = _re.sub(r"[^0-9T:\-\.Z+ ]", "", str(value)).strip()
    m = _re.match(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})"
                  r"(\.\d+)?\s*(Z|[+\-]\d{2}:?\d{2})?$", text)
    if not m or m.group(1) == "1601":
        return None
    frac = float("0" + m.group(7)) if m.group(7) else 0.0
    try:
        when = _dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                            int(m.group(4)), int(m.group(5)), int(m.group(6)),
                            tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    at = when.timestamp() + frac
    zone = m.group(8)
    if zone and zone != "Z":
        sign = -1 if zone[0] == "-" else 1
        digits = zone[1:].replace(":", "")
        at -= sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    return at


def iso(at):
    """'YYYY-MM-DD HH:MM:SS' (UTC) for epoch seconds, None for None."""
    if at is None:
        return None
    return _dt.datetime.fromtimestamp(at, _dt.timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S")


def field(row, name, position=None):
    """One field of an event: "Name: value" or "Name=value" in its
    EventDescription (the offline parse), else insert `position` of its
    Keywords (the live parse). None when neither has it."""
    desc = str(row.get("EventDescription") or "")
    if name in desc:
        m = _re.search(r"(?:^|[|;,]\s*)" + _re.escape(name) +
                       r"\s*[:=]\s*([^;|]*)", desc)
        if m:
            return m.group(1).strip()
    if position is None:
        return None
    words = str(row.get("Keywords") or "")
    if not words or words == "N/A":
        return None
    parts = words.split(",")
    if position < len(parts):
        value = parts[position].strip()
        return value if value != "" else None
    return None


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def kind_of_state(target, effective):
    """The kind of a sleep from Kernel-Power 42's (or a wake record's)
    TargetState and EffectiveState."""
    if target == 6:
        return FAST_STARTUP if effective == 5 else SHUTDOWN
    state = effective if effective in (2, 3, 4, 5) else target
    if state == 5:
        return HIBERNATE
    if state in (2, 3, 4):
        return SLEEP
    if state == 1:
        return STANDBY
    return SLEEP


def event_type(row):
    """The word for one event's dot on a timeline, read with its provider
    and fields: 'sleep', 'hibernate', 'fast_startup', 'modern_standby',
    'modern_standby_exit', 'wake', 'resume', 'power_on', 'power_off',
    'unexpected_shutdown'; None for a row that is no power event (a clock
    change is Kernel-General 1, not a wake)."""
    key, got = rule(row.get("Source"), row.get("EventID"))
    if key is None:
        return None
    role, fields = got
    if role == "enter":
        return kind_of_state(_int(field(row, "TargetState", 0)),
                             _int(field(row, "EffectiveState", 1)))
    if role == "boot":
        bt = _int(field(row, "BootType", 0)) if key[1] == 27 else None
        return {1: "fast_startup_boot", 2: "hibernate_resume"}.get(
            bt, "power_on")
    return {"resume": "resume", "wake_record": "wake",
            "standby_enter": STANDBY, "standby_exit": "modern_standby_exit",
            "shutdown": "power_off", "crash": "unexpected_shutdown"}[role]


def events(rows):
    """The power events among `rows` (dicts with EventID, Source,
    EventTimestampUTC, Keywords, EventDescription), in time order, each
    {at, role, key, f: {field: value}, i: its index in rows}."""
    out = []
    for i, row in enumerate(rows):
        key, got = rule(row.get("Source"), row.get("EventID"))
        if key is None:
            continue
        at = epoch(row.get("EventTimestampUTC"))
        if at is None:
            continue
        role, fields = got
        f = dict((name, field(row, name, pos)) for name, pos in fields.items())
        rec = _int(row.get("RecordNumber"))
        out.append({"at": at, "role": role, "key": key, "f": f, "i": i,
                    "rec": rec if rec is not None else -1})
    # time, then the log's own order: a 507 and the next 506 are often
    # written in one second, and the second alone cannot order them
    out.sort(key=lambda e: (e["at"], e["rec"], e["i"]))
    return out


def _label(key):
    return "%s %d" % key


def _cycle(kind, start, start_event, power_state=None):
    return {"kind": kind, "state": STATE[kind], "start": start, "end": None,
            "seconds": None, "power_state": power_state, "boot_type": None,
            "start_event": start_event, "end_event": None, "end_exact": False,
            "ended_by": None, "reason": None, "resumed": False}


def _close(c, at, end_event, exact, ended_by=None):
    c["end"] = at
    c["end_event"] = end_event
    c["end_exact"] = bool(exact)
    if ended_by:
        c["ended_by"] = ended_by


def read(rows):
    """{"cycles": [...], "boots": [epoch...], "orphans": [...]}: every power
    cycle in `rows`, in time order (see the module's words)."""
    evs = events(rows)
    cycles, boots, orphans = [], [], []
    sleep = None        # an open 42 (sleep, hibernate or Fast Startup)
    standby = None      # an open 506
    down = None         # an open shut-down (109, 13, 6006)
    last_boot = None    # the time of the last boot cluster
    awaiting = None     # a cycle a boot closed whose wake record may follow

    def push(c):
        cycles.append(c)
        return c

    for e in evs:
        at, role, key, f = e["at"], e["role"], e["key"], e["f"]
        if role == "enter":
            t, eff = _int(f.get("TargetState")), _int(f.get("EffectiveState"))
            kind = kind_of_state(t, eff)
            if standby is not None:
                # standby that turned into hibernation: 507 is written first
                # when it is written at all
                _close(standby, at, _label(key), False, "next_event")
                standby = None
            if sleep is not None:
                # a second enter with no wake between: when it woke is not
                # recorded, only that it was up again by now
                _close(sleep, at, _label(key), False, "next_event")
                sleep = None
            if down is not None and kind == FAST_STARTUP and \
                    at - down["start"] <= CLUSTER_SECONDS:
                down.update(kind=FAST_STARTUP, state=STATE[FAST_STARTUP],
                            power_state=POWER_STATES.get(t))
                sleep, down = down, None
                continue
            if down is not None:
                _close(down, at, _label(key), False, "next_event")
                down = None
            sleep = push(_cycle(kind, at, _label(key), POWER_STATES.get(t)))
            sleep["effective_state"] = POWER_STATES.get(eff)
            sleep["reason"] = _int(f.get("Reason"))
            awaiting = None
        elif role == "resume":
            if sleep is not None:
                sleep["resumed"] = True
            else:
                orphans.append({"at": at, "event": _label(key),
                                "why": "a resume with no sleep before it"})
        elif role == "wake_record":
            slept, woke = epoch(f.get("SleepTime")), epoch(f.get("WakeTime"))
            target = _int(f.get("TargetState"))
            eff = _int(f.get("EffectiveState"))
            mine = None
            if sleep is not None and (slept is None or
                                      slept <= sleep["start"] + PAIR_SECONDS):
                mine, sleep = sleep, None
            elif awaiting is not None and slept is not None and \
                    abs(slept - awaiting["start"]) <= PAIR_SECONDS:
                mine = awaiting
            if mine is not None:
                if slept is not None and woke is not None and woke >= slept:
                    mine["start"] = min(mine["start"], slept)
                    if mine.get("ended_by") in ("next_event", "boot"):
                        mine["ended_by"] = None
                    _close(mine, woke, _label(key), True)
                elif mine["end"] is None:
                    _close(mine, at, _label(key), False)
                awaiting = None
            elif slept is not None and woke is not None and woke >= slept:
                # its 42 is not held (rolled out of the log): the wake record
                # alone says when, and what state
                c = push(_cycle(kind_of_state(target, eff), slept, None,
                                POWER_STATES.get(target)))
                _close(c, woke, _label(key), True)
                c["from"] = "wake_record_only"
            else:
                orphans.append({"at": at, "event": _label(key),
                                "why": "a wake record with no times"})
        elif role == "standby_enter":
            if standby is not None:
                _close(standby, at, _label(key), False, "next_event")
            if sleep is not None and sleep["resumed"]:
                # up again: the sleep ended by now; its wake record may follow
                _close(sleep, at, _label(key), False, "next_event")
                awaiting, sleep = sleep, None
            standby = push(_cycle(STANDBY, at, _label(key), "S0"))
            standby["reason"] = _int(f.get("Reason"))
        elif role == "standby_exit":
            late = [c for c in cycles[-3:] if c["kind"] == STANDBY and
                    c["end"] is not None and not c["end_exact"] and
                    c.get("ended_by") == "next_event" and
                    0 <= at - c["end"] <= CLUSTER_SECONDS]
            if standby is not None:
                _close(standby, at, _label(key), True)
                standby = None
            elif late:
                # a 6006 or a 42 stamped a moment before this 507 closed it
                # first; the 507 is its true end
                late[-1]["ended_by"] = None
                _close(late[-1], at, _label(key), True)
            else:
                us = _int(f.get("DurationInUs"))
                floor = max([c["end"] for c in cycles if c["end"] is not None]
                            or [None]) if cycles else None
                if us is not None and us > 0:
                    start = at - us / 1e6
                    if floor is not None and start < floor:
                        start = floor
                    if start < at:
                        c = push(_cycle(STANDBY, start, None, "S0"))
                        _close(c, at, _label(key), True)
                        c["from"] = "exit_only"
                        continue
                orphans.append({"at": at, "event": _label(key),
                                "why": "left Modern Standby with no entry"})
        elif role == "shutdown":
            if standby is not None:
                # left standby by this time at the latest
                _close(standby, at, _label(key), False, "next_event")
                standby = None
            if down is not None and at - down["start"] <= CLUSTER_SECONDS:
                continue                       # the same shut-down
            if sleep is not None:
                if sleep["kind"] == FAST_STARTUP and at - sleep["start"] <= \
                        CLUSTER_SECONDS:
                    continue                   # written with its 42
                _close(sleep, at, _label(key), False, "next_event")
                sleep = None
            if down is not None:
                _close(down, at, _label(key), False, "next_event")
            down = push(_cycle(SHUTDOWN, at, _label(key), "S5"))
            awaiting = None
        elif role == "boot":
            bt = _int(f.get("BootType")) if key == ("Kernel-Boot", 27) \
                else None
            if last_boot is not None and at - last_boot <= CLUSTER_SECONDS \
                    and sleep is None and down is None:
                # the same boot (27 and 12 at one second, 6005 later)
                if bt is not None and awaiting is not None:
                    awaiting["boot_type"] = BOOT_TYPES.get(bt)
                continue
            last_boot = at
            boots.append(at)
            if standby is not None:
                # a boot ends whatever the machine was in: it was not on
                _close(standby, at, _label(key), False, "boot")
                standby = None
            target = down if down is not None else sleep
            if target is None:
                if bt is not None and awaiting is not None and                         awaiting["end"] is not None and                         at - awaiting["end"] <= CLUSTER_SECONDS:
                    # the resume's own boot, after its standby closed it
                    awaiting["boot_type"] = BOOT_TYPES.get(bt)
                    if bt == 1:
                        awaiting.update(kind=FAST_STARTUP,
                                        state=STATE[FAST_STARTUP])
                    elif bt == 2:
                        awaiting.update(kind=HIBERNATE, state=STATE[HIBERNATE])
                continue
            if bt == 1:
                target.update(kind=FAST_STARTUP, state=STATE[FAST_STARTUP])
            elif bt == 2 and target["kind"] != HIBERNATE:
                target.update(kind=HIBERNATE, state=STATE[HIBERNATE])
            elif bt == 0 and target is sleep:
                # a cold boot after a sleep: it never resumed (power was lost
                # or the hibernation was discarded)
                target["ended_by"] = "cold_boot"
            if bt is not None:
                target["boot_type"] = BOOT_TYPES.get(bt)
            _close(target, at, _label(key), True, target.get("ended_by"))
            if target is sleep:
                sleep = None
                awaiting = target
            else:
                down = None
                awaiting = target if target["kind"] != SHUTDOWN else None
        elif role == "crash":
            sip = _int(f.get("SleepInProgress"))
            boot_at = last_boot if last_boot is not None and \
                at - last_boot <= CLUSTER_SECONDS else at
            prior = [c for c in cycles if c["kind"] == CRASH and
                     abs(c["end"] - boot_at) <= CLUSTER_SECONDS]
            if prior:
                if sip:
                    prior[0]["power_state"] = POWER_STATES.get(sip)
                continue                       # 41 and 6008: one crash
            for c in (sleep, down, standby):
                if c is not None:
                    _close(c, boot_at, _label(key), False, "crash")
            # a cycle the boot already closed, when the crash says it was the
            # sleep that never came back
            for c in reversed(cycles):
                if c["end"] is not None and abs(c["end"] - boot_at) <= \
                        CLUSTER_SECONDS and c["kind"] != CRASH:
                    if c.get("ended_by") in (None, "cold_boot", "boot") and \
                            (sip or c.get("ended_by") == "cold_boot"):
                        c["ended_by"] = "crash"
                    break
            sleep = down = standby = None
            awaiting = None
            c = push(_cycle(CRASH, None, None, POWER_STATES.get(sip)
                            if sip else None))
            _close(c, boot_at, _label(key), True)
            c["sleep_in_progress"] = POWER_STATES.get(sip) if sip else None
    # what is still open stays open: its end is not recorded yet
    cycles.sort(key=lambda c: (c["start"] if c["start"] is not None
                               else c["end"]))
    # never two cycles over one moment: a cycle ends where the next begins
    real = [c for c in cycles if c["start"] is not None]
    dropped = []
    k = 0
    while k + 1 < len(real):
        a, b = real[k], real[k + 1]
        if a["end"] is None or a["end"] > b["start"]:
            if a["end"] is None or not a["end_exact"]:
                _close(a, b["start"], b["start_event"], False,
                       a.get("ended_by") or "next_event")
            else:
                # the earlier cycle's end is exact (a wake record's WakeTime):
                # what began inside it is the resume's own, kept after it
                b["start"] = a["end"]
                b["clipped"] = True
                if b["end"] is not None and b["end"] <= b["start"]:
                    dropped.append(b)
                    del real[k + 1]
                    continue
        k += 1
    cycles = [c for c in cycles if not any(c is d for d in dropped)]
    for c in cycles:
        if c["start"] is not None and c["end"] is not None:
            c["seconds"] = max(0.0, c["end"] - c["start"])
    return {"cycles": cycles, "boots": boots, "orphans": orphans}


def session_bands(cycles, until=None):
    """The desktop session lane's bands for the power cycles: one band per
    cycle of its kind ('sleep', 'hibernate', 'modern_standby',
    'fast_startup', 'shutdown'), and 'power' (on) between them. Times are
    epoch seconds; `end` None is a band still open (or `until`)."""
    out = []
    real = [c for c in cycles if c["start"] is not None]
    for c in real:
        out.append({"start": c["start"], "end": c["end"], "type": c["kind"],
                    "start_event": c["start_event"] or c["kind"],
                    "end_event": c["end_event"] or "ongoing",
                    "is_dirty": c.get("ended_by") == "crash",
                    "power_state": c.get("power_state"),
                    "boot_type": c.get("boot_type"),
                    "end_exact": c.get("end_exact"),
                    "ended_by": c.get("ended_by"),
                    "seconds": c.get("seconds")})
    crashes = sorted(c["end"] for c in cycles if c["kind"] == CRASH)
    # on: from each end to the next start; an on stretch a crash cut has
    # the crash's boot as its end, dirty, as the lane always drew it
    ends = sorted([c for c in real if c["end"] is not None and
                   c["kind"] != STANDBY or c["end"] is not None],
                  key=lambda c: c["end"])
    starts = sorted(real, key=lambda c: c["start"])
    for c in ends:
        nxt = [s for s in starts if s["start"] >= c["end"] and s is not c]
        nxt = nxt[0]["start"] if nxt else None
        cut = [x for x in crashes if x > c["end"] and (nxt is None or
                                                       x <= nxt)]
        if cut:
            out.append({"start": c["end"], "end": cut[0], "type": "power",
                        "start_event": c["end_event"],
                        "end_event": "unexpected_shutdown", "is_dirty": True})
            continue
        end = nxt if nxt is not None else until
        if end is not None and end - c["end"] < 1:
            continue                           # on for less than a second
        out.append({"start": c["end"], "end": end, "type": "power",
                    "start_event": c["end_event"],
                    "end_event": "next_cycle" if nxt is not None
                    else "ongoing", "is_dirty": False})
    out.sort(key=lambda b: b["start"])
    return out
