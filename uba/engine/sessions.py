"""
Interactive session reconstruction from Security 4624 / 4634 / 4647 events.

Sessions provide *context annotations* for other events ("during analyst's
interactive session") — they are never used to attribute an action to a
user by themselves (an unattributed file write during a session stays
unattributed; the session is shown as a subtitle only).

Only interactive logon types (2 local, 10 RDP, 11 cached) OPEN a session:
service/network logons (types 3/4/5) happen constantly in the background and
say nothing about a human presence. Type 7 (workstation unlock) does not open
a session either — it *resumes* the one already running, so it is recorded on
that session instead of creating an overlapping second window.

Three things this module is deliberately careful about, because each one
produced a confidently wrong answer before:

1. **Pairing is two-pass.** Windows writes the logoff in the same second as
   the logon, and the row order inside that second reflects parser insertion
   order, not event order. A single pass that popped the open logon when it
   met the logoff therefore discarded *every* logoff on a real case (10 of 10),
   so no session ever closed. Logons and logoffs are now collected first and
   paired by LogonId afterwards, so row order cannot matter.

2. **An unfinished session has no end, and no duration.** ``end_ts`` is set
   only from a real logoff. When none was recorded the session stays open
   (``end_basis="open"``) and ``duration_seconds`` is None — the old code
   capped it at the last log timestamp, which turned three unfinished sessions
   into reported 82.2 / 31.4 / 3.9-hour sessions that never happened. The
   annotation window still needs *some* bound, so ``context_end_ts`` is carried
   separately and is never shown as a duration.

3. **Windows double-logs interactive logons.** Two 4624 rows per logon instant
   means two identical "signed in" sessions; they are collapsed on
   (username, logon type, start) with their LogonIds merged.

4. **A sign-out followed at once by a sign-in is one sitting** (round WD,
   2026-11-12). On the real day a 09:00 sign-out, two failed attempts and a
   sign-in a minute later made two sessions, and the second was closed in its
   own first second by the logoff of its linked token: 253 activities after
   09:01 had "no sign-in session". Now a logoff in the same second as the
   sign-in closes the session only when every LogonId of it was logged off
   (one linked token's logoff is not the sitting's end), and a sign-in of the
   same account within CHAIN_GAP_SECONDS of its sign-out continues that session
   with a pause (``pauses``) rather than opening another. Round UBA-R4
   (R4-7, the lead's Q3 ruling): an interactive sign-in (types 2, 10, 11),
   one token or two, is never ended by a logoff in its own first second; it
   runs to a later logoff or sign-out of its LogonIds, and with none it stays
   open, bounded by the next shutdown, boot or sign-in of the account. A
   type-7 unlock's own token never ends the session it resumes.

5. **Locks, and Windows' own sign-in record** (round MX42). Security 4800 /
   4801 (the workstation locked / unlocked, when that auditing is on) are kept
   on the session they belong to (by LogonId, else the account and the window)
   as ``locks``, each lock paired with the unlock after it into a "locked"
   pause; a type-7 unlock (4624) closes a lock no 4801 closed. Winlogon's
   System 7001 / 7002 (sign-in / sign-out notifications, written with no
   auditing configured and kept far longer than Security) carry the account's
   SID: a 7002 ends a session no 4634 / 4647 ended (``end_basis`` "winlogon"),
   and a 7001 that no Security sign-in matches - the Security log has rolled
   over - opens a session of its own, from the System log, ended by that
   account's next 7002. A 7001 / 7002 with no SID, or a SID no profile has,
   names nobody and opens nothing.

6. **A sitting never runs across a start-up, a shutdown or a crash** (round
   D152-UBAFACTS, #2). A sign-out and a sign-in a minute apart with a
   restart between them are two sittings: no chain is made across a machine
   boundary (EventLog 6005 / 6006 / 6008, the 1074 shutdown or restart,
   Kernel-Power 41 written at the start after a crash, Kernel-General 12 /
   13), and a Winlogon 7002 after the next start-up never ends a sitting
   begun before it. A boundary at the very second a session started is the
   one it followed, not one between; a 1074 with no 6006 / 6008 / 12 / 13
   within SHUTDOWN_FOLLOW_SECONDS after it was cancelled (shutdown /a) and
   is no boundary.

7. **A re-authentication is no new sitting and no unlock** (round
   D152-UBAFACTS, #3). Windows can check the account again inside a sitting:
   a sign-in (type 2, 10 or 11) and a type-7 logon arrive within seconds,
   and every one of their LogonIds is logged off within the same seconds. A
   sign-in whose every LogonId is logged off within REAUTH_SECONDS of it,
   while the account's sitting is still running (no boundary between), is
   kept on that sitting as a re-authentication (``reauths``), never as a new
   session or a sign-out; a type-7 logon within REAUTH_SECONDS of a sign-in
   or a re-authentication is one too, never an unlock - unless a lock (4800)
   is open before it, which makes it an unlock. From the account's first
   4800 / 4801 on, the case audits its locks, and a type 7 is an unlock only
   after a lock. An open sitting's bound (``context_end_ts``) is worked out
   after the chaining, so a re-authentication's start never bounds it.
"""

import bisect
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from uba.utils import log_parser, sid_utils
from uba.utils.timeparse import epoch_seconds, normalize_ts

logger = logging.getLogger(__name__)

# A sign-in this soon after the same account's sign-out continues the session
# (a pause), the Workday's `pause_gap_minutes` (uba/engine/workday.py).
CHAIN_GAP_SECONDS = 5 * 60
REMOTE_LOGON_TYPE = "10"

