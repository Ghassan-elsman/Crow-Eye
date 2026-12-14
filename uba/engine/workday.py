"""The Workday: one account's day told as a working day (round WD, 2026-11-12).

Data in, words out. A pure function over what the engine and the parsers have
already recorded: the sign-in sessions, the screen locks, Windows' own record
of keyboard, mouse and window time (SRUM's App Timeline, one row per program
and stretch), and the stored activities. No database, no Qt. The desktop's
UBA window calls it through its bridge (getWorkday), and Crow-Eye Sentinel's
server runs the same model; uba/tests/fixtures/workday_day.json holds both to
the same day.

    build_workday(day_input, kinds=None) -> dict

`day_input` (times are UTC 'YYYY-MM-DD HH:MM:SS'; `day` is a day of `zone`):

    {"day", "machine", "account",
     "zone": {"known", "offset_minutes", "name", "kind": "machine"|"utc"|"mine",
              "dst": getCaseTimeZone's rule | null},
     "sessions": [{"account", "start", "end", "end_basis", "is_open",
                   "failed_before", "logon_type", "pauses"}],
     "locks": [{"ts", "kind": "lock"|"unlock"}],
     "input": [{"app", "start", "end", "keyboard_s", "mouse_s", "focus_s", "fg",
                "audio_in_s", "audio_out_s", "record"}],   # the last three optional
     "events": [stored event rows: event_id, rule_id, behavior_class, activity,
                ts_start, ts_end, actor_type, actor_name, actor_sid, app_name,
                description, severity, aggregate_count, operator, details],
     "correlation": [{"wing_name", "event_ids", "first_ts"}],
     "drift": [{"feature", "text"}],
     "drift_source": "what compared the day with the account's usual days",
     "browser_reason": "why no web history reached Crow-Eye, when known",
     "settings": {"pause_gap_minutes": 5, "idle_minutes": 10, "clock": "12"}}

The rules, shared with Crow-Eye Sentinel's port, with the rule for the
actual work time:
  - a program is matched on its lower-case file name, with or without .exe,
    a trailing '!App' (a Store app id) dropped; a Store package family by its
    whole name or the part before '_';
  - ACTUAL WORK TIME runs while there is keyboard or mouse input and stops at
    the last input once `idle_minutes` (10) pass with none: the input
    stretches are joined across gaps SHORTER than `idle_minutes`, a gap of
    `idle_minutes` or more is time not working, and the pauses are cut out;
  - SRUM gives a window per program and stretch (its start, end and seconds
    of input), not a time for each key. A window with input counts whole when
    no idle gap could fit inside it (its span minus its input seconds is under
    `idle_minutes`); otherwise only its input seconds count, from its start
    (start + input seconds). Never more than the evidence shows;
  - time in an app is its time in front (focus seconds, else its keyboard and
    mouse seconds), counted only for the part of its window that is work time;
  - a call is use (round D152-UBATIME): an app with microphone input
    (audio_in_s) that day is counted by its hours of use instead, each SRUM
    write once: the longer of its whole time in front and its time in a call,
    at most the time the write covers; both stay their own figures, and each
    call is placed on the day. Sound out alone is never a call;
  - a pause is a lock and unlock, the sign-in or lock screen in front, or a
    sign-out followed by a sign-in of the same account within
    `pause_gap_minutes` (5); that sign-out and sign-in are one session;
  - an open last session stays open: "still signed in at the last record".

Words: plain and impersonal, for a manager or HR reader as well as an analyst.
No intent is written, an email or a message is only ever time in its app, a
web address's contents are never quoted, and what the evidence does not decide
is said to be not decided.
"""

import json
import os
import re
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

try:
    from uba.engine import computer_own
except ImportError:         # the slim edition (uba/edition.py)
    computer_own = None

# The slim edition (uba/edition.py; this module stays standard library only,
# so it reads the edition from the predicate's absence): the day's facts and
# two lanes, AI agent and Other; no lane of who did it, no computer's line,
# no reasons
SLIM = computer_own is None
# The slim edition's lanes, in their order (uba/edition.py SLIM_LANES): a row
# is the AI agent's exactly when its rule is one of the agent's own records
SLIM_LANES = (("ai", "AI agent"), ("other", "Other"))


def _slim_lane(ev) -> str:
    """A row's slim lane (uba/edition.py lane_of)."""
    return "ai" if str((ev or {}).get("rule_id") or "").startswith("ai_agent") else "other"

# Held for review's one definition (round UBA-R4, revision 21, item 15):
# the full edition's, which the engine and the store read too
HELD_WORDS = computer_own.HELD_WORDS if not SLIM else ()


def _held_for_review(e) -> bool:
    """A Not decided row the full edition sets apart (round UBA-R4, revision 20d,
    the lead's ruling B): the full edition's test for a held row, exactly as the
    store's Held for review tile reads it. The caller has already placed the
    row in the Not decided lane. Never in the slim edition."""
    return (not SLIM) and computer_own.held_for_review(e)


# What a line says when its evidence is missing
NOT_KNOWN = "not known" if SLIM else "not decided"
# The slim edition's name for the programs the work kinds call Windows' helpers;
# the shipped uba/config/work_kinds.json names them so too (round D152-SLIM4)
SLIM_HELPERS_LABEL = "Windows programs"
# The full edition's own name for them, from its private part; the shipped
# name stands when that part is absent
FULL_HELPERS_LABEL = (getattr(computer_own, "HELPERS_LABEL", "") or SLIM_HELPERS_LABEL) if not SLIM \
    else SLIM_HELPERS_LABEL


def _slim_kinds(kinds: dict) -> dict:
    """The work kinds with the helpers named as the slim edition names them."""
    out = dict(kinds or {})
    if isinstance(out.get(HELPERS), dict):
        out[HELPERS] = dict(out[HELPERS], label=SLIM_HELPERS_LABEL)
    return out


def _full_kinds(kinds: dict) -> dict:
    """The work kinds with the helpers named as the full edition names them,
    when they carry the shipped name (an administrator's own name stands)."""
    out = dict(kinds or {})
    helpers = out.get(HELPERS)
    if isinstance(helpers, dict) and helpers.get("label") in (None, "", SLIM_HELPERS_LABEL):
        out[HELPERS] = dict(helpers, label=FULL_HELPERS_LABEL)
    return out


CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")
KINDS_PATH = os.path.join(CONFIG_DIR, "work_kinds.json")
WORKDAY_PATH = os.path.join(CONFIG_DIR, "workday.json")
# The administrator's overrides of the work kinds, in Crow-Eye's global
# settings (config/case_history_manager read_global_setting).
SETTING_KEY = "uba_work_kinds"
DEFAULT_SETTINGS = {"pause_gap_minutes": 5, "idle_minutes": 10, "clock": "12"}
# What numbers.needs_review counts. The window's day input (workday_input)
# asks for the Needs review tile's own severities (filters.js: suspicious and
# critical), so the number and the rows it opens match the tile; a day input
# naming no "review_severities" setting counts notable rows too.
TILE_REVIEW_SEVERITIES = ("suspicious", "critical")
DEFAULT_REVIEW_SEVERITIES = ("notable", "suspicious", "critical")


def needs_review_count(rows, severities=None) -> int:
    """How many rows need review: the one count the Workday's "to review"
    and the day card's counts.needs_review both say (round D152-UBAFACTS,
    #15). A row needs review when its severity is one of `severities`, the
    Needs review tile's own (TILE_REVIEW_SEVERITIES) unless the caller names
    others."""
    sev = tuple(str(s) for s in (severities or TILE_REVIEW_SEVERITIES))
    return sum(1 for r in rows or () if str((r or {}).get("severity")) in sev)


# The machine's power records (the boot_shutdown rule's rows, by the System
# log event they came from): a start, a stop, or the start after a crash
# (round D152-UBAFACTS, #2 and #4)
POWER_KINDS = {6005: "start", 12: "start", 6006: "stop", 1074: "stop", 13: "stop", 6008: "crash", 41: "crash"}
# a stop followed by a start this soon is a restart
RESTART_SECONDS = 15 * 60
POWER_WORDS = {"restart": "the computer restarted at {}", "shutdown": "the computer shut down at {}",
               "start": "the computer started at {}",
               "crash": "the computer started at {} after shutting down unexpectedly"}


def power_marks(rows) -> List[tuple]:
    """[(UTC datetime, kind, event_id)] of the rows that are the machine's
    starts and stops (activity boot_shutdown), oldest first."""
    out = []
    for r in rows or ():
        if str((r or {}).get("activity") or "") != "boot_shutdown":
            continue
        at = r.get("t") if isinstance(r.get("t"), datetime) else _dt(r.get("ts_start"))
        if at is None:
            continue
        d = r.get("d") if isinstance(r.get("d"), dict) else _details(r)
        try:
            eid = int(d.get("event_id"))
        except (TypeError, ValueError):
            eid = None
        kind = POWER_KINDS.get(eid) or ("start" if str(d.get("transition") or "") == "start" else "stop")
        out.append((at, kind, r.get("event_id"), eid))
    out.sort(key=lambda m: (m[0], str(m[2])))
    # a 1074 the machine did not go down after within 10 minutes was
    # cancelled (shutdown /a): not a stop (round D152-UBAFACTS review, 5)
    kept = []
    for i, (at, kind, rid, eid) in enumerate(out):
        if eid == 1074 and not any(e in (6006, 6008, 12, 13) and timedelta(0) <= t - at <= timedelta(minutes=10)
                                   for t, _k, _r, e in out):
            continue
        kept.append((at, kind, rid))
    return kept


def power_episodes(marks) -> List[dict]:
    """The machine's restarts, shutdowns, starts and starts after a crash,
    read off power_marks: [{"at", "kind", "until", "event_ids"}] where `at` is
    when it went down (or came up, for a start), `until` when it came up
    again (a restart, or a start after a crash)."""
    out, i, marks = [], 0, list(marks or [])
    while i < len(marks):
        at, kind, eid = marks[i]
        ids = [eid]
        if kind == "stop":
            j = i + 1
            while j < len(marks) and marks[j][1] == "stop" and (marks[j][0] - at).total_seconds() <= RESTART_SECONDS:
                ids.append(marks[j][2])
                j += 1
            if j < len(marks) and marks[j][1] in ("start", "crash") \
                    and (marks[j][0] - at).total_seconds() <= RESTART_SECONDS:
                until = marks[j][0]
                ids.append(marks[j][2])
                j += 1
                # the rest of that start's records (6005 and 12 together)
                while j < len(marks) and marks[j][1] == "start" and (marks[j][0] - until).total_seconds() <= 120:
                    ids.append(marks[j][2])
                    j += 1
                out.append({"at": at, "kind": "restart", "until": until, "event_ids": ids})
            else:
                out.append({"at": at, "kind": "shutdown", "until": None, "event_ids": ids})
            i = j
            continue
        # a start, or the start after a crash (6008 and Kernel-Power 41 are
        # written as the machine comes up again): one episode with the other
        # records of the same start
        crash = kind == "crash"
        j = i + 1
        while j < len(marks) and marks[j][1] in ("start", "crash") and (marks[j][0] - at).total_seconds() <= 120:
            crash = crash or marks[j][1] == "crash"
            ids.append(marks[j][2])
            j += 1
        out.append({"at": at, "kind": "crash" if crash else "start", "until": at, "event_ids": ids})
        i = j
    return out
HELPERS, PAUSES, OTHER = "helpers", "pauses", "other"
GAMES = "games"             # work_kinds.json's games section (round UBA-R4, revision 17, I)
# the applications acting by themselves, folded into one app of their own kind
# (round UBA-R3, b: the full edition's "app" kind of program)
APPS_KIND, APPS_KIND_LABEL, APPS_FOLD_NAME = "apps_by_themselves", "Apps by themselves", "Apps"
BLOCK_JOIN_SECONDS = 120          # windows of one kind this close are one block
FAILED_NEAR_SECONDS = 600         # failed sign-ins this close are one item
# What the Workday's times measure, said beside them (round UBA-R4, revision
# 7, the lead's ruling on R7-10): working time, the time in front counted by
# its share of keyboard and mouse input, never the story's time in front
MEASURE_WORDS = "working time, from keyboard and mouse"
LARGE_DELETE_OWN = 100            # files deleted at once from the account's own folders
LARGE_DELETE_UNKNOWN = 1000       # ... from a folder the record does not name
TS_FMT = "%Y-%m-%d %H:%M:%S"

FAMILIES = OrderedDict([
    ("security", "Security changes"),
    ("signin", "Sign-in trouble"),
    ("data", "Data movement"),
    ("unusual", "Unusual for this person"),
])
# The "unusual" label of a day no person is attributed to (no account, no
# sign-in): the machine's day, never a person's.
UNUSUAL_MACHINE = "Unusual for this machine"

# UBA's own site categories (site_categories.json), in words for this summary.
SITE_CATEGORY_WORDS = {
    "file_sharing": "File sharing", "paste": "Paste sites", "anonymiser": "Anonymisers",
    "crypto": "Cryptocurrency", "remote_access": "Remote access", "ai_chat": "AI chat",
    "hacking_tools": "Hacking resources",
}
BROWSER_ACTIVITIES = ("web_browsing", "site_visit", "web_search", "file_download", "file_upload",
                      "bookmark", "media_playback", "open_tabs")
FILE_WORK_ACTIVITIES = ("file_opened", "file_access")
SESSION_ACTIVITIES = ("logon", "logoff", "unlock", "failed_logon")

# A Drift change by its feature, in words (Crow-Eye Sentinel sends its own
# sentence in "text"; these are for a change that arrives without one).
DRIFT_WORDS = {
    "files_written": "far more files were written than is usual for this account",
    "folders_written": "files were written into more folders than is usual for this account",
    "files_copied": "more files were copied than is usual for this account",
    "archive_writes": "more archives (zip, rar, 7z) were written than is usual for this account",
    "staging_folder": "files were gathered into one folder in a way not seen before for this account",
    "removable_device": "a removable drive not seen before for this account was used",
    "transfer_tool_run": "a file-transfer program not seen before for this account ran",
    "sharing_domain": "a file-sharing site not seen before for this account was visited",
    "uploads": "more uploads than is usual for this account",
    "removable_writes": "more files than usual were written to removable drives",
    "cover_up": "an action that removes traces (an archive deleted, history cleared) not seen before for this account",
    "ai_paste_channel": "a paste, AI chat or anonymiser site not seen before for this account was used",
    "wipe_tool_run": "a wiping or tampering program not seen before for this account ran",
    "mass_soft_delete": "more files than usual were moved to the Recycle Bin",
    "sensitive_search": "a search on a sensitive subject not seen before for this account",
    "new_sync_client": "a cloud sync program not seen before for this account",
    "new_printer": "a printer not seen before for this account",
    "docs_opened": "more documents were opened than is usual for this account",
    "behaviour_wing_hits": "more behaviour patterns matched than is usual for this account",
}

# What the computer did by itself, by kind, for its one line.
COMPUTER_KINDS = OrderedDict([
    ("programs", ("program run", "program runs")),
    ("tasks", ("scheduled task", "scheduled tasks")),
    ("services", ("service or driver change", "service or driver changes")),
    ("network", ("background network record", "background network records")),
    ("appdata", ("burst of program-data (AppData) changes", "bursts of program-data (AppData) changes")),
    ("updates", ("update", "updates")),
    ("devices", ("built-in or non-storage device recorded", "built-in or non-storage devices recorded")),
    ("power", ("start-up or shut-down", "start-ups and shut-downs")),
    ("accounts", ("account or sign-in record", "account and sign-in records")),
    ("matches", ("pattern match on its own programs", "pattern matches on its own programs")),
    ("other", ("other record", "other records")),
])
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")


