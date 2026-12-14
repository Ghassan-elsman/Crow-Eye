"""The Activity Story, read as a day: repeats folded into one line, and a
summary at the top of each day (2026-11-03).

Pure functions over stored event rows (dicts with the `events` table's columns:
event_id, rule_id, behavior_class, activity, ts_start, ts_end, actor_name,
actor_sid, description, severity, aggregate_count, app_name, details_json or
details). No database, no Qt: the desktop window calls them through the bridge
and Crow-Eye Sentinel calls them on its kept story, so both say the same thing.

Rules for every sentence written here:
  - built only from the rows given; a count, a name or a time that is not in
    them is never written;
  - no words of intent (meant, tried, wanted, in order to);
  - every line keeps the ids of the events it stands for, so it opens them.
"""

import contextvars
import json
import re
from collections import OrderedDict, defaultdict
from typing import Dict, Iterable, List, Optional

from uba import edition
from uba.engine import description
from uba.engine.models import is_user_type
from uba.engine.workday import _QUOTED, zoned_text

SEVERITY_ORDER = {"routine": 0, "notable": 1, "suspicious": 2, "critical": 3}
PERSON_CLASSES = ("user", "application")      # what a person did, or a program they ran
COMPUTER_CLASSES = ("system", "system_app")   # what the computer did by itself
REPEAT_MIN = 3                # three or more alike in one day become one line
REPEAT_GAP_SECONDS = 2 * 3600 # ... when no two are more than two hours apart
LOGON_RULES = ("interactive_logon", "winlogon_logon_notification", "workstation_unlock")
LOGOFF_RULES = ("logoff", "winlogon_logoff_notification")
# New-to-the-day things the summary names, in this order.
FIRSTS = ("usb_connected", "usb_file_copy", "files_collected", "rdp_outbound",
          "printer_added", "cloud_sync_client", "app_installed", "mounted_volume",
          "network_share_access")

# How a folded group reads: activity -> (singular verb phrase, plural pattern).
# {n} is the count, {what} the shared subject (folder, program, site).
_GROUP_WORDS = {
    "file_opened": "opened {n} files in {what}",
    "file_access": "chose {n} files in {what} in Open/Save dialogs",
    "file_created": "created files in {what} {n} times",
    "file_edited": "changed files in {what} {n} times",
    "file_renamed": "renamed or moved files in {what} {n} times",
    "file_deleted": "deleted files in {what} {n} times",
    "file_soft_deleted": "moved files from {what} to the Recycle Bin {n} times",
    "program_run": "ran {what} {n} times",
    "app_launch": "opened {what} {n} times",
    "process_created": "started {what} {n} times",
    "app_usage": "used {what} {n} times",
    "web_browsing": "visited {n} pages on {what}",
    "site_visit": "visited {n} pages on {what}",
    "web_search": "searched the web {n} times",
    "file_download": "downloaded {n} files",
    "folder_browsing": "browsed {n} folders in {what}",
    "logon": "signed in {n} times",
    "logoff": "signed out {n} times",
    "unlock": "unlocked the computer {n} times",
    "failed_logon": "failed to sign in {n} times",
    "network_usage": "{what} transferred data {n} times",
    "network_session": "the computer connected to a network {n} times",
    "service_state_changed": "service start types changed {n} times",
    "windows_update": "Windows Update installed updates {n} times",
    "scheduled_task_run": "scheduled tasks ran {n} times",
    "execution": "scheduled tasks ran {n} times",
    "app_error": "{what} reported an error {n} times",
}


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
    except ValueError:
        return {}