# Logon types that open a session. Type 7 (unlock) resumes instead.
SESSION_OPENING_LOGON_TYPES = ("2", "10", "11")
UNLOCK_LOGON_TYPE = "7"

# Workstation locked / unlocked (Security; auditing "Other Logon/Logoff
# Events" must be on), and Winlogon's sign-in / sign-out notifications.
LOCK_EID, UNLOCK_EID = 4800, 4801
WINLOGON_LOGON_EID, WINLOGON_LOGOFF_EID = 7001, 7002
# A Winlogon 7001 this close to a Security sign-in of the same account is the
# same sign-in, not a second session.
WINLOGON_MATCH_SECONDS = 120
WINLOGON_LABEL = "sign-in (Windows sign-in record, System log)"

# System-log events that bound a session from the outside: a shutdown or a
# boot means whatever was signed in is no longer signed in.
_MACHINE_BOUNDARY_EIDS = (1074, 6005, 6006, 6008)
# ... and the ones read only from their own writer (round D152-UBAFACTS, #2):
# Kernel-Power 41 (the start after a crash or a lost power) and
# Kernel-General 12 / 13 (the operating system started / is shutting down)
_SOURCED_BOUNDARY_EIDS = ((41, "%Kernel-Power%"), (12, "%Kernel-General%"), (13, "%Kernel-General%"))
# The boundaries written as the machine starts (the rest are written as it
# stops): a sitting begun before one of them was over by then.
_START_BOUNDARY_EIDS = (6005, 6008, 41, 12)
# A 1074 (a shutdown or restart asked for) is a boundary only when the
# machine went down after it: a 6006, 6008, Kernel-General 12 or 13 within
# this many seconds. Else it was cancelled (shutdown /a) and nothing stopped
# (round D152-UBAFACTS review, 5).
SHUTDOWN_INITIATED_EID = 1074
SHUTDOWN_FOLLOW_EIDS = (6006, 6008, 12, 13)
SHUTDOWN_FOLLOW_SECONDS = 600


def _shutdown_followed(at_ts, follows) -> bool:
    """Whether the machine went down (an epoch in `follows`, sorted: the
    6006 / 6008 / 12 / 13 read) within SHUTDOWN_FOLLOW_SECONDS of the 1074
    at `at_ts`; one in the 1074's own second counts, whichever was read
    first."""
    at = epoch_seconds(at_ts)
    if at is None:
        return True
    i = bisect.bisect_left(follows, at)
    return i < len(follows) and follows[i] - at <= SHUTDOWN_FOLLOW_SECONDS


# A sign-in whose every LogonId is logged off this soon, inside a sitting, is
# a re-authentication; so is a type-7 logon this close to a sign-in (round
# D152-UBAFACTS, #3: "the same few seconds").
REAUTH_SECONDS = 5

# How a session ended — the analyst must be able to tell a recorded sign-out
# from an absence of evidence.
END_BASIS_LABEL = {
    "logoff": "signed out",
    "signout": "chose Sign out",
    "same-second": "sign-out recorded in the same second as the sign-in",
    "winlogon": "signed out (Windows sign-in record, System 7002)",
    "open": "no sign-out recorded",
}


# Bumped whenever a session's time or account is set (Session.__setattr__),
# so a SessionIndex's lookup tables are rebuilt after any such change, even
# one made to a session in place.
_CHANGES = [0]
_INDEXED = frozenset(("start_ts", "end_ts", "context_end_ts", "sid"))


def _epoch_once(obj, slot, ts):
    """epoch_seconds(ts), parsed once per string object: kept in the object's
    own __dict__ (not a dataclass field, so never compared, shown or stored)
    beside the string it came from."""
    kept = obj.__dict__.get(slot)
    if kept is not None and kept[0] is ts:
        return kept[1]
    value = epoch_seconds(ts)
    obj.__dict__[slot] = (ts, value)
    return value