# ===================================================================== config
def _read_json(path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_workday_config(path: Optional[str] = None) -> dict:
    data = _read_json(path or WORKDAY_PATH)
    return {
        "internal_devices": [str(w).lower() for w in data.get("internal_devices") or []],
        "site_kinds": [k for k in data.get("site_kinds") or [] if isinstance(k, dict)],
        "own_folders": [str(w).lower() for w in data.get("own_folders") or []],
        "unusual_hours": data.get("unusual_hours") or {"from": 6, "to": 22},
        "idle_minutes": data.get("idle_minutes", 10),
        "pause_gap_minutes": data.get("pause_gap_minutes", 5),
    }


def validate_overrides(overrides) -> List[str]:
    """Problems in an administrator's overrides; [] when they can be saved.

    {"apps": [{"name": "Visible name", "kind": a kind id | "helpers" |
    "pauses", "programs": ["prog.exe" | "package family", ...]}]}"""
    problems = []
    if overrides in (None, {}):
        return problems
    if not isinstance(overrides, dict) or not isinstance(overrides.get("apps", []), list):
        return ["The overrides must be {\"apps\": [...]}."]
    base = _read_json(KINDS_PATH)
    kinds = {k.get("id") for k in base.get("kinds") or []} | {HELPERS, PAUSES}
    for i, app in enumerate(overrides.get("apps") or []):
        where = "Entry {}".format(i + 1)
        if not isinstance(app, dict):
            problems.append("{} is not an object.".format(where))
            continue
        if not str(app.get("name") or "").strip() and app.get("kind") not in (HELPERS, PAUSES):
            problems.append("{} has no name.".format(where))
        if app.get("kind") not in kinds:
            problems.append("{}: '{}' is not a kind of work.".format(where, app.get("kind")))
        progs = app.get("programs")
        if not isinstance(progs, list) or not [p for p in progs if str(p or "").strip()]:
            problems.append("{} names no program.".format(where))
        elif any(("\\" in str(p) or "/" in str(p)) for p in progs):
            problems.append("{}: give a program's file name, not a path.".format(where))
    return problems


def merge_kinds(base: dict, overrides: Optional[dict]) -> dict:
    """The shipped list with an administrator's overrides merged over it.

    An override app takes its programs out of wherever the shipped list had
    them and puts them in its own kind (an existing app of the same name in
    that kind gains them). Kind "helpers" makes a program Windows itself;
    "pauses" makes it the sign-in or lock screen."""
    out = json.loads(json.dumps(base or {}))
    if not overrides or validate_overrides(overrides):
        return out
    for app in overrides.get("apps") or []:
        progs = [str(p).strip().lower() for p in app.get("programs") or [] if str(p or "").strip()]
        keys = set()
        for p in progs:
            keys.update(_program_keys(p))
        for kind in out.get("kinds") or []:
            for a in kind.get("apps") or []:
                a["programs"] = [p for p in a.get("programs") or [] if not (_program_keys(p) & keys)]
            kind["apps"] = [a for a in kind.get("apps") or [] if a.get("programs")]
        for section in (HELPERS, PAUSES):
            if isinstance(out.get(section), dict):
                out[section]["programs"] = [p for p in out[section].get("programs") or []
                                            if not (_program_keys(p) & keys)]
        target = app.get("kind")
        if target in (HELPERS, PAUSES):
            out.setdefault(target, {"label": "", "programs": []})["programs"].extend(progs)
            continue
        for kind in out.get("kinds") or []:
            if kind.get("id") != target:
                continue
            name = str(app.get("name") or "").strip()
            same = next((a for a in kind.setdefault("apps", []) if a.get("name") == name), None)
            if same is None:
                kind["apps"].append({"name": name, "programs": progs, "override": True})
            else:
                same["programs"] = list(dict.fromkeys(same["programs"] + progs))
                same["override"] = True
    return out


def load_work_kinds(overrides=None, path: Optional[str] = None) -> dict:
    """The work kinds: the shipped list (uba/config/work_kinds.json) with an
    administrator's overrides merged over it."""
    return merge_kinds(_read_json(path or KINDS_PATH), overrides)


def _program_keys(raw) -> set:
    """Every name a program can be matched by: 'C:\\x\\WhatsApp.exe' ->
    {'whatsapp.exe', 'whatsapp'}; '5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App'
    -> {..., '5319275a.whatsappdesktop'}."""
    s = str(raw or "").strip().strip('"').replace("/", "\\")
    base = s.rsplit("\\", 1)[-1].lower().split("!", 1)[0].strip()
    if not base:
        return set()
    keys = {base}
    if base.endswith(".exe"):
        keys.add(base[:-4])
    if "_" in base:
        fam = base.split("_", 1)[0]
        keys.add(fam)
        if fam.endswith(".exe"):
            keys.add(fam[:-4])
    return keys


def _own_name(raw) -> str:
    """A program in no list, by its own name: 'C:\\Tools\\OInstall.exe' -> 'OInstall'."""
    s = str(raw or "").strip().strip('"').replace("/", "\\").rsplit("\\", 1)[-1].split("!", 1)[0]
    if "_" in s and "." in s.split("_", 1)[0]:            # a Store package family
        s = s.split("_", 1)[0].rsplit(".", 1)[-1]
    if s.lower().endswith(".exe"):
        s = s[:-4]
    return s or "a program"


class KindIndex:
    """Program -> kind of work, from the merged work kinds."""

    def __init__(self, kinds: dict):
        self.kinds = kinds or {}
        self.labels = OrderedDict()
        self.index: Dict[str, tuple] = {}
        for kind in self.kinds.get("kinds") or []:
            kid = str(kind.get("id") or OTHER)
            self.labels[kid] = str(kind.get("label") or kid)
            for app in kind.get("apps") or []:
                for p in app.get("programs") or []:
                    for k in _program_keys(p):
                        self.index.setdefault(k, ("work", kid, str(app.get("name") or _own_name(p))))
        self.labels.setdefault(OTHER, "Other programs")
        # games, a kind of their own beside the work kinds (round UBA-R4,
        # revision 17, I): the work kinds' list itself is unchanged, and a
        # program an administrator put in a kind keeps it
        games = self.kinds.get(GAMES) or {}
        if games:
            self.labels[GAMES] = str(games.get("label") or "Games")
            for app in games.get("apps") or []:
                for p in app.get("programs") or []:
                    for k in _program_keys(p):
                        self.index.setdefault(k, ("work", GAMES, str(app.get("name") or _own_name(p))))
        for section, role in ((HELPERS, "helper"), (PAUSES, "pause")):
            spec = self.kinds.get(section) or {}
            self.labels[section] = str(spec.get("label") or section)
            for p in spec.get("programs") or []:
                for k in _program_keys(p):
                    self.index[k] = (role, section, str(spec.get("label") or section))

    def classify(self, program) -> dict:
        keys = _program_keys(program)
        s = str(program or "").strip().strip('"').replace("/", "\\").rsplit("\\", 1)[-1].lower()
        s = s.split("!", 1)[0]
        order = [s, s[:-4] if s.endswith(".exe") else s + ".exe", s.split("_", 1)[0]]
        for k in order + sorted(keys):
            hit = self.index.get(k)
            if hit:
                role, kind, name = hit
                return {"role": role, "kind": kind, "kind_label": self.labels.get(kind, kind),
                        "app": name}
        return {"role": "work", "kind": OTHER, "kind_label": self.labels.get(OTHER, "Other programs"),
                "app": _own_name(program)}


# ======================================================================= time
def _dt(ts) -> Optional[datetime]:
    try:
        return datetime.strptime(str(ts)[:19].replace("T", " "), TS_FMT)
    except (TypeError, ValueError):
        return None


def _ts(d: Optional[datetime]) -> Optional[str]:
    return d.strftime(TS_FMT) if d else None


def _nth_weekday(year, month, dow, occurrence) -> int:
    """Day of the month of the occurrence-th `dow` (0 Sunday; 5 = the last)."""
    first = (datetime(year, month, 1).weekday() + 1) % 7      # 0 = Sunday
    day = 1 + ((dow - first + 7) % 7) + (min(occurrence, 5) - 1) * 7
    nxt = datetime(year + (month == 12), (month % 12) + 1, 1)
    last = (nxt - timedelta(days=1)).day
    while day > last:
        day -= 7
    return day


def _valid_rule(r) -> bool:
    try:
        return (1 <= int(r["month"]) <= 12 and 0 <= int(r["dow"]) <= 6
                and 1 <= int(r["occurrence"]) <= 5)
    except (KeyError, TypeError, ValueError):
        return False


class Zone:
    """The zone the day is read in: the machine's (with its daylight-saving
    rule, as react-uba timepref.machineOffsetAt applies it), UTC, or the
    reader's own: the page's offset at the day's start, and each change of it
    within the day ("changes": [{"at" (UTC), "minutes"}]), so a
    daylight-saving day reads as Time in front reads it (round D152-UBATIME3,
    L3)."""

    def __init__(self, zone: Optional[dict]):
        z = zone if isinstance(zone, dict) else {}
        self.kind = z.get("kind") or "machine"
        try:
            off = float(z.get("offset_minutes"))
        except (TypeError, ValueError):
            off = None
        self.known = bool(z.get("known", True)) and off is not None
        if self.kind == "utc":
            self.known, off = True, 0.0
        self.base = off if self.known else 0.0
        self.name = str(z.get("name") or "")
        dst = z.get("dst")
        self.dst = self._rule(dst)
        # The year-by-year rules (case_time_zone's "years": Windows' Dynamic
        # DST), taken before the static rule; a year outside first..last takes
        # the nearest end's, as Windows does.
        years = z.get("years") if self.kind == "machine" and self.known else None
        self.years = years if isinstance(years, dict) and years.get("rules") else None
        self.fallback = self.kind == "machine" and not self.known
        self.changes = []
        if self.kind == "mine" and self.known:
            for c in z.get("changes") or []:
                try:
                    m = float(c["minutes"])
                    if m == m and abs(m) <= 1080:    # finite (not NaN, not infinite), within 18 h
                        self.changes.append((datetime.strptime(str(c["at"])[:19], "%Y-%m-%d %H:%M:%S"), m))
                except (KeyError, TypeError, ValueError):
                    continue
            self.changes.sort()

    @staticmethod
    def _rule(dst):
        return dst if (isinstance(dst, dict) and _valid_rule(dst.get("start") or {})
                       and _valid_rule(dst.get("end") or {})) else None

    def _year_rule(self, year: int):
        """(standard offset, dst rule) in force in `year`."""
        if self.years:
            try:
                y = min(max(int(year), int(self.years["first"])), int(self.years["last"]))
                rule = self.years["rules"].get(str(y))
                if rule is not None:
                    return float(rule.get("offset_minutes")), self._rule(rule.get("dst"))
            except (TypeError, ValueError, KeyError):
                pass
        return self.base, self.dst

    def offset_at(self, utc: datetime) -> float:
        if not self.known:
            return self.base
        if self.changes:
            off = self.base
            for at, minutes in self.changes:
                if utc >= at:
                    off = minutes
            return off
        base, dst = self._year_rule((utc + timedelta(minutes=self.base)).year)
        if dst is None:
            return base
        try:
            delta = float(dst.get("delta_minutes", 60))
        except (TypeError, ValueError):
            delta = 60.0
        year = (utc + timedelta(minutes=base)).year

        def instant(rule, offset):
            day = _nth_weekday(year, int(rule["month"]), int(rule["dow"]), int(rule["occurrence"]))
            local = datetime(year, int(rule["month"]), day, int(rule.get("hour") or 0),
                             int(rule.get("minute") or 0), int(rule.get("second") or 0))
            return local - timedelta(minutes=offset)

        on = instant(dst["start"], base)
        off = instant(dst["end"], base + delta)
        in_dst = (on <= utc < off) if on < off else (utc >= on or utc < off)
        return base + delta if in_dst else base

    def local(self, utc: datetime) -> datetime:
        return utc + timedelta(minutes=self.offset_at(utc))

    def to_utc(self, local: datetime) -> datetime:
        guess = local - timedelta(minutes=self.offset_at(local))
        again = self.offset_at(guess)
        return local - timedelta(minutes=again)

    def day_bounds(self, day: str):
        start = datetime.strptime(day, "%Y-%m-%d")
        return self.to_utc(start), self.to_utc(start + timedelta(days=1))

    def words(self, at: datetime) -> str:
        if self.fallback:
            return "UTC (the computer's time zone is not known)"
        if self.kind == "utc":
            return "UTC"
        m = int(round(self.offset_at(at)))
        sign = "-" if m < 0 else "+"
        off = "UTC{}{:02d}:{:02d}".format(sign, abs(m) // 60, abs(m) % 60)
        if self.kind == "mine":
            return "your time, " + off
        short = re.sub(r"\s+(Standard|Daylight)\s+Time$", "", self.name).strip()
        return "computer time, {}{}".format(short + ", " if short else "", off)


def clock_words(local: datetime, clock: str = "12") -> str:
    """'9:00 AM', '12:00 PM' (noon), '12:05 AM' (after midnight); or '09:00'."""
    if str(clock) == "24":
        return local.strftime("%H:%M")
    h = local.hour
    return "{}:{:02d} {}".format(12 if h % 12 == 0 else h % 12, local.minute, "AM" if h < 12 else "PM")


# The times a stored description carries, said in the view's one zone (round
# D152-UBA6A, #2). An extractor writes a sentence's times as the stored UTC
# text; the row's own start and end are known to be its times, and any other
# time the extractor wrote is named in its details' TEXT_TIMES as [the words
# as written, the UTC time they stand for]. Only those are said again: a
# time inside quoted evidence (a command, a path) is never touched.
TEXT_TIMES = "text_times"
# a time in a sentence: never one with its own zone after it (Z, UTC, GMT,
# +hh:mm), which says its own zone (round D152-UBA6A review, #3)
_TEXT_TIME = re.compile(r"(?<!\d)(?<!\d:)(?:(\d{4}-\d{2}-\d{2})[ T])?(\d{2}):(\d{2})(?::(\d{2}))?"
                        r"(?!\d|:\d|\.\d|Z|\s?(?:UTC|GMT)\b|\+\d{2}:?\d{2}\b)")
# words the sentence quotes (a command, a file, a value): kept as written;
# a quote opened by a run of backticks closes at a run as long, so
# ``a `b` c`` is one quote (round D152-UBA6A re-review, nit)
_QUOTED = re.compile(r"(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)|\"[^\"]*\"|(?<![\w'])'[^'\n]*'(?!\w)")


def text_time(details: dict, utc, shown=None) -> str:
    """The words `shown` (the UTC text itself by default) for a time an
    extractor writes into a sentence, named in `details` so the view says
    it in its zone (round D152-UBA6A, #2)."""
    words = str(shown if shown is not None else (utc or ""))
    when = str(utc or "")[:19].replace("T", " ")
    if words and len(when) >= 16 and isinstance(details, dict):
        pair = [words, when]
        known = details.setdefault(TEXT_TIMES, [])
        if pair not in known:
            known.append(pair)
    return words


def _row_details(row) -> dict:
    for key in ("details", "d"):
        if isinstance(row.get(key), dict):
            return row[key]
    try:
        d = json.loads(row.get("details_json") or "{}")
    except (TypeError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


def _utc_dt(text) -> Optional[datetime]:
    s = str(text or "").replace("T", " ")
    for n, fmt in ((19, "%Y-%m-%d %H:%M:%S"), (16, "%Y-%m-%d %H:%M")):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def _time_words(local: datetime, has_day: bool, has_seconds: bool, clock: str) -> str:
    if str(clock) == "24":
        words = local.strftime("%H:%M:%S" if has_seconds else "%H:%M")
    else:
        h = local.hour
        words = "{}:{:02d}{} {}".format(12 if h % 12 == 0 else h % 12, local.minute,
                                        ":{:02d}".format(local.second) if has_seconds else "",
                                        "AM" if h < 12 else "PM")
    return (local.strftime("%Y-%m-%d ") + words) if has_day else words


def zoned_text(row, zone=None, clock: str = "24", text=None) -> str:
    """A stored row's description (or `text`, words built from it) with its
    times said in `zone` (a workday.Zone or named_zone.NamedZone, the view's
    one zone) on `clock` ("12" or "24"): the row's own start and end, and the
    times its details name (TEXT_TIMES), each at the precision it was written
    (a day and time, a time; with or without seconds). With no zone, the
    words as stored, in UTC as the row's own clock (round D152-UBA6A, #2).
    Words in quotes (backticks, double quotes, a quoted name) and a time
    with its own zone after it are never changed (the review, #3)."""
    words = str(row.get("description") or "") if text is None else str(text)
    if zone is None or not words:
        return words
    known = {}
    for ts in (row.get("ts_start"), row.get("ts_end")):
        at = _utc_dt(ts)
        if at is not None and len(str(ts or "")) >= 16:
            # its own time with its day, and its hours alone ("between 22:28
            # and 22:31" of an hourly record)
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%H:%M:%S", "%H:%M"):
                known.setdefault(at.strftime(fmt), at)
    for pair in _row_details(row).get(TEXT_TIMES) or []:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            at = _utc_dt(pair[1])
            if at is not None and pair[0]:
                known[str(pair[0]).replace("T", " ")] = at
    if not known:
        return words

    def said(m):
        token = m.group(0).replace("T", " ")
        at = known.get(token)
        if at is None:
            return m.group(0)
        try:
            local = zone.local(at)
        except Exception:
            return m.group(0)
        return _time_words(local, bool(m.group(1)), m.group(4) is not None, clock)
    # only outside the words the sentence quotes (round D152-UBA6A review, #3)
    out, at = [], 0
    for q in _QUOTED.finditer(words):
        out.append(_TEXT_TIME.sub(said, words[at:q.start()]))
        out.append(q.group(0))
        at = q.end()
    out.append(_TEXT_TIME.sub(said, words[at:]))
    return "".join(out)


def duration_words(seconds) -> str:
    """'under a minute', '37 min', '2 h', '2 h 50 min' (to the nearest minute)."""
    try:
        s = max(0.0, float(seconds or 0))
    except (TypeError, ValueError):
        s = 0.0
    m = int(s / 60.0 + 0.5)
    if m < 1:
        return "under a minute"
    if m < 60:
        return "{} min".format(m)
    h, mm = divmod(m, 60)
    return "{} h".format(h) if not mm else "{} h {} min".format(h, mm)


# ------------------------------------------------------------ hours of use
# Round D152-UBATIME (a real day tested on 2026-12-12). SRUM writes the App
# Timeline about once an hour, and one write often holds two rows for one
# program (two instances, each with its own span). A program's seconds are
# added up per write and never counted past the time that write's rows cover,
# so two instances never count one hour twice.
#
# A call is use: a program that took microphone input (audio_in_s) was in a
# call for those seconds, whether its window was in front or not. Sound out
# alone (music, a video) is playing sound, never a call, and never counted as
# use. An hour in front and in a call is counted once: the longer of the two,
# at most the hour (the record gives each one's seconds, not when they fell,
# so this never counts more than the evidence shows).
#
# Only a meetings or messaging app's microphone input is a call. Any other
# program that took microphone input (a recorder, a browser, a game) "used the
# microphone": shown, never a call and never counted as use. A call is counted
# only for the signed-in, unlocked part of its hours, as time in front is.
CALL_JOIN_SECONDS = 300           # writes with a call this close are one call
CALL_KINDS = frozenset({"meetings", "messaging"})
_CALL_INDEX: Dict[str, "KindIndex"] = {}   # the work kinds' index, per set of overrides


def kind_index(overrides=None) -> "KindIndex":
    """The work kinds' index with an administrator's overrides merged over
    the shipped list, built once per set of overrides: a changed set is a
    new key, so an app added to Messaging is read at once."""
    key = json.dumps(overrides or {}, sort_keys=True, default=str)
    idx = _CALL_INDEX.get(key)
    if idx is None:
        if len(_CALL_INDEX) >= 8:
            _CALL_INDEX.clear()
        idx = _CALL_INDEX[key] = KindIndex(load_work_kinds(overrides))
    return idx


def call_kind(program, idx=None, overrides=None) -> bool:
    """Whether a program's microphone input is a call: an app of the
    meetings or messaging kind (uba/config/work_kinds.json with the
    administrator's overrides, or the Workday's own merged kinds as idx)."""
    c = (idx or kind_index(overrides)).classify(program)
    return c["role"] == "work" and c["kind"] in CALL_KINDS


def _covered_seconds(spans) -> float:
    """Seconds of the union of [(start, end)] spans."""
    total, cur = 0.0, None
    for a, b in sorted(spans):
        if cur is not None and a <= cur[1]:
            cur[1] = max(cur[1], b)
            continue
        if cur is not None:
            total += (cur[1] - cur[0]).total_seconds()
        cur = [a, b]
    if cur is not None:
        total += (cur[1] - cur[0]).total_seconds()
    return total


def hours_of_use(windows) -> List[dict]:
    """One program's App Timeline windows, one bucket per SRUM write (per
    account): [{"start", "end", "front", "call", "mic", "sound", "used"}],
    oldest first. Each window is {"start", "end" (datetimes), "focus"
    (seconds in front), "call" (seconds of microphone input in a call),
    "mic" (seconds of microphone input that is no call, never use), "sound"
    (seconds of sound out), "record" (the write's time, a datetime or None),
    "sid"}. A window with no write time is its own write, keyed by its end."""
    groups = OrderedDict()
    for w in windows:
        rec = w.get("record") or w["end"]
        key = (str(w.get("sid") or ""), rec.replace(second=0, microsecond=0))
        groups.setdefault(key, []).append(w)
    out = []
    for ws in groups.values():
        cap = _covered_seconds([(w["start"], w["end"]) for w in ws if w["end"] > w["start"]])

        def total(k):
            s = 0.0
            for w in ws:
                try:
                    s += max(0.0, float(w.get(k) or 0))
                except (TypeError, ValueError):
                    pass
            return min(cap, s)
        front, call, sound = total("focus"), total("call"), total("sound")
        out.append({"start": min(w["start"] for w in ws), "end": max(w["end"] for w in ws),
                    "front": front, "call": call, "mic": total("mic"), "sound": 0.0 if call > 0 else sound,
                    "used": min(cap, max(front, call))})
    out.sort(key=lambda b: (b["start"], b["end"]))
    return out


# Time in front's own figures per app (round D152-UBATIME3, ruling
# B): the Workday shows each app's time in front and its active time exactly
# as Time in front counts them (drivers.input_layer), beside its work time.
# Active is the one test of active use (input_windows.active, the R4-11
# ruling): a window whose keyboard and mouse (or, with neither recorded, its
# input total) reach ACTIVE_SHARE of its time in front is active for all of
# it. This module stays standard-library only, so the share is kept here too;
# test_d152_ubatime holds the two equal.
ACTIVE_SHARE = 0.10
APP_MIN_SECONDS = 30              # an app under this, in front and at work, is not listed


def window_active(keyboard, mouse, user_input, focus) -> bool:
    """input_windows.active over one window's seconds."""
    used = (keyboard + mouse) or user_input
    if used <= 0:
        return False
    return focus <= 0 or used >= focus * ACTIVE_SHARE - 1e-9


def front_and_active(windows):
    """(front, active) seconds of one program's windows, as Time in front
    counts them: its time in front per SRUM write, capped at the time that
    write's rows cover, and the active part of it scaled down with the cap.
    Each window is hours_of_use's, with "active" (window_active)."""
    front = sum(b["front"] for b in hours_of_use(windows))
    raw = sum(max(0.0, float(w.get("focus") or 0)) for w in windows)
    act = float(sum(max(0.0, float(w.get("focus") or 0)) for w in windows if w.get("active")))
    if raw > front:
        act = act * front / raw if raw > 0 else 0.0
    return front, min(act, front)


# A program name many vendors use (round D152-UBATIME3): it is the listed app
# only when its own path or recorded name says so (a launcher.exe is Opera's
# only in an Opera folder), else the program by its own name.
GENERIC_PROGRAMS = frozenset(("launcher", "update", "updater", "setup", "install", "installer", "uninstall",
                              "helper", "app", "client", "main"))


def _generic_unnamed(c: dict, program, names) -> bool:
    """A work app found by a generic program name that its paths and
    recorded name do not name."""
    base = _own_name(program).lower()
    if c.get("role") != "work" or base not in GENERIC_PROGRAMS:
        return False
    word = re.sub(r"[^a-z0-9]", "", str(c.get("app") or "").lower())
    if not word or word == base:
        return False
    for n in names:
        folders = str(n or "").lower().replace("/", "\\").split("\\")[:-1]
        if any(word in re.sub(r"[^a-z0-9]", "", f) for f in folders):
            return False
    return True


def _listed_app(idx, program, names) -> str:
    """The app a program is listed as: its kind's app, or its own name where
    a generic program name is not named by its paths (_generic_unnamed: a
    launcher.exe is Opera only in an Opera folder; round D152-UBATIME3, L5)."""
    c = idx.classify(program)
    if _generic_unnamed(c, program, [n for n in names if n]):
        return _own_name(program)
    return c["app"]


def call_spans(buckets) -> List[tuple]:
    """[(start, end, seconds)] of the calls in one program's hours of use.
    Writes with a call that follow one another are one call. It starts at
    the first write's end less its call seconds and ends at the last write's
    start plus its call seconds (the hours between were a call whole). A
    lone write's call is placed at its end."""
    runs = []
    for b in sorted((b for b in buckets if b["call"] > 0), key=lambda b: (b["start"], b["end"])):
        if runs and b["start"] <= runs[-1][-1]["end"] + timedelta(seconds=CALL_JOIN_SECONDS):
            runs[-1].append(b)
        else:
            runs.append([b])
    out = []
    for run in runs:
        first, last = run[0], run[-1]
        start = max(first["start"], first["end"] - timedelta(seconds=first["call"]))
        end = first["end"] if len(run) == 1 else min(last["end"], last["start"] + timedelta(seconds=last["call"]))
        out.append((start, max(start, end), sum(b["call"] for b in run)))
    return out


def _call_figures(c) -> dict:
    """An app's own figures when it was in a call: its whole time in front,
    its time in a call, and when each call was (UTC)."""
    return {"front_seconds": round(c["front"], 1), "call_seconds": round(c["call"], 1),
            "calls": [{"start": _ts(a), "end": _ts(b), "seconds": round(s, 1)} for a, b, s in c["spans"]]}


def seconds_words(seconds) -> str:
    """duration_words, with a time under a minute in whole seconds ('34 s'),
    as Time in front says it (round D152-UBA6A, #4)."""
    try:
        s = int(round(max(0.0, float(seconds or 0))))
    except (TypeError, ValueError):
        s = 0
    return "{} s".format(s) if s < 60 else duration_words(s)


def _call_words(a) -> str:
    """' (in a call 3 h 11 min, in front 39 min)' for an app with a call."""
    if not a.get("call_seconds"):
        return ""
    words = "in a call " + duration_words(a["call_seconds"])
    if a.get("front_seconds"):
        words += ", in front " + duration_words(a["front_seconds"])
    return " ({})".format(words)


def _app_words(a) -> str:
    """'Brave 3 h 17 min in front, 3 h 17 min active' (round D152-UBATIME3),
    with ' (in a call 3 h 11 min)' for an app with a call; an app in a call
    whose window was not in front, 'Zoom in a call 3 h 11 min'."""
    front, act = a.get("front_seconds") or 0.0, a.get("active_seconds") or 0.0
    call = a.get("call_seconds") or 0.0
    if front < APP_MIN_SECONDS and call:
        return "{} in a call {}".format(a["name"], duration_words(call))
    # Time in front's own figures as Time in front says them (round
    # D152-UBA6A, #4): under a minute in seconds, never rounded to "1 min",
    # and "not active" only when there was no active use at all
    words = "{} {} in front, {}".format(a["name"], seconds_words(front),
                                        seconds_words(act) + " active" if int(round(act)) > 0 else "not active")
    if call:
        words += " (in a call {})".format(duration_words(call))
    return words


HELPERS_NAMED = 3                 # the helpers the apps line names, the largest first


def _left_out_words(helper_front, named=()) -> str:
    """' Not listed as apps: Windows' own helpers (PickerHost 14 min,
    ShellHost 40 s), 15 min in front.' - the programs Time in front lists
    that the apps line leaves out as no app, the largest named by their own
    names (round D152-UBA6A, #4 and its review, #7); '' when they were in
    front under APP_MIN_SECONDS, the line's own threshold. `named` is
    [(name, seconds in front)], the largest first; a helper under
    APP_MIN_SECONDS is never named."""
    if helper_front < APP_MIN_SECONDS:
        return ""
    names = ["{} {}".format(n, seconds_words(s)) for n, s in named if s >= APP_MIN_SECONDS][:HELPERS_NAMED]
    more = len([1 for _n, s in named if s >= APP_MIN_SECONDS]) > HELPERS_NAMED
    listed = " ({}{})".format(", ".join(names), ", ..." if more else "") if names else ""
    return " Not listed as apps: Windows' own helpers{}, {} in front.".format(listed, seconds_words(helper_front))



def _count_words(n, one, many=None) -> str:
    words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
    return "{} {}".format(words.get(n, str(n)), one if n == 1 else (many or one + "s"))


def _join(items: List[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _date_words(day: str) -> str:
    d = datetime.strptime(day, "%Y-%m-%d")
    return "{} {} {} {}".format(WEEKDAYS[d.weekday()], d.day, MONTHS[d.month - 1], d.year)


# ===================================================================== events
def _details(row) -> dict:
    d = row.get("details")
    if isinstance(d, dict):
        return d
    raw = row.get("details_json")
    if not raw:
        return {}
    try:
        out = json.loads(raw)
        return out if isinstance(out, dict) else {}
    except (TypeError, ValueError):
        return {}


def _paths(ev) -> List[str]:
    d = ev["d"]
    out = []
    for k in ("path", "folder", "value", "target", "program_path", "executable", "image_path",
              "original_path", "local_path", "directory"):
        v = d.get(k)
        if v:
            out.append(str(v))
    return out


def _low(text) -> str:
    return str(text or "").replace("/", "\\").lower()


def _in_appdata(ev) -> bool:
    # The area key the engine writes on a grouped file row (round UA): its
    # folder holds only words ('an application data area'), which the path
    # test below never matched, so a 1,474-file AppData burst was the
    # person's.
    if str(ev["d"].get("area") or "") in ("app_data", "program_data", "program_files", "windows", "ntfs",
                                          "temp"):
        return True
    for p in _paths(ev):
        lp = "\\" + _low(p).lstrip(".\\") + "\\"
        if "\\appdata\\" in lp or "\\application data\\" in lp or "\\programdata\\" in lp \
                or lp.startswith("\\windows\\") or "\\temp\\" in lp:
            return True
    return False


def _own_folder(path, own) -> str:
    """'Documents' when the path is in one of a profile's own folders, else ''."""
    lp = "\\" + _low(path).lstrip(".\\")
    m = re.search(r"\\users\\[^\\]+\\([^\\]+)", lp)
    if m and m.group(1) in own and "\\appdata\\" not in lp:
        return m.group(1).capitalize() if m.group(1) != "onedrive" else "OneDrive"
    return ""


def _driver(ev) -> str:
    if ev.get("rule_id") == "ai_agent_turn" or ev.get("operator_kind") == "ai_agent":
        return "ai"
    return {"person": "people", "remote_person": "people", "automation": "apps",
            "program": "apps"}.get(str(ev.get("operator") or ""), "undecided")


# The one meaning of "user" (models.is_user_type, round UBA-R2, revision 13,
# L4), inline, so a standalone copy of this file needs nothing of the engine's.
# The characters of the Unicode White_Space property, spelled out: U+0009-000D,
# 0020, 0085, 00A0, 1680, 2000-200A, 2028, 2029, 202F, 205F, 3000.
_WHITE_SPACE = ("\u0009\u000a\u000b\u000c\u000d\x20\u0085\u00a0\u1680"
                "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
                "\u2028\u2029\u202f\u205f\u3000")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _is_user_actor(ev) -> bool:
    """A person's account: actor_type trimmed of exactly the White_Space
    characters, its ASCII letters lower-cased, equal to 'user' (no other
    letter changes); or a person's SID (S-1-5-21-*, Entra's S-1-12-1-*)."""
    sid = str(ev.get("actor_sid") or "")
    atype = ev.get("actor_type")
    user = atype is not None and str(atype).strip(_WHITE_SPACE).translate(_ASCII_LOWER) == "user"
    return user or sid.startswith("S-1-5-21-") or sid.startswith("S-1-12-1-")


# ====================================================================== model
class _Day:
    def __init__(self, inp: dict, kinds: Optional[dict], cfg: Optional[dict]):
        self.inp = inp or {}
        kinds = kinds if kinds is not None else load_work_kinds()
        self.idx = KindIndex(_slim_kinds(kinds) if SLIM else _full_kinds(kinds))
        self.cfg = cfg or load_workday_config()
        # The case the day's events are judged under (round UA, the lead's
        # ruling 2): the machine's system drive and volume map, and the
        # registrations a bare name resolves through; C: with none when the
        # input carries none
        case = self.inp.get("case")
        self.own_rules = (computer_own.for_case(**case)
                          if not SLIM and isinstance(case, dict) and case else None)
        # The lanes judged as the story's landing judges them (round UBA-R3,
        # revision 2, L-b): while the engine that told the story stores no
        # launch marks, its Prefetch runs are
        # judged without the launch-mark rule
        self.lane_rules = (computer_own.without_launch_marks(self.own_rules)
                           if not SLIM and self.inp.get("engine_repin_owed") is True else self.own_rules)
        # The shipped defaults, then uba/config/workday.json, then the call's own.
        s = dict(DEFAULT_SETTINGS)
        s.update({k: self.cfg[k] for k in ("idle_minutes", "pause_gap_minutes") if self.cfg.get(k) is not None})
        s.update({k: v for k, v in (self.inp.get("settings") or {}).items() if v is not None})
        self.settings = s
        self.clock = "24" if str(s.get("clock")) == "24" else "12"
        review = s.get("review_severities")
        self._review = (tuple(str(x) for x in review) if isinstance(review, (list, tuple)) and review
                        else DEFAULT_REVIEW_SEVERITIES)
        self.gap = timedelta(minutes=float(s.get("pause_gap_minutes") or 5))
        self.idle = timedelta(minutes=float(s.get("idle_minutes") or 10))
        self.zone = Zone(self.inp.get("zone"))
        self.day = str(self.inp.get("day") or "")[:10]
        self.lo, self.hi = self.zone.day_bounds(self.day)
        self.account = str(self.inp.get("account") or "")
        self.used = set()              # event ids a worth-a-look item stands on

    # ---------------------------------------------------------------- words
    def t(self, utc: Optional[datetime]) -> str:
        return clock_words(self.zone.local(utc), self.clock) if utc else ""

    def said(self, ev) -> str:
        """A stored row's description with its times in the day's zone and
        clock (zoned_text; round D152-UBA6A, #2), without its full stop."""
        return zoned_text(ev, self.zone, self.clock).rstrip(".")

    def clip(self, a: datetime, b: datetime):
        return max(a, self.lo), min(b, self.hi)

    # ---------------------------------------------------------------- input
    def own_fold(self, c: dict, program, stored=None, paths=None, home=None) -> dict:
        """A work window's program judged by the one predicate (round UBA-R3,
        b; the full edition's kind of the program, with the day's case): Windows' own joins
        the helpers' "Windows itself" row, an application's own is the one
        "Apps" app of the kind "Apps by themselves"; the person's programs,
        the unlabelled ones, the helpers and the pauses stay as listed. A
        window that carries the label its program's full paths gave
        (`own_kind`, a stored input layer) is read as stored: a
        svchost.exe found in a temporary folder is never Windows' by its
        name. Otherwise the window's own full paths (`paths`, round UBA-R3,
        L3) decide (the full edition's reading of the paths), the name only where it has
        none. A program the helpers list or a fold takes by its name whose
        own label says otherwise (a Temp svchost.exe) is listed as the
        person's programs are; a pause (the sign-in or lock screen) stays
        one. A program the helpers list takes by its name stays "Windows
        itself" only while every path is at Windows' home (round UBA-R3,
        revision 2, M-2: the full edition's test that every path is at
        home; a stored layer carries the verdict as `own_home`): a
        Temp dllhost is listed, whatever its name's label. The slim edition
        lists each program by its name."""
        if SLIM or c.get("role") == "pause":
            return c
        named = computer_own.program_kind(program, self.own_rules)
        if isinstance(home, bool):
            at_home = home
        elif paths:
            at_home = computer_own.paths_home(paths, self.own_rules)
        else:
            at_home = None
        if isinstance(stored, str) and stored in computer_own.KINDS + ("",):
            kind = stored
        elif paths:
            kind = computer_own.paths_kind(paths, self.own_rules, name=program)
        else:
            kind = named
        if c.get("role") == "helper" and at_home is False:
            return {"role": "work", "kind": OTHER, "kind_label": self.idx.labels.get(OTHER, "Other programs"),
                    "app": _own_name(program)}
        if c.get("role") == "helper" and kind == named:
            return c
        if kind == "windows":
            return {"role": "helper", "kind": HELPERS, "kind_label": self.idx.labels.get(HELPERS, HELPERS),
                    "app": self.idx.labels.get(HELPERS, HELPERS)}
        if kind == "app":
            return {"role": "work", "kind": APPS_KIND, "kind_label": APPS_KIND_LABEL, "app": APPS_FOLD_NAME,
                    "fold": "app"}
        if c.get("role") == "helper" or c.get("fold"):
            # the name's label taken away by the program's own evidence: one
            # of the person's programs, by its own name
            return {"role": "work", "kind": OTHER, "kind_label": self.idx.labels.get(OTHER, "Other programs"),
                    "app": _own_name(program)}
        return c

    def windows(self):
        out = []
        for w in self.inp.get("input") or []:
            a, b = _dt(w.get("start")), _dt(w.get("end"))
            if a is None or b is None or b <= a or b <= self.lo or a >= self.hi:
                continue
            ca, cb = self.clip(a, b)
            frac = (cb - ca).total_seconds() / (b - a).total_seconds()
            num = {}
            for k in ("keyboard_s", "mouse_s", "focus_s", "audio_in_s", "audio_out_s", "input_s"):
                try:
                    num[k] = max(0.0, float(w.get(k) or 0)) * frac
                except (TypeError, ValueError):
                    num[k] = 0.0
            c = self.idx.classify(w.get("app"))
            if _generic_unnamed(c, w.get("app"), [w.get("app"), w.get("label")] + list(w.get("paths") or [])):
                # a generic name no path names (round D152-UBATIME3)
                c = {"role": "work", "kind": OTHER, "kind_label": self.idx.labels.get(OTHER, "Other programs"),
                     "app": _own_name(w.get("app"))}
            c = self.own_fold(c, w.get("app"), w.get("own_kind"), w.get("paths"), w.get("own_home"))
            if w.get("label") and c.get("app") == _own_name(w.get("app")):
                # a program in no list by its own name as Windows recorded it
                # (Cyberpunk2077, never cyberpunk2077: revision 7, ruling 10)
                c = dict(c, app=_own_name(w.get("label")))
            inp_s = num["keyboard_s"] + num["mouse_s"]
            # a call only in a meetings or messaging app; any other program
            # used the microphone (round D152-UBATIME)
            in_call = c["role"] == "work" and c["kind"] in CALL_KINDS
            out.append(dict(c, program=str(w.get("app") or ""), start=ca, end=cb,
                            # the program's own name as Windows recorded it
                            own_name=_own_name(w.get("label") or w.get("app")),
                            # time in front is the window's focus only: input
                            # with no focus is never in front (round D152-UBATIME3)
                            front=num["focus_s"],
                            input=inp_s, keyboard=num["keyboard_s"], mouse=num["mouse_s"],
                            focus=num["focus_s"],
                            # active as Time in front says it (round D152-UBATIME3)
                            active=window_active(num["keyboard_s"], num["mouse_s"], num["input_s"],
                                                 num["focus_s"]),
                            sid=str(w.get("sid") or ""),
                            # microphone input (a call) and sound out, and the
                            # SRUM write the window came in (round D152-UBATIME)
                            call=num["audio_in_s"] if in_call else 0.0,
                            mic=0.0 if in_call else num["audio_in_s"],
                            sound=num["audio_out_s"], record=_dt(w.get("record")),
                            # a window begun the day before, cut at midnight
                            # (round UBA-R4, revision 17, I)
                            carried=a < self.lo))
        out.sort(key=lambda w: (w["start"], w["end"], w["program"]))
        return out

    # ------------------------------------------------------------- sessions
    def power(self) -> List[tuple]:
        """The machine's starts and stops (power_marks): the day input's
        "power" rows when it carries them (workday_input, the engine's own
        boot_shutdown rows around the day), else the day's events."""
        if not hasattr(self, "_power"):
            given = self.inp.get("power")
            self._power = power_marks(given if isinstance(given, list) else (self.inp.get("events") or []))
        return self._power

    def _crosses(self, a: datetime, b: datetime) -> bool:
        """A start, stop or crash of the machine at or between a and b: no
        sitting runs across it (round D152-UBAFACTS, #2)."""
        return any(a <= at <= b for at, _kind, _id in self.power())

    def sessions(self):
        rows = []
        acct = self.account.lower()
        # The engine's sessions (workday_input, "sessions_built") are the
        # Sign-ins view's own, already chained and cut at restarts: the
        # Workday reads them as they are (round D152-UBAFACTS, #2); a day
        # input of raw sign-ins is chained here, never across a restart
        built = self.inp.get("sessions_built") is True
        for s in self.inp.get("sessions") or []:
            if acct and str(s.get("account") or s.get("username") or "").lower() not in ("", acct):
                continue
            start = _dt(s.get("start") or s.get("start_ts"))
            if start is None:
                continue
            end = _dt(s.get("end") or s.get("end_ts"))
            basis = str(s.get("end_basis") or "")
            same_second = basis == "same-second" or (end is not None and end <= start)
            if s.get("is_open") or basis == "open" or same_second:
                end = None
            pauses = []
            for p in s.get("pauses") or []:
                pa, pb = _dt(p.get("start")), _dt(p.get("end"))
                if pa and pb:
                    pauses.append({"start": pa, "end": pb, "kind": p.get("kind") or "signed_out",
                                   "failed": int(p.get("failed") or 0)})
            reauths = [_dt(r.get("ts")) for r in s.get("reauths") or [] if isinstance(r, dict)]
            rows.append({"account": str(s.get("account") or s.get("username") or ""),
                         "start": start, "end": end, "pauses": pauses,
                         "failed_before": int(s.get("failed_before") or 0),
                         "logon_type": str(s.get("logon_type") or ""),
                         "starts": [start], "same_second": same_second,
                         "reauths": [r for r in reauths if r is not None],
                         # an open sitting's bound: what proves it was over
                         # (the engine's context_end_ts)
                         "bound": _dt(s.get("bound")) if end is None else None})
        rows.sort(key=lambda r: r["start"])
        if built:
            # an open sitting whose bound is before the day is not the day's
            return self._cut([r for r in rows if r["start"] < self.hi and (
                r["end"] > self.lo if r["end"] is not None else (r["bound"] is None or r["bound"] > self.lo))])
        # A sign-out in the same second as the sign-in closes a token, not a
        # sitting: such a session counts only as the account's LAST sign-in
        # (no end recorded after it); an earlier one is no session at all.
        last = {}
        for r in rows:
            last[r["account"].lower()] = r
        rows = [r for r in rows if not r["same_second"] or last[r["account"].lower()] is r]
        chained = []
        for r in rows:
            prev = next((c for c in reversed(chained) if c["account"].lower() == r["account"].lower()), None)
            if prev is not None and self._crosses(prev["end"] or prev["start"], r["start"]):
                prev = None         # the machine stopped or started between them
            if prev is not None:
                if prev["end"] is not None and r["start"] - prev["end"] <= self.gap:
                    # Signed in again within the gap - or before the sign-out
                    # (an overlapping token): one sitting.
                    if r["start"] > prev["end"]:
                        prev["pauses"].append({"start": prev["end"], "end": r["start"],
                                               "kind": "signed_out", "failed": r["failed_before"]})
                    prev["end"] = None if r["end"] is None else max(prev["end"], r["end"])
                    prev["pauses"] += r["pauses"]
                    prev["starts"].append(r["start"])
                    continue
                if prev["end"] is None and r["start"] >= prev["start"]:
                    # No sign-out was recorded before this sign-in: one
                    # sitting, signed in again (an unlock recorded as a sign-in).
                    prev["pauses"].append({"start": r["start"], "end": r["start"],
                                           "kind": "signed_in_again", "failed": r["failed_before"]})
                    prev["end"] = r["end"]
                    prev["pauses"] += r["pauses"]
                    prev["starts"].append(r["start"])
                    continue
            chained.append(r)
        return self._cut([c for c in chained if c["start"] < self.hi and (c["end"] is None or c["end"] > self.lo)])

    def _cut(self, sessions):
        """An open sitting ends where the machine next stopped, restarted or
        started (round D152-UBAFACTS, #2): `cut` is that episode
        (power_episodes), never a sign-out; None when none follows it."""
        episodes = power_episodes(self.power())
        slack = timedelta(seconds=120)
        for n, s in enumerate(sessions):
            s["cut"] = None
            if s["end"] is None:
                # before the account's next sign-in and the sitting's bound
                nxt = next((o["start"] for o in sessions[n + 1:] if o["account"].lower() == s["account"].lower()),
                           None)
                limit = min([t for t in (nxt, s.get("bound") and s["bound"] + slack) if t] or [None],
                            key=lambda t: t or datetime.max)
                s["cut"] = next((e for e in episodes if e["at"] > s["start"]
                                 and (limit is None or e["at"] <= limit)), None)
        return sessions

    def between(self, a: datetime, b: Optional[datetime]) -> List[dict]:
        """The machine's restarts and shutdowns from a minute before `a` (a
        sign-out is written as the shutdown begins) to `b` (or the day's
        end): what the day's sign-in words name after a sign-out."""
        b = b or self.hi
        return [e for e in power_episodes(self.power())
                if e["kind"] in ("restart", "shutdown") and a - timedelta(seconds=60) <= e["at"] < b]

    def pauses(self, sessions, windows):
        out = []
        for s in sessions:
            out += [dict(p) for p in s["pauses"]]
        locks = sorted(((_dt(l.get("ts")), str(l.get("kind") or "")) for l in self.inp.get("locks") or []),
                       key=lambda x: (x[0] or datetime.min))
        open_lock = None
        for ts, kind in locks:
            if ts is None:
                continue
            if kind == "lock":
                open_lock = ts
            elif kind == "unlock" and open_lock is not None:
                out.append({"start": open_lock, "end": ts, "kind": "locked", "failed": 0})
                open_lock = None
        for w in windows:
            if w["role"] == "pause" and w["front"] > 0:
                out.append({"start": w["start"], "end": w["end"], "kind": "lock_screen", "failed": 0})
        out = [p for p in out if p["end"] >= p["start"]]
        out.sort(key=lambda p: (p["start"], p["end"]))
        merged = []
        rank = {"signed_out": 3, "signed_in_again": 2, "locked": 1, "lock_screen": 0}
        for p in out:
            if merged and p["start"] <= merged[-1]["end"]:
                m = merged[-1]
                m["end"] = max(m["end"], p["end"])
                if rank.get(p["kind"], 0) > rank.get(m["kind"], 0):
                    m["kind"] = p["kind"]
                m["failed"] = max(m["failed"], p["failed"])
            else:
                merged.append(dict(p))
        return merged

    # ---------------------------------------------------------------- hours
    def bounded(self, w):
        """The part of one SRUM window that is known work time: the whole
        window when no idle gap could fit inside it, else only its input
        seconds, from its start. None for a window without input."""
        if w["role"] == "pause" or w["input"] <= 0:
            return None
        span = (w["end"] - w["start"]).total_seconds()
        if span - w["input"] < self.idle.total_seconds():
            return (w["start"], w["end"])
        return (w["start"], w["start"] + timedelta(seconds=w["input"]))

    def hours(self, windows, pauses):
        stretches = sorted(b for b in (self.bounded(w) for w in windows) if b)
        joined, idle = [], []
        for a, b in stretches:
            # A gap shorter than idle_minutes is work; idle_minutes or more is not.
            if joined and a - joined[-1][1] < self.idle:
                joined[-1][1] = max(joined[-1][1], b)
            else:
                if joined:
                    idle.append({"start": joined[-1][1], "end": a, "kind": "idle", "failed": 0})
                joined.append([a, b])
        # The pauses are cut out of the work time, and listed as idle, labelled.
        inside = []
        for p in pauses:
            hit = None
            for a, b in joined:
                oa, ob = max(a, p["start"]), min(b, p["end"])
                if ob > oa or (p["start"] == p["end"] and a <= p["start"] <= b):
                    hit = (oa, ob) if ob > oa else (p["start"], p["end"])
                    break
            if hit:
                inside.append(dict(p, start=hit[0], end=hit[1]))
        # A pause that falls in time not working is named in that gap.
        for p in pauses:
            if any(p is q or (p["start"] == q["start"] and p["end"] == q["end"]) for q in inside):
                continue
            for g in idle:
                if g["start"] <= p["start"] < g["end"] or g["start"] < p["end"] <= g["end"]:
                    g.setdefault("pauses", []).append(p)
                    break
        work = []
        for a, b in joined:
            pieces = [(a, b)]
            for p in inside:
                nxt = []
                for x, y in pieces:
                    if p["end"] <= x or p["start"] >= y:
                        nxt.append((x, y))
                        continue
                    if p["start"] > x:
                        nxt.append((x, p["start"]))
                    if p["end"] < y:
                        nxt.append((p["end"], y))
                pieces = nxt
            work += [list(pc) for pc in pieces if pc[1] > pc[0]]
        worked = sum((b - a).total_seconds() for a, b in work)
        gaps = sorted(idle + inside, key=lambda g: (g["start"], g["end"]))
        # the first and last activity are the day's own: a window carried
        # over from the evening before, cut at midnight, never says the day
        # began at 12:00 AM (round UBA-R4, revision 17, I)
        own = sorted(b for b in (self.bounded(w) for w in windows if not w.get("carried")) if b)
        first = own[0][0] if own else (joined[0][0] if joined else None)
        last = max(b for _a, b in own) if own else (joined[-1][1] if joined else None)
        return {"work": work, "idle": gaps, "worked": worked,
                "input_s": sum(w["input"] for w in windows if w["role"] != "pause"),
                "first": first, "last": last}

    @staticmethod
    def _overlap(a, b, work) -> float:
        return sum(max(0.0, (min(b, y) - max(a, x)).total_seconds()) for x, y in work)

    # ------------------------------------------------------------------ apps
    def set_present(self, sessions, pauses):
        """The signed-in, unlocked time of the day: the account's sittings
        less their pauses (signed out, locked, the lock screen). None when no
        sitting is recorded: then nothing is cut (round D152-UBATIME)."""
        if not sessions:
            self._present = None
            return
        spans = []
        for s in sessions:
            a, b = max(s["start"], self.lo), min(s["end"] or self.hi, self.hi)
            pieces = [(a, b)] if b > a else []
            for p in pauses:
                nxt = []
                for x, y in pieces:
                    if p["end"] <= x or p["start"] >= y:
                        nxt.append((x, y))
                        continue
                    if p["start"] > x:
                        nxt.append((x, p["start"]))
                    if p["end"] < y:
                        nxt.append((p["end"], y))
                pieces = nxt
            spans += pieces
        self._present = spans

    def present_share(self, w) -> float:
        """The share of a window that is signed-in, unlocked time (1 when no
        sitting is recorded)."""
        present = getattr(self, "_present", None)
        if present is None:
            return 1.0
        span = (w["end"] - w["start"]).total_seconds()
        return min(1.0, self._overlap(w["start"], w["end"], present) / span) if span > 0 else 0.0

    def present_spans(self, spans) -> list:
        """[(start, end, seconds)] cut to the signed-in, unlocked time; each
        piece keeps its share of the span's seconds. Unchanged when no
        sitting is recorded."""
        present = getattr(self, "_present", None)
        if present is None:
            return list(spans)
        out = []
        for a, b, secs in spans:
            whole = (b - a).total_seconds()
            for x, y in sorted(present):
                pa, pb = max(a, x), min(b, y)
                if pb > pa:
                    out.append((pa, pb, secs * (pb - pa).total_seconds() / whole if whole > 0 else 0.0))
        return out

    def microphone(self, windows) -> list:
        """[{"name", "seconds"}]: the programs that used the microphone and
        are no meetings or messaging app, each write at most its hour and only
        its signed-in, unlocked part. Shown, never a call, never use."""
        mine = defaultdict(list)
        for w in windows:
            if w.get("mic", 0) > 0 and w["role"] == "work":
                mine[w["app"]].append(w)
        out = []
        for app, ws in mine.items():
            buckets = hours_of_use([{"start": w["start"], "end": w["end"], "mic": w["mic"] * self.present_share(w),
                                     "record": w["record"]} for w in ws])
            secs = sum(b["mic"] for b in buckets)
            if secs >= 60:
                out.append({"name": app, "seconds": round(secs, 1)})
        return sorted(out, key=lambda m: (-m["seconds"], m["name"]))

    def calls(self, windows) -> dict:
        """The apps of the work kinds that were in a call this day (round
        D152-UBATIME): {(kind, app): {"front", "call", "used", "spans",
        "kind_label", "programs", "first", "last"}}, from their windows' hours
        of use. Empty when no window carries microphone input."""
        if getattr(self, "_calls", None) is not None:
            return self._calls
        mine = defaultdict(list)
        for w in windows:
            if w["role"] == "work":
                mine[(w["kind"], w["app"])].append(w)
        out = {}
        for key, ws in mine.items():
            if not any(w["call"] > 0 for w in ws):
                continue
            # the call counted only for the signed-in, unlocked part of its
            # window, as time in front is (round D152-UBATIME)
            buckets = hours_of_use([{"start": w["start"], "end": w["end"], "focus": w["front"],
                                     "call": w["call"] * self.present_share(w), "sound": w["sound"],
                                     "record": w["record"]}
                                    for w in ws])
            if not any(b["call"] > 0 for b in buckets):
                continue
            # each call placed by its whole hours, then cut to the signed-in,
            # unlocked time: a call broken by a lock is two calls, each at its
            # own times (round D152-UBATIME2). The pieces' seconds are scaled
            # to the call counted, each capped at its own length: a piece never
            # claims more time than it spans, so where the placement is
            # shorter than the call they add up to less. A call whose placed
            # time falls wholly in a lock keeps its place and its figures
            placed = call_spans(hours_of_use([
                {"start": w["start"], "end": w["end"], "focus": 0.0, "call": w["call"], "record": w["record"]}
                for w in ws]))
            total = sum(b["call"] for b in buckets)
            spans = self.present_spans(placed)
            if sum(s for _a, _b, s in spans) <= 0:
                spans = placed
            got = sum(s for _a, _b, s in spans)
            spans = [(a, b, min((b - a).total_seconds(), s * total / got)) for a, b, s in spans] \
                if got > 0 else spans
            out[key] = {"front": sum(b["front"] for b in buckets), "call": sum(b["call"] for b in buckets),
                        "used": sum(b["used"] for b in buckets), "spans": spans,
                        "kind_label": ws[0]["kind_label"],
                        "programs": set(_own_name(w["program"]) for w in ws),
                        "first": min([w["start"] for w in ws if w["front"] > 0] + [s[0] for s in spans]),
                        "last": max([w["end"] for w in ws if w["front"] > 0] + [s[1] for s in spans])}
        self._calls = out
        return out

    def apps(self, windows, work):
        """Time in front per app and kind, counted only for the part of each
        window that is work time; the helpers and the sign-in or lock screen
        apart, as time in front. An app that was in a call this day is
        counted by its hours of use instead: each hour once, the longer of
        its whole time in front and its time in a call, at most the hour
        (round D152-UBATIME), with both kept as their own figures. Every app
        also carries Time in front's own figures, front_seconds and
        active_seconds, and an app only in front is listed by them (round
        D152-UBATIME3, ruling B); the kinds' seconds stay work time."""
        kinds = OrderedDict()
        not_work = OrderedDict()
        calls = self.calls(windows)
        for w in windows:
            if w["front"] <= 0:
                continue
            if w["role"] in ("helper", "pause"):
                n = not_work.setdefault(w["kind"], {"id": w["kind"], "label": w["kind_label"],
                                                    "seconds": 0.0, "programs": set()})
                n["seconds"] += w["front"]
                n["programs"].add(_own_name(w["program"]))
                continue
            span = (w["end"] - w["start"]).total_seconds()
            share = self._overlap(w["start"], w["end"], work) / span if span > 0 else 0.0
            front = w["front"] * min(1.0, share)
            if front <= 0:
                continue
            k = kinds.setdefault(w["kind"], {"id": w["kind"], "label": w["kind_label"],
                                             "seconds": 0.0, "apps": OrderedDict()})
            a = k["apps"].setdefault(w["app"], {"name": w["app"], "seconds": 0.0, "input_s": 0.0,
                                                "programs": set(), "first": w["start"], "last": w["end"],
                                                "fold": w.get("fold") or ""})
            a["seconds"] += front
            a["input_s"] += w["input"]
            a["programs"].add(_own_name(w["program"]))
            a["first"], a["last"] = min(a["first"], w["start"]), max(a["last"], w["end"])
            k["seconds"] += front
        for (kind, app), c in calls.items():
            # in a call: its hours of use, in place of the work time's share
            k = kinds.setdefault(kind, {"id": kind, "label": c["kind_label"], "seconds": 0.0, "apps": OrderedDict()})
            a = k["apps"].setdefault(app, {"name": app, "seconds": 0.0, "input_s": 0.0, "programs": set(),
                                           "first": c["first"], "last": c["last"], "fold": ""})
            k["seconds"] += c["used"] - a["seconds"]
            a["seconds"] = c["used"]
            a["programs"] |= c["programs"]
            a["first"], a["last"] = min(a["first"], c["first"]), max(a["last"], c["last"])
            a["call"] = c
        # Time in front's own figures, each program counted as Time in front
        # counts it (front_and_active), not cut to the work time or to the
        # signed-in time; an app only in front is listed by them, its work
        # time 0 (round D152-UBATIME3, ruling B)
        own = defaultdict(lambda: defaultdict(list))
        for w in windows:
            if w["role"] == "work":
                own[(w["kind"], w["app"])][w["program"]].append(
                    {"start": w["start"], "end": w["end"], "focus": w["focus"], "active": w["active"],
                     "record": w["record"], "sid": w.get("sid") or ""})
        for (kind, app), progs in own.items():
            figures = [front_and_active(ws) for ws in progs.values()]
            front, act = sum(f for f, _a in figures), sum(a_ for _f, a_ in figures)
            k = kinds.get(kind)
            a = k["apps"].get(app) if k else None
            if a is None:
                if front <= 0:
                    continue
                shown = [w for w in windows if w["role"] == "work" and (w["kind"], w["app"]) == (kind, app)
                         and w["focus"] > 0]
                k = kinds.setdefault(kind, {"id": kind, "label": shown[0]["kind_label"], "seconds": 0.0,
                                            "apps": OrderedDict()})
                a = k["apps"][app] = {"name": app, "seconds": 0.0, "input_s": sum(w["input"] for w in shown),
                                      "programs": set(_own_name(w["program"]) for w in shown),
                                      "first": min(w["start"] for w in shown), "last": max(w["end"] for w in shown),
                                      "fold": shown[0].get("fold") or ""}
            a["front_s"], a["active_s"] = front, act
        # an app under APP_MIN_SECONDS of work, in front and in a call is not
        # listed (round D152-UBATIME3)
        for k in kinds.values():
            for name in [n for n, a in k["apps"].items()
                         if max(a["seconds"], a.get("front_s", 0.0), a["call"]["call"] if a.get("call") else 0.0)
                         < APP_MIN_SECONDS]:
                k["seconds"] -= k["apps"].pop(name)["seconds"]
        # Windows' own helper programs are no app, and Time in front lists
        # them: their time in front as Time in front counts it, so the apps
        # line can say what it leaves out (round D152-UBA6A, #4)
        helpers = defaultdict(list)
        for w in windows:
            if w["role"] == "helper":
                helpers[w["program"]].append({"start": w["start"], "end": w["end"], "focus": w["focus"],
                                              "active": w["active"], "record": w["record"],
                                              "sid": w.get("sid") or ""})
        self.helper_front = sum(front_and_active(ws)[0] for ws in helpers.values())
        named = defaultdict(float)
        for program, ws in helpers.items():
            own = next((w["own_name"] for w in windows if w["role"] == "helper" and w["program"] == program
                        and w.get("own_name")), _own_name(program))
            named[own] += front_and_active(ws)[0]
        self.helpers_named = sorted(named.items(), key=lambda x: (-x[1], x[0].lower()))
        for kid in [kid for kid, k in kinds.items() if not k["apps"]]:
            del kinds[kid]

        def rank(a):
            return max(a["seconds"], a.get("front_s", 0.0))
        out = []
        for k in sorted(kinds.values(), key=lambda k: (-sum(rank(a) for a in k["apps"].values()), k["label"])):
            apps = sorted(k["apps"].values(), key=lambda a: (-rank(a), a["name"]))
            out.append({"id": k["id"], "label": k["label"], "seconds": round(max(0.0, k["seconds"]), 1),
                        "apps": [dict(dict({"name": a["name"], "seconds": round(a["seconds"], 1),
                                            "input_seconds": round(a["input_s"], 1),
                                            "programs": sorted(a["programs"]),
                                            "first": _ts(a["first"]), "last": _ts(a["last"])},
                                           **({"fold": a["fold"]} if a["fold"] else {}),
                                           **(_call_figures(a["call"]) if a.get("call") else {})),
                                      # Time in front's figures, its front over the call's own
                                      front_seconds=round(a.get("front_s", 0.0), 1),
                                      active_seconds=round(a.get("active_s", 0.0), 1)) for a in apps]})
        nw = [{"id": n["id"], "label": n["label"], "seconds": round(n["seconds"], 1),
               "programs": sorted(n["programs"])}
              for n in sorted(not_work.values(), key=lambda n: (n["id"] != PAUSES, -n["seconds"]))]
        return out, nw

    def blocks(self, windows, work):
        """The work-block strip: per kind, the parts of its windows in front
        that are work time, joined across BLOCK_JOIN_SECONDS."""
        pieces = defaultdict(list)
        for w in windows:
            if w["role"] != "work" or w["front"] <= 0:
                continue
            for x, y in work:
                a, b = max(w["start"], x), min(w["end"], y)
                if b > a:
                    pieces[w["kind"]].append((a, b, w["app"], w["kind_label"]))
        # a call is use, keyboard or not: its place on its kind's row (round
        # D152-UBATIME)
        for (kind, app), c in self.calls(windows).items():
            for a, b, _s in c["spans"]:
                a, b = max(a, self.lo), min(b, self.hi)
                if b > a:
                    pieces[kind].append((a, b, app, c["kind_label"]))
        out = []
        for kind, ps in pieces.items():
            cur = None
            for a, b, app, label in sorted(ps):
                if cur and a - cur["end"] <= timedelta(seconds=BLOCK_JOIN_SECONDS):
                    cur["end"] = max(cur["end"], b)
                    if app not in cur["apps"]:
                        cur["apps"].append(app)
                else:
                    cur = {"kind": kind, "label": label, "start": a, "end": b, "apps": [app]}
                    out.append(cur)
        out.sort(key=lambda b: (b["start"], b["kind"]))
        return [dict(b, start=_ts(b["start"]), end=_ts(b["end"])) for b in out]

    # ---------------------------------------------------------------- events
    def events(self):
        out = []
        for r in self.inp.get("events") or []:
            ts = _dt(r.get("ts_start"))
            if ts is None or ts < self.lo or ts >= self.hi:
                continue
            ev = dict(r)
            ev["t"] = ts
            ev["d"] = _details(r)
            ev["n"] = max(1, int(r.get("aggregate_count") or 1))
            out.append(ev)
        out.sort(key=lambda e: (e["t"], str(e.get("event_id"))))
        return out

    def is_internal_device(self, ev) -> bool:
        d = ev["d"]
        if str(d.get("storage") or "").lower() == "yes":
            return False
        if str(d.get("device_id") or "").upper().startswith("ROOT_HUB"):
            return True
        name = " ".join(str(d.get(k) or "") for k in ("device", "name", "class", "description")).lower()
        return any(w in name for w in self.cfg["internal_devices"])

    def review_severities(self) -> tuple:
        """The severities numbers.needs_review counts (TILE_REVIEW_SEVERITIES
        for the window's day input)."""
        return self._review

    def is_storage(self, ev) -> bool:
        if ev.get("rule_id") == "usb_storage_connection":
            return True
        return (ev.get("activity") == "usb_connected" and str(ev["d"].get("storage") or "").lower() == "yes")

    def own_kind(self, ev) -> str:
        """'windows', 'app' or '' by the one predicate (the full edition's),
        read once per event. A row the engine stored with its label (the
        desktop store's own_kind, judged with the machine's case) keeps it,
        so the desktop's Workday and the server's count the same (round 6,
        R7); a row with none is judged here with this day's case."""
        if SLIM:
            return ""
        if "_own" not in ev:
            stored = ev.get("own_kind")
            if isinstance(stored, str) and stored in computer_own.KINDS + ("",) and "own_kind" in ev:
                ev["_own"] = stored
            else:
                ev["_own"] = computer_own.own_kind(ev, self.own_rules)
        return ev["_own"]

    def actor(self, ev) -> str:
        """One of the full edition's ACTORS by the one predicate, with this day's
        case, read once per event. The slim edition's two lanes: the AI
        agent's own records and the others (uba/edition.py lane_of)."""
        if SLIM:
            return _slim_lane(ev)
        if "_actor" not in ev:
            lane = computer_own.actor_of(ev, self.lane_rules, kind=self.own_kind(ev))
            # an event with no actor key at all fails closed too (round 10,
            # R10-6): the day input always carries the stored lane
            if lane == "person":
                # The person's line only where the lane stored with the row is
                # the person's (round 9, R9-1): a day's recompute with a stale
                # verdict once put the computer's rows on the person's line. A
                # row stored on another lane keeps it, and a row stored with no
                # lane (a story from before the actor split, or one an engine
                # without the predicate wrote) fails closed. The day's own
                # case may still find Windows' or an application's work the
                # story was told without (the machine's facts arriving later).
                stored = str(ev.get("actor") or "")
                lane = stored if stored in computer_own.ACTORS else "undecided"
            else:
                # the lane the full edition's attribution stored where the label decides none (an
                # application by itself, R2), and a held row stays held: the
                # Workday counts as the store's by_lane does (round UBA-R4,
                # revision 22, item 4)
                stored = str(ev.get("actor") or "")
                if stored in computer_own.ACTORS and stored != lane:
                    if lane == "undecided" and stored in ("computer", "apps"):
                        lane = stored
                    elif stored == "undecided" and computer_own.held_for_review({}, ev.get("operator_basis")):
                        # set apart by the full edition's own reason, never
                        # by a rating alone: a flagged
                        # Windows row stays on the computer's line
                        lane = "undecided"
            ev["_actor"] = lane
        return ev["_actor"]

    def is_computer(self, ev) -> bool:
        """The computer's line: the rows in the computer's lane (round 6, one
        count): Windows' own work by the one predicate, which the person's
        own verdict outranks. A helper's name, a class, the System actor,
        the computer's own account and the attribution's "program" are no
        evidence (rulings 1, R1 and R8), and an application acting by itself
        is the apps' line's. numbers.computer is this line's count."""
        return self.actor(ev) == "computer"

    def computer_kind(self, ev) -> str:
        act, rule = str(ev.get("activity") or ""), str(ev.get("rule_id") or "")
        if rule == "windows_maintained_file" or (act.startswith("file_") and _in_appdata(ev)):
            return "appdata"
        if act in ("windows_update", "app_installed"):
            return "updates"
        if act in ("execution", "persistence") or rule.startswith("scheduled_task"):
            return "tasks"
        if act in ("service_installed", "service_state_changed", "autostart_service", "driver_present"):
            return "services"
        if act.startswith("network_"):
            return "network"
        if act in ("usb_connected", "device_present", "device", "connected_device"):
            return "devices"
        if act == "boot_shutdown":
            return "power"
        if act in ("account_enumeration", "runas", "privileged_logon", "account_management"):
            return "accounts"
        if act in ("program_run", "process_created", "program_presence", "app_launch", "app_usage",
                   "presence", "app_error"):
            return "programs"
        return "other"


def _item(day, family, ev_list, text, why, evidence, confidence, steps=None, rules=None):
    ids = [e.get("event_id") for e in ev_list if e.get("event_id")]
    day.used.update(ids)
    first = min(e["t"] for e in ev_list) if ev_list else None
    last = max(e["t"] for e in ev_list) if ev_list else None
    return {"family": family, "family_label": FAMILIES[family], "time": _ts(first),
            "clock": day.t(first) if first else "", "text": text, "why": why,
            "evidence": evidence, "confidence": confidence, "event_ids": ids[:200],
            "steps": steps or [], "matches": [],
            "filter": {"rules": sorted(set(rules or [e.get("rule_id") for e in ev_list if e.get("rule_id")])),
                       "start": _ts(first - timedelta(minutes=1)) if first else None,
                       "end": _ts(last + timedelta(minutes=1)) if last else None}}


def _clusters(evs, seconds):
    out = []
    for e in sorted(evs, key=lambda e: e["t"]):
        if out and (e["t"] - out[-1][-1]["t"]).total_seconds() <= seconds:
            out[-1].append(e)
        else:
            out.append([e])
    return out


def _tool_of(value: str):
    """(tool name, folder words) for a Defender exclusion's value."""
    v = str(value or "").replace("/", "\\").rstrip("\\")
    name = v.rsplit("\\", 1)[-1]
    lv = "\\" + v.lower() + "\\"
    if "\\rar$ex" in lv:
        where = "unpacked from a RAR archive into the Temp folder"
    elif "\\7zo" in lv:
        where = "unpacked from a 7-Zip archive into the Temp folder"
    elif "\\temp\\" in lv:
        where = "in the Temp folder"
    elif "\\downloads\\" in lv:
        where = "in the Downloads folder"
    elif "\\desktop\\" in lv:
        where = "on the Desktop"
    else:
        where = ""
    return name, where


def _worth_security(day, evs):
    items = []
    excl = [e for e in evs if e.get("rule_id") == "defender_exclusion"]
    for group in _clusters(excl, 600):
        values = [str(e["d"].get("value") or "") for e in group]
        tools, where = [], ""
        for v in values:
            name, w = _tool_of(v)
            tools.append("'{}'".format(name) if "." in name else "the folder '{}'".format(name))
            where = where or w
        folder_tokens = set()
        names = set()
        for v in values:
            lv = v.replace("/", "\\").lower().rstrip("\\")
            names.add(lv.rsplit("\\", 1)[-1])
            m = re.search(r"\\(rar\$ex[^\\]*|7zo[^\\]*)", lv)
            if m:
                folder_tokens.add(m.group(1))
        exe_names = {n for n in names if n.endswith(".exe")}
        t0 = group[0]["t"]
        related = []
        for e in evs:
            if e in group or abs((e["t"] - t0).total_seconds()) > 6 * 3600:
                continue
            hay = (_low(" ".join(_paths(e))) + " " + _low(e.get("app_name")) + " "
                   + _low(e.get("description")))
            if any(tok in hay for tok in folder_tokens) or any(n in hay for n in exe_names):
                related.append(e)
        steps = []
        unpacked = [e for e in related if str(e.get("activity") or "").startswith("file_")
                    or e.get("activity") == "files_collected"]
        ran = [e for e in related if e.get("activity") in ("program_run", "process_created", "app_launch")]
        if unpacked:
            steps.append({"time": _ts(unpacked[0]["t"]), "clock": day.t(unpacked[0]["t"]),
                          "text": ("{} {}".format(_count_words(sum(e["n"] for e in unpacked), "file was",
                                                               "files were").capitalize(), where)
                                   if where.startswith("unpacked") else
                                   "{} written into the tool's folder{}".format(
                                       _count_words(sum(e["n"] for e in unpacked), "file was",
                                                    "files were").capitalize(), ", " + where if where else "")),
                          "event_ids": [e.get("event_id") for e in unpacked]})
        # the exclusion's time is the key's last write, an upper bound, when
        # the event says so (round D152-UBANOISE, #11): it is told as present
        # by then, never as an act at that minute
        bound = any("time_basis" in e["d"] and str(e["d"].get("time_basis") or "") != "value (txn log)"
                    for e in group)
        steps.append({"time": _ts(t0), "clock": day.t(t0),
                      "text": ("Windows Defender is set to ignore {} (set at or before {})".format(
                          _join(tools), day.t(t0)) if bound else
                               "Windows Defender was set to ignore {}".format(_join(tools))),
                      "event_ids": [e.get("event_id") for e in group]})
        if ran:
            steps.append({"time": _ts(ran[0]["t"]), "clock": day.t(ran[0]["t"]),
                          "text": "{} ran".format(_join(sorted({"'{}'".format(
                              _own_name(e.get("app_name") or e["d"].get("executable") or "") + ".exe")
                              for e in ran}))),
                          "event_ids": [e.get("event_id") for e in ran]})
        steps.sort(key=lambda s: s["time"])
        text = ("The antivirus (Windows Defender) is set to ignore {}{} (set at or before {}).".format(
            _join(tools), ", " + where if where else "", day.t(t0)) if bound else
                "At {}, the antivirus (Windows Defender) was set to ignore {}{}.".format(
            day.t(t0), _join(tools), ", " + where if where else ""))
        why = ("An exclusion turns the antivirus check off for that program or folder, so anything "
               "in it runs unchecked. The record does not say who set it.")
        items.append(_item(day, "security", group + related, text, why,
                           "Windows Defender's settings in the registry", "recorded", steps,
                           rules=["defender_exclusion"] + sorted({e.get("rule_id") for e in related})))
    # only real clock changes (round D152-UBANOISE, #8): a routine
    # correction (Windows Time's sync) and the time the computer was off or
    # asleep are not listed
    changes = [e for e in evs if e.get("rule_id") == "time_changed" and e.get("severity") != "routine"
               and not e["d"].get("power_gap")]
    for group in _clusters(changes, 600):
        items.append(_item(day, "security", group,
                           "The computer's clock was changed at {}{}.".format(
                               day.t(group[0]["t"]), " ({} times)".format(len(group)) if len(group) > 1 else ""),
                           "A changed clock makes the times recorded after it harder to trust. It is "
                           "often an automatic correction; Windows does not record who changed it.",
                           "the Windows event log", "recorded"))
    for group in _clusters([e for e in evs if e.get("rule_id") == "log_cleared"], 600):
        items.append(_item(day, "security", group,
                           "A Windows event log was erased at {}.".format(day.t(group[0]["t"])),
                           "Erasing a log removes the record of what happened before it.",
                           "the Windows event log", "recorded"))
    for e in [e for e in evs if e.get("rule_id") == "security_posture_changed"]:
        items.append(_item(day, "security", [e],
                           "A security setting was changed at {}: {}.".format(
                               day.t(e["t"]), day.said(e)),
                           "Security settings decide what Windows checks and blocks.",
                           "Windows' security settings in the registry", "recorded"))
    made = [e for e in evs if e.get("activity") in ("service_installed", "persistence", "autostart",
                                                    "autostart_service")
            and (_is_user_actor(e) or e.get("operator") in ("person", "remote_person"))]
    for e in made:
        items.append(_item(day, "security", [e],
                           "A program was set to start {} at {}: {}.".format(
                               "automatically" if SLIM else "by itself",
                               day.t(e["t"]), day.said(e)),
                           "A program that starts by itself keeps running without anyone opening it.",
                           "Windows' start-up settings", "recorded"))
    return items


def _worth_signin(day, evs, sessions):
    items = []
    failed = [e for e in evs if e.get("activity") == "failed_logon"]
    starts = sorted(t for s in sessions for t in s["starts"])
    for group in _clusters(failed, FAILED_NEAR_SECONDS):
        n = sum(e["n"] for e in group)
        last = group[-1]["t"]
        after = next((t for t in starts if timedelta(0) <= t - last <= timedelta(seconds=FAILED_NEAR_SECONDS)), None)
        text = "{} at {}{}.".format(_count_words(n, "failed sign-in attempt").capitalize(),
                                    day.t(group[0]["t"]),
                                    ", then a successful sign-in at {}".format(day.t(after)) if after else
                                    ", with no successful sign-in right after")
        items.append(_item(day, "signin", group, text,
                           "Usually a mistyped password or PIN. Many in a row can mean someone else "
                           "trying the account.", "sign-in records in the Windows Security log", "recorded"))
    hours = day.cfg["unusual_hours"]
    for s in sessions:
        for t in s["starts"]:
            if not (day.lo <= t < day.hi):
                continue
            h = day.zone.local(t).hour
            if h < int(hours.get("from", 6)) or h >= int(hours.get("to", 22)):
                items.append({"family": "signin", "family_label": FAMILIES["signin"], "time": _ts(t),
                              "clock": day.t(t),
                              "text": "Signed in at {}, outside the usual working hours ({} to {}).".format(
                                  day.t(t), clock_words(datetime(2000, 1, 1, int(hours.get("from", 6))), day.clock),
                                  clock_words(datetime(2000, 1, 1, int(hours.get("to", 22)) % 24), day.clock)),
                              "why": "A sign-in at night or very early is unusual for most office work.",
                              "evidence": "sign-in records in the Windows Security log",
                              "confidence": "recorded", "event_ids": [], "steps": [], "matches": [],
                              "filter": {"activities": list(SESSION_ACTIVITIES), "start": _ts(t), "end": _ts(t + timedelta(minutes=1))}})
        if s["logon_type"] == "10":
            items.append({"family": "signin", "family_label": FAMILIES["signin"], "time": _ts(s["start"]),
                          "clock": day.t(s["start"]),
                          "text": "Signed in over Remote Desktop (from another computer) at {}.".format(day.t(s["start"])),
                          "why": "The account was used from another computer, not at this one's keyboard.",
                          "evidence": "sign-in records in the Windows Security log", "confidence": "recorded",
                          "event_ids": [], "steps": [], "matches": [],
                          "filter": {"activities": list(SESSION_ACTIVITIES), "start": _ts(s["start"]),
                                     "end": _ts(s["start"] + timedelta(minutes=1))}})
    return items


def _worth_data(day, evs):
    items = []
    own = day.cfg["own_folders"]
    for e in evs:
        if not day.is_storage(e) or day.is_internal_device(e):
            continue
        # a drive attached when the computer started, seen before: Windows'
        # record of it at every start, no connection (round D152-UBANOISE, #10)
        if e["d"].get("present_at_start"):
            continue
        name = e["d"].get("device") or "a USB drive"
        items.append(_item(day, "data", [e],
                           "The USB storage drive '{}' was connected at {}.".format(name, day.t(e["t"])),
                           "Files can be copied to or from a removable drive.",
                           "Windows' record of USB devices", "recorded"))
    for e in evs:
        act = e.get("activity")
        if act == "usb_copy":
            text = "{} written to a USB drive at {}.".format(
                _count_words(e["n"], "file was", "files were").capitalize(), day.t(e["t"]))
            why = "Files on a removable drive can leave the organisation."
        elif act == "files_collected":
            text = "{} gathered into one folder ({}) at {}.".format(
                _count_words(e["n"], "file was", "files were").capitalize(),
                _own_folder(e["d"].get("folder"), own) or "a folder", day.t(e["t"]))
            why = "Gathering many files in one place often comes before copying or sending them."
        elif act == "file_upload":
            text = "A file was probably sent to {} at {} (a form was submitted on a file-sharing site).".format(
                e["d"].get("host") or "a website", day.t(e["t"]))
            why = "Uploading sends a copy of a file outside the computer. This is inferred, not recorded."
        elif act in ("file_deleted", "file_soft_deleted") and e["n"] >= LARGE_DELETE_OWN:
            folder = e["d"].get("folder") or ""
            where = _own_folder(folder, own)
            if _in_appdata(e):
                continue
            verb = "moved to the Recycle Bin" if act == "file_soft_deleted" else "deleted"
            if where:
                text = "{} {} from {} at {}.".format(_count_words(e["n"], "file was", "files were").capitalize(),
                                                     verb, where, day.t(e["t"]))
                why = "Deleting many of the account's own files at once is unusual."
            elif e["n"] >= LARGE_DELETE_UNKNOWN and (not folder or "unknown" in _low(folder)
                                                     or str(folder).startswith("[")):
                text = "{:,} files were permanently {} at {}; the record does not say from which folder.".format(
                    e["n"], verb if verb != "deleted" else "deleted", day.t(e["t"]))
                why = ("Large deletions are often routine clean-up by a program. The folder is not known, "
                       "so whether these were the person's files is {}.".format(NOT_KNOWN))
            else:
                continue
        else:
            continue
        items.append(_item(day, "data", [e], text, why, "the file system's change journal"
                           if act.startswith("file_") else "the browser and file records",
                           "inferred" if act in ("file_upload", "usb_copy") else "recorded"))
    return items


def linked_steps_words(n: int, first: str, last: str, rule: Optional[str] = None) -> str:
    """A correlation match's line (round D152-UBAFACTS, #17): "One linked
    step at 1:53 PM." / "Two linked steps between 1:53 PM and 2:10 PM." -
    one time when the steps share a minute. `rule`, for the slim edition,
    whose items carry no "why": the correlation rule that linked them, the
    short reason it may show."""
    count = _count_words(n, "linked step", "linked steps")
    text = count[0].upper() + count[1:]
    text += " at {}".format(first) if first == last else " between {} and {}".format(first, last)
    if rule:
        text += ", found together by Crow-Eye's correlation rule '{}'".format(rule)
    return text + "."


def _worth_unusual(day, evs, ids_in_day, items_before):
    items, computer_matches = [], 0
    by_id = {e.get("event_id"): e for e in evs}
    for m in day.inp.get("correlation") or []:
        ids = [i for i in (m.get("event_ids") or []) if i in ids_in_day]
        if not ids:
            continue
        mevs = sorted((by_id[i] for i in ids if i in by_id), key=lambda e: e["t"])
        person = [e for e in mevs if not day.is_computer(e)]
        name = str(m.get("wing_name") or "a correlation rule")
        if any(e.get("event_id") in day.used for e in mevs):
            # Matches on steps another item already tells join that item.
            for it in items_before:
                if set(it["event_ids"]) & set(ids):
                    it["matches"].append(name)
                    break
            continue
        if not person:
            computer_matches += 1
            continue
        steps = [{"time": _ts(e["t"]), "clock": day.t(e["t"]),
                  "text": day.said(e), "event_ids": [e.get("event_id")]}
                 for e in mevs[:6]]
        items.append(_item(day, "unusual", mevs,
                           linked_steps_words(len(mevs), day.t(mevs[0]["t"]), day.t(mevs[-1]["t"]),
                                              name if SLIM else None),
                           "Crow-Eye's correlation rule '{}' found these steps together.".format(name),
                           "Crow-Eye's correlation results", "inferred", steps))
    # What made the comparison, in the caller's words (the server names its
    # own); neutral when none is given.
    drift_source = (str(day.inp.get("drift_source") or "").strip()
                    or "a comparison with the account's own usual days")
    for dft in day.inp.get("drift") or []:
        feat = str(dft.get("feature") or "")
        text = str(dft.get("text") or "") or (DRIFT_WORDS.get(feat) or
                                              "a change from this account's usual pattern ({})".format(
                                                  feat.replace("_", " ")))
        text = text[0].upper() + text[1:]
        if not text.endswith("."):
            text += "."
        items.append({"family": "unusual", "family_label": FAMILIES["unusual"], "time": None, "clock": "",
                      "text": text, "why": "Compared with this account's own usual days.",
                      "evidence": drift_source,
                      "confidence": "inferred", "event_ids": [str(i) for i in dft.get("event_ids") or []][:200],
                      "steps": [], "matches": [], "filter": {}})
    # A flagged row is told whatever its lane (round 6, R1): Windows' own
    # row that needs review is on the computer's line AND worth a look
    flagged = [e for e in evs if str(e.get("severity")) in ("suspicious", "critical")
               and e.get("event_id") not in day.used]
    for e in flagged[:3]:
        items.append(_item(day, "unusual", [e], "{} at {}.".format(
            day.said(e), day.t(e["t"])),
            "Crow-Eye's behaviour rules mark this kind of activity as worth checking.",
            "Crow-Eye's behaviour rules", "recorded"))
    if len(flagged) > 3:
        rest = flagged[3:]
        items.append(_item(day, "unusual", rest, "{} more activities flagged by the behaviour rules.".format(
            len(rest)), "Each one opens with its evidence.", "Crow-Eye's behaviour rules", "recorded"))
    return items, computer_matches


def _session_out(s) -> dict:
    """One sitting as the Workday answers it. `reauths` (re-authentications
    inside it) and `ended_by` (the machine's restart, shutdown or crash that
    ended an open sitting) only when there are any (round D152-UBAFACTS)."""
    out = {"account": s["account"], "start": _ts(s["start"]), "end": _ts(s["end"]),
           "open": s["end"] is None, "logon_type": s["logon_type"],
           "pauses": [{"start": _ts(p["start"]), "end": _ts(p["end"]), "kind": p["kind"],
                       "failed": p["failed"]} for p in s["pauses"]]}
    if s.get("reauths"):
        out["reauths"] = [_ts(t) for t in s["reauths"]]
    if s.get("cut"):
        out["ended_by"] = {"kind": s["cut"]["kind"], "at": _ts(s["cut"]["at"])}
    return out


def _typed_prompt(e) -> bool:
    """An AI agent turn the person asked for by typing a request (the turn
    rule's started_by "request"), not a sub-agent's, a program's or a
    schedule's."""
    if str(e.get("rule_id") or "") != "ai_agent_turn":
        return False
    d = e.get("d") if isinstance(e.get("d"), dict) else _details(e)
    return str(d.get("started_by") or "") == "request" and not d.get("sub_agent")


# What a person made, for the day's first and last activity (round
# D152-UBAFACTS, #14), beside the sign-ins of the sessions and SRUM's input.
# Browser rows count only when the person browsed (PERSON_VISIT_SOURCES);
# media playing and a snapshot of open tabs are not acts of the person at
# that time (round D152-UBAFACTS review, 2).
PERSON_MADE_ACTIVITIES = ("logon", "logoff", "unlock") + tuple(
    a for a in BROWSER_ACTIVITIES if a not in ("media_playback", "open_tabs"))
# The browser rows' visit_source (extractors/browser.py _visit_source) a
# person's own visit carries: "browsed", or none recorded (a Gecko visit, a
# case parsed before the column). Never synced, extension, imported_* or
# agent. The rows hold a day's visits together, so no single transition is
# there to filter on: the transitions stay with the visits in the history.
PERSON_VISIT_SOURCES = ("browsed", "")


def _person_browsed(e) -> bool:
    """A browser row of the person's own visits (PERSON_VISIT_SOURCES)."""
    d = e.get("d") if isinstance(e.get("d"), dict) else _details(e)
    return str(d.get("visit_source") or "").strip().lower() in PERSON_VISIT_SOURCES


def _person_span(day, sessions, evs, hrs):
    """(first, last): the day's first and last activity a person made - the
    sittings' sign-ins, re-authentications and sign-outs, the keyboard and
    mouse windows (SRUM, hrs), typed AI requests and browser visits - never a
    record that is only the system's or the machine's start (round
    D152-UBAFACTS, #14). (None, None) when there is none."""
    moments = [m for m in (hrs.get("first"), hrs.get("last")) if m]
    for s in sessions:
        for t in list(s.get("starts") or [s["start"]]) + list(s.get("reauths") or []) + [s.get("end")]:
            if t is not None and day.lo <= t < day.hi:
                moments.append(t)
    for e in evs:
        act = str(e.get("activity") or "")
        if act == "boot_shutdown" or not _is_user_actor(e):
            continue
        if act in BROWSER_ACTIVITIES and (act not in PERSON_MADE_ACTIVITIES or not _person_browsed(e)):
            continue
        if act in PERSON_MADE_ACTIVITIES or _typed_prompt(e):
            moments.append(e["t"])
    if not moments:
        return None, None
    return min(moments), max(moments)


_Day.person_span = _person_span


# ======================================================================= main
def build_workday(day_input: dict, kinds: Optional[dict] = None, config: Optional[dict] = None) -> dict:
    """The Workday of one account and one day of the chosen zone. See the
    module docstring for the input; uba/docs/WORKDAY.md for the output."""
    day = _Day(day_input, kinds, config)
    if len(day.day) != 10:
        return {"error": "a day is required", "lines": []}
    windows = day.windows()
    sessions = day.sessions()
    pauses = day.pauses(sessions, windows)
    hrs = day.hours(windows, pauses)
    day.set_present(sessions, pauses)
    kinds_out, not_work = day.apps(windows, hrs["work"])
    mic_out = day.microphone(windows)
    evs = day.events()
    ids_in_day = {e.get("event_id") for e in evs}
    mid = day.lo + (day.hi - day.lo) / 2
    lines = []

    # ---- a. actual work time ---------------------------------------------
    last_record = max([w["end"] for w in windows if w["role"] == "work" and (w["front"] > 0 or w["input"] > 0)]
                      + [e["t"] for e in evs if not day.is_computer(e)]
                      or [None], key=lambda x: x or datetime.min)
    idle_m = int(round(day.idle.total_seconds() / 60))
    # the day's first and last activity a person made, from every record of
    # it, not SRUM's alone (round D152-UBAFACTS, #14)
    first, last = day.person_span(sessions, evs, hrs)
    if hrs["first"]:
        # The report states the work time and the work;
        # time without input is not typed (it stays in hours.idle and shows as
        # gaps on the work-block strip).
        text = "Actual work time: {}. First activity at {}, last at {}.".format(
            duration_words(hrs["worked"]), day.t(first), day.t(last))
    else:
        text = "Actual work time: not known. No keyboard or mouse input reached Crow-Eye for this day."
        if first:
            text += " First activity at {}, last at {}.".format(day.t(first), day.t(last))
    # The sign-ins in the same line: when the sitting began and how it ended.
    sb = []
    for n, s in enumerate(sessions):
        if s["start"] >= day.lo:
            sb.append("signed in at {}".format(day.t(s["start"])))
        elif n == 0:
            sb.append("already signed in when the day began")
        if s["end"] is None:
            cut = s.get("cut")
            if cut is not None and cut["at"] < day.hi:
                # the machine stopped under the sitting (round D152-UBAFACTS, #2)
                sb.append(POWER_WORDS[cut["kind"]].format(day.t(cut["at"])))
            elif n < len(sessions) - 1:
                sb.append("no sign-out recorded before the next sign-in")
            elif last_record:
                sb.append("still signed in at the last record, {}".format(day.t(last_record)))
            else:
                sb.append("no sign-out recorded")
        elif s["end"] < day.hi:
            sb.append("signed out at {}".format(day.t(s["end"])))
            # the restart or shutdown after it (round D152-UBAFACTS, #2)
            for after in day.between(s["end"], sessions[n + 1]["start"] if n < len(sessions) - 1 else None):
                sb.append(POWER_WORDS[after["kind"]].format(day.t(after["at"])))
    if sb:
        joined = "; ".join(sb)
        text += " " + joined[0].upper() + joined[1:] + "."
    elif hrs["first"]:
        text += " No sign-in was recorded for this day."
    lines.append({"id": "hours", "label": "Actual work time", "text": text,
                  "event_ids": [e.get("event_id") for e in evs
                                if e.get("activity") in ("input",) + SESSION_ACTIVITIES][:200],
                  "evidence": "Windows' own record of keyboard, mouse and window time, and the sign-in records",
                  "confidence": "measured" if hrs["first"] else NOT_KNOWN,
                  "filter": {"activities": ["input"] + list(SESSION_ACTIVITIES),
                             "start": _ts(first or day.lo),
                             "end": _ts((last or day.hi) - timedelta(seconds=1))}})

    # ---- b. time in each app ---------------------------------------------
    if kinds_out:
        parts = []
        for k in kinds_out:
            # Time in front's figures, in front and active (round D152-UBATIME3)
            parts.append("{}: {}".format(k["label"], ", ".join(_app_words(a) for a in k["apps"])))
        text = "Time in each app: " + ". ".join(parts) + "."
        # what the line leaves out, said (round D152-UBA6A, #4): Time in
        # front lists every program, the line only apps of APP_MIN_SECONDS
        text += _left_out_words(getattr(day, "helper_front", 0.0), getattr(day, "helpers_named", ()))
        # when each call was, in the day's zone (round D152-UBATIME)
        placed = ["{} from about {} to about {}".format(a["name"], day.t(_dt(c["start"])), day.t(_dt(c["end"])))
                  for k in kinds_out for a in k["apps"] for c in a.get("calls") or []]
        if placed:
            text += " In a call: " + "; ".join(placed) + "."
    else:
        text = "Time in each app: not known. No window time reached Crow-Eye for this day."
    if mic_out:
        # not a meetings or messaging app: shown, never a call, never work
        # time (round D152-UBATIME)
        text += " Used the microphone, not counted as work time: " + "; ".join(
            "{} {}".format(m["name"], duration_words(m["seconds"])) for m in mic_out) + "."
    lines.append({"id": "apps", "label": "Time in each app", "text": text,
                  "event_ids": [e.get("event_id") for e in evs if e.get("activity") == "input"][:200],
                  "evidence": "Windows' own record of which window was in front, and for how long",
                  "confidence": "measured" if kinds_out else NOT_KNOWN,
                  "filter": {"activities": ["input", "app_usage"], "start": _ts(day.lo),
                             "end": _ts(day.hi - timedelta(seconds=1))}})

    # ---- c. the web ------------------------------------------------------
    web = _web(day, evs, kinds_out)
    lines.append({"id": "web", "label": "On the web", "text": web["text"], "event_ids": web["event_ids"],
                  "evidence": "the browsers' own history, downloads and searches",
                  "confidence": "recorded" if web["available"] else NOT_KNOWN,
                  "filter": {"activities": list(BROWSER_ACTIVITIES), "start": _ts(day.lo),
                             "end": _ts(day.hi - timedelta(seconds=1))}})

    # ---- d. files worked on ----------------------------------------------
    files = _files(day, evs)
    if files["items"]:
        shown = files["items"][:6]
        text = "Files opened from the account's own folders: " + "; ".join(
            "'{}' {} {}{}".format(f["name"], "on the" if f["folder"] == "Desktop" else "in", f["folder"],
                                  " ({})".format(f["program"]) if f["program"] else "")
            for f in shown)
        if len(files["items"]) > len(shown):
            text += "; and {} more".format(len(files["items"]) - len(shown))
        lines.append({"id": "files", "label": "Files", "text": text + ".",
                      "evidence": "Windows' recent-files lists and shortcuts", "confidence": "recorded",
                      "filter": {"activities": list(FILE_WORK_ACTIVITIES), "start": _ts(day.lo),
                                 "end": _ts(day.hi - timedelta(seconds=1))},
                      "event_ids": files["event_ids"][:200]})

    # ---- worth a look ----------------------------------------------------
    worth = _worth_security(day, evs) + _worth_signin(day, evs, sessions) + _worth_data(day, evs)
    unusual, computer_matches = _worth_unusual(day, evs, ids_in_day, worth)
    for it in worth:
        if it.get("matches") and not SLIM:
            it["why"] += " Crow-Eye's correlation {} '{}' also linked {}.".format(
                "rule" if len(it["matches"]) == 1 else "rules", "', '".join(it["matches"]),
                "these" if len(it["event_ids"]) > 1 else "it")
    worth += unusual
    order = list(FAMILIES)
    worth.sort(key=lambda i: (order.index(i["family"]), i["time"] or "9999"))
    if not day.account and not sessions:
        # No person is attributed (no account asked, no sign-in): "Unusual
        # for this person" named someone the record does not hold, on a day
        # nobody was signed in. The machine is what was compared.
        for it in worth:
            if it["family"] == "unusual":
                it["family_label"] = UNUSUAL_MACHINE

    # ---- the computer itself ---------------------------------------------
    counts = OrderedDict((k, 0) for k in COMPUTER_KINDS)
    comp_ids = []
    for e in evs:
        if not day.is_computer(e):
            continue
        counts[day.computer_kind(e)] += 1
        comp_ids.append(e.get("event_id"))
    counts["matches"] = computer_matches
    shown = [(k, n) for k, n in counts.items() if n]
    shown.sort(key=lambda kv: -kv[1])
    if shown:
        ctext = "The computer's own activity, not the person's: " + ", ".join(
            "{:,} {}".format(n, COMPUTER_KINDS[k][0 if n == 1 else 1]) for k, n in shown) + "."
    else:
        ctext = "No activity of the computer's own was recorded for this day."
    computer = {"text": ctext, "counts": dict(counts), "event_ids": comp_ids[:200], "total": len(comp_ids),
                "filter": {"lanes": ["computer"], "start": _ts(day.lo),
                           "end": _ts(day.hi - timedelta(seconds=1)), "show_computer": True}}

    # ---- the numbers "The day in short" carried --------------------------
    # who did it, by lane (round 7, R1): people, apps, ai and undecided are
    # the lanes' counts, never the attribution's driver words, so the panel's
    # figures are the lanes the tiles, the story and the console count
    lanes = defaultdict(int)
    held = 0
    for e in evs:
        lane = day.actor(e)
        # Held for review is a lane of its own (round UBA-R4, revision 20d,
        # the lead's ruling B): a Not decided row the full edition sets apart,
        # exactly as the store's tile and drill-down read it
        if lane == "undecided" and _held_for_review(e):
            held += 1
            continue
        lanes[lane] += 1
    numbers = {"activities": len(evs), "people": lanes["person"], "apps": lanes["apps"],
               "ai": lanes["ai"], "undecided": lanes["undecided"],
               # the one count of rows that need review (round D152-UBAFACTS, #15)
               "needs_review": needs_review_count(evs, day.review_severities()),
               # One count (round 6): each row in exactly one lane
               # (the full edition's lane of the row), the lanes the tiles, the drill-downs
               # and the console count; computer is the computer line's count
               "computer": sum(1 for e in evs if day.actor(e) == "computer"),
               "apps_by_themselves": sum(1 for e in evs if day.actor(e) == "apps"),
               "person": sum(1 for e in evs if day.actor(e) == "person"),
               "not_decided": lanes["undecided"],
               "held_for_review": held}
    # the rows without a time (auto-starts, installs) counted apart, never in
    # a lane of the day, as the day-filtered tiles count them (round UBA-R4,
    # revision 24, M-d); the key is there only when there are such rows
    timeless = sum(1 for r in day.inp.get("events") or [] if _dt(r.get("ts_start")) is None)
    if timeless:
        numbers["without_time"] = timeless

    out = {
        "day": day.day, "date_words": _date_words(day.day), "machine": str(day.inp.get("machine") or ""),
        "account": day.account,
        "zone": {"words": day.zone.words(mid), "kind": day.zone.kind, "known": not day.zone.fallback,
                 "offset_minutes": day.zone.offset_at(mid), "clock": day.clock},
        "bounds": {"start": _ts(day.lo), "end": _ts(day.hi)},
        "lines": lines,
        "hours": {"worked_seconds": round(hrs["worked"], 1), "input_seconds": round(hrs["input_s"], 1),
                  "idle_minutes": idle_m,
                  "first_active": _ts(first), "last_active": _ts(last),
                  "last_record": _ts(last_record),
                  "work": [{"start": _ts(a), "end": _ts(b)} for a, b in hrs["work"]],
                  "idle": [{"start": _ts(g["start"]), "end": _ts(g["end"]), "kind": g["kind"],
                            "failed": g.get("failed", 0),
                            "seconds": (g["end"] - g["start"]).total_seconds()} for g in hrs["idle"]]},
        "sessions": [_session_out(s) for s in sessions],
        "kinds": kinds_out, "not_work": not_work, "blocks": day.blocks(windows, hrs["work"]),
        "web": {k: v for k, v in web.items() if k != "text"},
        "files": files["items"],
        "worth_a_look": worth,
        "computer": computer,
        "numbers": numbers,
        "shared": _shared(day, day_input, sessions),
        # the apps' lane, which "N apps by themselves" opens - by lane, never
        # by class (round 6, one count)
        "apps_by_themselves": {
            "total": numbers["apps_by_themselves"],
            "event_ids": [e.get("event_id") for e in evs if day.actor(e) == "apps"][:200],
            "filter": {"lanes": ["apps"], "start": _ts(day.lo), "end": _ts(day.hi - timedelta(seconds=1))}},
    }
    if mic_out:
        # programs that used the microphone and are no meetings or messaging
        # app, only when there are any (round D152-UBATIME)
        out["microphone"] = mic_out
    if SLIM:
        _slim(out, day, evs)
    out["text"] = share_text(out)
    return out


def _slim(out: dict, day, evs) -> None:
    """The slim edition's Workday (uba/edition.py): the day's facts with
    two lanes, AI agent and Other, counted; no computer's line, no lanes of
    who did it, and worth-a-look items as facts without their reasons."""
    counts = defaultdict(int)
    for e in evs:
        counts[day.actor(e)] += 1
    out["lanes"] = [{"key": key, "label": label, "count": counts[key]} for key, label in SLIM_LANES]
    numbers = out.get("numbers") or {}
    kept = {"activities": numbers.get("activities", len(evs)), "ai": counts["ai"],
            "other": counts["other"], "needs_review": numbers.get("needs_review", 0)}
    if "without_time" in numbers:
        kept["without_time"] = numbers["without_time"]
    out["numbers"] = kept
    out.pop("computer", None)
    out.pop("apps_by_themselves", None)
    for it in out.get("worth_a_look") or []:
        it.pop("why", None)


SHARED_WORDS = "One shared Windows account: Crow-Eye cannot tell which person did this"
SHARED_FAILED_MIN = 10


def _shared(day, day_input: dict, sessions) -> dict:
    """Whether one Windows account is shared by several people, and why.

    A shared account makes "the person" several people: every activity of the
    day is one account's, and nothing in Windows' record tells who sat at the
    keyboard. Said when a sitting opened after `shared_failed_min` failed
    sign-ins or more (workday.json): several people trying a password they
    were told, as on a reception desk (29 failed attempts in the hour before
    one sitting). A person who mistyped twice is not a shared account. A label
    or a directory flag will say it too once the server sends one (round
    UA2); nothing here claims it before then."""
    try:
        n = int(day.cfg.get("shared_failed_min") or SHARED_FAILED_MIN)
    except (TypeError, ValueError):
        n = SHARED_FAILED_MIN
    n = min(20, max(3, n))
    for s in (day_input or {}).get("sessions") or []:
        failed = int(s.get("failed_before") or 0)
        if failed >= n:
            return {"shared": True,
                    "basis": "{} failed sign-ins before the sitting that opened at {} (the setting is {})".format(
                        failed, str(s.get("start") or "")[:16], n),
                    "words": SHARED_WORDS}
    return {"shared": False, "basis": "", "words": ""}


def _site_kind(day, host: str, category: str = ""):
    if category in SITE_CATEGORY_WORDS:
        return category, SITE_CATEGORY_WORDS[category]
    h = str(host or "").lower().lstrip(".")
    if h.startswith("www."):
        h = h[4:]
    try:
        from uba.engine import site_categories as sc
        cat = sc.categorize(h)
    except Exception:                       # pragma: no cover - no category file
        cat = None
    if cat in SITE_CATEGORY_WORDS:
        return cat, SITE_CATEGORY_WORDS[cat]
    best = None
    for kind in day.cfg["site_kinds"]:
        for dom in kind.get("domains") or []:
            dom = str(dom).lower()
            if h == dom or h.endswith("." + dom):
                if best is None or len(dom) > best[2]:
                    best = (str(kind.get("id")), str(kind.get("label")), len(dom))
    if best:
        return best[0], best[1]
    return "other", "Other sites"


def _web(day, evs, kinds_out):
    web = [e for e in evs if e.get("activity") in BROWSER_ACTIVITIES]
    sites = defaultdict(lambda: defaultdict(int))
    labels = {}
    per_browser = defaultdict(lambda: [0, 0])           # browser -> [sites, visits] when no host list
    for e in web:
        if e.get("activity") not in ("web_browsing", "site_visit"):
            continue
        hosts = e["d"].get("hosts")
        if isinstance(hosts, dict) and hosts:
            for h, n in hosts.items():
                kid, label = _site_kind(day, h, str(e["d"].get("category") or ""))
                labels[kid] = label
                sites[kid][h] = max(sites[kid][h], int(n or 1)) if e.get("activity") == "site_visit" \
                    else sites[kid][h] + int(n or 1)
        elif e.get("activity") == "web_browsing":
            b = str(e["d"].get("browser") or e.get("app_name") or "a browser")
            per_browser[b][0] += int(e["d"].get("distinct_hosts") or 0)
            per_browser[b][1] += int(e["d"].get("visits") or e["n"])
    searches = sum(int(e["d"].get("searches") or e["n"]) for e in web if e.get("activity") == "web_search")
    engines = sorted({str(x) for e in web if e.get("activity") == "web_search" for x in e["d"].get("engines") or []})
    downloads, seen = [], set()
    for e in web:
        if e.get("activity") != "file_download":
            continue
        key = (e["d"].get("file"), e["d"].get("host"))
        if key in seen:
            continue
        seen.add(key)
        downloads.append({"file": str(e["d"].get("file") or "a file"), "host": str(e["d"].get("host") or ""),
                          "time": _ts(e["t"]), "event_id": e.get("event_id")})
    uploads = [{"host": str(e["d"].get("host") or "a website"), "time": _ts(e["t"]), "event_id": e.get("event_id")}
               for e in web if e.get("activity") == "file_upload"]
    available = bool(web)
    cats = []
    order = [str(k.get("id")) for k in day.cfg["site_kinds"]]
    for kid, hosts in sites.items():
        ranked = sorted(hosts.items(), key=lambda kv: (-kv[1], kv[0]))
        cats.append({"id": kid, "label": labels.get(kid, kid),
                     "visits": sum(hosts.values()),
                     "sites": [{"host": h, "visits": n} for h, n in ranked]})
    cats.sort(key=lambda c: (c["id"] == "other", -c["visits"], c["label"]))
    browsers = [a for k in kinds_out if k["id"] == "web" for a in k["apps"]]
    if not available:
        reason = str(day.inp.get("browser_reason") or "").strip().rstrip(".")
        text = "No web history reached Crow-Eye for this day{}.".format(" ({})".format(reason) if reason else "")
        if browsers:
            text += " {} {} in use for {}; what was opened in {} is not in the evidence.".format(
                _join([b["name"] for b in browsers]), "was" if len(browsers) == 1 else "were",
                duration_words(sum(b["seconds"] for b in browsers)), "it" if len(browsers) == 1 else "them")
        return {"available": False, "text": text, "categories": [], "searches": 0, "engines": [],
                "downloads": [], "uploads": [], "reason": reason,
                "event_ids": []}
    parts = []
    for c in cats:
        if c["id"] == "other" and len(c["sites"]) > 3:
            parts.append("Other sites: {} sites ({} visits)".format(len(c["sites"]), c["visits"]))
            continue
        shown = c["sites"][:5]
        more = len(c["sites"]) - len(shown)
        parts.append("{}: {}{}".format(c["label"], ", ".join(
            "{} ({} visit{})".format(s["host"], s["visits"], "" if s["visits"] == 1 else "s") for s in shown),
            " and {} more".format(more) if more else ""))
    for b, (n_sites, visits) in sorted(per_browser.items()):
        parts.append("{} sites in {} ({} visits)".format(n_sites, b, visits))
    text = "On the web: " + ("; ".join(parts) if parts else "no site visits recorded") + "."
    if searches:
        text += " {} {}{}.".format(searches, "web search" if searches == 1 else "web searches",
                                   " ({})".format(", ".join(engines)) if engines else "")
    if downloads:
        text += " Downloaded: {}{}.".format(", ".join(
            "'{}'{}".format(d["file"], " from {}".format(d["host"]) if d["host"] else "") for d in downloads[:5]),
            " and {} more".format(len(downloads) - 5) if len(downloads) > 5 else "")
    if uploads:
        text += " Probably uploaded (a form was sent): a file to {}.".format(_join(sorted({u["host"] for u in uploads})))
    return {"available": True, "text": text, "categories": cats, "searches": searches, "engines": engines,
            "downloads": downloads, "uploads": uploads, "reason": "",
            "event_ids": [e.get("event_id") for e in web][:200]}


def _files(day, evs):
    own = day.cfg["own_folders"]
    items, seen, ids = [], set(), []
    for e in evs:
        if e.get("activity") not in FILE_WORK_ACTIVITIES:
            continue
        paths = [str(e["d"].get("path") or "")] + [str(p) for p in e["d"].get("documents") or []
                                                   if isinstance(p, str)]
        for p in paths:
            folder = _own_folder(p, own)
            if not folder:
                continue
            name = p.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            prog = e["d"].get("application") or ""
            prog = _listed_app(day.idx, prog, [prog, e["d"].get("application_path")]) if prog else ""
            items.append({"name": name, "folder": folder, "program": prog, "time": _ts(e["t"]),
                          "event_id": e.get("event_id")})
            ids.append(e.get("event_id"))
    return {"items": items, "event_ids": ids}


def share_text(w: dict) -> str:
    """The summary as plain text, for "Copy summary" and the printed page
    (without the generation line, which the page adds)."""
    who = w.get("account") or "The account"
    head = ["Workday summary", "{}{}, {}".format(who, " on " + w["machine"] if w.get("machine") else "",
                                                 w.get("date_words") or w.get("day")),
            "Times: " + w["zone"]["words"], ""]
    body = ["{}: {}".format(l["label"], l["text"]) if not l["text"].startswith(l["label"]) else l["text"]
            for l in w.get("lines") or []]
    worth = w.get("worth_a_look") or []
    tail = []
    if worth:
        tail += ["", "Worth a look"]
        for i in worth:
            line = "- {}: {}".format(i["family_label"], i["text"])
            if i.get("why"):
                line += " Why it matters: " + i["why"]
            tail.append(line)
            for s in i.get("steps") or []:
                tail.append("    {} {}".format(s.get("clock") or "", s.get("text") or ""))
    if w.get("computer"):
        tail += ["", "The computer itself: " + w["computer"]["text"]]
    shared = w.get("shared") or {}
    if shared.get("shared") and shared.get("words"):
        # the caveat travels with the copied and printed day (round UA)
        head += [shared["words"] + ("" if not shared.get("basis") else " (" + shared["basis"] + ")."), ""]
    return "\n".join(head + body + tail)
