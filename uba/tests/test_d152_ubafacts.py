"""Round D152-UBAFACTS: views that reported wrong facts on a real case.

One synthetic fixture per finding of the audit:
  #2  sessions never run across a restart or a crash, and the Workday reads
      the Sign-ins view's own sessions;
  #3  a sign-in checked again within seconds is a re-authentication of the
      sitting, not a new session, a sign-out or an unlock;
  #4  the day card's sign-in words are in time order and name the restarts;
  #6  the AI agent page's figures under a day are that day's;
  #7  Replay the day gets the whole day, the routine thinned evenly;
  #14 the Workday's first and last activity come from every record a person
      made, not SRUM's alone;
  #15 the day card and the Workday count "needs review" alike;
  #17 a correlation match's line reads as English, with its reason in slim.
The review of the round (R1-R7) adds: the bound of a sitting after a
re-authentication, browser rows no person made, the type-7 rule by account,
Replay's ceiling, same-second and cancelled boundaries, and old stores.

Locked on 2026-12-13 by the round's test author, whole, by uba/tests/D152-UBAFACTS-LOCK.sha256;
the terms are uba/tests/D152-UBAFACTS-TEST-CONTRACT.md. A locked test changes only through its
test author.
"""

import json
import sqlite3
import types
from datetime import datetime, timedelta

import pytest

from uba.engine import story_digest, workday
from uba.engine.sessions import SessionBuilder
from uba.utils.db_access import DbPool

D = "2026-11-12 "
SID = "S-1-5-21-111-222-333-1001"
EGYPT = {"known": True, "offset_minutes": 120, "name": "Egypt Standard Time", "kind": "machine"}

OFF_4624 = ("SubjectUserSid: S-1-5-18; SubjectUserName: PC$; SubjectDomainName: WG; "
            "SubjectLogonId: 0x3e7; TargetUserSid: " + SID + "; "
            "TargetUserName: Analyst; TargetDomainName: PC; TargetLogonId: {}; "
            "LogonType: {}; WorkstationName: PC")
OFF_4634 = ("TargetUserSid: " + SID + "; TargetUserName: Analyst; "
            "TargetDomainName: PC; TargetLogonId: {}; LogonType: {}")
OFF_4647 = ("TargetUserSid: " + SID + "; TargetUserName: Analyst; "
            "TargetDomainName: PC; TargetLogonId: {}")
OFF_LOCK = ("TargetUserSid: " + SID + "; TargetUserName: Analyst; "
            "TargetDomainName: PC; TargetLogonId: {}; SessionId: 1")


SID2 = "S-1-5-21-111-222-333-1002"


def _as(words, user=None):
    """An event's words for another account, `user` (its SID is SID2)."""
    return words if user is None else words.replace(SID, SID2).replace("Analyst", user)


def _sessions(tmp_path, security, system=()):
    """SessionBuilder over a Log_Claw.db of `security` rows (eid, ts, logon id,
    logon type[, another account's name]) and `system` rows (eid, ts,
    source)."""
    conn = sqlite3.connect(str(tmp_path / "Log_Claw.db"))
    conn.executescript("""
        CREATE TABLE SecurityLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, TaskCategory TEXT, EventDescription TEXT);
        CREATE TABLE SystemLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, EventDescription TEXT);
    """)
    words = {4624: OFF_4624, 4634: OFF_4634, 4647: OFF_4647, 4800: OFF_LOCK, 4801: OFF_LOCK}
    conn.executemany("INSERT INTO SecurityLogs (EventID, EventTimestampUTC, Keywords, EventDescription) "
                     "VALUES (?,?,?,?)",
                     [(r[0], r[1], "0x8020000000000000", _as(words[r[0]].format(r[2], r[3]), *r[4:]))
                      for r in security])
    conn.executemany("INSERT INTO SystemLogs (EventID, Source, EventTimestampUTC, EventDescription) "
                     "VALUES (?,?,?,?)", [(eid, src, ts, "") for eid, ts, src in system])
    conn.commit()
    conn.close()
    pool = DbPool(str(tmp_path))
    try:
        return SessionBuilder(pool).build()
    finally:
        pool.close()


def bare(**changes):
    """A Workday day input with nothing but what the test gives it."""
    inp = {"day": "2026-11-12", "account": "Analyst", "machine": "PC", "zone": dict(EGYPT),
           "sessions": [], "locks": [], "input": [], "events": [], "settings": {}}
    inp.update(changes)
    return inp


def ev(eid, ts, rule, activity, severity="routine", user=True, **details):
    row = {"event_id": eid, "rule_id": rule, "activity": activity, "ts_start": ts, "ts_end": ts,
           "severity": severity, "description": "%s at %s" % (rule, ts), "aggregate_count": 1,
           "actor_type": "User" if user else "System", "actor_name": "Analyst" if user else "SYSTEM",
           "actor_sid": SID if user else "S-1-5-18", "details": details}
    return row


def power(eid, ts, event_id):
    return ev(eid, ts, "boot_shutdown", "boot_shutdown", user=False, event_id=event_id,
              transition="start" if event_id == 6005 else "stop")


def line(w, lid):
    return next(l for l in w["lines"] if l["id"] == lid)


# ----------------------------------------------------------------------- #2
def test_2_a_sign_in_after_a_crash_is_a_new_session(tmp_path):
    """Signed out 12:00:00, the machine crashed and came up (Kernel-Power 41
    and EventLog 6005 at 12:02), signed in again at 12:03:30: within
    CHAIN_GAP_SECONDS of the sign-out, so rel-0152-final chained the two into
    one sitting across the crash. A sitting never runs across a start-up."""
    index = _sessions(tmp_path, [(4624, D + "09:00:00", "0xa1", 2), (4634, D + "12:00:00", "0xa1", 2),
                                 (4624, D + "12:03:30", "0xa2", 2)],
                      [(41, D + "12:02:00", "Microsoft-Windows-Kernel-Power"),
                       (6005, D + "12:02:05", "EventLog")])
    assert [(s.start_ts, s.end_ts) for s in index.sessions] == [
        (D + "09:00:00", D + "12:00:00"), (D + "12:03:30", None)]
    assert index.sessions[0].pauses == []