def _epoch(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        from datetime import datetime, timezone
        return datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _zoned(ts, zone=None) -> str:
    """A stored UTC time as "YYYY-MM-DD HH:MM:SS" in the view's chosen zone
    (`zone`, a workday.Zone; round UBA-R4, R4-9), so a sentence's hours and
    day agree with the card's clock. With no zone, the stored text (UTC)."""
    if not ts:
        return ""
    s = str(ts)
    if zone is None:
        return s
    from datetime import datetime
    try:
        at = datetime.strptime(s[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return s
    try:
        return zone.local(at).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return s


def _day(ts, zone=None) -> str:
    return _zoned(ts, zone)[:10]


def _day_after(day: str) -> str:
    from datetime import datetime, timedelta
    try:
        return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    except ValueError:
        return ""


# the view's chosen clock for the sentences' times, "24" or "12" (round
# UBA-R4, revision 17, H): set for one group_repeats call
_CLOCK = contextvars.ContextVar("uba_story_clock", default="24")


def clock_time(hhmm: str, clock=None) -> str:
    """'14:00' on the chosen clock: '2:00 PM' on the 12-hour clock."""
    clock = str(clock or _CLOCK.get() or "24")
    if clock != "12" or not re.match(r"^\d{2}:\d{2}$", hhmm or ""):
        return hhmm
    h, m = int(hhmm[:2]), hhmm[3:]
    return "{}:{} {}".format(h % 12 or 12, m, "AM" if h < 12 else "PM")


def _hhmm(ts: Optional[str], zone=None) -> str:
    s = _zoned(ts, zone)
    return clock_time(s[11:16]) if s and len(s) >= 16 else ""


def person_of(row) -> str:
    """Who a line is about, for reading: the resolved name, or '' (the computer)."""
    return str(row.get("actor_name") or "")


def _person_key(row) -> str:
    return str(row.get("actor_sid") or row.get("actor_name") or "")


def _a_path(text: str) -> bool:
    """Whether stored folder text is a path (a drive, a root, a device or a
    relative './' path, or any backslash) rather than the engine's own words
    ("the Downloads folder")."""
    s = str(text or "").strip().strip('"')
    return bool(re.match(r"^(?:[A-Za-z]:|\\|\.[\\/]|/)", s)) or "\\" in s


def subject_of(row, rules=None) -> str:
    """What the activity was done to, shared by the rows a group folds.

    The row's own stored words first (round UBA-R2, revision 8, LOW-2): its
    area words (ShellBags store the folder's path and "a temporary folder"),
    else its folder when stored as words (a file burst's "the Downloads
    folder"); a stored path is labelled with the case's rules (`rules`, the
    case's path rules both callers pass), so D:\\Windows\\Temp on a C:
    case is a temporary folder."""
    from uba.engine.path_geometry import AREAS
    d = _details(row)
    area = d.get("area")
    if (d.get("folder") or d.get("path")) and isinstance(area, str) and area.strip() \
            and area.strip() not in AREAS:
        return area.strip()
    folder = d.get("folder")
    if folder and not _a_path(folder):
        return str(folder)
    for key in ("folder", "path"):
        if d.get(key):
            return description.folder_label(str(d[key]), rules)
    for key in ("site", "host", "domain"):
        if d.get(key):
            return str(d[key])
    if row.get("app_name"):
        return str(row["app_name"])
    for key in ("executable", "program", "name"):
        if d.get(key):
            return description.app_display_name(str(d[key]))
    return ""


def _not_storage_usb(row) -> bool:
    """A USB device that is no storage drive (a built-in camera, fingerprint
    reader, Bluetooth radio, hub): never 'plugged in', never data movement."""
    return (row.get("rule_id") == "usb_connected"
            and str(_details(row).get("storage") or "").lower() != "yes")


def lane_of(row) -> str:
    """The row's one lane (round 7): the lane the store keeps (`actor`), else
    the one predicate's (the full edition's lane of the row, with the row's stored label
    when it has one). Never the class. The slim edition's two lanes: the AI
    agent's own records and the others (edition.lane_of)."""
    if edition.is_slim():
        return edition.lane_of(row)
    try:
        from uba.engine import computer_own
    except ImportError:
        return edition.lane_of(row)
    a = row.get("actor")
    if a in computer_own.ACTORS:
        # the AI lane is the AI tool's own record and the rows it names, never
        # a browser record (round 11, R11-9; round UBA-R4, R4-AI): the store's
        # own reading
        from uba.engine.event_store import keeps_ai_lane
        if a == "ai" and not keeps_ai_lane(row):
            return "undecided"
        return a
    stored = row.get("own_kind")
    kind = stored if "own_kind" in row and stored in computer_own.KINDS + ("",) else None
    lane = computer_own.actor_of(row, kind=kind)
    # a row stored with no lane, or with no actor key at all, never takes
    # the person from its stored verdict (round 11, R11-8; round 12, L5):
    # not decided, as the store reads it
    if lane == "person":
        return "undecided"
    return lane


def is_person_activity(row) -> bool:
    """The person's own activity: a row on the person's lane (round 7), never
    a class."""
    return lane_of(row) == "person"


def _worst(rows) -> str:
    return max((str(r.get("severity") or "routine") for r in rows),
               key=lambda s: SEVERITY_ORDER.get(s, 0))


def _on_account(rows, who) -> bool:
    """Whether a fold reads "On <name>'s account": a User's rows that are not
    all on the person's lane, decided by LANE (round UBA-R2, revision 9, the
    lead's LOW-2 wording ruling). The words are never looked for in the
    rows: the store keeps them raw, the prefix is added only at read time
    (event_store, the full edition's lane words)."""
    # actor_type in any case, trimmed (revision 10, hardening): 'user',
    # 'USER' and ' User ' are a User's. The slim edition decides no lane, so
    # never
    if edition.is_slim():
        return False
    if not any(is_user_type(r.get("actor_type")) for r in rows):
        return False
    return not all(lane_of(r) == "person" for r in rows)


# A program's rows with no person as their subject (round UBA-R4, R4-10 b):
# the program is named once, never as if it were the person
_PROGRAM_WORDS = {
    "program_run": "the program {what} ran {n} times",
    "process_created": "the program {what} was started {n} times",
    "app_launch": "the program {what} was opened {n} times",
    "app_usage": "the program {what} was used {n} times",
}
_SUBJECT_SLOT = re.compile(r" (?:in|from|on) \{what\}")


def _person_like(row) -> bool:
    """Whether a row's actor is an account (a User, a person's SID, or one of
    Windows' own accounts), not a program named as the actor."""
    sid = str(row.get("actor_sid") or "")
    kind = str(row.get("actor_type") or "").strip().lower()
    return is_user_type(row.get("actor_type")) or kind == "system" or sid.startswith("S-1-")


def _folder_names(rows) -> List[str]:
    """The folders' own names the rows carry (a stored name, or the last
    part of a stored path), in order, once each."""
    out = []
    for r in rows:
        d = _details(r)
        for key in ("folder", "path"):
            v = str(d.get(key) or "").strip().strip('"').rstrip("\\/")
            if not v:
                continue
            name = re.split(r"[\\/]", v)[-1] if (key == "folder" or "\\" in v or "/" in v) else ""
            if name and not name.endswith(":") and name not in out:
                out.append(name)
            break
    return out


def _plain_words(rows, zone=None) -> str:
    """What a group of an activity with no folding words says (round UBA-R4,
    R4-10 a): the rows' own description, never the rule's name, its own
    hours said in the chosen zone (revision 5, ruling 7). A fold says its own
    span, never its first row's too (revision 6, ruling 5)."""
    first = rows[0]
    if str(first.get("rule_id") or "") not in ZONED_RULES:
        # its times in the chosen zone (round D152-UBA6A, #2)
        text = zoned_text(first, zone, _CLOCK.get()).strip().rstrip(".")
        return text or "the same activity was recorded"
    text = str(first.get("description") or "")
    span = _own_span(first) if not first.get("words_zoned") else None
    if span is not None:
        # the first row's own span dropped from its words, in any zone,
        # where it was found (never inside quoted words)
        at = span[3]
        text = text[:at - 1] + text[at + len(span[0]):] if at > 0 and text[at - 1] == " " \
            else _replace_span(text, span, "")
    elif first.get("words_zoned"):
        own = _zoned_span(first.get("ts_start"), first.get("ts_end") or first.get("ts_start"), zone)
        text = text.replace(" " + own, "", 1) if " " + own in text else text
    text = " ".join(text.split()).strip().rstrip(".")
    return text or "the same activity was recorded"


def srum_hours(row) -> int:
    """How many hourly SRUM records one stored line stands for: its hours
    list where alike hours were stored as one (revision 7, ruling 9)."""
    hours = _details(row).get("hours")
    return len(hours) if isinstance(hours, list) and hours else 1


HOURS_IN_A_ROW_S = 65 * 60     # hourly records this close follow one another


def _duration_words(value) -> str:
    """A number of seconds in words ('23 h 1 min'); any other text as it is
    (the same reading as extractors/artifacts.duration_words)."""
    s = str(value).strip() if value is not None else ""
    try:
        seconds = int(float(s))
    except ValueError:
        return s
    if seconds < 60:
        return "{} s".format(seconds)
    hours, minutes = seconds // 3600, (seconds % 3600) // 60
    if hours and minutes:
        return "{} h {} min".format(hours, minutes)
    return "{} h".format(hours) if hours else "{} min".format(minutes)


def _in_a_row(rows) -> bool:
    """Whether a fold's lines follow one another hour after hour (each
    starts within 65 minutes of the one before ends)."""
    spans = sorted((_epoch(r.get("ts_start")), _epoch(r.get("ts_end") or r.get("ts_start"))) for r in rows)
    for (_a0, b0), (a1, _b1) in zip(spans, spans[1:]):
        if a1 is None or b0 is None or a1 - b0 > HOURS_IN_A_ROW_S:
            return False
    return True


def _srum_fold_text(rows, who) -> str:
    """A fold of hourly SRUM foreground lines (revision 7, ruling 8 a): the
    program's window in N hours; active use or idle only where every line
    says so from the App Timeline; never her as subject off her lane. Hours
    that are not in a row are said so (revision 17, H)."""
    d = _details(rows[0])
    app = str(d.get("application") or rows[0].get("app_name") or "the program")
    who = who or str(rows[0].get("actor_name") or "")
    n = sum(srum_hours(r) for r in rows)
    hours = "{} {}hour{}".format(n, "" if _in_a_row(rows) else "separate ", "" if n == 1 else "s")
    texts = [str(r.get("description") or "") for r in rows]
    mine = all(lane_of(r) == "person" for r in rows)
    if mine and all("actively used" in t for t in texts):
        return "{} actively used '{}' in {}".format(who, app, hours).strip()
    if mine and all("left open in front, idle" in t for t in texts):
        return "{} had '{}' left open in front, idle, in {}".format(who, app, hours).strip()
    if mine and who:
        return "{} had a window of '{}' on the session in {}".format(who, app, hours)
    # never "a window was open" and no "window" at all (round UBA-R4,
    # revision 20, R2; the lead's ruling C); the slim edition decides no lane
    if edition.is_slim():
        return "'{}' ran in {}".format(app, hours)
    return "'{}' ran by itself in {}".format(app, hours)


def _group_text(rows, who, what, zone=None) -> str:
    n = sum(int(r.get("aggregate_count") or 1) if r.get("activity") in (
        "web_browsing", "site_visit", "file_opened", "file_access", "folder_browsing")
        else 1 for r in rows)
    activity = rows[0].get("activity")
    pattern = _GROUP_WORDS.get(activity)
    # the span from the earliest start to the latest end, in time order; the
    # next day named when it ends past midnight (round UBA-R4, revision 2, D)
    starts = [str(r.get("ts_start")) for r in rows if r.get("ts_start")]
    ends = [str(r.get("ts_end") or r.get("ts_start")) for r in rows if r.get("ts_end") or r.get("ts_start")]
    first, last = (min(starts) if starts else None), (max(ends) if ends else None)
    span = ""
    if _hhmm(first, zone) and _hhmm(last, zone):
        days = (_day(last, zone) > _day(first, zone))
        if days:
            span = " between {} and {} the next day".format(_hhmm(first, zone), _hhmm(last, zone)) \
                if _day_after(_day(first, zone)) == _day(last, zone) else \
                " between {} and {} on {}".format(_hhmm(first, zone), _hhmm(last, zone), _day(last, zone))
        else:
            span = (" at {}".format(_hhmm(first, zone)) if _hhmm(first, zone) == _hhmm(last, zone)
                    else " between {} and {}".format(_hhmm(first, zone), _hhmm(last, zone)))
    if str(rows[0].get("rule_id") or "") == "app_foreground_usage":
        # hourly SRUM records: in how many hours, never "N times" nor active
        # use from SRUM alone (round UBA-R4, revision 7, ruling 8 a)
        return _srum_fold_text(rows, who) + span
    if who and not _person_like(rows[0]):
        # a program named as the actor (MSEDGE) is never the subject
        who = ""
        pattern = _PROGRAM_WORDS.get(activity, pattern)
    if pattern is None:
        # the rows' own words with how many times, never the rule's name
        # (round UBA-R4, R4-10 a); the description already names its actor
        words = _plain_words(rows, zone)
        if who and is_user_type(rows[0].get("actor_type")) and _on_account(rows, who) \
                and words.startswith(who + " "):
            words = "On {}'s account: {}".format(who, words[len(who) + 1:])
        if str(rows[0].get("rule_id") or "") == "network_session":
            # network time in words, never a bare count of seconds (revision
            # 17, H)
            raw = str(_details(rows[0]).get("connected_time") or "").strip()
            if raw and words.endswith(raw):
                words = words[:len(words) - len(raw)] + _duration_words(raw)
        if words[-1:].isdigit() or str(rows[0].get("rule_id") or "") == "network_session":
            # a number never glued to the count (revision 17, H)
            return "{}; {} times{}".format(words, len(rows), span)
        return "{} {} times{}".format(words, len(rows), span)
    note = ""
    if not what or what == description.UNKNOWN_FOLDER:
        # no "one place" and no "an unknown folder" (round UBA-R4, R4-10 d):
        # the folders by the names the rows carry, else honestly no folder
        names = _folder_names(rows)
        if names:
            listed = ", ".join(names[:3]) + (" and {} more".format(len(names) - 3) if len(names) > 3 else "")
            if activity == "folder_browsing":
                pattern = "browsed {n} folders (" + listed.replace("{", "(").replace("}", ")") + ")"
            else:
                what = "the folders " + listed
        if not names or activity != "folder_browsing":
            if not names:
                pattern = _SUBJECT_SLOT.sub("", pattern)
                if str(activity or "").startswith("file_") or activity == "folder_browsing":
                    note = " (Windows kept no record of the folder)"
            what = what if what and what != description.UNKNOWN_FOLDER else "a program Windows did not name"
    body = pattern.format(n=n, what=what)
    if who and not body.startswith(("the computer", "Windows", "scheduled", "service")) \
            and not (pattern and pattern.startswith("{what}")):
        if _on_account(rows, who):
            # rows not on her lane that read "On <name>'s account" fold into a
            # line that says it so, never "<name> created..." (round UBA-R2,
            # revision 8, LOW-2)
            body = "On {}'s account: {}".format(who, body)
        else:
            body = "{} {}".format(who, body)
    else:
        body = body[0].upper() + body[1:]
    return body + span + note


def group_repeats(rows: Iterable[dict], min_count: int = REPEAT_MIN,
                  gap_seconds: int = REPEAT_GAP_SECONDS, rules=None, zone=None, clock=None) -> List[dict]:
    """group_repeats with the sentences' times on the view's chosen clock
    (`clock`, "24" or "12"; round UBA-R4, revision 17, H)."""
    token = _CLOCK.set(str(clock or "24"))
    try:
        return _group_repeats(rows, min_count, gap_seconds, rules, zone)
    finally:
        _CLOCK.reset(token)


def in_zone(rows: Iterable[dict], zone=None, clock=None) -> List[dict]:
    """Each row with its description's times said in the view's chosen
    zone and clock (zoned_words), for a list the story does not fold: the
    rows without a time, Replay the day, one event's evidence (round
    D152-UBA6A, #2). With no zone, the rows as stored."""
    rows = list(rows)
    if zone is None:
        return rows
    token = _CLOCK.set(str(clock or "24"))
    try:
        out = []
        for r in rows:
            if isinstance(r, dict) and "description" in r:
                r = dict(r, description=zoned_words(r, zone))
            out.append(r)
        return out
    finally:
        _CLOCK.reset(token)


def _group_repeats(rows: Iterable[dict], min_count: int = REPEAT_MIN,
                   gap_seconds: int = REPEAT_GAP_SECONDS, rules=None, zone=None) -> List[dict]:
    """The rows in their given order, with runs of alike activity folded.

    Alike = same day, same person, same rule, same subject (folder, program,
    site; subject_of, with `rules`, the case's rules, labelling
    a stored path), no two more than `gap_seconds` apart, so rows of two
    areas never fold into one line. A run of `min_count` or more
    becomes one line: {"kind": "group", "text", "event_ids", "rule_id",
    "activity", "severity" (the worst), "ts_start", "ts_end", "count", "person"}.
    Every other row passes through as {"kind": "event", "event_id", ...the row}.
    A timeless row is never folded. Nothing is dropped: the event ids of a group
    are every row it stands for. `zone` (a workday.Zone, the view's chosen
    one) sets the day a row falls on and the hours a line says (round
    UBA-R4, R4-9); with none, UTC. In a zone an AI agent's session lines are
    regrouped by that zone's day of each step (revision 6, ruling 2).
    """
    rows = list(rows)
    if zone is not None:
        rows = _zoned_sessions(rows, zone)
    buckets: Dict[tuple, List[List[int]]] = defaultdict(list)
    for i, r in enumerate(rows):
        if not r.get("ts_start"):
            continue
        key = (_day(r["ts_start"], zone), _person_key(r), r.get("rule_id"), subject_of(r, rules))
        runs = buckets[key]
        t = _epoch(r.get("ts_start"))
        if runs:
            last = rows[runs[-1][-1]]
            lt = _epoch(last.get("ts_end") or last.get("ts_start"))
            if t is not None and lt is not None and abs(t - lt) <= gap_seconds:
                runs[-1].append(i)
                continue
        runs.append([i])
    leader, member = {}, set()
    for runs in buckets.values():
        for run in runs:
            if len(run) >= min_count:
                ordered = sorted(run, key=lambda j: str(rows[j].get("ts_start")))
                leader[min(run)] = ordered
                member.update(run)
    out = []
    for i, r in enumerate(rows):
        if i in leader:
            g = [rows[j] for j in leader[i]]
            who, what = person_of(g[0]), subject_of(g[0], rules)
            out.append({
                "kind": "group", "text": _group_text(g, who, what, zone),
                "event_ids": [x.get("event_id") for x in g],
                "rule_id": g[0].get("rule_id"), "activity": g[0].get("activity"),
                "behavior_class": g[0].get("behavior_class"),
                "severity": _worst(g), "ts_start": g[0].get("ts_start"),
                "ts_end": g[-1].get("ts_end") or g[-1].get("ts_start"),
                "count": len(g), "person": who, "subject": what})
        elif i not in member:
            item = dict(r, kind="event")
            item.pop("words_zoned", None)
            if zone is not None and "description" in r:
                item["description"] = zoned_words(r, zone)
            out.append(item)
    return out


# The single-event lines whose stored words carry their own UTC hours: the
# input layer's (story_rules.input_activity), an AI agent's turn and session
# (extractors/ai_agents._span) (round UBA-R4, R4-9; revision 6, ruling 8)
ZONED_RULES = ("input_activity", "ai_agent_turn", "ai_agent_session")


_DATED_SPAN = re.compile(r"between (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) and (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})")
_HOURS_SPAN = re.compile(r"between (\d{2}:\d{2}) and (\d{2}:\d{2})( the next day| on (\d{4}-\d{2}-\d{2}))?")
_AT_TIME = re.compile(r"\bat (\d{2}:\d{2})\b")


def _shift_day(day: str, n: int) -> str:
    from datetime import datetime, timedelta
    try:
        return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d")
    except ValueError:
        return day


def _unquoted(text) -> str:
    """The words with every quoted span (a command, a file, a value) blanked
    out, each character kept in its place: the row's own span is looked for
    only outside them (round D152-UBA6A review, #3)."""
    return _QUOTED.sub(lambda m: "\x00" * len(m.group(0)), str(text or ""))


def _replace_span(text, span, new) -> str:
    """The words with the row's own span (_own_span: found outside quoted
    words, at span[3]) replaced by `new`."""
    at = span[3]
    return text[:at] + new + text[at + len(span[0]):]


def _own_span(row):
    """(the words of the row's own span as stored, its UTC start, its UTC
    end, where the words start), or None: "between A and B" with or without
    the next-day words, the dated form of a span across midnight ("between
    2026-11-20 23:50 and 2026-11-21 00:10"), or "at A" at the row's own
    minute. Read from the words themselves on the row's own UTC date, as the
    stored end of a line may be its start; never inside quoted words (a
    command the row quotes; round D152-UBA6A review, #3)."""
    text = _unquoted(row.get("description"))
    start = _zoned(row.get("ts_start"))
    if len(start) < 16:
        return None
    day, own = start[:10], start[11:16]
    m = _DATED_SPAN.search(text)
    if m:
        return (m.group(0), "{} {}:00".format(m.group(1), m.group(2)), "{} {}:00".format(m.group(3), m.group(4)),
                m.start())
    found = list(_HOURS_SPAN.finditer(text))
    if found:
        m = next((x for x in found if x.group(1) == own), found[0])
        a, b = m.group(1), m.group(2)
        first = "{} {}:00".format(day, a)
        if m.group(4):
            end_day = m.group(4)
        elif m.group(3) or b < a:
            end_day = _shift_day(day, 1)
        else:
            end_day = day
        return m.group(0), first, "{} {}:00".format(end_day, b), m.start()
    for m in _AT_TIME.finditer(text):
        if m.group(1) == own:
            at = "{} {}:00".format(day, own)
            return m.group(0), at, at, m.start()
    return None


def _zoned_span(start, end, zone) -> str:
    if _zoned(start, zone)[:16] == _zoned(end, zone)[:16]:
        return "at {}".format(_hhmm(start, zone))
    return span_words(start, end, zone)


def zoned_words(row, zone=None) -> str:
    """A stored description whose words carry the row's own UTC hours (the
    input layer's "between 09:00 and 10:02", an AI agent's turn and session),
    read in the view's chosen zone (round UBA-R4, R4-9; revision 6, ruling
    8); any other row's words as stored."""
    text = str(row.get("description") or "")
    if zone is not None and str(row.get("rule_id") or "") not in ZONED_RULES and not row.get("words_zoned") \
            and "description" in row:
        # any other row's own times and the times its extractor named, in
        # the zone (round D152-UBA6A, #2)
        return zoned_text(row, zone, _CLOCK.get())
    if zone is None or str(row.get("rule_id") or "") not in ZONED_RULES or row.get("words_zoned"):
        return row.get("description")
    # the stored words, with or without their next-day words (revision 5,
    # ruling 7), said again in the zone
    span = _own_span(row)
    if span is None:
        return row.get("description")
    _old, start, end, _at = span
    return _replace_span(text, span, _zoned_span(start, end, zone))


def _short_words(text, n=80) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n - 3].rstrip() + "..."


def _session_line(row, first, last, counts, n_sub, zone, whole=None) -> str:
    """A session line's words for one day of the chosen zone, as
    extractors/ai_agents._session_text writes them in UTC."""
    d = _details(row)
    who = str(row.get("actor_name") or d.get("user") or "") or "A user"
    folder = str(d.get("project") or "").rstrip("\\/") or "an unknown folder"
    text = "{} worked with {} in {} {}".format(who, d.get("agent") or row.get("app_name") or "an AI agent", folder,
                                               _zoned_span(first, last, zone))
    if d.get("title"):
        text += " ('{}')".format(_short_words(d.get("title")))
    prompts, commands, changes = counts

    def plural(n, word):
        return "{} {}{}".format(n, word, "" if n == 1 else "s")
    parts = []
    if prompts:
        parts.append("made {}".format(plural(prompts, "request")))
    if commands:
        parts.append("ran {}".format(plural(commands, "command")))
    if changes:
        parts.append("changed files {}".format(plural(changes, "time")))
    if n_sub:
        parts.append("started {}".format(plural(n_sub, "sub-agent")))
    if parts:
        text += ": " + ", ".join(parts)
    if whole:
        text += " (one day of a session from {} to {})".format(_day(whole[0], zone), _day(whole[1], zone))
    return text


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _session_key(row, d) -> tuple:
    """Which session a session line belongs to: its session_id, else the
    session record's own id (its ai_agent_sessions evidence row), else its
    agent with its session file or project and first step (revision 9,
    ruling 5)."""
    agent, user = d.get("agent") or row.get("app_name"), d.get("user")
    if d.get("session_id"):
        return (agent, user, "id", d.get("session_id"))
    refs = row.get("evidence")
    if not isinstance(refs, list):
        try:
            refs = json.loads(row.get("evidence_json") or "[]")
        except (TypeError, ValueError):
            refs = []
    for ref in refs if isinstance(refs, list) else []:
        if not isinstance(ref, dict):
            ref = getattr(ref, "__dict__", {}) or {}
        if str(ref.get("table") or "") == "ai_agent_sessions" and ref.get("rowids"):
            return (agent, user, "row", str(list(ref.get("rowids"))[0]))
    return (agent, user, "file", d.get("session_file") or d.get("project") or "", d.get("session_first") or "")


def _zoned_sessions(rows, zone):
    """An AI agent's session lines regrouped by the chosen zone's day of each
    step (round UBA-R4, revision 6, ruling 2): one line per local day with
    steps, its counts and span recomputed from the per-15-minute counts the
    extractor keeps (details.quarters). An older session line with no
    session_id or no quarters (revision 9, ruling 5) is keyed by the session
    record's own id (its evidence row) and its lines are joined per local day
    by their own counts and spans."""
    sessions = OrderedDict()
    for i, r in enumerate(rows):
        if str(r.get("rule_id") or "") != "ai_agent_session":
            continue
        d = _details(r)
        sessions.setdefault(_session_key(r, d), []).append(i)
    if not sessions:
        return rows
    replace, drop = {}, set()
    for idx in sessions.values():
        own = {i: _details(rows[i]).get("quarters") or {} for i in idx}
        whole = all(isinstance(q, dict) and q for q in own.values())
        days = OrderedDict()
        if whole:
            quarters = {}
            for q in own.values():
                quarters.update(q)
            for key in sorted(quarters):
                try:
                    p, c, ch, f, l = quarters[key]
                except (TypeError, ValueError):
                    continue
                day = _day(f, zone)
                cur = days.setdefault(day, [0, 0, 0, f, l])
                cur[0], cur[1], cur[2] = cur[0] + int(p or 0), cur[1] + int(c or 0), cur[2] + int(ch or 0)
                cur[3], cur[4] = min(cur[3], f), max(cur[4], l)
        else:
            if len(idx) < 2:
                continue                  # one old line: said as stored, in the zone
            for i in sorted(idx, key=lambda j: str(rows[j].get("ts_start") or "")):
                r, d = rows[i], _details(rows[i])
                f = str(r.get("ts_start") or "")
                l = str(r.get("ts_end") or r.get("ts_start") or "")
                if not f:
                    continue
                counts = (_int(d.get("day_prompts", d.get("prompts"))),
                          _int(d.get("day_commands", d.get("commands"))),
                          _int(d.get("day_file_changes", d.get("file_changes"))))
                day = _day(f, zone)
                cur = days.setdefault(day, [0, 0, 0, f, l])
                cur[0], cur[1], cur[2] = cur[0] + counts[0], cur[1] + counts[1], cur[2] + counts[2]
                cur[3], cur[4] = min(cur[3], f), max(cur[4], l)
                own[i] = {"_": [0, 0, 0, f, l]}
        # the view's window, when the page carries it: a zone day of the
        # session outside it is another day's line (revision 17, G)
        window = next((rows[i].get("view_window") for i in idx if rows[i].get("view_window")), None)
        if window:
            lo, hi = str(window[0] or ""), str(window[1] or "")
            for day in list(days):
                f, l = str(days[day][3]), str(days[day][4])
                if (lo and l < lo) or (hi and f > hi):
                    del days[day]
            if not days:
                drop.update(idx)
                continue
        if not days:
            continue
        base = rows[idx[0]]
        d0 = _details(base)
        s_first = d0.get("session_first") or base.get("ts_start")
        s_last = d0.get("session_last") or base.get("ts_end") or base.get("ts_start")
        multi = len(days) > 1 or (s_first and s_last and _day(s_first, zone) != _day(s_last, zone))
        n_sub = 0 if multi else int(d0.get("sub_agents") or 0)
        ids = [rows[i].get("event_id") for i in idx]
        new, used = [], set()
        for day, (p, c, ch, f, l) in days.items():
            owner = next((rows[i] for i in idx if any(isinstance(v, (list, tuple)) and len(v) > 3 and v[3] == f
                                                      for v in own[i].values())), base)
            eid = owner.get("event_id")
            if eid in used:
                eid = "{}@{}".format(eid, day)
            used.add(eid)
            text = _session_line(owner, f, l, (p, c, ch), n_sub, zone, (s_first, s_last) if multi else None)
            # the chips read the counts the sentence gives: the zone day's
            # (round UBA-R4, revision 11, R11-4)
            details = dict(_details(owner), day=day, day_prompts=p, day_commands=c, day_file_changes=ch,
                           day_sub_agents=n_sub)
            line = dict(owner, event_id=eid, ts_start=f, ts_end=l, description=text, words_zoned=True,
                        session_event_ids=ids, details=details)
            if "details_json" in line:
                line["details_json"] = json.dumps(details)
            new.append(line)
        replace[idx[0]] = new
        drop.update(idx[1:])
    out = []
    for i, r in enumerate(rows):
        if i in drop:
            continue
        out.extend(replace[i]) if i in replace else out.append(r)
    return out


def _next_day_words(start, end, zone=None) -> str:
    """' the next day' (or ' on <day>') when a span ends on a later day than
    it starts, in `zone`; '' otherwise."""
    a, b = _day(start, zone), _day(end, zone)
    if not a or not b or b <= a:
        return ""
    return " the next day" if _day_after(a) == b else " on {}".format(b)


def span_words(start, end, zone=None) -> str:
    """'between HH:MM and HH:MM', naming the next day when the span ends past
    midnight, in the chosen zone (round UBA-R4, revision 5, ruling 7)."""
    return "between {} and {}{}".format(_hhmm(start, zone), _hhmm(end, zone), _next_day_words(start, end, zone))


def _own_second_logoff(out, ins) -> bool:
    """A logoff in the very second of the same account's sign-in, of its own
    LogonId where both record one: Windows logging the sign-in's linked
    tokens off, never the end of the day (round UBA-R4, R4-7)."""
    at = str(out.get("ts_start") or "")[:19]
    lid = str(_details(out).get("logon_id") or "").strip().lower()
    for r in ins:
        if str(r.get("ts_start") or "")[:19] != at:
            continue
        own = str(_details(r).get("logon_id") or "").strip().lower()
        if not lid or not own or lid == own:
            return True
    return False


def _active_share(p) -> Optional[bool]:
    """Whether one program's stretch in front was active use: keyboard +
    mouse in its own window at least ACTIVE_SHARE of its focus time (round
    UBA-R4, R4-11); None where no input was recorded at all."""
    if p.get("keyboard_s") is None and p.get("mouse_s") is None and p.get("input_s") is None:
        return None
    try:
        w = {"focus": float(p.get("focus_s") or 0), "keyboard": float(p.get("keyboard_s") or 0),
             "mouse": float(p.get("mouse_s") or 0), "input": float(p.get("input_s") or 0)}
    except (TypeError, ValueError):
        return None
    # the one test of active use, input-total fallback included (round
    # UBA-R4, revision 5, ruling 12)
    from uba.engine.input_windows import active
    return active(w)


# Active use: keyboard + mouse at least this share of the time in front (the
# lead's Q1 ruling, round UBA-R4); the full edition's ACTIVE_SHARE is the same number
ACTIVE_SHARE = 0.10


def _held_reader():
    """Held for review's one reading (the full edition's reading of a row it sets apart), or
    never in the slim edition, which holds nothing."""
    computer_own = edition.private_module("computer_own")
    if computer_own is None:
        return lambda _row: False
    return computer_own.held_for_review


# At most this many sign-in moments are named in a day card's line; the ones
# between the first and the last few are counted instead
SIGN_IN_PARTS_MAX = 8


def _sign_in_parts(name: str, ins: list, outs: list, sessions, power: list, day: str, zone):
    """The sign-in words of one person's day card line, in time order (round
    D152-UBAFACTS, #4): sign-ins, sign-outs, and the machine's restarts,
    shutdowns and crashes between them. From the engine's `sessions` (the
    Sign-ins view's own, re-authentications already inside their sitting)
    when they name the person, else from the day's sign-in rows. Returns
    (parts, event_ids)."""
    moments = []        # (ts, kind, remote, event_id)
    own = [s for s in sessions or [] if str(s.get("username") or "").lower() == name.lower()]
    if own:
        for s in own:
            st = str(s.get("start_ts") or "")
            if st and _day(st, zone) == day:
                moments.append((st, "in", str(s.get("logon_type")) == "10", None))
            for p in s.get("pauses") or []:
                if p.get("kind") == "signed_out" and p.get("start") and _day(p["start"], zone) == day:
                    moments.append((str(p["start"]), "out", False, None))
                if p.get("kind") == "signed_out" and p.get("end") and _day(p["end"], zone) == day:
                    moments.append((str(p["end"]), "in", False, None))
            en = str(s.get("end_ts") or "")
            if en and s.get("end_basis") != "same-second" and _day(en, zone) == day:
                moments.append((en, "out", False, None))
        by_ts = {(str(r.get("ts_start")), "in"): r.get("event_id") for r in ins}
        by_ts.update({(str(r.get("ts_start")), "out"): r.get("event_id") for r in outs})
        moments = [(t, k, rem, by_ts.get((t, k))) for t, k, rem, _ in moments]
    else:
        signins = [r for r in ins if r.get("rule_id") != "workstation_unlock"] or ins
        for r in signins:
            moments.append((str(r.get("ts_start")), "in", str(_details(r).get("logon_type")) == "10",
                            r.get("event_id")))
        for r in outs:
            moments.append((str(r.get("ts_start")), "out", False, r.get("event_id")))
    if not moments:
        return [], []
    from datetime import timedelta
    outs_at = sorted(m[0] for m in moments if m[1] == "out")
    for e in power:
        at = e["at"].strftime("%Y-%m-%d %H:%M:%S")
        key = at
        if e["kind"] in ("shutdown", "restart"):
            # Windows writes the sign-out as the shutdown it began goes on:
            # a sign-out within a minute after the stop is told before it
            soon = (e["at"] + timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")
            key = max([at] + [t for t in outs_at if at <= t <= soon])
        moments.append((key, e["kind"], False, next((i for i in e.get("event_ids") or [] if i), None), at))
    moments = [m if len(m) == 5 else m + (m[0],) for m in moments]
    order = {"out": 0, "shutdown": 1, "restart": 1, "crash": 1, "start": 1, "in": 2}
    moments.sort(key=lambda m: (m[0], order.get(m[1], 3)))
    # power episodes before the person's first moment or after the last say
    # nothing about the person's day
    person = [i for i, m in enumerate(moments) if m[1] in ("in", "out")]
    moments = moments[person[0]:person[-1] + 1]
    # a start-up is said only when the machine stopped before it (a restart
    # says its own start)
    moments = [m for i, m in enumerate(moments)
               if m[1] != "start" or any(p[1] in ("shutdown", "out") for p in moments[:i])]

    words = []
    seen_in = seen_out = False
    n_in = sum(1 for m in moments if m[1] == "in")
    last_out = max((i for i, m in enumerate(moments) if m[1] == "out"), default=-1)
    last_in = max((i for i, m in enumerate(moments) if m[1] == "in"), default=-1)
    for i, (_key, kind, remote, _id, ts) in enumerate(moments):
        at = _hhmm(ts, zone)
        if kind == "in":
            if not seen_in and not seen_out:
                w = "first signed in at {}".format(at)
            elif not seen_in:
                w = "signed in at {}".format(at)
            else:
                w = "signed in again at {}".format(at)
            if remote:
                w += " (over Remote Desktop)"
            if i == last_in and last_in > last_out and (seen_out or n_in > 1):
                w += ", with no sign-out after it"
            seen_in = True
        elif kind == "out":
            w = ("last signed out at {}" if i == last_out and last_out > last_in and seen_in
                 else "signed out at {}").format(at)
            seen_out = True
        else:
            from uba.engine.workday import POWER_WORDS
            w = POWER_WORDS[kind].format(at)
        words.append(w)
    if len(words) > SIGN_IN_PARTS_MAX:
        head, tail = words[:2], words[-(SIGN_IN_PARTS_MAX - 3):]
        between = len(words) - len(head) - len(tail)
        words = head + ["{} more sign-in{} and sign-out{} between".format(
            between, "" if between == 1 else "s", "" if between == 1 else "s")] + tail
    ids = [m[3] for m in moments if m[3]]
    return words, (ids[:1] + ids[-1:] if len(ids) > 1 else ids) + \
        [m[3] for m in moments if m[3] and m[1] not in ("in", "out")][:20]


def day_summary(rows: Iterable[dict], day: str, person: Optional[str] = None,
                max_highlights: int = 5, zone=None, front_layer=None, sessions=None) -> dict:
    """The opening card of one day, built only from that day's rows.

    Returns {"day", "lines": [{"text", "event_ids"}], "people": [...],
    "counts": {"person", "on_account", "computer", "needs_review"}}. Who by
    lane (round 7): `person` the person's lane, `on_account` the rows on a
    person's account that are not decided, `computer` Windows' own lane; a
    person's line says "<name>: ..." only when every row of theirs is on the
    person's lane, else "On <name>'s account: ...". `person` (an actor_sid or
    name) limits the card to that person's rows. `zone` (a workday.Zone, the
    view's chosen one) sets which rows are the day's and the hours the lines
    say (round UBA-R4, R4-9); with none, UTC. `front_layer` (the programs of
    drivers.input_layer for the same day and zone) gives the "In front" line
    Time in front's own minutes; with none, the stored input rows tell it.
    """
    rows = [r for r in rows if _day(r.get("ts_start"), zone) == day]
    if person:
        rows = [r for r in rows if person in (r.get("actor_sid"), r.get("actor_name"))]
    lines = []
    people = OrderedDict()
    lanes = dict((id(r), lane_of(r)) for r in rows)
    slim = edition.is_slim()
    for r in rows:
        # A person: the actor resolved to a user (actor_type 'User', or an
        # account SID). Application events name their program as the actor
        # ('TIMEOUT', 'WC'), which is not a person. The account's rows on the
        # person's lane or not decided; the computer's and the apps' are
        # proven someone else's and are never the person's.
        sid = str(r.get("actor_sid") or "")
        is_user = (is_user_type(r.get("actor_type"))
                   or sid.startswith("S-1-5-21-") or sid.startswith("S-1-12-1-"))
        # the slim edition decides no lane: every row of a user's account
        if (slim or lanes[id(r)] in ("person", "undecided")) and person_of(r) and is_user:
            people.setdefault(person_of(r), []).append(r)
    computer = [r for r in rows if lanes[id(r)] == "computer"]
    own_count = sum(1 for own in people.values() for r in own if lanes[id(r)] == "person")
    on_account = sum(1 for own in people.values() for r in own if lanes[id(r)] == "undecided")
    review = [r for r in rows if SEVERITY_ORDER.get(str(r.get("severity")), 0) >= 1
              and not _not_storage_usb(r)]

    # the machine's restarts, shutdowns and crashes inside the day (round
    # D152-UBAFACTS, #4)
    from uba.engine import workday as _workday
    power = _workday.power_episodes(_workday.power_marks(rows))
    for name, own in people.items():
        ins = sorted((r for r in own if r.get("rule_id") in LOGON_RULES),
                     key=lambda r: str(r.get("ts_start")))
        outs = sorted((r for r in own if r.get("rule_id") in LOGOFF_RULES),
                      key=lambda r: str(r.get("ts_start")))
        # a logoff in a sign-in's own second is its linked token's, never
        # the day's last sign-out (round UBA-R4, R4-7)
        outs = [r for r in outs if not _own_second_logoff(r, ins)]
        parts, ids = _sign_in_parts(name, ins, outs, sessions, power, day, zone)
        n = len(own)
        # the person's own words only when every row is on the person's lane
        mine = slim or all(lanes[id(r)] == "person" for r in own)
        text = ("{}: {} activit{}" if mine else "On {}'s account: {} activit{}").format(
            name, n, "y" if n == 1 else "ies")
        if parts:
            text += "; " + ", ".join(parts)
        lines.append({"text": text, "event_ids": ids})

    firsts = []
    for rule in FIRSTS:
        for r in rows:
            if r.get("rule_id") == rule:
                # A USB device that is no storage drive - the built-in camera,
                # fingerprint reader, Bluetooth radio or a hub, recorded at
                # every start-up - is not something plugged in (round WD).
                if _not_storage_usb(r):
                    continue
                firsts.append(r)
    seen = set()
    for r in firsts:
        if r.get("event_id") in seen:
            continue
        seen.add(r.get("event_id"))
        # its times in the chosen zone (round D152-UBA6A, #2)
        lines.append({"text": str(zoned_words(r, zone) or ""), "event_ids": [r.get("event_id")]})
        if len(seen) >= max_highlights:
            break

    left = max_highlights - len(seen)
    if left > 0:
        worst = sorted((r for r in review if r.get("event_id") not in seen),
                       key=lambda r: (-SEVERITY_ORDER.get(str(r.get("severity")), 0),
                                      str(r.get("ts_start"))))
        # One line per rule: four Defender exclusions set in the same minute are
        # one thing to look at, said once with how many more there are.
        by_rule = OrderedDict()
        for r in worst:
            by_rule.setdefault(r.get("rule_id"), []).append(r)
        for rule_rows in list(by_rule.values())[:left]:
            text = str(zoned_words(rule_rows[0], zone) or "")
            if len(rule_rows) > 1:
                text += " (and {} more like it)".format(len(rule_rows) - 1)
            lines.append({"text": text, "event_ids": [r.get("event_id") for r in rule_rows][:200]})

    # What was in front: the programs that had the focus that day, from the
    # input activity (SRUM's foreground records), longest first.
    front = defaultdict(float)
    # each program's time in front split into active use and left open in
    # front, idle (round UBA-R4, R4-11): active when keyboard + mouse in its
    # own window reach ACTIVE_SHARE of its focus time
    active, idle = defaultdict(float), defaultdict(float)
    front_ids = []
    # The Windows helpers and the sign-in or lock screen are not work
    # (uba/config/work_kinds.json, round WD).
    from uba.engine.workday import kind_index
    from uba.engine.workday_input import current_overrides
    # with the administrator's overrides, as the Workday (round D152-UBATIME2)
    kinds = kind_index(current_overrides())
    for r in rows:
        if r.get("rule_id") != "input_activity":
            continue
        front_ids.append(r.get("event_id"))
        for p in (_details(r).get("programs") or []):
            if not isinstance(p, dict) or kinds.classify(p.get("app"))["role"] != "work":
                continue
            app = str(p.get("app") or "")
            try:
                focus = float(p.get("focus_s") or 0)
            except (TypeError, ValueError):
                continue
            front[app] += focus
            share = _active_share(p)
            if share is True:
                active[app] += focus
            elif share is False:
                idle[app] += focus
    # Time in front's own figures when the caller has them (front_layer, the
    # programs of drivers.input_layer for this day and zone): each write's
    # instances capped at its span, a record across midnight counted for its
    # share of the day, and a call counted as use, so the card and Time in
    # front never disagree for one program and day (round D152-UBATIME)
    call, rank = defaultdict(float), front
    if front_layer is not None:
        front, active, idle, rank = (defaultdict(float), defaultdict(float),
                                     defaultdict(float), defaultdict(float))
        for p in front_layer:
            app = str(p.get("label") or p.get("app") or "")
            if not app or kinds.classify(app)["role"] != "work":
                continue
            front[app] += float(p.get("focus_s") or 0)
            active[app] += float(p.get("active_s") or 0)
            idle[app] += float(p.get("idle_s") or 0)
            call[app] += float(p.get("call_s") or 0)
            rank[app] += float(p.get("used_s") or p.get("focus_s") or 0)
    top = [(a, s) for a, s in sorted(rank.items(), key=lambda kv: -kv[1]) if a and s >= 60][:5]
    if top:
        def _words(a, s):
            # zero parts are left out (round UBA-R4, revision 7, ruling 8 d)
            on, off = int(round(active.get(a, 0.0) / 60)), int(round(idle.get(a, 0.0) / 60))
            mic = int(round(call.get(a, 0.0) / 60))
            if not on and not off and not mic:
                return "{} {} min".format(a, int(round(s / 60)))
            parts = []
            if on:
                parts.append("{} min active".format(on))
            if off:
                parts.append("{} min left open in front, idle".format(off))
            if mic:
                # a call is use, in front or not (round D152-UBATIME)
                parts.append("in a call {} min".format(mic))
            return "{} {}".format(a, ", ".join(parts))
        # a program in a call whose window was never in front has a clause
        # of its own, never under "In front" (round D152-UBATIME)
        behind = [(a, s) for a, s in top if int(round(front.get(a, 0.0) / 60)) == 0
                  and int(round(call.get(a, 0.0) / 60)) > 0]
        shown = [(a, s) for a, s in top if (a, s) not in behind]
        if shown:
            lines.append({"text": "In front (the window being used): " + "; ".join(
                _words(a, s) for a, s in shown), "event_ids": front_ids[:200]})
        if behind:
            lines.append({"text": "In a call, its window not in front: " + "; ".join(
                "{} {} min".format(a, int(round(call[a] / 60))) for a, _s in behind),
                "event_ids": front_ids[:200]})
    # Who drove it, by lane (round 7): the attribution's word decides no lane, so a
    # row it called a program is Windows', an application's or not decided
    # Held for review is its own count, split out of not decided as the
    # store's lane reads it (round UBA-R4, revision 21, item 12)
    # every row of the day by its lane, held split out, as the store's by_lane
    # and the Workday count them (revision 22, item 4): never only the rows
    # the full edition's attribution gave an operator. The slim edition decides no lane: no line
    ops = defaultdict(list)
    held_for_review = _held_reader()
    for r in rows if not slim else ():
        lane = lanes[id(r)]
        if lane == "undecided" and held_for_review(r):
            lane = "held"
        ops[lane].append(r.get("event_id"))
    if ops:
        words = (("person", "by the person"), ("ai", "by an AI agent"),
                 ("apps", "by applications by themselves"), ("computer", "by Windows itself"),
                 ("held", "held for review"), ("undecided", "not decided"))
        parts = ["{} {}".format(len(ops[k]), w) for k, w in words if ops.get(k)]
        lines.append({"text": "Who drove it: " + ", ".join(parts),
                      "event_ids": [i for k, _w in words for i in ops.get(k, [])][:200]})
    if computer:
        lines.append({"text": "The computer itself recorded {} activit{} (updates, services, "
                              "devices and the like)".format(
                                  len(computer), "y" if len(computer) == 1 else "ies"),
                      "event_ids": [r.get("event_id") for r in computer][:200]})
    return {"day": day, "lines": lines, "people": list(people.keys()),
            # the one count of rows that need review, the Workday's and the
            # Needs review tile's (round D152-UBAFACTS, #15)
            "counts": {"person": own_count, "on_account": on_account, "computer": len(computer),
                       "needs_review": _workday.needs_review_count(rows)}}
