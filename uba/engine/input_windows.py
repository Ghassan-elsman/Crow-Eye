"""SRUM's App Timeline as windows of focus and input, per person and program.

The reading of Windows' own input record the desktop keeps public: one row
per program and stretch (InputWindows), the 4-second slots its *_timeline
bitmaps decode to (input_runs), and whether a window was used actively or
left open in front, idle (active, ACTIVE_SHARE, IDLE_WORDS). The session
story's input lines, the time in front per app and the Workday read it.

Crow-Eye Sentinel's attribution reads the same windows; where it is
present it names a Store app's package family on each window, else the
family is left empty.
"""

import logging
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
from typing import List, Optional

from uba.edition import private_module
from uba.utils.timeparse import _canonical

logger = logging.getLogger(__name__)


def _family(value) -> str:
    """The AppX package family a window's path names (path_geometry.family_of,
    the full edition's own reading where it is present); '' otherwise."""
    who_drove = private_module("who_drove")
    if who_drove is not None:
        return who_drove._family(value)
    from uba.engine import path_geometry
    return path_geometry.family_of(value)


SLACK_MINUTES = 5          # an activity just after a window closed still belongs to it


# A line stamped at its window's start in whole seconds (the fraction cut)
# is still inside it (round UBA-R4, R4-3)
START_GRACE = timedelta(seconds=1)


# Active use: keyboard + mouse in the program's own window at least this share
# of its focus time; below it the program was left open in front, idle (round
# UBA-R4, R4-11, the lead's Q1 ruling: no separate 60 s rule)
ACTIVE_SHARE = 0.10


IDLE_WORDS = "left open in front, idle"


def _base(path) -> str:
    p = str(path or "").strip().strip('"').replace("/", "\\")
    return p.rsplit("\\", 1)[-1].lower()


def _dt(ts) -> Optional[datetime]:
    try:
        text = str(ts)[:19]
        # the app-wide form read from its fields, as strptime reads it, without
        # strptime's format and locale work (D152-PERF2: 237,000 calls, 2.8 s)
        dt = _canonical(text)
        if dt is not None:
            return dt
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------ input windows
LONG_WINDOW = timedelta(hours=6)    # a window longer is kept apart from the bisected index