@dataclass
class Session:
    username: str
    sid: str
    logon_type: str
    logon_type_label: str
    start_ts: str
    end_ts: Optional[str] = None        # None = no logoff was recorded
    end_basis: str = "open"             # logoff | signout | same-second | open
    # Bound used only for "was this user signed in at moment X" annotation.
    # Derived from the next machine boundary / next logon, NEVER presented as
    # the end of the session and never used to compute a duration.
    context_end_ts: Optional[str] = None
    logon_ids: List[str] = field(default_factory=list)
    unlocks: List[str] = field(default_factory=list)
    start_rowid: int = 0
    end_rowid: int = 0
    unlock_rowids: List[int] = field(default_factory=list)
    # Sign-outs followed at once by a sign-in, inside this session:
    # [{"start": sign-out, "end": the next sign-in, "kind": "signed_out"}].
    pauses: List[dict] = field(default_factory=list)
    # Locks and unlocks of this session, oldest first:
    # [{"ts", "kind": "lock" | "unlock", "event_id", "rowid"}] (4800 / 4801).
    locks: List[dict] = field(default_factory=list)
    # "security" (4624) or "winlogon" (System 7001, the Security log had none).
    source: str = "security"
    # Re-authentications inside this sitting (round D152-UBAFACTS, #3):
    # [{"ts", "logon_type", "logon_ids", "rowid"}], oldest first - a sign-in
    # or a type-7 logon whose tokens were logged off within seconds.
    reauths: List[dict] = field(default_factory=list)

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        # After the set: a reader that saw the old count cannot have built
        # its tables from the old value and keep them past the change.
        if name in _INDEXED:
            _CHANGES[0] += 1

    # The epochs are read for every event the UBA labels (SessionIndex), and
    # each reading parsed its time string again: 116k SRUM rows against 90
    # sessions spent minutes parsing the same few hundred strings
    # (D152-PERF). Each is now parsed once per string it is read from: kept
    # beside the very string object it came from, so a time set anew is
    # parsed anew.
    @property
    def start_epoch(self) -> Optional[float]:
        return _epoch_once(self, "_start_epoch_of", self.start_ts)

    @property
    def end_epoch(self) -> Optional[float]:
        return _epoch_once(self, "_end_epoch_of", self.end_ts) if self.end_ts else None

    @property
    def context_end_epoch(self) -> Optional[float]:
        """Upper bound of the annotation window. None = unbounded."""
        ts = self.end_ts or self.context_end_ts
        return _epoch_once(self, "_context_end_epoch_of", ts) if ts else None

    @property
    def duration_seconds(self) -> Optional[float]:
        """Seconds the session is *known* to have lasted, or None.

        None whenever no sign-out was recorded — there is no evidence for a
        duration, and an inferred one would read as a measurement.
        """
        start, end = self.start_epoch, self.end_epoch
        if start is None or end is None:
            return None
        return max(0.0, end - start)

    @property
    def is_open(self) -> bool:
        return self.end_ts is None

    def to_dict(self) -> dict:
        return {
            "username": self.username, "sid": self.sid,
            "logon_type": self.logon_type,
            "logon_type_label": self.logon_type_label,
            "start_ts": self.start_ts, "end_ts": self.end_ts,
            "end_basis": self.end_basis,
            "end_basis_label": END_BASIS_LABEL.get(self.end_basis, self.end_basis),
            "context_end_ts": self.context_end_ts,
            "duration_seconds": self.duration_seconds,
            "is_open": self.is_open,
            "logon_ids": list(self.logon_ids),
            "unlocks": list(self.unlocks),
            "unlock_count": len(self.unlocks),
            "pauses": [dict(p) for p in self.pauses],
            "locks": [dict(lk) for lk in self.locks],
            "source": self.source,
            "reauths": [dict(r) for r in self.reauths],
        }


class SessionIndex:
    """Queryable set of interactive sessions."""

    def __init__(self, sessions: List[Session]):
        self.sessions = sorted(
            [s for s in sessions if s.start_epoch is not None],
            key=lambda s: s.start_epoch,
        )

    def context_for(self, ts_epoch: Optional[float], sid: Optional[str] = None) -> str:
        """Human-readable annotation for a moment in time, or ''."""
        session = self.session_at(ts_epoch, sid=sid)
        if session is None:
            return ""
        return "during {}'s {}".format(session.username, session.logon_type_label)

    def user_at(self, ts_epoch: Optional[float], sid: Optional[str] = None) -> str:
        """Username of the interactive session covering a moment, or ''.

        This is the account that was signed in at that time — it is used only
        as a *labelled* association ("logged-in user"), never as proof the
        account performed the activity."""
        session = self.session_at(ts_epoch, sid=sid)
        return session.username if session else ""

    def session_at(self, ts_epoch: Optional[float], sid: Optional[str] = None) -> Optional[Session]:
        """The session covering a moment: the event's own account's when
        ``sid`` names one that covers it, else the latest covering session.

        The latest session alone was wrong whenever two accounts were signed
        in at once: on one laptop 485 of the first account's rows were put in
        the second account's session because it had signed in later. With
        no account (or none of that account's sessions covering the moment)
        the latest covering session is still the answer."""
        if ts_epoch is None:
            return None
        # The same answer as walking every session that started by then and
        # keeping the last that covers the moment (and the last of the
        # account's own), found from the other end: the sessions that started
        # by then by bisection, walked newest first, and the walk stops where
        # no earlier session reaches the moment (D152-PERF: the walk from the
        # first session, once per event, was minutes on a large case).
        starts, reach, sids = self._lookup()
        want = str(sid or "").strip().upper()
        best = None
        for i in range(bisect.bisect_right(starts, ts_epoch) - 1, -1, -1):
            if reach[i] < ts_epoch:
                break              # nothing at i or before covers the moment
            s = self.sessions[i]
            end = s.context_end_epoch
            if end is None or end >= ts_epoch:
                if best is None:
                    best = s       # latest session containing the moment wins
                    if not want:
                        break
                if sids[i] == want:
                    return s       # the account's own, the latest of them
        return best

    def _lookup(self):
        """(start epochs, reach, upper-case SIDs) of the sessions in order,
        where reach[i] is the latest annotation bound of sessions 0..i
        (infinite once one is unbounded). Built on first use, and again
        whenever `sessions` is another list or another length, or a
        session's time or account was set since."""
        built = self.__dict__.get("_built")
        if (built is not None and built[0] is self.sessions and built[1] == len(self.sessions)
                and built[2] == _CHANGES[0]):
            return built[3]
        starts, reach, sids = [], [], []
        top = float("-inf")
        for s in self.sessions:
            if s.start_epoch is None:
                break              # the walk stopped at a session with no start
            starts.append(s.start_epoch)
            end = s.context_end_epoch
            top = float("inf") if end is None else max(top, end)
            reach.append(top)
            sids.append(str(s.sid or "").strip().upper())
        tables = (starts, reach, sids)
        self.__dict__["_built"] = (self.sessions, len(self.sessions), _CHANGES[0], tables)
        return tables

    def to_list(self) -> List[dict]:
        return [s.to_dict() for s in self.sessions]


