"""LO7 (round MX42): the sessions take Security 4800 / 4801 (the workstation
locked / unlocked) and Winlogon's System 7001 / 7002 (sign-in / sign-out
notifications, which name the account by SID and outlive the Security log),
and the Workday's pauses get the locks (workday_input passes them)."""

import os
import sqlite3

from uba.engine.sessions import SessionBuilder
from uba.utils.db_access import DbPool

SID = "S-1-5-21-111-222-333-1001"
OTHER_SID = "S-1-5-21-999-999-999-1009"       # no profile has it
LOGON_KW = ("S-1-5-18,PC$,WG,0x3e7,{sid},Alice,PC,{lid},{lt},User32,Negotiate,-,-,-,-,0,0x0,"
            "C:\\Windows\\System32\\winlogon.exe,-,-")
SCHEMA = """
CREATE TABLE SecurityLogs (EventID INTEGER, Source TEXT, EventType TEXT, Category TEXT,
    EventTimestampUTC TEXT, ComputerName TEXT, User TEXT, Keywords TEXT, TaskCategory TEXT,
    EventDescription TEXT);
CREATE TABLE SystemLogs (EventID INTEGER, Source TEXT, EventType TEXT, Category TEXT,
    EventTimestampUTC TEXT, ComputerName TEXT, User TEXT, Keywords TEXT, EventDescription TEXT);
CREATE TABLE ApplicationLogs (EventID INTEGER, Source TEXT, EventType TEXT, Category TEXT,
    EventTimestampUTC TEXT, ComputerName TEXT, User TEXT, Keywords TEXT, EventDescription TEXT);
"""


class Resolver:
    def username_for_sid(self, sid):
        return {SID: "Alice"}.get(sid)


def _case(tmp_path, security, system):
    d = tmp_path / "Target_Artifacts"
    d.mkdir()
    conn = sqlite3.connect(os.path.join(str(d), "Log_Claw.db"))
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO SecurityLogs (EventID, EventTimestampUTC, Keywords, EventDescription) "
                     "VALUES (?, ?, ?, '')", security)
    conn.executemany("INSERT INTO SystemLogs (EventID, Source, EventTimestampUTC, Keywords, EventDescription) "
                     "VALUES (?, ?, ?, ?, '')", system)
    conn.commit()
    conn.close()
    return SessionBuilder(DbPool(str(d)), Resolver()).build()


def _logon(ts, lid="0x5fc1d", lt="2"):
    return (4624, ts, LOGON_KW.format(sid=SID, lid=lid, lt=lt))


def _lock(eid, ts, lid="0x5fc1d"):
    return (eid, ts, "{},Alice,PC,{},1".format(SID, lid))


def _winlogon(eid, ts, sid=SID):
    return (eid, "Microsoft-Windows-Winlogon", ts, "1," + sid if sid else "N/A")


def test_a_lock_and_its_unlock_are_a_locked_pause(tmp_path):
    idx = _case(tmp_path, [_logon("2026-06-12 09:00:00"),
                           _lock(4800, "2026-06-12 12:00:00"), _lock(4801, "2026-06-12 12:45:00"),
                           (4634, "2026-06-12 17:00:00", SID + ",Alice,PC,0x5fc1d,2")], [])
    (s,) = idx.sessions
    assert [lk["kind"] for lk in s.locks] == ["lock", "unlock"]
    assert {"start": "2026-06-12 12:00:00", "end": "2026-06-12 12:45:00", "kind": "locked"} in s.pauses
    assert s.to_dict()["locks"][0]["event_id"] == 4800


def test_a_lock_closed_by_a_type_7_unlock(tmp_path):
    idx = _case(tmp_path, [_logon("2026-06-12 09:00:00"), _lock(4800, "2026-06-12 12:00:00"),
                           _logon("2026-06-12 12:30:00", lid="0x777", lt="7"),
                           (4634, "2026-06-12 17:00:00", SID + ",Alice,PC,0x5fc1d,2")], [])
    (s,) = idx.sessions
    assert {"start": "2026-06-12 12:00:00", "end": "2026-06-12 12:30:00", "kind": "locked"} in s.pauses


def test_no_lock_events_no_locked_pause(tmp_path):
    # negative: a session without 4800 / 4801 has no "locked" pause
    idx = _case(tmp_path, [_logon("2026-06-12 09:00:00"),
                           (4634, "2026-06-12 17:00:00", SID + ",Alice,PC,0x5fc1d,2")], [])
    (s,) = idx.sessions
    assert s.locks == [] and not [p for p in s.pauses if p["kind"] == "locked"]


def test_winlogon_7002_ends_a_session_no_logoff_ended(tmp_path):
    idx = _case(tmp_path, [_logon("2026-06-12 09:00:00")],
                [_winlogon(7001, "2026-06-12 09:00:05"), _winlogon(7002, "2026-06-12 18:10:00")])
    (s,) = idx.sessions                    # the 7001 is the same sign-in, not a second session
    assert s.end_ts == "2026-06-12 18:10:00" and s.end_basis == "winlogon"
    assert s.to_dict()["end_basis_label"].startswith("signed out (Windows sign-in record")


def test_winlogon_alone_opens_a_session_when_security_rolled_over(tmp_path):
    idx = _case(tmp_path, [], [_winlogon(7001, "2026-05-01 08:00:00"), _winlogon(7002, "2026-05-01 16:30:00")])
    (s,) = idx.sessions
    assert (s.username, s.source, s.start_ts, s.end_ts) == ("Alice", "winlogon", "2026-05-01 08:00:00",
                                                            "2026-05-01 16:30:00")
    assert idx.user_at(s.start_epoch + 60) == "Alice"


def test_winlogon_without_a_known_sid_names_nobody(tmp_path):
    # negative: no SID, or a SID no profile has, opens nothing and ends nothing
    idx = _case(tmp_path, [_logon("2026-06-12 09:00:00")],
                [_winlogon(7001, "2026-05-01 08:00:00", sid=""), _winlogon(7001, "2026-05-02 08:00:00", OTHER_SID),
                 _winlogon(7002, "2026-06-12 18:10:00", sid="")])
    (s,) = idx.sessions
    assert s.is_open and s.source == "security"


def test_the_workday_input_passes_the_locks(tmp_path):
    from uba.engine import workday_input
    idx = _case(tmp_path, [_logon("2026-06-12 09:00:00"),
                           _lock(4800, "2026-06-12 12:00:00"), _lock(4801, "2026-06-12 12:45:00")], [])

    class Eng:
        sessions = idx
    assert workday_input._locks(Eng(), "Alice") == [
        {"ts": "2026-06-12 12:00:00", "kind": "lock"}, {"ts": "2026-06-12 12:45:00", "kind": "unlock"}]
    assert workday_input._locks(Eng(), "Bob") == []