class InputWindows:
    """SRUM App Timeline rows as windows of focus and input, per person and app.

    One row is one program for one account over a stretch that ends at
    `end_time` and lasted `span_ms` (roughly an hour). Seconds of focus,
    keyboard and mouse input are totals for that stretch."""

    def __init__(self, rows: List[dict]):
        self.rows = rows
        self.by_sid = defaultdict(list)
        for w in rows:
            self.by_sid[w["sid"]].append(w)
        self.by_app = defaultdict(list)
        for w in rows:
            self.by_app[w["app"]].append(w)
        # an index per account, per program and over all: the windows sorted
        # by start, and the longest window's length, so every window that can
        # cover a moment lies in one bisected range, whatever how many overlap
        # (round UBA-R4, revision 7, ruling 4: no fixed slice drops one)
        self._sid_index = {sid: self._index(ws) for sid, ws in self.by_sid.items()}
        self._app_index = {app: self._index(ws) for app, ws in self.by_app.items()}
        self._all_index = self._index(list(rows))
        self.starts = {sid: ix[1] for sid, ix in self._sid_index.items()}

    @staticmethod
    def _index(ws):
        """(normal windows sorted by start, their starts, the longest normal
        window, the long windows): a window over LONG_WINDOW goes in a small
        list scanned as it is, so one long (or damaged) span never widens
        every bisected range (round UBA-R4, revision 8, ruling 3)."""
        ws.sort(key=lambda w: w["start"])
        normal = [w for w in ws if (w["end"] - w["start"]) <= LONG_WINDOW]
        long_ = [w for w in ws if (w["end"] - w["start"]) > LONG_WINDOW]
        longest = max(((w["end"] - w["start"]) for w in normal), default=timedelta(0))
        return normal, [w["start"] for w in normal], max(longest, timedelta(0)), long_

    @staticmethod
    def _cover(index, when: datetime) -> List[dict]:
        """The windows of an index that cover `when` (with the slack), in
        start order."""
        ws, starts, longest, long_ = index
        slack = timedelta(minutes=SLACK_MINUTES)
        out = []
        if ws:
            lo = bisect_left(starts, when - slack - longest)
            hi = bisect_right(starts, when + START_GRACE)
            out = [w for w in ws[lo:hi] if w["start"] - START_GRACE <= when <= w["end"] + slack]
        if long_:
            extra = [w for w in long_ if w["start"] - START_GRACE <= when <= w["end"] + slack]
            if extra:
                out = sorted(out + extra, key=lambda w: w["start"])
        return out

    @staticmethod
    def _overlap(index, a: datetime, b: datetime) -> List[dict]:
        """The windows of an index that overlap [a, b], in start order."""
        ws, starts, longest, long_ = index
        out = []
        if ws:
            lo = bisect_left(starts, a - longest)
            hi = bisect_left(starts, b)
            out = [w for w in ws[lo:hi] if w["end"] > a and w["start"] < b]
        if long_:
            extra = [w for w in long_ if w["end"] > a and w["start"] < b]
            if extra:
                out = sorted(out + extra, key=lambda w: w["start"])
        return out

    def overlapping(self, sid: str, a: datetime, b: datetime) -> List[dict]:
        """Windows of this account that overlap [a, b] (a SRUM record's hour:
        revision 7, ruling 1)."""
        index = self._sid_index.get(sid)
        return self._overlap(index, a, b) if index else []

    def overlapping_app(self, app: str, a: datetime, b: datetime) -> List[dict]:
        index = self._app_index.get(app)
        return self._overlap(index, a, b) if index else []

    @classmethod
    def load(cls, pool, start: Optional[datetime] = None, end: Optional[datetime] = None) -> "InputWindows":
        """Every App Timeline row, or only those whose record time falls in
        [start, end] (the Who drove it tab's one day)."""
        rows = []
        if pool is None or not pool.has_table("srum", "srum_app_timeline"):
            return cls(rows)
        conn = pool.get("srum")
        cols = ("timestamp", "end_time", "span_ms", "duration_ms", "app_name", "app_path",
                "user_sid", "user_name", "in_focus_s", "user_input_s",
                "keyboard_input_s", "mouse_input_s", "timeline_end", "user_input_timeline",
                "flags", "in_focus_timeline", "keyboard_input_timeline",
                # microphone input (a call) and sound out (round D152-UBATIME)
                "audio_in_s", "audio_out_s")
        have = [c if pool.has_column("srum", "srum_app_timeline", c) else "NULL" for c in cols]
        where, args = "", ()
        if start is not None and end is not None and have[0] != "NULL":
            where = " WHERE timestamp >= ? AND timestamp <= ?"
            args = (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"))
        try:
            cur = conn.execute("SELECT rowid, %s FROM srum_app_timeline%s" % (", ".join(have), where), args)
        except Exception as e:
            logger.warning("UBA: SRUM input windows not read (%s)", type(e).__name__)
            return cls(rows)
        from uba.utils import sid_utils
        for r in cur:
            end = _dt(r[2]) or _dt(r[1])
            span = r[3] or r[4]
            try:
                span = float(span)
            except (TypeError, ValueError):
                span = None
            if end is None or not span:
                continue
            num = []
            for v in r[9:13] + r[18:20]:
                try:
                    num.append(float(v or 0))
                except (TypeError, ValueError):
                    num.append(0.0)
            rows.append({
                "rowid": r[0], "end": end, "start": end - timedelta(milliseconds=span),
                # the SRUM write the row came in (about once an hour), and its
                # seconds of microphone input and of sound out (round D152-UBATIME)
                "record": _dt(r[1]), "audio_in": num[4], "audio_out": num[5],
                # the program by its own name where SRUM gives one (a Store
                # app's path is its package family, not a file: round 13, M2)
                "app": _base(r[5]) if str(r[5] or "").strip().lower().endswith(".exe") else _base(r[6] or r[5]),
                "app_label": str(r[5] or _base(r[6])),
                # the program's full path as SRUM wrote it (round 12, R12-2):
                # the started program's own input is matched by it
                "app_path": str(r[6] or ""),
                # the package family a Store app's window names (round 13, M2)
                "family": _family(r[6]),
                "sid": sid_utils.normalize_sid(r[7]) or "", "user": str(r[8] or ""),
                "focus": num[0], "input": num[1], "keyboard": num[2], "mouse": num[3],
                "runs": input_runs(r[14], slot_end(r[13])),
                "keyboard_runs": input_runs(r[17], slot_end(r[13])),
                # SRUM keeps a foreground record (Flags bit 0x100, the only rows
                # with focus time) and a background record per program and
                # stretch (proven on this machine's rows, 2026-11-03).
                "fg": bool(_int(r[15]) & FOREGROUND_FLAG) or num[0] > 0,
                "focus_end": slot_end(r[13]),
                "focus_bits": _int(r[16]),
                "focus_runs": input_runs(r[16], slot_end(r[13]))})
        return cls(rows)

    def covering(self, sid: str, when: datetime) -> List[dict]:
        """Windows of this account that cover `when` (with the slack). A
        window covers a line stamped at its own start, which the stamp gives
        in whole seconds (round UBA-R4, R4-3: a window from 09:00:58.766
        covers its line at 09:00:58)."""
        index = self._sid_index.get(sid)
        return self._cover(index, when) if index else []

    def covering_app(self, app: str, when: datetime) -> List[dict]:
        """Windows of this program (any account) that cover `when`."""
        index = self._app_index.get(app)
        return self._cover(index, when) if index else []

    def covering_any(self, when: datetime) -> List[dict]:
        """Every window (any program, any account) that covers `when`."""
        return self._cover(self._all_index, when)

    def first_last(self):
        if not self.rows:
            return None, None
        return min(w["start"] for w in self.rows), max(w["end"] for w in self.rows)


# SRUM's *_timeline columns, decoded and proven on 2026-11-03 against a scripted
# 30 s on / 30 s off run (decoded runs within ~8 s of the real ones):
# `timeline_end` is Unix time in 4096 ms units, and each *_timeline value is a
# bitmap of up to 64 slots of 4096 ms, bit 0 the slot that ends at
# timeline_end, bit i the slot ending i slots before it - the last ~4.4 minutes
# of the program's stretch at ~4-second resolution.
SLOT_SECONDS = 4.096


def slot_end(units) -> Optional[datetime]:
    try:
        u = int(units)
    except (TypeError, ValueError):
        return None
    if u <= 0:
        return None
    try:
        return datetime(1970, 1, 1) + timedelta(seconds=u * SLOT_SECONDS)
    except OverflowError:
        return None


def is_filler(bits: int) -> bool:
    """SRUM's default fill (0x2A in every byte: 3038287259199220266 as 64 bits,
    707406378 as 32) is not a record. Decoded as a bitmap it reads as a perfect
    on/off rhythm - exactly what the rhythm signal calls a timer."""
    if bits <= 0:
        return False
    raw = bits.to_bytes((bits.bit_length() + 7) // 8, "little")
    return len(raw) >= 4 and all(b == 0x2A for b in raw)


def input_runs(bitmap, end: Optional[datetime]) -> List[tuple]:
    """[(start, stop)] stretches with input, oldest first, from one bitmap."""
    try:
        bits = int(bitmap or 0)
    except (TypeError, ValueError):
        return []
    if is_filler(bits):
        return []
    if not bits or end is None:
        return []
    runs, cur = [], None
    for i in range(bits.bit_length() - 1, -1, -1):
        on = (bits >> i) & 1
        start = end - timedelta(seconds=SLOT_SECONDS * (i + 1))
        if on and cur is None:
            cur = start
        if not on and cur is not None:
            runs.append((cur, start))
            cur = None
    if cur is not None:
        runs.append((cur, end))
    return runs


FOREGROUND_FLAG = 0x100


FG, BG = "foreground", "background"


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def typed(w) -> bool:
    return (w["keyboard"] + w["mouse"] + w["input"]) > 0


def active(w) -> bool:
    """Active use of a window (round UBA-R4, R4-11): keyboard + mouse (or
    the input total where neither is recorded) at least ACTIVE_SHARE of its
    focus time. A window with input and no focus recorded is active."""
    used = (w["keyboard"] + w["mouse"]) or w["input"]
    focus = w.get("focus") or 0.0
    if used <= 0:
        return False
    return focus <= 0 or used >= focus * ACTIVE_SHARE - 1e-9


def idle_words(w) -> str:
    """'left open in front, idle' with the window's numbers."""
    used = (w["keyboard"] + w["mouse"]) or w["input"]
    return "{} ({:.0f} s of keyboard and mouse in {:.0f} s in front, under {:.0f}% of it)".format(
        IDLE_WORDS, used, w.get("focus") or 0.0, ACTIVE_SHARE * 100)


def input_words(w) -> str:
    parts = []
    if w["keyboard"]:
        parts.append("{:.0f} s of keyboard".format(w["keyboard"]))
    if w["mouse"]:
        parts.append("{:.0f} s of mouse".format(w["mouse"]))
    if not parts and w["input"]:
        parts.append("{:.0f} s of input".format(w["input"]))
    return " and ".join(parts)


# ---------------------------------------------------------- foreground or background
# Whether the program a program activity names was the window in front then:
# time in front's own reading of the input windows (round D152-SLIM2, M2), the
# same in both editions. The full edition's attribution reads it too.

# Activities whose app_name is the program that ran. For the others (a file
# opened, a folder browsed) the app named is the object, not what was driven.
APP_DRIVEN = {"app_usage", "program_run", "app_launch", "process_created", "network_usage",
              "program_presence", "application_state", "app_error"}
# Records that a program was SEEN (ShimCache, AmCache, the Compatibility
# Assistant): their time is a write or file time, not a moment the program
# ran, so they have no foreground or background
PRESENCE_RULES = frozenset({"compat_assistant_execution", "program_presence", "program_presence_amcache"})
EXEC_EXTS = (".exe", ".com", ".scr", ".pif", ".bat", ".cmd")


def _hhmm(d: datetime) -> str:
    return d.strftime("%H:%M")


def focus_reaches(w, when: datetime) -> bool:
    """Whether the 4-second focus record of this foreground row covers `when`."""
    end = w.get("focus_end")
    if end is None or not w.get("fg"):
        return False
    slots = min(64, max(1, int(((w["end"] - w["start"]).total_seconds()) // SLOT_SECONDS) + 1))
    return end - timedelta(seconds=SLOT_SECONDS * slots) <= when <= end + timedelta(seconds=SLOT_SECONDS)


def app_state(app: str, sid: str, when: datetime, windows: "InputWindows"):
    """("foreground" | "background" | "", basis) of a program at a moment.

    foreground: its 4-second focus record shows it was the window in front then,
    or (when the record does not reach that moment) it had focus in that stretch.
    background: the focus record reaches the moment and shows another window in
    front, or the program had only a background record in that stretch."""
    if not app:
        return "", ""
    ws = [w for w in windows.covering_app(app, when) if not sid or not w["sid"] or w["sid"] == sid]
    if not ws:
        return "", ""
    name = ws[0]["app_label"] or app
    fg = [w for w in ws if w["fg"]]
    if not fg:
        start, end = min(w["start"] for w in ws), max(w["end"] for w in ws)
        return BG, "{} ran only in the background between {} and {} (never the window in front)".format(
            name, _hhmm(start), _hhmm(end))
    reach = [w for w in fg if focus_reaches(w, when)]
    for w in reach:
        for a, b in w["focus_runs"]:
            if a - timedelta(seconds=SLOT_SECONDS) <= when <= b + timedelta(seconds=SLOT_SECONDS):
                return FG, "{} was the window in front at {} (Windows' 4-second focus record)".format(
                    name, when.strftime("%H:%M:%S"))
    if reach:
        return BG, "{} was not the window in front at {}: another program had the focus then (Windows' 4-second focus record)".format(
            name, when.strftime("%H:%M:%S"))
    w = max(fg, key=lambda x: x["focus"])
    return FG, "{} had the focus for {:.0f} s between {} and {}".format(
        name, w["focus"], _hhmm(w["start"]), _hhmm(w["end"]))


# ---------------------------------------------------------- an hourly record's state
# SRUM's application usage record (app_foreground_usage) is one line per
# program and hour, stamped at the write. Whether the program was in front is
# that hour's App Timeline focus for the same program and account, never the
# one moment of the stamp (at which the program's focus row has often already
# ended) and never the record's face_time, which is the time a window was on
# screen, not focus (round D152-UBATIME).
HOURLY_RULES = frozenset({"app_foreground_usage"})
RECORD_SLACK = timedelta(seconds=90)      # one write's rows carry its time
RECORD_SHARE = 0.5                        # a row lies inside a record's hour when most of it does


def _record_index(windows: "InputWindows") -> dict:
    """{(program, write minute): [rows]} and, under the key (None, write
    minute), every program's rows of that write; built once per InputWindows."""
    index = getattr(windows, "_by_record", None)
    if index is None:
        index = defaultdict(list)
        for w in windows.rows:
            if w.get("record") is not None:
                minute = w["record"].replace(second=0, microsecond=0)
                index[(w["app"], minute)].append(w)
                index[(None, minute)].append(w)
        windows._by_record = index
    return index


def write_rows(app, when: datetime, windows: "InputWindows") -> List[dict]:
    """The App Timeline rows of the write at `when` (within RECORD_SLACK),
    of one program, or of every program when app is None."""
    index = _record_index(windows)
    minute = (when - RECORD_SLACK).replace(second=0, microsecond=0)
    last = (when + RECORD_SLACK).replace(second=0, microsecond=0)
    out = []
    while minute <= last:
        out += [w for w in index.get((app, minute), ()) if abs(w["record"] - when) <= RECORD_SLACK]
        minute += timedelta(minutes=1)
    return out


def _minutes(seconds: float) -> str:
    if seconds < 60:
        return "{:.0f} s".format(seconds)
    return "{:.0f} min".format(seconds / 60.0)


# The words of a basis that rests on a call: a person in a call is using the
# program, whatever window is in front (round D152-UBATIME)
CALL_WORDS = "in a call for"


def record_state(app: str, sid: str, when: datetime, windows: "InputWindows"):
    """("foreground" | "background" | "", basis) of a program over the SRUM
    hour that ends at `when`: in front when its App Timeline rows of that
    write had focus; in the background when they had none (with its call,
    when a meetings or messaging app took microphone input, or that it used
    the microphone); "" when the App Timeline holds no row of the program for
    that hour, and the basis says so; ("", "") when the case has no App
    Timeline at all. The basis names no clock time: it is stored, and the
    view reads times in its own zone."""
    if not app or not windows.rows:
        return "", ""
    mine = lambda w: not sid or not w["sid"] or w["sid"] == sid  # noqa: E731
    own = [w for w in write_rows(app, when, windows) if mine(w)]
    taken = {id(w) for w in own}
    ws = [dict(w) for w in own]
    # the program's rows of the hour before the stamp that the write's own
    # rows do not hold, each counted only for its part of that hour, and the
    # hour never more than 60 min. With no row of that write (a parse without
    # the write time, or a record stamped apart from the App Timeline's
    # writes), every row the hour overlaps; beside the write's own rows, a
    # row another write carries only when most of it lies inside the hour,
    # counted with that write's rows: the hour sums ALL of the program's rows
    # in [T - 1 h, T], as its verdict does (round UBA-R4, revision 17b, B)
    lo = when - timedelta(hours=1)
    rec = own[0]["record"] if own else when
    for w in windows.overlapping_app(app, lo, when):
        if id(w) in taken or not mine(w):
            continue
        whole = (w["end"] - w["start"]).total_seconds()
        a, b = max(w["start"], lo), min(w["end"], when)
        inside = max(0.0, (b - a).total_seconds())
        if own and whole > 0 and inside < whole * RECORD_SHARE:
            continue
        frac = inside / whole if whole > 0 else 1.0
        ws.append(dict(w, start=a, end=max(a, b), record=rec, focus=w["focus"] * frac,
                       audio_in=(w.get("audio_in") or 0.0) * frac,
                       audio_out=(w.get("audio_out") or 0.0) * frac))
    if not ws:
        return "", ("Windows' App Timeline holds no record of this program for this record's hour, so "
                    "whether its window was in front is not known")
    from uba.engine.workday import call_kind, hours_of_use
    from uba.engine.workday_input import current_overrides
    name = ws[0]["app_label"] or app
    in_call = call_kind(name, overrides=current_overrides())
    buckets = hours_of_use([{"start": w["start"], "end": w["end"], "focus": w["focus"],
                             "call": (w.get("audio_in") or 0.0) if in_call else 0.0,
                             "mic": 0.0 if in_call else (w.get("audio_in") or 0.0),
                             "sound": w.get("audio_out") or 0.0,
                             "record": w.get("record"), "sid": w["sid"]} for w in ws])
    front = min(3600.0, sum(b["front"] for b in buckets))
    call = min(3600.0, sum(b["call"] for b in buckets))
    mic = min(3600.0, sum(b["mic"] for b in buckets))
    used_mic = "; it used the microphone for {} of that hour".format(_minutes(mic)) if mic > 0 else ""
    if front > 0:
        basis = "{} was the window in front for {} in this record's hour (Windows' App Timeline)".format(
            name, _minutes(front))
        if call > 0:
            basis += "; it was {} {} of that hour".format(CALL_WORDS, _minutes(call))
        return FG, basis + used_mic
    if call > 0:
        return BG, ("{} was not the window in front in this record's hour, but it was {} {} of that hour, "
                    "with the microphone in use (Windows' App Timeline)".format(name, CALL_WORDS, _minutes(call)))
    return BG, ("{} ran behind other windows in this record's hour: it was never the window in front "
                "(Windows' App Timeline)".format(name) + used_mic)


def _details_of(row: dict) -> dict:
    d = row.get("details")
    if isinstance(d, dict):
        return d
    try:
        import json
        d = json.loads(row.get("details_json") or "{}")
    except (TypeError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


def program_of(row: dict, details: dict) -> str:
    """The program file a program activity names (its process path, its
    executable, its app_name), as the input windows name it."""
    for v in (details.get("process_path"), details.get("executable"), row.get("app_name"),
              details.get("application"), details.get("program")):
        b = _base(v)
        if b.endswith(EXEC_EXTS):
            return b
    a = _base(row.get("app_name"))
    # a dotted name (Grammarly.Desktop) is still a program's name
    return a + ".exe" if a and not a.endswith(EXEC_EXTS) else a


def _names_program(row: dict, details: dict) -> bool:
    """Whether a row names a program (an executable) rather than a package
    alone: winget.exe is not AppInstaller.exe."""
    for v in (row.get("app_name"), details.get("application"), details.get("executable"),
              details.get("process_path"), details.get("program_path"), details.get("path")):
        if str(v or "").strip().strip('"').lower().endswith(".exe"):
            return True
    return False


def _started_path(row: dict, details: dict) -> str:
    """The full path of the program a row names, or "" when it names only a
    program's name."""
    for v in (details.get("process_path"), details.get("executable"), details.get("path"),
              details.get("program_path")):
        s = str(v or "").strip()
        if s and ("\\" in s or "/" in s):
            return s
    return ""


def row_family(row: dict, details: dict) -> str:
    """The package family a row names: its application's package name, or the
    WindowsApps folder its program runs from. A SRUM line names its package
    by its friendly name; the package's own name stays in its app_path."""
    for v in (row.get("app_name"), details.get("application"), _started_path(row, details),
              details.get("app_path")):
        f = _family(v)
        if f:
            return f
    return ""


def _windows_family(fam: str) -> bool:
    """Whether a family is Windows' own: the full edition's list where it is
    present; else every family of the Windows publisher, which holds many of
    Windows' programs (CBS holds Search, the touch keyboard ...)."""
    computer_own = private_module("computer_own")
    if computer_own is not None:
        return bool(fam) and computer_own._windows_package(fam)
    from uba.engine import path_geometry
    parts = path_geometry.package_parts(fam)
    return bool(parts) and parts[1] == path_geometry.WINDOWS_PUBLISHER


def family_links(fam: str, w: dict) -> bool:
    """Whether a row of package family `fam` links to input window `w`: the
    window's family is the row's; for a Windows family only the package's own
    program (its name's last part), never another program of it."""
    if not fam or (w.get("family") or _family(w.get("app_path"))) != fam:
        return False
    if not _windows_family(fam):
        return True
    app = str(w.get("app") or "")
    stem = app[:-4] if app.endswith(".exe") else app
    name = fam.rsplit("_", 1)[0]
    return bool(stem) and (name == stem or name.endswith("." + stem))


def state_of(row: dict, windows: "InputWindows"):
    """("foreground" | "background" | "", basis) of the program a program
    activity names, at the activity's time; ("", "") for a record that the
    program was only seen (PRESENCE_RULES) and for any other activity. A
    Store app's row that names its package, not its program file, is linked
    to the window of the program in that package's WindowsApps folder
    (round D152-SLIM3, M2). An hourly record (HOURLY_RULES) is read over its
    hour, by record_state (round D152-UBATIME)."""
    if str(row.get("rule_id") or "") in PRESENCE_RULES:
        return "", ""
    if str(row.get("activity") or "") not in APP_DRIVEN:
        return "", ""
    when = _dt(row.get("ts_start"))
    if when is None:
        return "", ""
    d = _details_of(row)
    app = program_of(row, d)
    if str(row.get("rule_id") or "") in HOURLY_RULES:
        # an hourly record: that hour's focus, never the stamp's moment. A
        # Store app's package is found among that write's rows, or the rows
        # of the hour before the stamp, never at the stamp's one moment
        # (round D152-UBATIME)
        if not write_rows(app, when, windows) and not windows.overlapping_app(app, when - timedelta(hours=1), when):
            fam = "" if _names_program(row, d) else row_family(row, d)
            if fam:
                hour = write_rows(None, when, windows) or windows._overlap(
                    windows._all_index, when - timedelta(hours=1), when)
                for w in hour:
                    if family_links(fam, w):
                        app = w["app"]
                        break
        return record_state(app, str(row.get("actor_sid") or ""), when, windows)
    if not windows.covering_app(app, when):
        fam = "" if _names_program(row, d) else row_family(row, d)
        if fam:
            for w in windows.covering_any(when):
                if family_links(fam, w):
                    app = w["app"]
                    break
    return app_state(app, str(row.get("actor_sid") or ""), when, windows)