class SessionBuilder:
    """Builds interactive sessions by pairing 4624 with 4634 / 4647 on LogonId."""

    def __init__(self, db_pool, resolver=None):
        self.db_pool = db_pool
        # Optional ActorResolver: normalizes the session username via SID ->
        # UserProfiles so a Microsoft-account logon recorded as
        # 'name@outlook.com' is labelled with the profile name ('analyst'),
        # consistent with actor_name.
        self.resolver = resolver

    # ------------------------------------------------------------------ #
    def build(self) -> SessionIndex:
        conn = self.db_pool.get("logs")
        if conn is None or not self.db_pool.has_table("logs", "SecurityLogs"):
            return SessionIndex([])

        try:
            rows = conn.execute(
                "SELECT rowid, EventID, EventTimestampUTC, Keywords, EventDescription "
                "FROM SecurityLogs WHERE EventID IN (4624, 4634, 4647, 4800, 4801) "
                "ORDER BY EventTimestampUTC, rowid"
            ).fetchall()
        except Exception as e:
            logger.warning("UBA: session query failed (%s)", type(e).__name__)
            return SessionIndex([])

        logons, unlocks, logoffs, last_ts = self._collect(rows)
        sessions = self._dedupe_logons(logons)
        self._pair_logoffs(sessions, logoffs)
        # the machine's starts and stops, read once (round D152-UBAFACTS, #2)
        marks = self._machine_marks()
        starts = [ts for ts, kind in marks if kind == "start"]
        winlogon = self._winlogon_rows()
        sessions += self._winlogon_sessions(sessions, winlogon, starts)
        self._winlogon_ends(sessions, winlogon, starts)
        # Bound BEFORE attaching unlocks: an unbounded session would otherwise
        # claim an unlock that falls outside the window the evidence can place
        # it in. Bounding depends only on logons and machine boundaries.
        bounds = [ts for ts, _kind in marks]
        self._bound_open_sessions(sessions, last_ts, bounds)
        sessions = self._chain(sessions, logoffs, bounds)
        # Bound again after chaining (round D152-UBAFACTS review, 1): the
        # sittings are the chained ones, so a re-authentication's start (no
        # longer a session) or a chained sign-in never bounds a sitting
        self._rebound_sittings(sessions, last_ts, bounds)
        self._attach_unlocks(sessions, unlocks, self._locks)
        self._attach_locks(sessions, self._locks)

        open_count = sum(1 for s in sessions if s.is_open)
        logger.info("UBA: built %d interactive sessions (%d with no recorded "
                    "sign-out)", len(sessions), open_count)
        return SessionIndex(sessions)

    # ------------------------------------------------------------------ #
    def _collect(self, rows):
        """Pass one: split the rows into logons, unlocks and logoffs.

        Nothing is paired here — see the module docstring for why doing it in
        one pass silently discarded every logoff.
        """
        logons: List[dict] = []
        unlocks: List[dict] = []
        logoffs: Dict[str, List[dict]] = {}
        self._locks: List[dict] = []
        last_ts = None

        for rowid, event_id, ts, keywords, desc in rows:
            ts = normalize_ts(ts) or ts
            if ts:
                last_ts = ts if last_ts is None or ts > last_ts else last_ts
            info = log_parser.parse_payload(event_id, keywords, desc)
            if not info:
                continue

            if event_id in (LOCK_EID, UNLOCK_EID):
                identity = self._identify(info)
                if identity is None or not ts:
                    continue
                self._locks.append({
                    "username": identity[0], "sid": identity[1],
                    "logon_id": info.get("logon_id", ""), "ts": ts, "rowid": rowid,
                    "event_id": event_id, "kind": "lock" if event_id == LOCK_EID else "unlock"})
                continue
            if event_id == 4624:
                logon_type = info.get("logon_type")
                if logon_type not in SESSION_OPENING_LOGON_TYPES \
                        and logon_type != UNLOCK_LOGON_TYPE:
                    continue
                identity = self._identify(info)
                if identity is None:
                    continue
                username, sid = identity
                entry = {
                    "username": username, "sid": sid,
                    "logon_type": logon_type,
                    "logon_type_label": info.get("logon_type_label",
                                                 "interactive session"),
                    "logon_id": info.get("logon_id", ""),
                    "ts": ts, "rowid": rowid,
                }
                (unlocks if logon_type == UNLOCK_LOGON_TYPE else logons).append(entry)
            else:   # 4634 logoff / 4647 user-initiated sign-out
                logon_id = info.get("logon_id", "")
                if not logon_id:
                    continue
                logoffs.setdefault(logon_id, []).append(
                    {"ts": ts, "rowid": rowid, "event_id": event_id})

        return logons, unlocks, logoffs, last_ts

    def _identify(self, info):
        """(username, sid) for a human interactive logon, or None.

        Service pseudo-accounts (DWM-1, UMFD-0, ...) log on interactively as
        type 2 constantly; they are not people and must never open a session.
        """
        user = info.get("target_user", "")
        sid = sid_utils.normalize_sid(info.get("target_sid"))
        if not sid_utils.is_human_account_name(user):
            return None
        if sid and sid_utils.classify_sid(sid) != "human_candidate":
            return None
        # Prefer the profile display name for this SID when available.
        profile_name = (self.resolver.username_for_sid(sid)
                        if self.resolver and sid else None)
        username = profile_name or user
        if not username:
            return None
        return username, sid

    # ------------------------------------------------------------------ #
    @staticmethod
    def _dedupe_logons(logons: List[dict]) -> List[Session]:
        """Collapse Windows' duplicate 4624 rows into one session each.

        Windows logs an interactive logon twice, which previously produced two
        identical overlapping sessions (and two identical "signed in" cards).
        The LogonIds differ, so both are kept on the surviving session — the
        logoff can arrive against either one.
        """
        by_key: Dict[tuple, Session] = {}
        for entry in logons:
            key = (entry["username"], entry["logon_type"], entry["ts"])
            session = by_key.get(key)
            if session is None:
                session = Session(
                    username=entry["username"], sid=entry["sid"],
                    logon_type=entry["logon_type"],
                    logon_type_label=entry["logon_type_label"],
                    start_ts=entry["ts"], start_rowid=entry["rowid"],
                )
                by_key[key] = session
            if entry["logon_id"] and entry["logon_id"] not in session.logon_ids:
                session.logon_ids.append(entry["logon_id"])
        return sorted(by_key.values(), key=lambda s: (s.start_ts, s.username))

    # ------------------------------------------------------------------ #
    @staticmethod
    def _pair_logoffs(sessions: List[Session], logoffs: Dict[str, List[dict]]):
        """Pass two: close each session from the logoffs for its LogonIds.

        Order-independent by construction. A logoff timestamped strictly before
        its own logon is clock skew and is skipped rather than producing a
        negative duration; one in the same second is kept but flagged, because
        that is what the log records.
        """
        claimed = set()
        for session in sessions:
            best = None
            same_second = None
            closed_ids = set()
            for logon_id in session.logon_ids:
                for cand in logoffs.get(logon_id, []):
                    marker = (logon_id, cand["rowid"])
                    if marker in claimed:
                        continue
                    if not cand["ts"] or cand["ts"] < session.start_ts:
                        continue            # predates its own logon: skew
                    closed_ids.add(logon_id)
                    if cand["ts"] == session.start_ts:
                        # A logoff in the sign-in's own second: the linked
                        # token of the sign-in, unless it is the only one.
                        if same_second is None:
                            same_second = (marker, cand)
                        continue
                    if best is None or cand["ts"] < best[1]["ts"]:
                        best = (marker, cand)
            # An interactive sign-in (types 2, 10, 11) is never ended by a
            # logoff in its own first second, one token or two: Windows logs
            # its linked tokens off then, and the sitting runs on to its
            # logoff, lock or shutdown (round UBA-R4, R4-7; the lead's Q3)
            if best is None and same_second is not None \
                    and str(session.logon_type) not in SESSION_OPENING_LOGON_TYPES \
                    and closed_ids >= set(session.logon_ids):
                best = same_second
            if best is None:
                continue
            marker, cand = best
            claimed.add(marker)
            session.end_ts = cand["ts"]
            session.end_rowid = cand["rowid"]
            if cand["ts"] == session.start_ts:
                session.end_basis = "same-second"
            else:
                session.end_basis = "signout" if cand["event_id"] == 4647 else "logoff"

    # ------------------------------------------------------------------ #
    @staticmethod
    def _chain(sessions: List[Session], logoffs: Optional[Dict[str, List[dict]]] = None,
               boundaries: Optional[List[str]] = None) -> List[Session]:
        """A sign-in of the same account within CHAIN_GAP_SECONDS of its
        sign-out continues that session: one sitting with a pause, never two
        sessions. A Remote Desktop sign-in never continues a session at the
        keyboard (or the other way round). Never across a machine start, stop
        or crash in `boundaries` (round D152-UBAFACTS, #2). A sign-in whose
        every LogonId was logged off within REAUTH_SECONDS, while the
        account's sitting still ran, is a re-authentication of that sitting
        (#3), kept in its ``reauths``."""
        from uba.utils.timeparse import epoch_seconds as _ep
        marks = sorted(boundaries or [])

        def crosses(a, b):
            # a start, stop or crash after a, up to b: one at a's own second
            # is the one a followed, not one between them
            i = bisect.bisect_right(marks, a)
            return i < len(marks) and marks[i] <= b

        out: List[Session] = []
        for s in sorted(sessions, key=lambda x: (x.start_ts, x.username)):
            prev = next((p for p in reversed(out) if p.username == s.username), None)
            same_kind = prev is not None and \
                (prev.logon_type == REMOTE_LOGON_TYPE) == (s.logon_type == REMOTE_LOGON_TYPE)
            if same_kind and prev.start_ts <= s.start_ts \
                    and (prev.end_ts is None or prev.end_ts >= s.start_ts) \
                    and not crosses(prev.start_ts, s.start_ts) \
                    and SessionBuilder._reauthenticated(s, logoffs):
                # the sitting's bound is recomputed after chaining (build):
                # a re-authentication's start never bounds it
                prev.reauths.append({"ts": s.start_ts, "logon_type": s.logon_type,
                                     "logon_ids": list(s.logon_ids), "rowid": s.start_rowid})
                continue
            if same_kind and prev.end_ts and prev.end_basis != "same-second" \
                    and not crosses(prev.end_ts, s.start_ts):
                a, b = _ep(prev.end_ts), _ep(s.start_ts)
                if a is not None and b is not None and 0 <= b - a <= CHAIN_GAP_SECONDS:
                    prev.pauses.append({"start": prev.end_ts, "end": s.start_ts, "kind": "signed_out"})
                    prev.pauses.extend(s.pauses)
                    prev.reauths.extend(s.reauths)
                    prev.end_ts, prev.end_basis, prev.end_rowid = s.end_ts, s.end_basis, s.end_rowid
                    prev.context_end_ts = s.context_end_ts
                    for lid in s.logon_ids:
                        if lid not in prev.logon_ids:
                            prev.logon_ids.append(lid)
                    continue
            out.append(s)
        return out

    @staticmethod
    def _reauthenticated(s: Session, logoffs: Optional[Dict[str, List[dict]]]) -> bool:
        """Whether every LogonId of a Security sign-in was logged off within
        REAUTH_SECONDS of it: Windows checking the account again, not a
        sitting (round D152-UBAFACTS, #3)."""
        if not logoffs or s.source != "security" or not s.logon_ids:
            return False
        start = s.start_epoch
        if start is None:
            return False
        for lid in s.logon_ids:
            if not any(c.get("ts") and 0 <= (epoch_seconds(c["ts"]) or -1e18) - start <= REAUTH_SECONDS
                       for c in logoffs.get(lid, [])):
                return False
        return True

    # ------------------------------------------------------------------ #
    @staticmethod
    def _attach_unlocks(sessions: List[Session], unlocks: List[dict], locks: Optional[List[dict]] = None):
        """Record type-7 unlocks on the session they resumed.

        An unlock that no session covers is not invented into one — the unlock
        *event* is still reported by the sessions_unlock rule; only the session
        model stays silent about a window it cannot evidence.

        Which type 7 is an unlock (round D152-UBAFACTS, #3, and its review):
        1. after a lock (4800) no unlock has closed yet: an unlock, even with
           a sign-in beside it;
        2. else within REAUTH_SECONDS of a sign-in or a re-authentication of
           the account: part of that check, kept in the session's ``reauths``;
        3. else, from the account's first lock record (4800 / 4801) on, the
           case audits its locks: with no lock open it is a re-authentication;
        4. else (no lock auditing yet): an unlock, as before.
        """
        # Every time is parsed once, into per-account sorted lists searched
        # with bisect (round D152-UBAFACTS re-review, 1): a case with thousands
        # of locks and unlocks is read in one pass, never once per unlock.
        marks_by_user: Dict[str, List[tuple]] = {}
        for t, kind, who in sorted((e["ts"], e["kind"], e["username"]) for e in (locks or []) if e.get("ts")):
            marks_by_user.setdefault(who, []).append((t, kind, epoch_seconds(t)))
        mark_ts = {who: [m[0] for m in marks] for who, marks in marks_by_user.items()}
        first_lock: Dict[str, str] = {who: marks[0][0] for who, marks in marks_by_user.items()}

        def locked_before(user, ts):
            # the 4801 of this very unlock is written in the same second or
            # two as its type 7, either first: an unlock mark closes the lock
            # only when it came REAUTH_SECONDS or more before. The latest
            # mark at or before ts that decides: a lock opens, an unlock
            # closes; an unlock too close to ts decides nothing.
            marks = marks_by_user.get(user)
            if not marks:
                return False
            at = epoch_seconds(ts)
            i = bisect.bisect_right(mark_ts[user], ts) - 1
            while i >= 0:
                _t, kind, e = marks[i]
                if kind == "lock":
                    return True
                if at is None or e is None or at - e >= REAUTH_SECONDS:
                    return False
                i -= 1
            return False

        # each account's sign-in and re-authentication moments, as epochs
        moments: Dict[str, List[float]] = {}
        sessions_by_user: Dict[str, List[Session]] = {}
        for s in sessions:
            sessions_by_user.setdefault(s.username, []).append(s)
            got = moments.setdefault(s.username, [])
            for moment in [s.start_ts] + [r["ts"] for r in s.reauths]:
                t = epoch_seconds(moment)
                if t is not None:
                    got.append(t)
        for got in moments.values():
            got.sort()

        def near_sign_in(user, ts):
            at = epoch_seconds(ts)
            got = moments.get(user)
            if at is None or not got:
                return False
            i = bisect.bisect_left(got, at - REAUTH_SECONDS)
            return i < len(got) and got[i] <= at + REAUTH_SECONDS

        for entry in unlocks:
            ts = entry["ts"]
            if not ts:
                continue
            covering = None
            for session in sessions_by_user.get(entry["username"], ()):
                if session.start_ts > ts:
                    continue
                bound = session.end_ts or session.context_end_ts
                if bound is None or bound >= ts:
                    covering = session
            if covering is None:
                continue
            user = entry["username"]
            audited = user in first_lock and ts >= first_lock[user]
            if not locked_before(user, ts) and (near_sign_in(user, ts) or audited):
                if not any(r["ts"] == ts and r["logon_type"] == UNLOCK_LOGON_TYPE for r in covering.reauths):
                    covering.reauths.append({"ts": ts, "logon_type": UNLOCK_LOGON_TYPE,
                                             "logon_ids": [entry["logon_id"]] if entry.get("logon_id") else [],
                                             "rowid": entry["rowid"]})
                    covering.reauths.sort(key=lambda r: r["ts"])
                    # a re-authentication is a moment the next type 7 is near
                    at = epoch_seconds(ts)
                    if at is not None:
                        bisect.insort(moments.setdefault(user, []), at)
                elif entry.get("logon_id"):
                    kept = next(r for r in covering.reauths
                                if r["ts"] == ts and r["logon_type"] == UNLOCK_LOGON_TYPE)
                    if entry["logon_id"] not in kept["logon_ids"]:
                        kept["logon_ids"].append(entry["logon_id"])
                continue
            if ts not in covering.unlocks:
                covering.unlocks.append(ts)
                covering.unlock_rowids.append(entry["rowid"])

    # ------------------------------------------------------------------ #
    @staticmethod
    def _attach_locks(sessions: List[Session], locks: List[dict]):
        """Keep each 4800 / 4801 on its session (by LogonId, else the account
        and the session's window), and pair each lock with the unlock after it
        - a 4801, or a type-7 unlock - into a "locked" pause."""
        for entry in sorted(locks, key=lambda e: (e["ts"], e["rowid"])):
            owner = None
            if entry["logon_id"]:
                owner = next((s for s in sessions if entry["logon_id"] in s.logon_ids), None)
            if owner is None:
                for s in sessions:
                    if s.username != entry["username"] or s.start_ts > entry["ts"]:
                        continue
                    bound = s.end_ts or s.context_end_ts
                    if bound is None or bound >= entry["ts"]:
                        owner = s
            if owner is None:
                continue
            owner.locks.append({"ts": entry["ts"], "kind": entry["kind"],
                                "event_id": entry["event_id"], "rowid": entry["rowid"]})
        for s in sessions:
            marks = [(lk["ts"], lk["kind"]) for lk in s.locks]
            marks += [(u, "unlock") for u in s.unlocks]
            open_lock = None
            for ts, kind in sorted(marks):
                if kind == "lock":
                    open_lock = open_lock or ts
                elif open_lock is not None:
                    s.pauses.append({"start": open_lock, "end": ts, "kind": "locked"})
                    open_lock = None
            if open_lock is not None:
                end = s.end_ts or s.context_end_ts
                if end and end >= open_lock:
                    # Locked until the session ended: no unlock was recorded.
                    s.pauses.append({"start": open_lock, "end": end, "kind": "locked"})
            s.pauses.sort(key=lambda p: (p["start"], p["end"]))

    # ------------------------------------------------------------------ #
    def _winlogon_rows(self) -> List[dict]:
        """Winlogon 7001 / 7002 rows that name an account by SID, oldest first."""
        conn = self.db_pool.get("logs")
        if conn is None or not self.db_pool.has_table("logs", "SystemLogs"):
            return []
        try:
            rows = conn.execute(
                "SELECT rowid, EventID, EventTimestampUTC, Keywords, EventDescription "
                "FROM SystemLogs WHERE EventID IN (?, ?) AND Source LIKE ? "
                "ORDER BY EventTimestampUTC, rowid",
                (WINLOGON_LOGON_EID, WINLOGON_LOGOFF_EID, "%Winlogon%")).fetchall()
        except Exception as e:
            logger.debug("UBA: Winlogon query failed (%s)", type(e).__name__)
            return []
        from uba.engine.extractors.logs import _winlogon_user_sid
        out = []
        for rowid, eid, ts, keywords, desc in rows:
            ts = normalize_ts(ts)
            sid = sid_utils.normalize_sid(_winlogon_user_sid(keywords, desc))
            name = (self.resolver.username_for_sid(sid)
                    if self.resolver is not None and sid else None)
            if not ts or not sid or not name:
                continue            # no SID, or one no profile has: names nobody
            out.append({"ts": ts, "eid": int(eid), "sid": sid, "username": name, "rowid": rowid})
        return out

    @staticmethod
    def _next_start(starts: Optional[List[str]], after: str) -> Optional[str]:
        """The first machine start-up (or start after a crash) after `after`."""
        marks = starts or []
        i = bisect.bisect_right(marks, after)
        return marks[i] if i < len(marks) else None

    @staticmethod
    def _winlogon_sessions(sessions: List[Session], rows: List[dict],
                           starts: Optional[List[str]] = None) -> List[Session]:
        """Sessions from a 7001 that no Security sign-in of the account matches
        (the Security log rolled over), each ended by the account's next 7002
        - before the machine's next start-up (round D152-UBAFACTS, #2)."""
        starts = sorted(starts or [])
        out = []
        for i, r in enumerate(rows):
            if r["eid"] != WINLOGON_LOGON_EID:
                continue
            t = epoch_seconds(r["ts"])
            if t is None:
                continue
            matched = False
            for s in sessions:
                if s.username != r["username"]:
                    continue
                st = s.start_epoch
                if st is not None and abs(st - t) <= WINLOGON_MATCH_SECONDS:
                    matched = True
                    break
                end = s.end_epoch
                if st is not None and end is not None and st <= t <= end:
                    matched = True
                    break
            if matched:
                continue
            session = Session(username=r["username"], sid=r["sid"], logon_type="",
                              logon_type_label=WINLOGON_LABEL, start_ts=r["ts"],
                              start_rowid=r["rowid"], source="winlogon")
            boot = SessionBuilder._next_start(starts, r["ts"])
            for later in rows[i + 1:]:
                if boot is not None and later["ts"] >= boot:
                    break           # the machine started again: this sitting was over
                if later["sid"] != r["sid"]:
                    continue
                if later["eid"] == WINLOGON_LOGON_EID:
                    break
                session.end_ts, session.end_rowid = later["ts"], later["rowid"]
                session.end_basis = "winlogon"
                break
            out.append(session)
        return out

    @staticmethod
    def _winlogon_ends(sessions: List[Session], rows: List[dict], starts: Optional[List[str]] = None):
        """A session no 4634 / 4647 ended takes the account's first 7002 after
        its start - before the account's next sign-in, and before the
        machine's next start-up (round D152-UBAFACTS, #2)."""
        starts = sorted(starts or [])
        for s in sessions:
            if not s.is_open:
                continue
            nxt = min((o.start_ts for o in sessions
                       if o is not s and o.username == s.username and o.start_ts > s.start_ts),
                      default=None)
            boot = SessionBuilder._next_start(starts, s.start_ts)
            if boot is not None and (nxt is None or boot < nxt):
                nxt = boot
            for r in rows:
                if r["eid"] != WINLOGON_LOGOFF_EID or r["username"] != s.username:
                    continue
                if r["ts"] <= s.start_ts or (nxt is not None and r["ts"] >= nxt):
                    continue
                s.end_ts, s.end_rowid, s.end_basis = r["ts"], r["rowid"], "winlogon"
                break

    # ------------------------------------------------------------------ #
    def _bound_open_sessions(self, sessions: List[Session], last_ts, boundaries=None):
        """Give every unfinished session an annotation bound (not an end).

        The bound is the first thing that proves the session was over: a
        shutdown/boot, or the same account signing in again. The last log
        timestamp is only the final fallback. This is what stops a session with
        no recorded sign-out from labelling weeks of unrelated activity with
        its user.
        """
        if boundaries is None:
            boundaries = self._machine_boundaries()
        starts_by_user: Dict[str, List[str]] = {}
        for session in sessions:
            starts_by_user.setdefault(session.username, []).append(session.start_ts)

        for session in sessions:
            if not session.is_open:
                continue
            candidates = [ts for ts in boundaries if ts > session.start_ts]
            candidates += [ts for ts in starts_by_user.get(session.username, [])
                           if ts > session.start_ts]
            if candidates:
                session.context_end_ts = min(candidates)
            elif last_ts and last_ts > session.start_ts:
                session.context_end_ts = last_ts

    @staticmethod
    def _rebound_sittings(sessions: List[Session], last_ts, boundaries):
        """The bound of every open sitting after chaining (round
        D152-UBAFACTS review, 1): read from the sitting's latest sign-in (a
        chained one included), never from a re-authentication's start, which
        is no session any more. The first machine boundary after it, or the
        account's next sitting, else the last record."""
        starts_by_user: Dict[str, List[str]] = {}
        for session in sessions:
            starts_by_user.setdefault(session.username, []).append(session.start_ts)
        for session in sessions:
            if not session.is_open:
                continue
            anchor = max([session.start_ts] + [p["end"] for p in session.pauses
                                               if p.get("kind") == "signed_out" and p.get("end")])
            candidates = [ts for ts in boundaries if ts > anchor]
            candidates += [ts for ts in starts_by_user.get(session.username, []) if ts > anchor]
            if candidates:
                session.context_end_ts = min(candidates)
            elif last_ts and last_ts > anchor:
                session.context_end_ts = last_ts
            else:
                session.context_end_ts = None

    def _machine_boundaries(self) -> List[str]:
        """Sorted timestamps of boots and shutdowns from the System log."""
        return [ts for ts, _kind in self._machine_marks()]

    def _machine_marks(self) -> List[tuple]:
        """Sorted (timestamp, "start" | "stop") of the machine's start-ups,
        crashes (written at the start after them) and shutdowns from the
        System log (round D152-UBAFACTS, #2)."""
        conn = self.db_pool.get("logs")
        if conn is None or not self.db_pool.has_table("logs", "SystemLogs"):
            return []
        marks = ",".join("?" for _ in _MACHINE_BOUNDARY_EIDS)
        sourced = " OR ".join("(EventID = ? AND Source LIKE ?)" for _ in _SOURCED_BOUNDARY_EIDS)
        params = list(_MACHINE_BOUNDARY_EIDS)
        for eid, source in _SOURCED_BOUNDARY_EIDS:
            params += [eid, source]
        try:
            rows = conn.execute(
                "SELECT EventTimestampUTC, EventID FROM SystemLogs "
                "WHERE EventID IN ({}) OR {} ORDER BY EventTimestampUTC".format(marks, sourced),
                params).fetchall()
        except Exception:
            try:            # a SystemLogs table with no Source column
                rows = conn.execute(
                    "SELECT EventTimestampUTC, EventID FROM SystemLogs "
                    "WHERE EventID IN ({}) ORDER BY EventTimestampUTC".format(marks),
                    list(_MACHINE_BOUNDARY_EIDS)).fetchall()
            except Exception as e:
                logger.debug("UBA: machine boundary query failed (%s)", type(e).__name__)
                return []
        read = []
        for ts, eid in rows:
            norm = normalize_ts(ts)
            if norm:
                try:
                    eid = int(eid)
                except (TypeError, ValueError):
                    eid = None
                read.append((norm, eid))
        read.sort(key=lambda r: r[0])
        follows = sorted(t for t in (epoch_seconds(n) for n, eid in read if eid in SHUTDOWN_FOLLOW_EIDS)
                         if t is not None)
        out = []
        for norm, eid in read:
            if eid == SHUTDOWN_INITIATED_EID and not _shutdown_followed(norm, follows):
                continue        # a shutdown or restart cancelled (shutdown /a): no boundary
            out.append((norm, "start" if eid in _START_BOUNDARY_EIDS else "stop"))
        return sorted(out)