def test_2_a_winlogon_sitting_ends_at_the_next_start_up(tmp_path):
    """An open sitting (no sign-out) bounded by the machine's next start: its
    annotation bound is the crash, not the next sign-in or the last record."""
    index = _sessions(tmp_path, [(4624, D + "09:00:00", "0xa1", 2), (4624, D + "12:03:30", "0xa2", 2)],
                      [(41, D + "11:00:00", "Microsoft-Windows-Kernel-Power")])
    assert len(index.sessions) == 2
    assert index.sessions[0].context_end_ts == D + "11:00:00"


def test_2_the_workday_never_chains_across_a_restart():
    """The Workday chained raw sign-ins itself: a sign-out at 12:00 and a
    sign-in at 12:03 were one sitting on the Workday even with a restart
    between them (the Sign-ins view said two)."""
    w = workday.build_workday(bare(
        sessions=[{"account": "Analyst", "start": D + "09:00:00", "end": D + "12:00:00", "end_basis": "logoff"},
                  {"account": "Analyst", "start": D + "12:03:30", "end": None, "end_basis": "open"}],
        events=[power("p1", D + "12:00:30", 1074), power("p2", D + "12:01:00", 6006),
                power("p3", D + "12:02:30", 6005)]))
    assert [(s["start"], s["end"]) for s in w["sessions"]] == [
        (D + "09:00:00", D + "12:00:00"), (D + "12:03:30", None)]
    assert w["sessions"][0]["pauses"] == []


def test_2_the_workday_reads_the_engines_sessions_as_they_are():
    """workday_input sends the engine's own sessions ("sessions_built"): the
    Workday tells exactly those, and an open sitting a restart ended says so
    instead of "still signed in at the last record"."""
    w = workday.build_workday(bare(
        sessions_built=True,
        sessions=[{"account": "Analyst", "start": "2026-08-04 23:49:29", "end": None, "end_basis": "open",
                   "is_open": True, "bound": "2026-08-12 00:57:47"},     # over months before the day
                  {"account": "Analyst", "start": D + "06:00:00", "end": None, "end_basis": "open",
                   "is_open": True, "bound": D + "08:00:00"},
                  # a token in its own second: the engine's session, told as it is
                  {"account": "Analyst", "start": D + "08:05:00", "end": D + "08:05:00",
                   "end_basis": "same-second"},
                  {"account": "Analyst", "start": D + "09:00:00", "end": None, "end_basis": "open",
                   "is_open": True}],
        power=[power("p1", D + "08:00:00", 1074), power("p2", D + "08:00:30", 6006),
               power("p3", D + "08:02:00", 6005)],
        input=[{"app": "notepad.exe", "start": D + "06:30:00", "end": D + "07:00:00", "keyboard_s": 300,
                "mouse_s": 100, "focus_s": 1800, "fg": True}]))
    assert len(w["sessions"]) == 3
    assert w["sessions"][0]["start"] == D + "06:00:00"
    assert w["sessions"][0]["ended_by"] == {"kind": "restart", "at": D + "08:00:00"}
    assert "the computer restarted at 10:00 AM" in line(w, "hours")["text"]


def test_2_the_workday_names_the_restart_after_a_sign_out():
    """12-09 of the real case: signed out 12:14 (machine time), the computer
    restarted, signed in 12:17."""
    w = workday.build_workday(bare(
        sessions_built=True,
        sessions=[{"account": "Analyst", "start": "2026-11-10 07:15:04", "end": D + "10:14:11",
                   "end_basis": "winlogon"},
                  {"account": "Analyst", "start": D + "10:17:35", "end": None, "end_basis": "open",
                   "is_open": True}],
        power=[power("p1", D + "10:14:07", 1074), power("p2", D + "10:14:49", 6006),
               power("p3", D + "10:15:37", 6005), power("p4", D + "10:16:04", 1074),
               power("p5", D + "10:16:04", 6006), power("p6", D + "10:16:48", 6005)]))
    assert ("Already signed in when the day began; signed out at 12:14 PM; the computer restarted at "
            "12:14 PM; the computer restarted at 12:16 PM; signed in at 12:17 PM") in line(w, "hours")["text"]


# ----------------------------------------------------------------------- #3
def test_3_a_re_authentication_is_no_new_session_and_no_unlock(tmp_path):
    """The real case: signed in (type 11) at 11:51:54; at 11:52:12 a type 11
    and a type 7 sign-in, and a 4634 for all four LogonIds in the same second,
    no lock auditing. rel-0152-final: two sessions, and an "unlock". It is one
    sitting with Windows checking the account again."""
    index = _sessions(tmp_path, [
        (4624, D + "11:51:54", "0x191b67", 11), (4624, D + "11:51:54", "0x191a0e", 11),
        (4624, D + "11:52:12", "0x41a2a3", 11), (4624, D + "11:52:12", "0x41a22d", 11),
        (4624, D + "11:52:12", "0x41b2bf", 7), (4624, D + "11:52:12", "0x41b1aa", 7),
        (4634, D + "11:52:12", "0x41a2a3", 11), (4634, D + "11:52:12", "0x41a22d", 11),
        (4634, D + "11:52:12", "0x41b2bf", 7), (4634, D + "11:52:12", "0x41b1aa", 7)])
    assert len(index.sessions) == 1
    s = index.sessions[0]
    assert s.start_ts == D + "11:51:54" and s.is_open
    assert s.unlocks == []
    assert [r["ts"] for r in s.reauths] == [D + "11:52:12", D + "11:52:12"]
    assert {r["logon_type"] for r in s.reauths} == {"11", "7"}


def test_3_with_lock_auditing_an_unlock_needs_a_lock(tmp_path):
    """Where the case records the account's locks, a type 7 after a 4800 is an
    unlock; a type 7 with no lock open before it is a re-authentication."""
    index = _sessions(tmp_path, [
        (4624, D + "08:00:00", "0xa1", 2),
        (4800, D + "10:00:00", "0xa1", ""), (4624, D + "10:20:00", "0xa2", 7),
        (4801, D + "10:20:01", "0xa1", ""),
        (4624, D + "13:00:00", "0xa3", 7)])
    assert len(index.sessions) == 1
    s = index.sessions[0]
    assert s.unlocks == [D + "10:20:00"]
    assert [r["ts"] for r in s.reauths] == [D + "13:00:00"]


# ----------------------------------------------------------------------- #4
def _card_rows():
    """12-12 of the real case, in UTC (Egypt is UTC+2): signed out 09:14:18,
    shut down 09:15, started 11:51, signed in 11:51:54, re-authenticated
    11:52:12 (a sign-in with its sign-out in the same second), restarted
    14:00 - 14:02, signed in 14:03."""
    return [ev("o1", D + "09:14:18", "logoff", "logoff"),
            power("p1", D + "09:15:00", 1074), power("p2", D + "09:15:30", 6006),
            power("p3", D + "11:51:00", 6005),
            ev("i1", D + "11:51:54", "interactive_logon", "logon", logon_type="11"),
            ev("i2", D + "11:52:12", "interactive_logon", "logon", logon_type="11"),
            ev("o2", D + "11:52:12", "logoff", "logoff"),
            power("p4", D + "14:00:00", 1074), power("p5", D + "14:00:20", 6006),
            power("p6", D + "14:02:00", 6005),
            ev("i3", D + "14:03:00", "interactive_logon", "logon", logon_type="2")]


def _times(text):
    import re
    return re.findall(r"\b(\d\d:\d\d)\b", text)


def test_4_the_day_card_tells_sign_ins_in_time_order_with_the_restarts():
    """rel-0152-final: "first signed in at 13:51, signed out at 11:14 and in
    again at 13:52" - out of order, the re-authentication told as a sign-in,
    no restart named."""
    sessions = [{"username": "Analyst", "start_ts": "2026-11-11 08:00:00", "end_ts": D + "09:14:18",
                 "end_basis": "logoff", "logon_type": "2", "pauses": []},
                {"username": "Analyst", "start_ts": D + "11:51:54", "end_ts": None, "end_basis": "open",
                 "logon_type": "11", "pauses": [], "reauths": [{"ts": D + "11:52:12"}]},
                {"username": "Analyst", "start_ts": D + "14:03:00", "end_ts": None, "end_basis": "open",
                 "logon_type": "2", "pauses": []}]
    s = story_digest.day_summary(_card_rows(), "2026-11-12", zone=workday.Zone(EGYPT), sessions=sessions)
    text = s["lines"][0]["text"]
    assert text.endswith("signed out at 11:14, the computer shut down at 11:15, the computer started at 13:51, "
                         "signed in at 13:51, the computer restarted at 16:00, signed in again at 16:03, "
                         "with no sign-out after it"), text
    assert _times(text) == sorted(_times(text))
    assert "13:52" not in text


def test_4_the_rows_alone_are_told_in_time_order_too():
    s = story_digest.day_summary(_card_rows(), "2026-11-12", zone=workday.Zone(EGYPT))
    text = s["lines"][0]["text"]
    assert _times(text) == sorted(_times(text)), text
    assert text.index("signed out at 11:14") < text.index("13:51")
    assert "the computer restarted at 16:00" in text


# ----------------------------------------------------------------------- #6
def _agents(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "ai_agents.db"))
    conn.executescript("""
        CREATE TABLE ai_agent_sessions (agent TEXT, user_name TEXT, session_id TEXT, parent_session_id TEXT,
            title TEXT, project_path TEXT, model TEXT, approval_mode TEXT, first_ts TEXT, last_ts TEXT,
            prompts INTEGER, commands INTEGER, file_changes INTEGER);
        CREATE TABLE ai_agent_steps (session_id TEXT, ts TEXT, role TEXT, kind TEXT, command TEXT,
            target TEXT, text TEXT, is_sidechain INTEGER, program TEXT);
    """)
    conn.execute("INSERT INTO ai_agent_sessions VALUES ('claude','Analyst','s1','','t','p','m','',"
                 "'2026-11-01 08:00:00','2026-11-12 18:00:00', 798, 4217, 193)")
    steps = []
    # three weeks of earlier steps, then the day's: 3 requests, 5 commands, 2 file changes
    for i in range(40):
        steps.append(("s1", "2026-11-0%d 09:%02d:00" % (1 + i % 9, i), "user", "prompt", "", "", "q%d" % i, 0, ""))
    for i in range(3):
        steps.append(("s1", D + "10:%02d:00" % i, "user", "prompt", "", "", "ask %d" % i, 0, ""))
    for i in range(5):
        steps.append(("s1", D + "11:%02d:00" % i, "assistant", "command", "dir %d" % i, "", "", 0, "cmd.exe"))
    steps.append(("s1", D + "11:00:00", "assistant", "command", "dir 0", "", "", 0, "cmd.exe"))  # a resume's repeat
    steps.append(("s1", D + "12:00:00", "assistant", "file_write", "", "a.txt", "", 0, ""))
    steps.append(("s1", D + "12:01:00", "assistant", "file_edit", "", "b.txt", "", 0, ""))
    steps.append(("s1", "2026-11-13 01:00:00", "assistant", "command", "late", "", "", 0, "cmd.exe"))
    conn.executemany("INSERT INTO ai_agent_steps VALUES (?,?,?,?,?,?,?,?,?)", steps)
    conn.commit()
    conn.close()


def test_6_an_agent_session_under_a_day_has_that_days_figures(tmp_path):
    """rel-0152-final sent only the session's lifetime columns (798 requests),
    which the page showed under "AI agent sessions on <day>"."""
    from uba.engine import drivers
    _agents(tmp_path)
    pool = DbPool(str(tmp_path))
    try:
        got = drivers.agent_sessions(pool, "2026-11-11 22:00:00", "2026-11-12 22:00:00")
    finally:
        pool.close()
    s = got["sessions"][0]
    assert s["day"] == {"prompts": 3, "commands": 5, "file_changes": 2}
    assert (s["prompts"], s["commands"], s["file_changes"]) == (798, 4217, 193)


# ----------------------------------------------------------------------- #7
def _store_with(rows):
    from uba.engine.event_store import UBAEventStore
    store = UBAEventStore()
    store.conn.executemany(
        "INSERT INTO events (event_id, rule_id, behavior_class, activity, ts_start, ts_end, actor_type, "
        "actor_name, actor_basis, description, severity, confidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(r[0], "program_run", "execution", "program_run", r[1], r[1], "User", "Analyst", "sid", "x", r[2],
          "high") for r in rows])
    store.conn.commit()
    return store


@pytest.fixture
def busy_bridge():
    from PyQt5.QtWidgets import QApplication
    QApplication.instance() or QApplication(["uba-tests"])
    from uba.uba_bridge import UBABridge
    day = datetime(2026, 11, 12, 6, 0, 0)
    rows = []
    # 5,000 routine activities between 06:00 and 19:00, and 40 notable ones
    for i in range(5000):
        rows.append(("r%05d" % i, (day + timedelta(seconds=i * 13 * 3600 // 5000)).strftime("%Y-%m-%d %H:%M:%S"),
                     "routine"))
    for i in range(40):
        rows.append(("n%02d" % i, (day + timedelta(minutes=i * 19)).strftime("%Y-%m-%d %H:%M:%S"), "notable"))
    b = UBABridge(".")
    b.engine = types.SimpleNamespace(store=_store_with(rows))
    b._analysis_done = True
    return b


def test_7_replay_gets_the_whole_day_thinned_evenly(busy_bridge):
    """rel-0152-final sent the day's first 2,000 by time: from 06:00 to about
    11:12, and nothing of the rest of the day."""
    from uba.uba_bridge import DAY_EVENTS_MAX
    out = json.loads(busy_bridge.getDayEvents(json.dumps({"day": "2026-11-12"})))
    evs = out["events"]
    assert out["total"] == 5040 and out["cut"] is True
    assert len(evs) <= DAY_EVENTS_MAX + 40
    hours = {e["ts_start"][11:13] for e in evs}
    assert hours == {"%02d" % h for h in range(6, 19)}, sorted(hours)
    assert sum(1 for e in evs if e["severity"] == "notable") == 40
    assert out["routine_total"] == 5000 and out["step"] >= 2
    assert out["routine_sent"] == sum(1 for e in evs if e["severity"] == "routine")
    per_hour = {}
    for e in evs:
        if e["severity"] == "routine":
            per_hour[e["ts_start"][11:13]] = per_hour.get(e["ts_start"][11:13], 0) + 1
    assert max(per_hour.values()) - min(per_hour.values()) <= 2, per_hour
    assert [e["ts_start"] for e in evs] == sorted(e["ts_start"] for e in evs)


def test_7_thin_step_fits_the_budget():
    from uba.uba_bridge import thin_step
    assert thin_step([10, 10], 50) == 1
    assert thin_step([385] * 13, 1960) == 3
    assert thin_step([5000], 1) == 5000


# ---------------------------------------------------------------------- #14
def test_14_first_and_last_activity_come_from_every_record_a_person_made():
    """The real day: SRUM's input ended at 10:31 (machine time), but she
    signed out at 11:14, signed in again at 13:51 and typed AI requests at
    13:55. rel-0152-final said "last at 10:31". A start-up and an agent turn
    nobody typed are not the person's."""
    w = workday.build_workday(bare(
        sessions=[{"account": "Analyst", "start": D + "05:50:00", "end": D + "09:14:00", "end_basis": "logoff"},
                  {"account": "Analyst", "start": D + "11:51:00", "end": None, "end_basis": "open"}],
        input=[{"app": "notepad.exe", "start": D + "06:00:00", "end": D + "08:31:00", "keyboard_s": 900,
                "mouse_s": 600, "focus_s": 9000, "fg": True}],
        events=[power("p1", D + "11:50:00", 6005),
                ev("t1", D + "11:55:00", "ai_agent_turn", "ai_agent_turn", started_by="request", sub_agent=0),
                ev("t2", D + "12:40:00", "ai_agent_turn", "ai_agent_turn", started_by="background task",
                   sub_agent=0),
                ev("t3", D + "12:50:00", "ai_agent_turn", "ai_agent_turn", started_by="request", sub_agent=1),
                power("p2", D + "13:30:00", 1074)]))
    assert w["hours"]["first_active"] == D + "05:50:00"
    assert w["hours"]["last_active"] == D + "11:55:00"
    assert "First activity at 7:50 AM, last at 1:55 PM." in line(w, "hours")["text"]


# ---------------------------------------------------------------------- #15
def test_15_the_day_card_and_the_workday_count_needs_review_alike():
    """rel-0152-final: the day card counted notable rows too (550 on the real
    12-12), the Workday the Needs review tile's suspicious and critical (24)."""
    rows = [ev("a%d" % i, D + "08:0%d:00" % i, "program_run", "program_run", "notable") for i in range(3)]
    rows += [ev("s1", D + "09:00:00", "program_run", "program_run", "suspicious"),
             ev("c1", D + "09:30:00", "defender_exclusion", "defense_evasion", "critical")]
    card = story_digest.day_summary(rows, "2026-11-12")
    w = workday.build_workday(bare(events=rows,
                                   settings={"review_severities": list(workday.TILE_REVIEW_SEVERITIES)}))
    assert card["counts"]["needs_review"] == w["numbers"]["needs_review"] == 2
    assert workday.needs_review_count(rows) == 2


# ---------------------------------------------------------------------- #17
def test_17_a_linked_steps_line_reads_as_english():
    """rel-0152-final: "One linked steps between 13:53 and 13:53"."""
    w = workday.build_workday(bare(
        events=[ev("x1", D + "11:53:00", "file_opened", "file_opened")],
        correlation=[{"wing_name": "Test Wing", "event_ids": ["x1"]}]))
    texts = [it["text"] for it in w["worth_a_look"] if it["family"] == "unusual"]
    assert texts and texts[0].startswith("One linked step at 1:53 PM"), texts
    assert workday.linked_steps_words(2, "1:53 PM", "2:10 PM") == "Two linked steps between 1:53 PM and 2:10 PM."
    assert workday.linked_steps_words(7, "1:53 PM", "1:53 PM") == "7 linked steps at 1:53 PM."


def test_17_the_slim_line_keeps_a_short_reason(monkeypatch):
    """The slim edition drops each item's "why"; its line keeps which
    correlation rule linked the steps."""
    monkeypatch.setattr(workday, "SLIM", True)
    w = workday.build_workday(bare(
        events=[ev("x1", D + "11:53:00", "file_opened", "file_opened"),
                ev("x2", D + "11:58:00", "file_opened", "file_opened")],
        correlation=[{"wing_name": "Test Wing", "event_ids": ["x1", "x2"]}]))
    it = next(it for it in w["worth_a_look"] if it["family"] == "unusual")
    assert "why" not in it
    assert it["text"] == ("Two linked steps between 1:53 PM and 1:58 PM, found together by "
                          "Crow-Eye's correlation rule 'Test Wing'."), it["text"]


# ------------------------------------------------------------ review of the round
D2 = "2026-11-13 "


def test_r1_the_bound_survives_a_re_authentication(tmp_path):
    """Signed in 08:00, no sign-out; Windows checked the account again at
    09:00 (a type 11 logged off at 09:00:01); the machine shut down at 18:00
    and came up the next morning. The sitting's bound is the 18:00 shutdown:
    the re-authentication's start is no bound (it left None)."""
    index = _sessions(tmp_path, [
        (4624, D + "08:00:00", "0xa1", 2),
        (4624, D + "09:00:00", "0xb1", 11), (4634, D + "09:00:01", "0xb1", 11),
        (4624, D2 + "08:05:00", "0xc1", 2)],
        [(1074, D + "18:00:00", "User32"), (6006, D + "18:00:00", "EventLog"),
         (6005, D2 + "08:00:00", "EventLog")])
    assert [s.start_ts for s in index.sessions] == [D + "08:00:00", D2 + "08:05:00"]
    first = index.sessions[0]
    assert [r["ts"] for r in first.reauths] == [D + "09:00:00"]
    assert first.is_open and first.context_end_ts == D + "18:00:00"


def test_r1_the_real_case_sitting_keeps_its_bound(tmp_path):
    """The real 12-12 shape (test_3's sign-ins) and a restart at 15:00: the
    sitting begun at 11:51:54 is bounded by the restart, not by the
    re-authentication at 11:52:12 nor left with none."""
    index = _sessions(tmp_path, [
        (4624, D + "11:51:54", "0x191b67", 11), (4624, D + "11:51:54", "0x191a0e", 11),
        (4624, D + "11:52:12", "0x41a2a3", 11), (4624, D + "11:52:12", "0x41a22d", 11),
        (4624, D + "11:52:12", "0x41b2bf", 7), (4624, D + "11:52:12", "0x41b1aa", 7),
        (4634, D + "11:52:12", "0x41a2a3", 11), (4634, D + "11:52:12", "0x41a22d", 11),
        (4634, D + "11:52:12", "0x41b2bf", 7), (4634, D + "11:52:12", "0x41b1aa", 7)],
        [(1074, D + "15:00:00", "User32"), (6006, D + "15:00:20", "EventLog"),
         (6005, D + "15:01:10", "EventLog")])
    assert len(index.sessions) == 1
    s = index.sessions[0]
    assert s.start_ts == D + "11:51:54" and s.is_open
    assert s.context_end_ts == D + "15:00:00"
    assert s.to_dict()["context_end_ts"] == D + "15:00:00"


def test_r2_browser_rows_no_person_made_are_not_activity():
    """Only the person's own visits (visit_source browsed, or none recorded)
    set the first and last activity: a synced, extension, imported or agent
    visit, and media playing, are not the person's acts at that time."""
    w = workday.build_workday(bare(
        input=[{"app": "notepad.exe", "start": D + "06:00:00", "end": D + "08:31:00", "keyboard_s": 900,
                "mouse_s": 600, "focus_s": 9000, "fg": True}],
        events=[ev("b1", D + "09:00:00", "web_browsing", "web_browsing", visit_source="browsed"),
                ev("b2", D + "10:00:00", "site_visit", "site_visit"),
                ev("x1", D + "14:00:00", "web_browsing", "web_browsing", visit_source="synced"),
                ev("x2", D + "14:30:00", "web_browsing", "web_browsing", visit_source="extension"),
                ev("x3", D + "15:00:00", "web_browsing", "web_browsing", visit_source="imported_firefox"),
                ev("x4", D + "15:30:00", "web_browsing", "web_browsing", visit_source="agent"),
                ev("x5", D + "16:00:00", "media_playback", "media_playback")]))
    assert w["hours"]["first_active"] == D + "06:00:00"
    assert w["hours"]["last_active"] == D + "10:00:00"


def test_r3_an_open_lock_makes_a_type_7_an_unlock_beside_a_sign_in(tmp_path):
    """Locked at 10:00; at 10:20 the unlock (type 7) came with a type 11
    check logged off a second later. The lock open before it makes the type 7
    an unlock; the type 11 is the re-authentication."""
    index = _sessions(tmp_path, [
        (4624, D + "08:00:00", "0xa1", 2),
        (4800, D + "10:00:00", "0xa1", ""),
        (4624, D + "10:20:00", "0xa2", 7), (4624, D + "10:20:00", "0xa3", 11),
        (4634, D + "10:20:01", "0xa3", 11), (4801, D + "10:20:01", "0xa1", "")])
    assert len(index.sessions) == 1
    s = index.sessions[0]
    assert s.unlocks == [D + "10:20:00"]
    assert [(r["ts"], r["logon_type"]) for r in s.reauths] == [(D + "10:20:00", "11")]


def test_r3_the_strict_rule_starts_at_each_accounts_first_lock_record(tmp_path):
    """Analyst's first lock record is at 10:00: her 09:00 type 7 came before
    the case audited her locks, so it is an unlock as before; the 13:00 one,
    with no lock open, is a re-authentication. Other's lock records (07:10)
    never make Analyst's locks audited, and his own 09:30 type 7 with no lock
    open is a re-authentication."""
    index = _sessions(tmp_path, [
        (4624, D + "07:00:00", "0xb1", 2, "Other"),
        (4800, D + "07:10:00", "0xb1", "", "Other"), (4624, D + "07:15:00", "0xb2", 7, "Other"),
        (4801, D + "07:15:01", "0xb1", "", "Other"),
        (4624, D + "09:30:00", "0xb3", 7, "Other"),
        (4624, D + "08:00:00", "0xa1", 2),
        (4624, D + "09:00:00", "0xa2", 7),
        (4800, D + "10:00:00", "0xa1", ""), (4624, D + "10:20:00", "0xa3", 7),
        (4801, D + "10:20:01", "0xa1", ""),
        (4624, D + "13:00:00", "0xa4", 7)])
    by_start = {s.start_ts: s for s in index.sessions}
    analyst, other = by_start[D + "08:00:00"], by_start[D + "07:00:00"]
    assert analyst.unlocks == [D + "09:00:00", D + "10:20:00"]
    assert [r["ts"] for r in analyst.reauths] == [D + "13:00:00"]
    assert other.unlocks == [D + "07:15:00"]
    assert [r["ts"] for r in other.reauths] == [D + "09:30:00"]


def _class_store(rows):
    """An event store of (event_id, ts, severity, activity) rows."""
    from uba.engine.event_store import UBAEventStore
    store = UBAEventStore()
    store.conn.executemany(
        "INSERT INTO events (event_id, rule_id, behavior_class, activity, ts_start, ts_end, actor_type, "
        "actor_name, actor_basis, description, severity, confidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(r[0], r[3], "execution", r[3], r[1], r[1], "User", "Analyst", "sid", "x", r[2], "high")
         for r in rows])
    store.conn.commit()
    return store


def test_r4_replay_never_sends_more_than_its_ceiling():
    """50,000 notable activities over the day, 35 suspicious or critical, 300
    input windows and 3,000 routine: rel-0152-final sent the first 2,000 by
    time; the round sent every notable one (50,000+). At most 5,000 go: every
    suspicious and critical one, the notable ones evenly over every hour,
    and the counts of each class to say the cut."""
    from PyQt5.QtWidgets import QApplication
    QApplication.instance() or QApplication(["uba-tests"])
    from uba.uba_bridge import UBABridge, DAY_EVENTS_CEILING
    day = datetime(2026, 11, 12)
    at = lambda s: (day + timedelta(seconds=s)).strftime("%Y-%m-%d %H:%M:%S")
    rows = [("n%05d" % i, at(i * 86399 // 50000), "notable", "program_run") for i in range(50000)]
    rows += [("s%02d" % i, at(i * 2400 + 7), "critical" if i % 5 == 0 else "suspicious", "program_run")
             for i in range(35)]
    rows += [("i%03d" % i, at(i * 280 + 3), "routine", "input") for i in range(300)]
    rows += [("r%04d" % i, at(i * 28 + 5), "routine", "program_run") for i in range(3000)]
    b = UBABridge(".")
    b.engine = types.SimpleNamespace(store=_class_store(rows))
    b._analysis_done = True
    out = json.loads(b.getDayEvents(json.dumps({"day": "2026-11-12"})))
    evs = out["events"]
    assert DAY_EVENTS_CEILING == 5000
    assert out["total"] == 53335 and out["cut"] is True
    assert len(evs) <= 5000
    sent = {e["event_id"] for e in evs}
    assert all("s%02d" % i in sent for i in range(35))
    assert out["flagged_total"] == out["flagged_sent"] == 35
    assert out["notable_total"] == 50000
    notable = [e for e in evs if e["severity"] == "notable"]
    assert out["notable_sent"] == len(notable) and len(notable) >= 2400
    per_hour = {}
    for e in notable:
        per_hour[e["ts_start"][11:13]] = per_hour.get(e["ts_start"][11:13], 0) + 1
    assert len(per_hour) == 24
    assert max(per_hour.values()) - min(per_hour.values()) <= 2, per_hour
    assert out["input_total"] == 300 and out["routine_total"] == 3000
    assert out["input_sent"] + out["routine_sent"] + len(notable) + 35 == len(evs)
    assert [e["ts_start"] for e in evs] == sorted(e["ts_start"] for e in evs)


def test_r4_day_plan_fills_the_ceiling_class_by_class():
    from uba.uba_bridge import day_plan
    # more suspicious and critical than the ceiling: spread evenly too, and
    # the input windows keep their reserved places
    plan = day_plan({"flagged": {"08": 3000, "09": 3000}, "input": {"08": 50}, "routine": {"08": 10}})
    assert plan["flagged"] == {"08": 2475, "09": 2475}
    assert plan["input"] == {"08": 50}
    assert sum(plan["routine"].values()) == 0
    assert sum(sum(q.values()) for q in plan.values()) <= 5000
    # a quiet day: everything goes
    plan = day_plan({"notable": {"08": 5}, "input": {"08": 2}, "routine": {"08": 30}})
    assert plan == {"flagged": {}, "notable": {"08": 5}, "input": {"08": 2}, "routine": {"08": 30}}


def test_r4_a_budget_smaller_than_the_hours_spreads_over_the_day():
    """Re-review: a class whose budget is under its number of hours kept
    only the morning's rows (the cursor stopped at the earliest). 4,990
    suspicious rows leave 10 places for 24 hours of notable rows: they go to
    hours across the whole day; the input windows keep 200 places."""
    from uba.uba_bridge import day_plan, spread_quota
    hours = {"%02d" % h: 100 for h in range(24)}
    q = spread_quota(hours, 10)
    assert sum(q.values()) == 10 and max(q.values()) == 1
    kept = sorted(h for h, n in q.items() if n)
    assert kept[0] == "00" and kept[-1] >= "20", kept
    plan = day_plan({"flagged": {"08": 4790}, "notable": hours, "input": {"%02d" % h: 30 for h in range(24)}})
    assert sum(plan["input"].values()) == 200
    assert sum(plan["notable"].values()) == 10
    assert max(h for h, n in plan["notable"].items() if n) >= "20"
    # uneven hours: a quiet hour gives its rest to the busy ones
    assert spread_quota({"01": 2, "02": 100, "03": 100}, 52) == {"01": 2, "02": 25, "03": 25}


def test_r4_the_bridge_keeps_each_hours_rows_evenly():
    from uba.uba_bridge import keep_evenly
    for n, q in ((10, 3), (7, 7), (100, 1), (5, 0), (13, 12)):
        kept = [i for i in range(n) if keep_evenly(i, n, q)]
        assert len(kept) == q
        if q:
            assert kept[0] == 0


def test_r5_a_mark_in_the_sessions_own_second_is_not_crossed(tmp_path):
    """The machine started at 08:00:00 and the sign-in came in the same
    second; Windows checked the account again at 09:00. The start is the one
    the sitting followed, not one between: one sitting, one
    re-authentication."""
    index = _sessions(tmp_path, [
        (4624, D + "08:00:00", "0xa1", 2),
        (4624, D + "09:00:00", "0xb1", 11), (4634, D + "09:00:01", "0xb1", 11)],
        [(6005, D + "08:00:00", "EventLog")])
    assert len(index.sessions) == 1
    assert [r["ts"] for r in index.sessions[0].reauths] == [D + "09:00:00"]


def test_r5_a_cancelled_shutdown_is_no_boundary(tmp_path):
    """A 1074 at 12:00:30 with nothing after it (shutdown /a): the sign-out at
    12:00 and the sign-in at 12:03 are one sitting with a pause, in the
    Sign-ins view and on the Workday."""
    index = _sessions(tmp_path, [(4624, D + "09:00:00", "0xa1", 2), (4634, D + "12:00:00", "0xa1", 2),
                                 (4624, D + "12:03:00", "0xa2", 2)],
                      [(1074, D + "12:00:30", "User32"), (6006, D + "18:00:00", "EventLog")])
    assert len(index.sessions) == 1
    assert len(index.sessions[0].pauses) == 1
    w = workday.build_workday(bare(
        sessions=[{"account": "Analyst", "start": D + "09:00:00", "end": D + "12:00:00", "end_basis": "logoff"},
                  {"account": "Analyst", "start": D + "12:03:00", "end": None, "end_basis": "open"}],
        events=[power("p1", D + "12:00:30", 1074)]))
    assert len(w["sessions"]) == 1
    assert workday.power_marks([power("p1", D + "12:00:30", 1074)]) == []
    kept = workday.power_marks([power("p1", D + "12:00:30", 1074), power("p2", D + "12:00:30", 6006)])
    assert [m[2] for m in kept] == ["p1", "p2"]


def test_r7_an_old_store_rebuilds_once_never_under_the_lock():
    """A stored list from before the round (no "reauths") is rebuilt once
    per store fingerprint, kept in memory, and never while this thread holds
    the store's lock: there the stored list answers."""
    import threading
    from uba.engine import behavior_engine as be
    built = []

    class _Index:
        def to_list(self):
            return [{"start_ts": "new", "reauths": []}]

    def rebuild():
        built.append(1)
        return _Index()

    lock = threading.RLock()
    key = ("store.db", "2026-12-01", "stamp-r7")
    be._REBUILT.pop(key, None)
    old = [{"start_ts": "old"}]
    s = be._StoredSessions(old, rebuild, key=key, lock_held=lambda: be._lock_owned(lock))
    with lock:
        assert s.to_list() == [{"start_ts": "old"}]
    assert built == [] and s.needs_rebuild()
    assert s.prepare() is True
    assert s.to_list() == [{"start_ts": "new", "reauths": []}]
    again = be._StoredSessions(old, rebuild, key=key, lock_held=lambda: be._lock_owned(lock))
    assert not again.needs_rebuild() and again.prepare() is False
    with lock:
        assert again.to_list() == [{"start_ts": "new", "reauths": []}]
    assert built == [1]
    be._REBUILT.pop(key, None)


def test_r7_the_bridge_rebuilds_before_it_takes_the_lock():
    """getSessions, getDaySummary and getWorkday call the rebuild before the
    store's lock is taken, and hand back the pool connections it opened."""
    from PyQt5.QtWidgets import QApplication
    QApplication.instance() or QApplication(["uba-tests"])
    from uba.uba_bridge import UBABridge
    seen = []

    class _Lock:
        held = False

        def __enter__(self):
            _Lock.held = True

        def __exit__(self, *a):
            _Lock.held = False

    class _Sessions:
        def prepare(self):
            seen.append(("prepare", _Lock.held))
            return True

        def to_list(self):
            return []

    b = UBABridge(".")
    b.engine = types.SimpleNamespace(store=types.SimpleNamespace(lock=_Lock()), sessions=_Sessions(),
                                     sessions_report=lambda: {"sessions": []})
    b._analysis_done = True
    b._cleanup_worker_pool = lambda: seen.append(("cleanup", _Lock.held))
    json.loads(b.getSessions())
    assert seen[:2] == [("prepare", False), ("cleanup", False)]


# ------------------------------------------------------- re-review of the round
def _timed_build(tmp_path, name, security):
    import time
    folder = tmp_path / name
    folder.mkdir()
    best = None
    for _ in range(3):
        t0 = time.perf_counter()
        index = _sessions(folder, security) if not (folder / "Log_Claw.db").exists() else _rebuild(folder)
        took = time.perf_counter() - t0
        best = took if best is None else min(best, took)
    return index, best


def _rebuild(folder):
    pool = DbPool(str(folder))
    try:
        return SessionBuilder(pool).build()
    finally:
        pool.close()


def _at(seconds):
    return (datetime(2026, 11, 12, 6, 0, 0) + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


def test_rr1_unlocks_are_read_in_one_pass(tmp_path):
    """Re-review: 3,000 lock and unlock records and their type-7 unlocks
    took 20 times as long as the same case without the type 7s (each type 7
    walked every lock record, sign-in and re-authentication and parsed each
    time again). Within 2x now - the base edition's cost."""
    locks, with_type7 = [(4624, _at(0), "0xa1", 2)], [(4624, _at(0), "0xa1", 2)]
    for i in range(1500):
        t = 60 + i * 20
        locks += [(4800, _at(t), "0xa1", ""), (4801, _at(t + 10), "0xa1", "")]
        with_type7 += [(4800, _at(t), "0xa1", ""), (4624, _at(t + 9), "0xb%x" % i, 7),
                       (4801, _at(t + 10), "0xa1", "")]
    plain, t_plain = _timed_build(tmp_path, "plain", locks)
    index, t_type7 = _timed_build(tmp_path, "type7", with_type7)
    assert len(index.sessions) == 1 and len(index.sessions[0].unlocks) == 1500
    assert t_type7 <= 2 * t_plain + 0.05, (t_type7, t_plain)


def test_rr1_many_type_7s_without_lock_auditing_stay_fast(tmp_path):
    """600 sittings and 3,000 type-7 sign-ins with no lock auditing."""
    sittings, with_type7 = [], []
    for i in range(600):
        rows = [(4624, _at(i * 3600), "0xa%x" % i, 2), (4634, _at(i * 3600 + 3000), "0xa%x" % i, 2)]
        sittings += rows
        with_type7 += rows
    with_type7 += [(4624, _at((k * 700) % (600 * 3600) + 30), "0xc%x" % k, 7) for k in range(3000)]
    _plain, t_plain = _timed_build(tmp_path, "plain", sittings)
    index, t_type7 = _timed_build(tmp_path, "type7", with_type7)
    assert sum(len(s.unlocks) for s in index.sessions) == 2500
    # 3,000 more rows to read, each once: base reads it in about 0.3 s, d1fcf14
    # took about 5 s on the same machine
    assert t_type7 <= 2.0, (t_type7, t_plain)


def test_rr4_two_slots_starting_together_rebuild_once():
    """Re-review: two slots asking at once each rebuilt an old store's
    sessions. One lock per fingerprint (not the store's): the second waits
    and reads the first's."""
    import threading
    import time
    from uba.engine import behavior_engine as be
    built = []

    class _Index:
        def to_list(self):
            return [{"start_ts": "new", "reauths": []}]

    def rebuild():
        built.append(1)
        time.sleep(0.2)
        return _Index()

    key = ("store.db", "2026-12-01", "stamp-rr4")
    be._REBUILT.pop(key, None)
    old = [{"start_ts": "old"}]
    a = be._StoredSessions(old, rebuild, key=key)
    b = be._StoredSessions(old, rebuild, key=key)
    go = threading.Barrier(2)
    out = {}

    def run(name, s):
        go.wait()
        out[name] = s.prepare()
        out[name + "_list"] = s.to_list()

    threads = [threading.Thread(target=run, args=("a", a)), threading.Thread(target=run, args=("b", b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert built == [1]
    assert sorted([out["a"], out["b"]]) == [False, True]
    assert out["a_list"] == out["b_list"] == [{"start_ts": "new", "reauths": []}]
    be._REBUILT.pop(key, None)
