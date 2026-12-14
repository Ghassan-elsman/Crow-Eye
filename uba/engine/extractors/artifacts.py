"""
Artifact-primary extractors: behaviors proven by on-disk artifacts
(registry, prefetch, LNK/jump lists, SRUM, amcache...), optionally
corroborated by Security 4688 within the rule's time delta.

Data-quality rules encoded here (verified against a real case):
- UserAssist rows may have an EMPTY last_execution -> kept as timeless
  "run-count evidence" (never dropped, never given a fake time).
- BAM contains pseudo-rows ('Version', 'SequenceNumber') -> filtered by
  requiring a path-shaped process value.
- ShimCache proves PRESENCE, not execution -> its own confidence tier and
  "was present" wording.
- SRUM SIDs may carry a 'PySID:' prefix -> normalized before attribution.
- InstalledSoftware install_date is often 'YYYYMMDD' -> parsed explicitly
  (generic numeric parsing would misread it as an epoch).
"""

import json
import logging
import re
from collections import defaultdict
from datetime import datetime
from typing import List, Optional

from uba.edition import private_module
from uba.engine import description, path_geometry
from uba.engine.browser_programs import browser_program
from uba.engine.workday import text_time
from uba.engine.attribution import Actor
from uba.engine.models import (BehaviorEvent, EvidenceRef, CONF_ARTIFACT_ONLY,
                               CONF_CORROBORATED, CONF_LOG_ONLY, CONF_PRESENCE,
                               SEV_NOTABLE, SEV_SUSPICIOUS)
from uba.utils import sid_utils
from uba.utils.timeparse import epoch_seconds, normalize_ts

# a case's paths read by the one reading (path_geometry.reader)
_paths = path_geometry.reader()

logger = logging.getLogger(__name__)


def _is_dual_use(exe) -> bool:
    """Whether a program is one of Crow-Eye Sentinel's dual-use binaries;
    never in the slim edition (uba/edition.py), which ships no such list."""
    computer_own = private_module("computer_own")
    if computer_own is None:
        return False
    return computer_own.is_dual_use(exe)

_YYYYMMDD_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")

# Forensic caveats — the evidentiary limit of an artifact that can be created
# by an application as well as by the person. Shown to the reviewer so intent
# is never overclaimed.
CAVEAT_SHELLBAGS = (
    "ShellBags are created both when a person browses folders in File Explorer "
    "AND when an application opens a file/save dialog — this confirms the folder "
    "was accessed in this user's session, not necessarily deliberate browsing.")
# Windows files an Explorer window's view settings under Bags\\<n>\\Shell and a
# common file dialog's under ComDlg, and the parser records which in
# `bag_views`. Where it is present the blanket caveat above can be replaced by
# what actually happened; where it is absent - an older case, or a key with no
# NodeSlot - the blanket caveat is still the honest answer.
CAVEAT_SHELLBAGS_DIALOG = (
    "This folder's view was written by a file dialog hosted inside another "
    "application, not by an Explorer window — it shows the folder was reached "
    "in this user's session, and not that anyone browsed to it.")
CAVEAT_SHELLBAGS_EXPLORER = (
    "This folder's view was written by an Explorer window. That is consistent "
    "with a person browsing and is not proof of one: any application running "
    "as this user can open an Explorer view.")
CAVEAT_FILE_OPEN = (
    "Shortcuts, jump lists and recent-file lists are also written by "
    "applications opening files on the user's behalf — this shows the file was "
    "accessed in this user's session, not necessarily opened by hand.")
CAVEAT_SHARED_SHORTCUT = (
    "This shortcut sits outside every user profile (for example the Start Menu "
    "all users share), so it belongs to no one person. Installers create such "
    "shortcuts; its times say when the shortcut or its target was last touched, "
    "not that anyone opened the file.")
CAVEAT_PRESENCE = (
    "Presence evidence only: this shows the program existed on the computer. "
    "It does not prove the program was run, or by whom.")


def _norm_date(value) -> Optional[str]:
    """normalize_ts plus explicit YYYYMMDD handling (install dates)."""
    if value is None:
        return None
    text = str(value).strip()
    match = _YYYYMMDD_RE.match(text)
    if match:
        try:
            return datetime(int(match.group(1)), int(match.group(2)),
                            int(match.group(3))).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return normalize_ts(value)


def _mk(rule, ctx, ts, actor, text, evidence, confidence=CONF_ARTIFACT_ONLY,
        severity=None, details=None, count=1, ts_end=None, caveat="", app_name=""):
    actor_type, actor_name, actor_basis = actor
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"],
        activity=rule["activity"], ts_start=ts, ts_end=ts_end or ts,
        actor_type=actor_type, actor_name=actor_name, actor_basis=actor_basis,
        actor_sid=getattr(actor, "sid", ""),
        description=text, severity=severity or rule["severity"],
        confidence=confidence, caveat=caveat, app_name=app_name,
        session_context=ctx.session_context(ts, getattr(actor, "sid", "")) if ts else "",
        aggregate_count=count, details=details or {}, evidence=evidence)


def _rows(ctx, logical_db, sql, params=()):
    conn = ctx.pool.get(logical_db)
    if conn is None:
        return []
    try:
        return conn.execute(sql, params).fetchall()
    except Exception as e:
        # the database's role and the error's type only: its text can quote
        # a person's path (round UBA-R3, revision 9, L3)
        from uba.utils.db_access import role_of
        logger.warning("UBA: query failed on the %s database (%s)", role_of(logical_db), type(e).__name__)
        return []


def _value_column(ctx, table, default="row_data"):
    """Whichever spelling this case uses for a registry value's data.

    Current parsers write `row_data`; cases from older builds carry `data`.
    Asking for the wrong one is not an error an analyst ever sees - the query
    throws inside `_rows`, which logs a single line and returns [], so the
    whole behaviour disappears from the report with the run still green.
    """
    for name in (default, "data", "value"):
        if ctx.pool.has_column("registry", table, name):
            return name
    return default


def _owner_column(ctx, db, table, column):
    """`column` when this case's table has it, else NULL - for the per-row
    owner of a per-user artifact (a registry row's `user_name`, a shortcut's
    `Source_Path`). Older cases lack the column; asking for it anyway would
    throw inside `_rows` and empty the whole behaviour."""
    return column if ctx.pool.has_column(db, table, column) else "NULL"


def _hive_actor(ctx, label, owner=None, source_path=None):
    """The person a per-user artifact row belongs to.

    `owner` is the row's user_name (the hive it was read from); `source_path`
    is where a shortcut or jump-list file lives (...\\Users\\<profile>\\...).
    Either names the profile - and its SID - without guessing. Neither given:
    the only-profile rule in ActorResolver.from_user_hive.

    A file whose path is known but lies in no profile (ProgramData's Start
    Menu, Users\\Public) belongs to the machine, not to a person: it stays
    unattributed even on a one-profile machine.
    """
    if not owner and source_path:
        owner = ctx.resolver.profile_folder_in(source_path)
        if not owner:
            return Actor()
    return ctx.resolver.from_user_hive(label, owner=owner or None)


# A registry key's write time is an upper bound on every value under it: writing
# any value updates the whole key, so all it establishes is "not after T". The
# parser records which kind of time it found in `time_basis`.
BASIS_EXACT = "value (txn log)"
CAVEAT_KEY_TIME = (
    "This time is the registry KEY's last-write time, which is an upper bound "
    "on every value under it - another value in the same key may be what "
    "changed then. Read it as 'at or before', not as when this happened."
)


def _time_phrase(ts, basis):
    """How to say a registry-sourced time, given what it is.

    Returns ("", "") when there is no time at all, so a caller can fall back to
    a timeless event rather than writing a sentence about nothing.
    """
    if not ts:
        return "", ""
    if str(basis or "").strip() == BASIS_EXACT:
        return "at {}".format(ts), ""
    return "at or before {}".format(ts), CAVEAT_KEY_TIME


CAVEAT_MRU_KEY_TIME = (
    "An MRU list stores no time per entry. This is the containing key's own "
    "last-write time, so it dates the most recent entry in that list and not "
    "necessarily this one."
)


def _case_rules(ctx):
    """The case's rules the engine resolved once for this run
    (ctx.case_rules, BehaviorEngine._case_rules), or None: folder_label says
    "the Windows system area" only for the case's own Windows folder (round
    UBA-R2, revision 7, LOW-C)."""
    return getattr(ctx, "case_rules", None)


def _evidence_env(ctx):
    """%VARIABLE% -> value, read from the case's own system_environment table.

    Grounded in the evidence, never in the machine the analyst is sitting at:
    the parser already decoded `windir` to `C:\\Windows` for THIS case, and on
    an image that is somebody else's computer. A case without the table gets an
    empty map and nothing is expanded, which is the right answer rather than a
    plausible wrong one.
    """
    cached = getattr(ctx, "_uba_env_cache", None)
    if cached is not None:
        return cached
    env = {}
    if ctx.pool.has_column("registry", "system_environment", "value"):
        # an older table has no value_decoded: its raw value is read, as
        # every copy reads it (the full edition's environment_of, round UBA-R3,
        # revision 8, O1)
        decoded = "value_decoded" if ctx.pool.has_column("registry", "system_environment",
                                                         "value_decoded") else "NULL"
        rows = _rows(ctx, "registry",
                     "SELECT name, value, %s FROM system_environment" % decoded)
        env = _paths.environment_of(
            [{"name": r[0], "value": r[1], "value_decoded": r[2]} for r in rows])
    if "windir" in env:
        env.setdefault("systemroot", env["windir"])
    # %windir% and %SystemRoot% name Windows' folder on the case's RESOLVED
    # system drive (the run's own rules): where the volume map determined
    # another drive than the recorded value's, the drive is the map's
    # (revision 8, O2)
    resolved = _paths._drive_path(getattr(ctx, "system_drive", None))
    if resolved:
        for key in ("windir", "systemroot"):
            drive = _paths._drive_path(env.get(key))
            if drive and drive != resolved:
                text = str(env[key]).strip().strip('"')
                at = text.upper().find(drive)
                env[key] = resolved + text[at + 2:] if at >= 0 else env[key]
    try:
        ctx._uba_env_cache = env
    except Exception:
        pass
    return env


def _expanded(ctx, text):
    """A command with its %VARIABLES% resolved from the evidence, or as stored.

    ScheduledTasks stores `%windir%\\system32\\disksnapshot.exe` and has no
    decoded column of its own, so the expansion happens here - from the same
    environment the parser decoded, not from os.environ.
    """
    out = str(text or "")
    if "%" not in out:
        return out
    env = _evidence_env(ctx)
    for name, value in env.items():
        token = "%" + name + "%"
        lowered = out.lower()
        at = lowered.find(token)
        while at != -1:
            out = out[:at] + value + out[at + len(token):]
            lowered = out.lower()
            at = lowered.find(token)
    return out


# --------------------------------------------------------------------- #
def userassist_launch(ctx, rules) -> List[BehaviorEvent]:
    """UserAssist (GUI launches, per-user hive) merged with BAM; each timed
    launch is checked against Security 4688 within the rule's delta."""
    rule = rules[0]
    delta = rule.get("log_join", {}).get("delta_seconds", 5)
    events = []
    seen_timed = set()   # (exe_lower, ts) to dedupe BAM rows matching UserAssist

    if ctx.pool.has_table("registry", "UserAssist"):
        for rowid, path, run_count, last_exec, sid in _rows(
                ctx, "registry",
                "SELECT rowid, program_path, run_count, last_execution, user_sid "
                "FROM UserAssist"):
            if not path or str(path).startswith("UEME_"):
                continue
            app = description.app_display_name(path)
            actor = ctx.resolver.from_user_hive("the UserAssist record", sid)
            ts = normalize_ts(last_exec)
            evidence = [EvidenceRef(db="registry", table="UserAssist",
                                    rowids=[rowid], count=1)]
            details = {"program_path": path, "run_count": run_count}
            if ts:
                seen_timed.add((app.lower(), ts))
                hits = ctx.find_4688(path, ts, delta)
                confidence = CONF_ARTIFACT_ONLY
                if hits:
                    confidence = CONF_CORROBORATED
                    evidence.append(EvidenceRef(db="logs", table="SecurityLogs",
                                                role="corroborating",
                                                rowids=hits, count=len(hits)))
                text = "{} opened the program '{}'".format(actor[1] or "Someone", app)
                if run_count:
                    text += " (opened {} time{} in total)".format(
                        run_count, "s" if run_count != 1 else "")
                events.append(_mk(rule, ctx, ts, actor, text, evidence,
                                  confidence=confidence, details=details, app_name=app))
            elif run_count:
                text = ("{} has opened the program '{}' {} time{} "
                        "(Windows did not record the exact times)").format(
                            actor[1] or "Someone", app, run_count,
                            "s" if run_count != 1 else "")
                events.append(_mk(rule, ctx, None, actor, text, evidence,
                                  details=details, count=int(run_count) or 1, app_name=app))

    if ctx.pool.has_table("registry", "BAM"):
        for rowid, app_name, proc_path, sid, last_exec in _rows(
                ctx, "registry",
                "SELECT rowid, app_name, process_path, sid, last_execution FROM BAM"):
            path = proc_path or app_name or ""
            # Filter pseudo-rows: real BAM values are path-shaped
            if "\\" not in str(path) and not str(path).lower().endswith(".exe"):
                continue
            ts = normalize_ts(last_exec)
            if not ts:
                continue
            app = description.app_display_name(path)
            if (app.lower(), ts) in seen_timed:
                continue    # same launch already reported from UserAssist
            actor = ctx.resolver.from_sid(sid, "the background-activity (BAM) record")
            if actor[0] == "System":
                continue    # system processes belong to the application view
            evidence = [EvidenceRef(db="registry", table="BAM",
                                    rowids=[rowid], count=1)]
            hits = ctx.find_4688(path, ts, delta)
            confidence = CONF_ARTIFACT_ONLY
            if hits:
                confidence = CONF_CORROBORATED
                evidence.append(EvidenceRef(db="logs", table="SecurityLogs",
                                            role="corroborating",
                                            rowids=hits, count=len(hits)))
            events.append(_mk(
                rule, ctx, ts, actor,
                "{} used the program '{}'".format(actor[1] or "Someone", app),
                evidence, confidence=confidence, details={"program_path": path},
                app_name=app))
    return events


def prefetch_execution(ctx, rules) -> List[BehaviorEvent]:
    """Program execution from Prefetch. `run_times` holds up to 8 real run
    timestamps — each becomes its own execution event (4688-corroborated
    within the delta), giving the full run history rather than only the last
    run. A timeless summary carries the total run count."""
    rule = rules[0]
    delta = rule.get("log_join", {}).get("delta_seconds", 5)
    actor = ("Application", None, "prefetch trace of the program itself")
    events = []
    # The executable's full path from the Prefetch file's own referenced-file
    # list (resources: _meta.app_id and the file itself), so a run is judged
    # by where it ran from and not by its name alone (round UA, the lead's
    # ruling 1); a file whose list does not give it keeps the bare name.
    res_col = "resources" if ctx.pool.has_column("prefetch", "prefetch_data", "resources") else "NULL"
    for rowid, exe, run_count, last_exec, run_times, resources in _rows(
            ctx, "prefetch",
            "SELECT rowid, executable_name, run_count, last_executed, run_times, %s "
            "FROM prefetch_data" % res_col):
        app = description.app_display_name(exe)
        act = ("Application", app, actor[2])
        run_path = _prefetch_path(exe, resources)
        # the modules and scripts a dual-use host's run loaded (round UBA-R2,
        # R2-4): dllhost and wmiprvse are judged by them
        loaded = _loaded_files(exe, resources, run_path) if _is_dual_use(exe) else None

        run_ts = []
        if run_times:
            try:
                parsed = json.loads(run_times)
                if isinstance(parsed, list):
                    run_ts = [normalize_ts(t) for t in parsed]
                    run_ts = [t for t in run_ts if t]
            except (ValueError, TypeError):
                run_ts = []
        if not run_ts:
            single = normalize_ts(last_exec)
            if single:
                run_ts = [single]

        # One event per recorded run (deduped).
        for ts in sorted(set(run_ts), reverse=True):
            evidence = [EvidenceRef(db="prefetch", table="prefetch_data",
                                    rowids=[rowid], count=1)]
            confidence = CONF_ARTIFACT_ONLY
            hits = ctx.find_4688(exe, ts, delta)
            details = _with_path({"executable": exe, "run_count": run_count}, run_path)
            if loaded is not None:
                details["loaded_files"] = list(loaded)
            if hits:
                confidence = CONF_CORROBORATED
                evidence.append(EvidenceRef(db="logs", table="SecurityLogs",
                                            role="corroborating",
                                            rowids=hits, count=len(hits)))
                # the parent the corroborating 4688 names (round UBA-R3, L1),
                # so an interactive parent at its home is the run's launch mark
                parent = ctx.parent_of_4688(hits, run_path) if hasattr(ctx, "parent_of_4688") else ""
                if parent:
                    details["parent_process"] = parent
            events.append(_mk(
                rule, ctx, ts, act,
                "The program '{}' ran on the computer".format(app),
                evidence, confidence=confidence,
                details=details, app_name=app))

        # Timeless total-runs summary when Prefetch counted more runs than it
        # kept timestamps for (it stores at most 8).
        if run_count and int(run_count or 0) > len(run_ts):
            events.append(_mk(
                rule, ctx, None, act,
                "The program '{}' has run {} times in total on this computer "
                "(Windows keeps only the {} most recent run times)".format(
                    app, run_count, len(run_ts)),
                [EvidenceRef(db="prefetch", table="prefetch_data",
                             rowids=[rowid], count=1)],
                confidence=CONF_ARTIFACT_ONLY, count=int(run_count),
                details=_with_path({"executable": exe, "run_count": run_count}, run_path), app_name=app))
    return events


def _with_path(details, path):
    if path:
        details["program_path"] = path
    return details


_VOLUME_HEAD = re.compile(r"(?i)^(\\\\[?.]\\|\\\?\?\\)?(\\?device\\harddiskvolume\d+|\\?volume\{[^}\\]*\}|[a-z]:)")


def _below_volume(path):
    """A path below its drive or volume, lower case: '\\windows\\system32\\x.dll'."""
    s = str(path or "").strip().strip('"').replace("/", "\\")
    return _VOLUME_HEAD.sub("", s, count=1).lower()


def _loaded_files(exe, resources, run_path):
    """The modules and scripts (_paths.MODULE_EXT) among a Prefetch
    run's referenced files, in Prefetch's order and as recorded (round
    UBA-R2, R2-4). The run's own file is left out (its path below the volume
    equals the run's; with no run path, its name is the executable's), as
    are data, resource (.mui) and hive files. [] when the list names none."""
    try:
        items = json.loads(resources) if isinstance(resources, str) else (resources or [])
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    own_below = _below_volume(run_path) if run_path else ""
    name = str(exe or "").strip().lower()
    out = []
    for item in items:
        path = str(item.get("path") or "").strip() if isinstance(item, dict) else ""
        if not path:
            continue
        low = path.lower()
        if not low.endswith(_paths.MODULE_EXT):
            continue
        if own_below and _below_volume(path) == own_below:
            continue
        if not own_below and low.replace("/", "\\").rsplit("\\", 1)[-1] == name:
            continue
        if path not in out:
            out.append(path)
    return out


def _prefetch_path(exe, resources):
    """The run's executable path from a Prefetch row's referenced files: its
    _meta.app_id, else the referenced file whose name is the executable's;
    '' when the list gives neither."""
    try:
        items = json.loads(resources) if isinstance(resources, str) else (resources or [])
    except (TypeError, ValueError):
        return ""
    if not isinstance(items, list):
        return ""
    name = str(exe or "").strip().lower()
    for item in items:
        meta = item.get("_meta") if isinstance(item, dict) else None
        if isinstance(meta, dict) and meta.get("app_id"):
            return str(meta["app_id"])
    for item in items:
        path = str(item.get("path") or "") if isinstance(item, dict) else ""
        if path and name and path.replace("/", "\\").rsplit("\\", 1)[-1].lower() == name:
            return path
    return ""


def shimcache_presence(ctx, rules) -> List[BehaviorEvent]:
    """Presence-only evidence, aggregated per folder area, timeless.
    ShimCache last_modified is the FILE's modification time, not an
    execution time — treating it as one would be forensically wrong."""
    rule = rules[0]
    buckets = defaultdict(list)
    for rowid, path in _rows(ctx, "shimcache",
                             "SELECT rowid, path FROM shimcache_entries"):
        # Packaged (Store/UWP) apps are stored tab-delimited, e.g.
        # "...\tMicrosoft.Todos\t8wekyb3d8bbwe\t" — not a filesystem path.
        if path and "\t" in path:
            buckets["Windows Store apps"].append((rowid, path))
        else:
            buckets[description.folder_label(path, _case_rules(ctx))].append((rowid, path))
    events = []
    for label, items in buckets.items():
        rowids = [r for r, _ in items]
        if label == "Windows Store apps":
            samples = []
            for _, p in items[:8]:
                parts = [x for x in str(p).split("\t") if x and not x[0].isdigit()]
                if parts:
                    samples.append(parts[0])
        else:
            samples = [description.app_display_name(p) for _, p in items[:8]]
        events.append(_mk(
            rule, ctx, None, ("", "", ""),
            "{} program{} in {} {} present on this computer and may have "
            "been run (presence evidence only — no dates)".format(
                len(items), "s" if len(items) != 1 else "", label,
                "were" if len(items) != 1 else "was"),
            [EvidenceRef(db="shimcache", table="shimcache_entries",
                         rowids=rowids[:50], count=len(rowids))],
            confidence=CONF_PRESENCE, count=len(items), caveat=CAVEAT_PRESENCE,
            details={"folder": label, "sample_programs": samples}))
    return events


_STEAM_INSTALL_RE = re.compile(r"^Steam App (\d{1,10})$", re.IGNORECASE)
_STEAM_COMMON_RE = re.compile(r"(?i)[\\/]steamapps[\\/]common[\\/]([^\\/]+)")


def _steam_game_name(location) -> str:
    """A Steam game's name from its install folder
    (...\\steamapps\\common\\<Name>), '' when the case records none."""
    m = _STEAM_COMMON_RE.search(str(location or "").strip().strip('"'))
    return m.group(1).strip() if m else ""


# An install date Windows keeps with no time of day: YYYYMMDD
# (InstalledSoftware), 'YYYY-MM-DD[ 00:00:00]' or 'MM/DD/YYYY[ 00:00:00]'
# (AmCache) - round D152-UBANOISE, #19
_DAY_ONLY_RES = (
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
    re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]00:00(?::00(?:\.0+)?)?)?Z?$"),
    re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?: 00:00(?::00)?)?$"),
)
DATE_ONLY = "date_only"


def _install_day(value) -> Optional[str]:
    """'YYYY-MM-DD' when an install date holds a day and no time of day."""
    text = str(value or "").strip()
    for i, pattern in enumerate(_DAY_ONLY_RES):
        m = pattern.match(text)
        if not m:
            continue
        y, mo, d = (m.group(3), m.group(1), m.group(2)) if i == 2 else (m.group(1), m.group(2), m.group(3))
        try:
            return datetime(int(y), int(mo), int(d)).strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def _install_when(ctx, value):
    """(ts_start, ts_end, extra details, words) of an install date.

    A day with no time (round D152-UBANOISE, #19) is never midnight UTC: it is
    the machine's LOCAL day, from its local midnight to the end of that day
    in UTC (the case's zone), marked details.time_basis = "date_only" and
    details.day, and said as "on <day>". A value that says it is UTC (ends in
    'Z') is that UTC day, never shifted (the review, #19). With no zone it is
    the day in UTC, still date-only. A value with a time of day is that
    time. The event spans the day: ts_start to ts_end."""
    day = _install_day(value)
    if not day:
        ts = _norm_date(value)
        return ts, None, {}, ""
    utc = str(value or "").strip().upper().endswith("Z")
    start = None if utc else _local_to_utc(ctx, day + " 00:00:00")
    end = None if utc else _local_to_utc(ctx, day + " 23:59:59")
    if not start or not end:
        start, end = day + " 00:00:00", day + " 23:59:59"
    when = {"time_basis": DATE_ONLY, "day": day}
    if utc:
        when["day_zone"] = "UTC"
    return start, end, when, " on {}{} (Windows records the day only)".format(day, " (UTC)" if utc else "")


def app_install(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []
    try:
        has_loc = bool(ctx.pool.has_column("registry", "InstalledSoftware", "install_location"))
    except Exception:
        has_loc = False
    base_sql = "SELECT rowid, display_name, display_version, publisher, install_date, {} FROM InstalledSoftware"
    installed = list(_rows(ctx, "registry", base_sql.format("install_location" if has_loc else "NULL")))
    if has_loc and not installed:
        # a table without the column, whatever the pool says: read without it
        installed = list(_rows(ctx, "registry", base_sql.format("NULL")))
    for rowid, name, version, publisher, install_date, location in installed:
        if not name:
            continue
        ts, ts_end, when, words = _install_when(ctx, install_date)
        steam = _STEAM_INSTALL_RE.match(str(name).strip())
        if steam:
            # Steam's uninstall entry of a game: the game by its install
            # folder's name when the case records it (steamapps\common\<Name>;
            # round UBA-R4, revision 17, H), else "A Steam game (app N)"
            # (revision 7, ruling 8 c); a sentence starts with a capital
            # (revision 17c)
            game = _steam_game_name(location)
            text = ("The Steam game '{}' (app {}) was installed".format(game, steam.group(1)) if game
                    else "A Steam game (app {}) was installed".format(steam.group(1)))
        else:
            text = "The program '{}' was installed".format(name)
        text += words
        if publisher:
            text += " (publisher: {})".format(publisher)
        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="registry", table="InstalledSoftware",
                         rowids=[rowid], count=1)],
            details=dict({"name": name, "version": version, "publisher": publisher}, **when),
            ts_end=ts_end, app_name=description.app_display_name(name)))

    seen = {e.details.get("name", "").lower() for e in events}
    for rowid, name, publisher, install_date, root_dir in _rows(
            ctx, "amcache",
            "SELECT rowid, name, publisher, install_date, root_dir_path "
            "FROM InventoryApplication"):
        if not name or str(name).lower() in seen:
            continue
        ts, ts_end, when, words = _install_when(ctx, install_date)
        text = "The application '{}' was installed{}".format(name, words)
        if publisher:
            text += " (publisher: {})".format(publisher)
        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="amcache", table="InventoryApplication",
                         rowids=[rowid], count=1)],
            details=dict({"name": name, "publisher": publisher, "path": root_dir}, **when),
            ts_end=ts_end, app_name=description.app_display_name(name)))
    return events


# --------------------------------------------------------------------- #
def network_share_access(ctx, rules) -> List[BehaviorEvent]:
    """Folders browsed on a network share (ShellBags rows carrying a
    network share / server name) — reveals access to remote/shared storage."""
    rule = rules[0]
    if not ctx.pool.has_table("registry", "Shellbags"):
        return []
    events = []
    owner_col = _owner_column(ctx, "registry", "Shellbags", "user_name")
    for rowid, name, network_share, server, share, accessed, owner in _rows(
            ctx, "registry",
            "SELECT rowid, file_name, network_share, server_name, share_name, "
            "accessed_date, " + owner_col + " FROM Shellbags "
            "WHERE (network_share IS NOT NULL AND network_share != '') "
            "OR (server_name IS NOT NULL AND server_name != '')"):
        location = network_share or (
            "\\\\{}\\{}".format(server, share) if server else (name or "a network share"))
        ts = normalize_ts(accessed)
        actor = _hive_actor(ctx, "the folder-view (ShellBags) record", owner)
        events.append(_mk(
            rule, ctx, ts, actor,
            "{} browsed the network share '{}'".format(
                actor[1] or "A user of this profile", location),
            [EvidenceRef(db="registry", table="Shellbags", rowids=[rowid], count=1)],
            caveat=CAVEAT_SHELLBAGS, details={"network_location": location}))
    return events


def shellbags_browsing(ctx, rules) -> List[BehaviorEvent]:
    """Folders that were rendered as a shell view in this user's session.

    Not "folders the user opened". A shell view is hosted by Explorer and by
    every File Open/Save dialog, and until the parser started reading Bags
    there was no way to tell the two apart, so every event carried the same
    hedge. Now a row can say which - and where it cannot, it still carries the
    hedge rather than picking one.
    """
    rule = rules[0]
    events = []
    # Older cases have no such column, and selecting it would empty the whole
    # behaviour out of the report with only a log line to show for it.
    has_views = ctx.pool.has_column("registry", "Shellbags", "bag_views")
    sql = ("SELECT rowid, file_name, parent_path, accessed_date, modified_date"
           + (", bag_views" if has_views else ", NULL")
           + ", " + _owner_column(ctx, "registry", "Shellbags", "user_name")
           + " FROM Shellbags")
    for rowid, name, parent, accessed, modified, views, owner in _rows(
            ctx, "registry", sql):
        if str(name or "").strip().lower() in ("", "(unnamed shell item)"):
            name = ""
        folder = "{}\\{}".format(parent, name) if (parent and name) else (name or "")
        if not folder:
            folder = ("a folder in {}".format(parent) if parent
                      else "a folder whose name Windows did not keep")
        ts = normalize_ts(accessed) or normalize_ts(modified)
        actor = _hive_actor(ctx, "the folder-view (ShellBags) record", owner)
        who = actor[1] or "this user profile"
        kinds = set((views or "").split(","))
        if kinds == {"ComDlg"}:
            text = ("The folder '{}' was shown in a file dialog inside another "
                    "program, in {}'s Windows session").format(
                        folder or "(unknown)", who)
            caveat = CAVEAT_SHELLBAGS_DIALOG
        elif kinds == {"Shell"}:
            text = "The folder '{}' was opened in Explorer in {}'s Windows session".format(
                folder or "(unknown)", who)
            caveat = CAVEAT_SHELLBAGS_EXPLORER
        else:
            text = "The folder '{}' was accessed in {}'s Windows session".format(
                folder or "(unknown)", who)
            caveat = CAVEAT_SHELLBAGS
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="Shellbags", rowids=[rowid], count=1)],
            caveat=caveat,
            details={"folder": folder, "area": description.folder_label(folder, _case_rules(ctx)),
                     "view_kind": views or ""}))
    return events


def file_open_artifacts(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []

    for rowid, source_name, local_path, t_access, t_mod, vol_type, net_share, src in _rows(
            ctx, "lnk",
            "SELECT rowid, Source_Name, Local_Path, Time_Access, Time_Modification, "
            "Volume_Type, Network_Share_Name, "
            + _owner_column(ctx, "lnk", "LNK_Files", "Source_Path")
            + " FROM LNK_Files"):
        target = _expanded(ctx, local_path or source_name or "")
        ts = normalize_ts(t_access) or normalize_ts(t_mod)
        actor = _hive_actor(ctx, "the Windows shortcut record", source_path=src)
        doc = description.app_display_name(target) if target else "(unknown file)"
        who = actor[1] or "this user profile"
        # Flag files that came from removable media or a network location.
        origin = ""
        if net_share:
            origin = " — stored on a network location ({})".format(net_share)
        elif vol_type and str(vol_type).strip().lower() in ("removable", "cd-rom", "remote"):
            origin = " — stored on removable media ({})".format(vol_type)
        if src and not ctx.resolver.profile_folder_in(src):
            # ProgramData's Start Menu, and the like: a shortcut every user of
            # the machine shares. Saying it was opened "in this user profile's
            # session" claimed a person and an act the file does not show.
            text = ("A shortcut to '{}' is in a location shared by every user of "
                    "this computer ({}){}".format(
                        doc, description.folder_label(src, _case_rules(ctx)), origin))
            caveat = CAVEAT_SHARED_SHORTCUT
        else:
            text = "'{}' was opened in {}'s session (shortcut, from {}){}".format(
                doc, who, description.folder_label(target, _case_rules(ctx)), origin)
            caveat = CAVEAT_FILE_OPEN
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="lnk", table="LNK_Files", rowids=[rowid], count=1)],
            caveat=caveat, details={"path": target, "shortcut_path": src or ""}))

    for rowid, app_desc, local_path, t_access, src in _rows(
            ctx, "lnk",
            "SELECT rowid, AppDesc, Local_Path, Time_Access, "
            + _owner_column(ctx, "lnk", "Automatic_JumpLists", "Source_Path")
            + " FROM Automatic_JumpLists"):
        if not local_path:
            continue
        ts = normalize_ts(t_access)
        actor = _hive_actor(ctx, "the jump-list record", source_path=src)
        doc = description.app_display_name(local_path)
        via = " using {}".format(app_desc) if app_desc else ""
        who = actor[1] or "this user profile"
        events.append(_mk(
            rule, ctx, ts, actor,
            "'{}' was opened in {}'s session{}".format(doc, who, via),
            [EvidenceRef(db="lnk", table="Automatic_JumpLists",
                         rowids=[rowid], count=1)],
            caveat=CAVEAT_FILE_OPEN,
            details={"path": local_path, "application": app_desc}))

    # Custom jump lists = per-application pinned/recent items. Round
    # D152-UBANOISE (#16): a custom jump list keeps no time for its items (no
    # DestList); the row's Time_Access is the embedded shortcut's copy of its
    # TARGET's access time, never when anyone opened the item. So an item is
    # told as being in the jump list, with no time - the RecentDocs pattern
    # (Windows keeps the list but not the times) - one event per profile,
    # program and item, however many jump-list files repeat it.
    if ctx.pool.has_table("lnk", "Custom_JumpLists"):
        grouped = {}
        for rowid, app_name, app_desc, local_path, t_access, src in _rows(
                ctx, "lnk",
                "SELECT rowid, Source_Name, AppDesc, Local_Path, Time_Access, "
                + _owner_column(ctx, "lnk", "Custom_JumpLists", "Source_Path")
                + " FROM Custom_JumpLists"):
            app = app_desc or app_name
            if str(app or "").strip().lower() in ("unknown", "(unknown)"):
                app = ""          # the jump list's app id was not resolved
            # a Store app's id said by its friendly name (revision 7, ruling
            # 8 b); the details keep the id as recorded
            recorded_app = app
            app = (description.aumid_display_name(app) or description.package_display_name(app) or app) \
                if app else app
            if not app and not local_path:
                continue
            actor = _hive_actor(ctx, "the application jump-list record",
                                source_path=src)
            key = (tuple(actor), str(getattr(actor, "sid", "") or ""), str(recorded_app or "").lower(),
                   str(local_path or "").lower())
            item = grouped.get(key)
            if item is None:
                grouped[key] = item = {"actor": actor, "app": app, "recorded_app": recorded_app,
                                       "path": local_path, "rowids": [], "jump_lists": set()}
            item["rowids"].append(rowid)
            item["jump_lists"].add(str(src or "").lower())
        browsers, jump_words = _jump_list_words()
        for item in grouped.values():
            actor, app, local_path = item["actor"], item["app"], item["path"]
            what = description.app_display_name(local_path) if local_path else (app or "an item")
            n = len(item["rowids"])
            lists = len(item["jump_lists"]) or n
            # a browser writing its own jump list (the item is the browser
            # itself, its app id not resolved): the browser's write, never
            # an open (round UBA-R4, revision 10, R10-2)
            browser = "" if app else str(local_path or "").replace("/", "\\").rsplit("\\", 1)[-1].lower()
            if browser in browsers:
                text = "{} ({} jump-list file{}; Windows keeps no time for them)".format(
                    jump_words(browser, actor[1] or ""), lists, "s" if lists != 1 else "")
            elif app:
                text = ("'{}' is in {}'s jump list, {}'s recent or pinned items (Windows keeps the list but "
                        "not when the item was opened)".format(what, app, actor[1] or "a user of this profile"))
            else:
                text = ("'{}' is in a program's jump list, {}'s recent or pinned items (the program was not "
                        "identified; Windows keeps the list but not when the item was opened)".format(
                            what, actor[1] or "a user of this profile"))
            events.append(_mk(
                rule, ctx, None, actor, text,
                [EvidenceRef(db="lnk", table="Custom_JumpLists",
                             rowids=item["rowids"][:50], count=n)],
                count=n, caveat=CAVEAT_FILE_OPEN,
                details={"application": item["recorded_app"], "path": local_path,
                         "time_basis": "none (a custom jump list keeps no time for its items)"}))

    for table, name_col, date_col, what in (
            ("OpenSaveMRU", "file_name", "access_date", "opened or saved"),
            ("LastSaveMRU", "folder_name", "access_date", "saved a file into")):
        if not ctx.pool.has_table("registry", table):
            continue
        for rowid, name, date, owner in _rows(
                ctx, "registry",
                "SELECT rowid, {}, {}, {} FROM {}".format(
                    name_col, date_col,
                    _owner_column(ctx, "registry", table, "user_name"), table)):
            if not name:
                continue
            ts = normalize_ts(date)
            actor = _hive_actor(ctx, "the open/save-dialog record", owner)
            events.append(_mk(
                rule, ctx, ts, actor,
                "{} {} '{}' via an Open/Save window".format(
                    actor[1] or "A user of this profile", what, name),
                [EvidenceRef(db="registry", table=table, rowids=[rowid], count=1)],
                caveat=CAVEAT_FILE_OPEN, details={"name": name}))

    if ctx.pool.has_table("registry", "RecentDocs"):
        # The parser decodes the document name into the value column; `name` is
        # just the MRU index ("0"/"1"/"MRUListEx"). Skip the MRUListEx ordering
        # row and any raw-binary values (Python-repr byte strings).
        #
        # The column is `row_data`. This asked for `data`, which RecentDocs has
        # never had - the query threw, _rows logged one line and returned [],
        # and every RecentDocs document silently vanished from the report.
        # Older cases really do use `data`, so ask which one is there.
        column = _value_column(ctx, "RecentDocs")
        owner_col = _owner_column(ctx, "registry", "RecentDocs", "user_name")
        # One list per hive: two profiles' recent documents are two people's.
        by_owner = defaultdict(list)
        for rowid, mru_name, data, owner in _rows(
                ctx, "registry",
                "SELECT rowid, name, %s, %s FROM RecentDocs" % (column, owner_col)):
            if not data or mru_name == "MRUListEx":
                continue
            doc = str(data).strip()
            if not doc or doc.startswith("b'") or doc.startswith('b"'):
                continue                 # undecoded binary value
            by_owner[owner or ""].append((rowid, doc))
        for owner, items in by_owner.items():
            actor = _hive_actor(ctx, "the recent-documents list", owner)
            docs, _seen = [], set()      # dedupe (same file appears per-extension subkey)
            for _r, d in items:
                if d.lower() not in _seen:
                    _seen.add(d.lower())
                    docs.append(d)
            preview = ", ".join(docs[:6])
            events.append(_mk(
                rule, ctx, None, actor,
                "{} recently opened {} document{}: {}{} (Windows keeps the "
                "list but not the exact times)".format(
                    actor[1] or "A user of this profile", len(docs),
                    "s" if len(docs) != 1 else "", preview,
                    ", …" if len(docs) > 6 else ""),
                [EvidenceRef(db="registry", table="RecentDocs",
                             rowids=[r for r, _ in items], count=len(docs))],
                count=len(docs), caveat=CAVEAT_FILE_OPEN,
                details={"documents": docs[:20]}))
    return events


# --------------------------------------------------------------------- #
_USB_STORAGE_DRIVER = re.compile(r"usbstor|uaspstor|mass storage", re.I)


def _usb_is_storage(device_id, desc_text, friendly) -> bool:
    """A drive files can be copied to or from, not a mouse, webcam or hub.
    USBDevices lists every USB device, the motherboard's root hubs included;
    a storage drive is enumerated under USBSTOR, or names a storage driver
    (usbstor.inf / uaspstor.inf, "Mass Storage") in its description."""
    if str(device_id or "").upper().startswith("USBSTOR"):
        return True
    return any(_USB_STORAGE_DRIVER.search(str(v or "")) for v in (desc_text, friendly))


def _inf_label(text) -> str:
    """'@usbhub3.inf,%usbhub3.roothubdevicedesc%;USB Root Hub (USB 3.0)' ->
    'USB Root Hub (USB 3.0)': Windows stores a driver resource reference in
    front of the readable name, and that reference is no name to a reader."""
    t = str(text or "").strip()
    if t.startswith("@") and ";" in t:
        t = t.rsplit(";", 1)[1].strip()
    return t


def _start_of(ctx, ts):
    """The BOOT a time falls in (ExtractorContext.boot_before: Kernel-General
    12 or EventLog 6005, never a resume), or None - also for a context with
    no power records (round D152-UBANOISE review, #10)."""
    find = getattr(ctx, "boot_before", None)
    return find(ts) if callable(find) and ts else None


def _serials_match(a, b) -> bool:
    """Two recorded serials of one device: one holds the other (a UAS
    bridge's 'MSFT30<disk serial>'), six characters at least."""
    a, b = str(a or "").strip().upper(), str(b or "").strip().upper()
    if len(a) < 6 or len(b) < 6 or "NULL" in (a, b):
        return False
    return a in b or b in a


def _usb_sightings(ctx):
    """[(serial, epoch)] of every earlier record of a USB storage device:
    USBStorageDevices' first connections and the Partition log's arrivals.
    Read once (round D152-UBANOISE review, #10)."""
    cached = getattr(ctx, "_usb_sightings", None)
    if cached is not None:
        return cached
    seen = []
    if ctx.pool.has_table("registry", "USBStorageDevices"):
        for serial, first_c in _rows(ctx, "registry",
                                     "SELECT serial_number, first_connected FROM USBStorageDevices"):
            epoch = epoch_seconds(normalize_ts(first_c))
            if epoch is not None and serial:
                seen.append((str(serial), epoch))
    if ctx.pool.has_table("logs", "partition_diagnostic"):
        for ts, bus, serial, capacity in _rows(ctx, "logs",
                                               "SELECT EventTimestampUTC, BusType, SerialNumber, Capacity "
                                               "FROM partition_diagnostic"):
            try:
                size = int(float(capacity))
            except (TypeError, ValueError):
                size = 0
            epoch = epoch_seconds(normalize_ts(ts))
            if epoch is not None and size > 0 and serial and str(bus or "").strip() in _REMOVABLE_BUS:
                seen.append((str(serial), epoch))
    try:
        ctx._usb_sightings = seen
    except AttributeError:
        pass
    return seen


def _seen_before_boot(ctx, serial, boot) -> bool:
    """True when the case holds a record of the device (by its serial) from
    before that boot: then its record at the boot is Windows re-detecting a
    drive that was already there, not a first connection."""
    return any(_serials_match(serial, s) and epoch < boot - 5 for s, epoch in _usb_sightings(ctx))


def _usb_serial(device_id) -> str:
    """'VID_2109&PID_0715\\MSFT30ABCDEFA81064' -> 'MSFT30ABCDEFA81064'."""
    return str(device_id or "").replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1].strip().upper()


# How near a storage adapter's last connection must be to its disk's arrival
# in the Partition log to be the same connection (seconds)
_ADAPTER_NEAR_S = 30


def _adapter_pairs(ctx):
    """{partition_diagnostic rowid: (USBDevices rowid, adapter label)} for a
    USB storage adapter (a UAS or bulk-only bridge, in USBDevices) and the
    disk behind it (in the Partition log), which are ONE device (round
    D152-UBANOISE, #10): the disk's serial is part of the adapter's, and the
    adapter's last connection is that disk's arrival. Read once."""
    cached = getattr(ctx, "_usb_adapter_pairs", None)
    if cached is not None:
        return cached
    pairs = {}
    if ctx.pool.has_table("registry", "USBDevices") and ctx.pool.has_table("logs", "partition_diagnostic"):
        adapters = []
        for rowid, device_id, desc_text, friendly, last_connected in _rows(
                ctx, "registry",
                "SELECT rowid, device_id, description, friendly_name, last_connected FROM USBDevices"):
            epoch = epoch_seconds(normalize_ts(last_connected))
            if epoch is not None and _usb_is_storage(device_id, desc_text, friendly):
                adapters.append((rowid, _usb_serial(device_id), epoch,
                                 _inf_label(friendly) or _inf_label(desc_text) or str(device_id or "")))
        if adapters:
            for rowid, ts, bus, serial, capacity in _rows(
                    ctx, "logs",
                    "SELECT rowid, EventTimestampUTC, BusType, SerialNumber, Capacity "
                    "FROM partition_diagnostic"):
                serial = str(serial or "").strip().upper()
                if str(bus or "").strip() not in _REMOVABLE_BUS or len(serial) < 6 or serial == "NULL":
                    continue
                epoch = epoch_seconds(normalize_ts(ts))
                if epoch is None:
                    continue
                for a_rowid, a_serial, a_epoch, label in adapters:
                    if serial in a_serial and abs(a_epoch - epoch) <= _ADAPTER_NEAR_S:
                        pairs[rowid] = (a_rowid, label)
    try:
        ctx._usb_adapter_pairs = pairs
    except AttributeError:
        pass
    return pairs


def usb_devices(ctx, rules) -> List[BehaviorEvent]:
    """USB devices Windows recorded (USBDevices, USBStorageDevices).

    Round D152-UBANOISE (#10, and its review): Windows records every
    attached device again at each BOOT (never a resume). A device that is no
    storage, recorded in a boot window, was attached when the computer
    started: routine. A storage device in a boot window is "present at
    start" only when the case holds an earlier record of that same device
    from before the boot; a first sighting stays notable. A storage adapter
    whose disk the Partition log records at that moment is told once, by
    usb_storage_connection, as one device."""
    rule = rules[0]
    events = []
    paired = {a for a, _label in _adapter_pairs(ctx).values()}
    for rowid, device_id, desc_text, friendly, last_connected in _rows(
            ctx, "registry",
            "SELECT rowid, device_id, description, friendly_name, last_connected "
            "FROM USBDevices"):
        label = (_inf_label(friendly) or _inf_label(desc_text) or device_id
                 or "a USB device")
        ts = normalize_ts(last_connected)
        built_in = str(device_id or "").upper().startswith("ROOT_HUB")
        storage = _usb_is_storage(device_id, desc_text, friendly)
        details = {"device": label, "device_id": device_id, "storage": "yes" if storage else "no"}
        severity = "routine" if built_in else None
        if rowid in paired:
            continue                     # told with its disk (usb_storage_connection)
        if built_in:
            text = ("This computer's USB controller '{}' is recorded (part of the "
                    "computer, not a device someone plugged in)".format(label))
        elif _start_of(ctx, ts) is not None and not storage:
            details["at_boot"] = True
            severity = "routine"
            text = ("The USB device '{}' was attached when the computer started (Windows records its "
                    "devices again at every start; not plugged in then)".format(label))
        elif _start_of(ctx, ts) is not None and _seen_before_boot(ctx, _usb_serial(device_id),
                                                                   _start_of(ctx, ts)):
            details["present_at_start"] = True
            severity = "routine"
            text = ("The USB storage device '{}' was attached when the computer started (recorded before; "
                    "Windows records it again at every start)".format(label))
        else:
            text = "The USB device '{}' was plugged into this computer".format(label)
        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="registry", table="USBDevices", rowids=[rowid], count=1)],
            severity=severity, details=details))
    if ctx.pool.has_table("registry", "USBStorageDevices"):
        for rowid, friendly, serial, first_c, last_c, last_r in _rows(
                ctx, "registry",
                "SELECT rowid, friendly_name, serial_number, first_connected, "
                "last_connected, last_removed FROM USBStorageDevices"):
            label = friendly or "a USB storage drive"
            ts = normalize_ts(last_c) or normalize_ts(first_c)
            first = normalize_ts(first_c)
            details = {"device": label, "serial": serial,
                       "removed": normalize_ts(last_r), "storage": "yes"}
            severity = None
            text = ("The USB storage drive '{}' was plugged into this computer "
                    "(files could be copied to or from it)".format(label))
            # seen before this start (its first connection earlier): attached
            # when the computer started, routine
            boot = _start_of(ctx, ts)
            if boot is not None and first and (epoch_seconds(first) or boot) < boot - 5:  # seen before this boot
                details["present_at_start"] = True
                severity = "routine"
                text = ("The USB storage drive '{}' was attached when the computer started (first connected "
                        "{}; Windows records it again at every start)".format(label, first))
                # the time the sentence says, said in the view's zone (round D152-UBA6A, #2)
                text_time(details, first)
            events.append(_mk(
                rule, ctx, ts, ("", "", ""), text,
                [EvidenceRef(db="registry", table="USBStorageDevices",
                             rowids=[rowid], count=1)],
                severity=severity, details=details))
    return events


def browser_history(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []
    for rowid, browser, url, title, visit_count, last_visit, owner in _rows(
            ctx, "registry",
            "SELECT rowid, browser, url, title, visit_count, last_visit, %s "
            "FROM BrowserHistory" % _owner_column(ctx, "registry", "BrowserHistory",
                                                  "user_name")):
        if not url:
            continue
        ts = normalize_ts(last_visit)
        actor = _hive_actor(ctx, "the browser-history registry record", owner)
        text = "{} visited '{}'".format(actor[1] or "A user of this profile",
                                        title or url)
        if browser:
            text += " in {}".format(browser)
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="BrowserHistory",
                         rowids=[rowid], count=1)],
            details={"url": url, "title": title, "visits": visit_count},
            app_name=browser_program(browser)))
    return events


def local_search(ctx, rules) -> List[BehaviorEvent]:
    rule = rules[0]
    events = []
    specs = [
        ("WordWheelQuery", "search_term", "access_date",
         "searched Windows for '{}'"),
        ("RunMRU", "command", "access_date",
         "ran '{}' from the Start-Run box"),
    ]
    for table, value_col, date_col, template in specs:
        if not ctx.pool.has_table("registry", table):
            continue
        for rowid, value, date, owner in _rows(
                ctx, "registry",
                "SELECT rowid, {}, {}, {} FROM {}".format(
                    value_col, date_col,
                    _owner_column(ctx, "registry", table, "user_name"), table)):
            if not value:
                continue
            ts = normalize_ts(date)
            actor = _hive_actor(ctx, "the {} record".format(table), owner)
            events.append(_mk(
                rule, ctx, ts, actor,
                "{} {}".format(actor[1] or "A user of this profile",
                               template.format(value)),
                [EvidenceRef(db="registry", table=table, rowids=[rowid], count=1)],
                details={"value": value}))
    if ctx.pool.has_table("registry", "TypedPaths"):
        # `row_data`, not `data` - see _value_column. Seventeen typed paths on
        # the reference system were being dropped by this one wrong name.
        by_owner = defaultdict(list)
        for rowid, data, owner in _rows(
                ctx, "registry", "SELECT rowid, %s, %s FROM TypedPaths"
                % (_value_column(ctx, "TypedPaths"),
                   _owner_column(ctx, "registry", "TypedPaths", "user_name"))):
            if data:
                by_owner[owner or ""].append((rowid, data))
        for owner, items in by_owner.items():
            actor = _hive_actor(ctx, "the typed-paths record", owner)
            events.append(_mk(
                rule, ctx, None, actor,
                "{} typed {} location{} directly into the Explorer address "
                "bar".format(actor[1] or "A user of this profile", len(items),
                             "s" if len(items) != 1 else ""),
                [EvidenceRef(db="registry", table="TypedPaths",
                             rowids=[r for r, _ in items], count=len(items))],
                count=len(items), details={"paths": [d for _, d in items[:10]]}))
    return events


# --------------------------------------------------------------------- #
def _srum_path_key(ctx, app_path):
    """A SRUM row's recorded path as its bucket's key (round AUD-E, E1): ''
    for a row that records no path. A path the case places on its system
    drive is keyed by where it is (the full edition's _locate: the place and the
    path below the volume root), so a device path and its drive path are one
    file (revision 1, R1-E1b); any other path by its text with case and
    separators folded, so two spellings of one file are one key and a copy
    elsewhere never is. svchost's ' [service]' stays part of the key. A
    quoted path with arguments is keyed by the quoted path alone (revision
    4, R4-A). A value that holds no path (_srum_no_path), or one that names
    no program, is no key, so the bucket falls back to the program's name
    (revision 6, R6-L1/L2; revision 7, R7-F3)."""
    text = str(_paths.quoted_part(app_path) or "").strip().strip('"').strip()
    if _srum_no_path(text) or description.app_display_name(app_path) == description.UNKNOWN_PROGRAM:
        return ""
    try:
        where, below = _paths._locate(text, getattr(ctx, "case_rules", None))
    except Exception:
        where, below = "", ""
    if where == "system" and below:
        return "system:" + below
    return text.replace("/", "\\").lower()


def _srum_add_path(bucket, app_path, path_key):
    """Count one row's recorded path, as recorded, in its bucket. A value
    whose key is '' (no path, or one that names no program) is never kept,
    so a path-less bucket stores no paths and is labelled by its name
    whatever the row order (revision 7, R7-F1, the lead's ruling)."""
    if not path_key:
        return
    text = str(app_path or "").strip()
    if text:
        counts = bucket.setdefault("path_counts", {})
        counts[text] = counts.get(text, 0) + 1


def _srum_pick(counts):
    """The one spelling a bucket shows, whatever the row order (round AUD-E
    revisions 8 and 9, R8-I3 and R9-F2, the lead's ruling): the one recorded
    most often; on a tie, the smallest compared casefolded, then exactly.
    None for no spelling."""
    if not counts:
        return None
    return min(counts.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))[0]


def _srum_path_details(bucket):
    """details' app_path and paths for a bucket that recorded any path
    (round AUD-E, E1): app_path the spelling _srum_pick chooses, paths every
    distinct recorded spelling sorted casefolded, then exactly, so the
    stored event never depends on the row order (revision 9, R9-F2); {} for
    a bucket that recorded none, so its shape is today's. The stored label
    of such a row is the full edition's label for SRUM's paths (the own-work pass and
    the full edition's attribution), never judged here."""
    counts = bucket.get("path_counts") or {}
    if not counts:
        return {}
    return {"app_path": _srum_pick(counts),
            "paths": sorted(counts, key=lambda p: (p.casefold(), p))}


def _srum_rowids(bucket):
    """A bucket's evidence rowids in one order whatever the row order, so the
    event id (which hashes the first of them) is too (revision 9, R9-F2)."""
    return sorted(bucket["rowids"],
                  key=lambda r: (0, r, "") if isinstance(r, int) else (1, 0, str(r)))


def _srum_folder(path):
    """The folder of a recorded path (the path without its file name), as
    recorded but without the quote characters a recorded path can carry
    (revision 2, R2-F6), and of a quoted path with arguments, the quoted
    path's (revision 4, R4-A); '' for a bare name."""
    text = str(_paths.quoted_part(path) or "").replace('"', "").strip()
    cut = max(text.rfind("\\"), text.rfind("/"))
    return text[:cut] if cut > 0 else ""


def _srum_no_path(value):
    """Whether a recorded value holds no path: the full edition's no_path, the one
    emptiness test of the SRUM key, name and label (revisions 5 to 7, R5-F6,
    R6-L1 and R7-F3: nothing left once whitespace, quotes, '\\' and '/' go)."""
    return _paths.no_path(value)


def _srum_app(app_path, app_name):
    """A SRUM row's program name: its recorded path's, else its app_name's
    when the path is none (_srum_no_path) or names no program (revision 5,
    R5-F6; revision 6, R6-L2: app_path '"" /arg' beside app_name
    'OneDrive.exe' is OneDrive, never an unknown program)."""
    if not _srum_no_path(app_path):
        name = description.app_display_name(app_path)
        if name != description.UNKNOWN_PROGRAM:
            return name
    return description.app_display_name(app_name)


class _SrumNames:
    """_srum_app and _srum_path_key of each recorded (path, name) once per
    run of an extractor (D152-PERF): SRUM repeats the same few hundred
    programs in every hourly record, and each reading of a path is a dozen
    regular expressions - most of a 116k-record case's time. Both are
    functions of the recorded values and the run's case rules alone; the key
    carries each value's type, so 1 and 1.0 (equal, and hashed alike) are
    never taken for each other."""

    def __init__(self, ctx):
        self.ctx = ctx
        self._apps = {}
        self._keys = {}

    def app(self, app_path, app_name):
        k = (type(app_path), app_path, type(app_name), app_name)
        try:
            return self._apps[k]
        except KeyError:
            v = self._apps[k] = _srum_app(app_path, app_name)
            return v

    def path_key(self, app_path):
        k = (type(app_path), app_path)
        try:
            return self._keys[k]
        except KeyError:
            v = self._keys[k] = _srum_path_key(self.ctx, app_path)
            return v


def _srum_bucket_key(path_key, app):
    """A SRUM row's bucket key, structured so a path and a name never
    collide (round AUD-E revision 9, R9-F1/F6, the lead's ruling): ('path',
    its key) for a row that records a path, else ('name', its program's name
    casefolded), so spellings that differ only in case are one bucket."""
    if path_key:
        return ("path", path_key)
    return ("name", str(app or "").casefold())


def _srum_count_name(bucket, app):
    """Count one row's spelling of its program's name in its bucket."""
    names = bucket.setdefault("names", {})
    names[app] = names.get(app, 0) + 1


def _srum_shown_name(bucket):
    """A bucket's shown program name, whatever the row order (revisions 8
    and 9, R8-I3, the lead's ruling): _srum_pick over its spellings."""
    return _srum_pick(bucket.get("names") or {}) or description.UNKNOWN_PROGRAM


def _srum_shared_names(ctx):
    """The names (lower-case) two or more of the case's known users share
    (round AUD-E, revision 2, R2-F2): an account by such a name is told
    apart by its SID."""
    try:
        known = dict(getattr(ctx.resolver, "known_users", None) or {})
    except Exception:
        return set()
    seen, shared = set(), set()
    for name in known.values():
        low = str(name or "").strip().lower()
        if not low:
            continue
        if low in seen:
            shared.add(low)
        seen.add(low)
    return shared


_SRUM_UNITS = {"ms": 0.001, "msec": 0.001, "s": 1.0, "sec": 1.0, "secs": 1.0, "min": 60.0, "mins": 60.0,
               "hr": 3600.0, "hrs": 3600.0, "h": 3600.0, "day": 86400.0, "days": 86400.0}
_SRUM_UNIT_RE = re.compile(r"^\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([a-z]*)\s*$", re.I)


def srum_seconds(value) -> Optional[float]:
    """Seconds from a SRUM time as the parser writes it (round UBA-R4,
    R4-4): a unit string ('0 ms', '59.99 s', '50.00 min', '1.02 hrs',
    '2 days', thousands separators as in '1,234 ms'), or a number, which
    stays the number it is. None for anything else."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _SRUM_UNIT_RE.match(str(value))
    if not m:
        return None
    try:
        number = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    unit = m.group(2).lower()
    if not unit:
        return number
    scale = _SRUM_UNITS.get(unit)
    return number * scale if scale is not None else None


SRUM_RECORD_SECONDS = 3600          # one SRUM record covers about one hour
SRUM_FACE_TICKS = 10000000          # face_time's 100-ns units per second
# face_time is summed over a program's processes, so a record may hold more
# than its hour (a browser's many processes): no ceiling, no damage mark, and
# never a duration or a time in front (round UBA-R4, revision 6, ruling 7)


def srum_cycles(value):
    """A SRUM cycle column (foreground_cycle_time): a CPU cycle count, never
    a time (round UBA-R4, revision 3, b). The count for a bare number; True
    for an old build's non-zero string ('1.02 hrs' says only that it ran);
    0 or None for zero or no value."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else 0
    text = str(value).strip()
    if not text:
        return None
    if re.match(r"^\d+$", text):
        return int(text) if int(text) > 0 else 0
    parsed = srum_seconds(text)
    return True if parsed and parsed > 0 else 0


def srum_face_seconds(value):
    """Seconds of a SRUM face_time (round UBA-R4, revision 3, a): a bare
    number is in 100-ns units; an old build's string is parsed
    (format_cpu_time's units). None for no value."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) / SRUM_FACE_TICKS
    text = str(value).strip()
    if not text:
        return None
    if re.match(r"^\d+$", text):
        return int(text) / float(SRUM_FACE_TICKS)
    return srum_seconds(text)


def _srum_actor(ctx, norm_sid):
    """The account of a SRUM row: its profile's name, or, for a person's
    SID no profile names, the SID kept in plain words (round UBA-R4,
    R4-10 e): such use is never dropped."""
    actor = ctx.resolver.from_sid(norm_sid, "the system resource-usage (SRUM) record")
    if actor[0] == "User":
        return actor
    if sid_utils.classify_sid(norm_sid) == "human_candidate":
        return Actor("User", "an account not known by name (SID {})".format(norm_sid),
                     "the system resource-usage (SRUM) record names this SID; no profile on the computer names it",
                     norm_sid)
    return actor


def srum_foreground(ctx, rules) -> List[BehaviorEvent]:
    """Programs used in front (SRUM's application usage), one line per SRUM
    record (Windows' hourly record) of a user and a program (round UBA-R4,
    R4-2), stamped at its record. Its units (revision 3, the lead's Q8
    rulings):

      - foreground_cycle_time is a CPU cycle count, never a time: only zero
        or non-zero (zero: the program never ran in front, no line); a bare
        count is kept as details.foreground_cycles; an old build's string
        ('1.02 hrs') says only non-zero;
      - face_time is in 100-ns units (/ 10,000,000 = details.face_s); an old
        build's string is parsed (format_cpu_time's units). It is summed
        over the program's processes, so it is kept as it is at any size and
        is never a duration (revision 6, ruling 7).

    The line's words say only that the program had a window on the person's
    session: active use, or a window left open idle, is the App Timeline's
    to say (the full edition's attribution pass rewords the line with its verdict).

    The program by its normalised recorded path, or by its name where no
    path is recorded (round AUD-E, E1), so a copy in a person's Temp is never
    merged with, or labelled as, the real program; several spellings of one
    file in one record stay one line."""
    rule = rules[0]
    buckets = defaultdict(lambda: {"rowids": [], "face": 0.0, "cycles": 0, "counted": False, "first_ts": None})
    names = _SrumNames(ctx)
    for rowid, ts, app_name, app_path, sid, user_name, fg_time, face_time in _rows(
            ctx, "srum",
            "SELECT rowid, timestamp, app_name, app_path, user_sid, user_name, "
            "foreground_cycle_time, face_time FROM srum_application_usage"):
        cycles = srum_cycles(fg_time)
        if not cycles:
            continue
        norm_sid = sid_utils.normalize_sid(sid)
        if sid_utils.classify_sid(norm_sid) != "human_candidate":
            continue
        ts = normalize_ts(ts)
        app = names.app(app_path, app_name)
        path_key = names.path_key(app_path)
        key = (norm_sid, _srum_bucket_key(path_key, app), ts or "")
        bucket = buckets[key]
        _srum_count_name(bucket, app)
        _srum_add_path(bucket, app_path, path_key)
        bucket["rowids"].append(rowid)
        if cycles is not True:
            bucket["cycles"] += cycles
            bucket["counted"] = True
        # every spelling of one file in one record summed (revision 5,
        # ruling 8)
        bucket["face"] += srum_face_seconds(face_time) or 0.0
        if bucket["first_ts"] is None or (ts and ts < bucket["first_ts"]):
            bucket["first_ts"] = ts
    events = []
    for (norm_sid, _key, rec_ts), bucket in buckets.items():
        app = _srum_shown_name(bucket)
        actor = _srum_actor(ctx, norm_sid)
        if actor[0] != "User":
            continue
        text = "{} had a window of '{}' on the session".format(actor[1], app)
        details = {"application": app, "day": (rec_ts or "")[:10]}
        if bucket["counted"]:
            details["foreground_cycles"] = bucket["cycles"]
        details["face_s"] = round(bucket["face"], 3)
        details.update(_srum_path_details(bucket))
        events.append(_mk(
            rule, ctx, bucket["first_ts"], actor, text,
            [EvidenceRef(db="srum", table="srum_application_usage",
                         rowids=_srum_rowids(bucket)[:50],
                         count=len(bucket["rowids"]))],
            count=len(bucket["rowids"]), details=details,
            app_name=app))
    return events


def srum_network(ctx, rules) -> List[BehaviorEvent]:
    """Per user+program+day data transfer volumes (SRUM network usage): the
    program by its normalised recorded path, or by its name where no path is
    recorded, and the account's SID kept apart and stored (round AUD-E,
    E1)."""
    rule = rules[0]
    buckets = defaultdict(lambda: {"rowids": [], "sent": 0, "recv": 0,
                                   "first_ts": None, "sid": ""})
    names = _SrumNames(ctx)
    for rowid, ts, app_name, app_path, sid, sent, received in _rows(
            ctx, "srum",
            "SELECT rowid, timestamp, app_name, app_path, user_sid, "
            "bytes_sent, bytes_received FROM srum_network_data_usage"):
        ts = normalize_ts(ts)
        app = names.app(app_path, app_name)
        norm_sid = sid_utils.normalize_sid(sid) or ""
        path_key = names.path_key(app_path)
        key = (norm_sid, _srum_bucket_key(path_key, app), (ts or "")[:10])
        bucket = buckets[key]
        _srum_count_name(bucket, app)
        _srum_add_path(bucket, app_path, path_key)
        bucket["rowids"].append(rowid)
        bucket["sid"] = bucket["sid"] or norm_sid
        try:
            bucket["sent"] += float(sent or 0)
            bucket["recv"] += float(received or 0)
        except (TypeError, ValueError):
            pass
        if bucket["first_ts"] is None or (ts and ts < bucket["first_ts"]):
            bucket["first_ts"] = ts
    events = []
    shared_names = _srum_shared_names(ctx)
    for (_sid, _key, day), bucket in buckets.items():
        app = _srum_shown_name(bucket)
        total = bucket["sent"] + bucket["recv"]
        if total <= 0:
            continue
        # whose account and which folder (round AUD-E, revision 1, R1-E1b):
        # two events of one program read apart; the account by the name the
        # resolver gives, else by its SID, and by both when another of the
        # case's known users has that name too (revision 2, R2-F2)
        # (the folder of the app_path the bucket shows, revision 9, R9-F2)
        folder = _srum_folder(_srum_path_details(bucket).get("app_path") or "")
        account = ""
        if bucket["sid"]:
            try:
                resolved = ctx.resolver.from_sid(bucket["sid"], "the SRUM network-usage record")
                name = resolved[1] if resolved and resolved[1] else ""
                if not name:
                    account = bucket["sid"]
                elif name.lower() in shared_names:
                    account = "{} ({})".format(name, bucket["sid"])
                else:
                    account = name
            except Exception:
                account = bucket["sid"]
        text = ("The program '{}'{} transferred {} over the network{} "
                "(sent {}, received {})".format(
                    app, " (from {})".format(folder) if folder else "",
                    description.humanize_bytes(total),
                    " on the account {}".format(account) if account else "",
                    description.humanize_bytes(bucket["sent"]),
                    description.humanize_bytes(bucket["recv"])))
        events.append(_mk(
            rule, ctx, bucket["first_ts"],
            ("Application", app, "the SRUM network-usage record names the program"),
            text,
            [EvidenceRef(db="srum", table="srum_network_data_usage",
                         rowids=_srum_rowids(bucket)[:50],
                         count=len(bucket["rowids"]))],
            count=len(bucket["rowids"]),
            details=dict({"application": app, "day": day,
                          "bytes_sent": bucket["sent"], "bytes_received": bucket["recv"]},
                         **dict(_srum_path_details(bucket),
                                **({"user_sid": bucket["sid"]} if bucket["sid"] else {}))),
            app_name=app))
    return events


def _local_to_utc(ctx, value):
    """A time the machine wrote in its LOCAL clock, as UTC text by the
    case's zone (ExtractorContext.local_to_utc); None with no zone."""
    convert = getattr(ctx, "local_to_utc", None)
    return convert(value) if callable(convert) else None


# A network profile's DateLastConnected is a SYSTEMTIME in the machine's local
# clock (round D152-UBANOISE, #1)
CAVEAT_NETWORK_LOCAL = (
    "Windows stores a network's last-connection time in the computer's local clock; it is converted to "
    "UTC with the case's time zone.")
CAVEAT_NETWORK_KEY = (
    "The case records no time zone, so the network's local last-connection time cannot be placed; the "
    "profile key's last-write time is used, which is an upper bound: read it as 'at or before'.")


def _network_key(guid, fallback) -> str:
    g = str(guid or "").strip().strip("{}").lower()
    return g or "name:" + str(fallback or "").strip().lower()


def _merge_network(nets, key, row):
    """Fold one record of a network into its entry: the name and the times
    the profile holds, every gateway MAC its signatures hold, every rowid."""
    net = nets.get(key)
    if net is None:
        net = nets[key] = {"guid": "", "name": "", "macs": [], "created": None, "last": None,
                           "written": None, "rowids": [], "table": row["table"]}
    for field in ("guid", "name"):
        if row.get(field) and not net[field]:
            net[field] = row[field]
    if row.get("mac") and row["mac"] not in net["macs"]:
        net["macs"].append(row["mac"])
    for field, pick in (("created", min), ("last", max), ("written", max)):
        value = normalize_ts(row.get(field)) if row.get(field) else None
        if value:
            net[field] = pick(net[field], value) if net[field] else value
    net["rowids"].extend(row["rowids"])


def _network_list_rows(ctx):
    """The Network_list fallback joined the way the collector writes it
    (Regclaw: one row per registry VALUE): a Profiles key's values (its
    subkey is the profile GUID; ProfileName, DateCreated, DateLastConnected)
    and a Signatures key's values (FirstNetwork, DefaultGatewayMac and the
    ProfileGuid that ties it to its profile) - one entry per network
    (round D152-UBANOISE review, #1)."""
    has = lambda c: ctx.pool.has_column("registry", "Network_list", c)
    cols = ["subkey", "name", "data", "decoded", "network_name", "connection_date", "gateway_mac"]
    picked = ", ".join(c if has(c) else "NULL" for c in cols)
    keys = {}
    for row in _rows(ctx, "registry", "SELECT rowid, %s FROM Network_list" % picked):
        rowid, subkey, name, data, decoded, net_name, conn_date, mac = row
        k = keys.setdefault(str(subkey or ""), {"values": {}, "rowids": [], "name": "", "date": "", "mac": ""})
        k["rowids"].append(rowid)
        k["values"][str(name or "").strip().lower()] = decoded if decoded not in (None, "") else data
        k["name"] = k["name"] or (net_name or "")
        k["date"] = k["date"] or (conn_date or "")
        k["mac"] = k["mac"] or (mac or "")
    out = []
    for subkey, k in keys.items():
        values = k["values"]
        if "profileguid" in values:          # a Signatures key
            out.append({"guid": values.get("profileguid"), "name": values.get("firstnetwork") or k["name"],
                        "mac": k["mac"], "created": None, "last": None, "written": None,
                        "rowids": k["rowids"], "table": "Network_list", "fallback": k["name"]})
        else:                                # a Profiles key: its subkey is the GUID
            created = values.get("datecreated")
            out.append({"guid": subkey if ("profilename" in values or "datelastconnected" in values) else "",
                        "name": values.get("profilename") or values.get("description") or k["name"],
                        "mac": k["mac"], "created": created if normalize_ts(created) else None,
                        "last": k["date"] or None, "written": None, "rowids": k["rowids"],
                        "table": "Network_list", "fallback": k["name"] or subkey})
    return out


def network_profiles(ctx, rules) -> List[BehaviorEvent]:
    """One event per network (round D152-UBANOISE, #1, and its review).

    NetworkProfiles holds one row per profile and signature, so a network
    seen through two gateways is two rows: they are one event, by its
    profile GUID. Network_list holds one row per registry VALUE (about a
    dozen per profile, the profile and its signature on different keys): it
    is read only when the case has no NetworkProfiles rows, and joined the
    way the collector writes it, one event per network there too. The
    profile's DateLastConnected is the machine's LOCAL time: it is converted
    to UTC with the case's zone, never read as UTC. With no zone, the profile
    key's last write (UTC, an upper bound) stands in and the sentence says
    'at or before'; with neither, the event has no time."""
    rule = rules[0]
    events = []
    actor = ("System", "Windows", "recorded in the network list")
    nets = {}
    if ctx.pool.has_table("registry", "NetworkProfiles"):
        cols = ["profile_guid", "profile_name", "gateway_mac", "date_created", "date_last_connected",
                "last_written", "time_basis", "description"]
        picked = ", ".join(c if ctx.pool.has_column("registry", "NetworkProfiles", c) else "NULL" for c in cols)
        for row in _rows(ctx, "registry", "SELECT rowid, %s FROM NetworkProfiles" % picked):
            rowid, guid, name, mac, created, last, written, basis, desc = row
            _merge_network(nets, _network_key(guid, name or desc), {
                "guid": guid, "name": name or desc, "mac": mac, "created": created, "last": last,
                "written": written, "rowids": [rowid], "table": "NetworkProfiles"})
    if not nets and ctx.pool.has_table("registry", "Network_list"):
        for row in _network_list_rows(ctx):
            _merge_network(nets, _network_key(row["guid"], row["fallback"]), row)
    for p in nets.values():
        if not p["name"]:
            continue
        caveat = CAVEAT_NETWORK_LOCAL
        ts = _local_to_utc(ctx, p["last"]) if p["last"] else None
        basis = "local time (DateLastConnected), converted to UTC" if ts else ""
        bound = False
        if ts is None and p["written"]:
            ts, basis, caveat, bound = normalize_ts(p["written"]), "key upper bound", CAVEAT_NETWORK_KEY, True
        if ts is None:
            caveat = ""
        details = {"network": p["name"], "gateway_mac": ", ".join(p["macs"]), "provider": "NetworkList",
                   "time_basis": basis}
        if p["guid"]:
            details["profile_guid"] = p["guid"]
        first = _local_to_utc(ctx, p["created"]) if p["created"] else None
        if first:
            details["first_connected"] = first
        if p["last"]:
            details["last_connected_local"] = normalize_ts(p["last"])
        if bound:
            when = " at or before {} (the case records no time zone; the profile's last write bounds it)".format(ts)
        elif ts is None and p["last"]:
            when = " (its local time cannot be placed: the case records no time zone)"
        else:
            when = ""
        rowids = p["rowids"]
        events.append(_mk(
            rule, ctx, ts, actor,
            "The computer {}connected to the network '{}'{}".format(
                "last " if p["last"] or p["written"] else "", p["name"], when),
            [EvidenceRef(db="registry", table=p["table"], rowids=rowids[:50], count=len(rowids))],
            caveat=caveat,
            # the record's writer (round UBA-R2, R2-6): Windows' Network List
            # Service writes the profile when the machine joins a network
            details=details))
    return events


def driver_binaries(ctx, rules) -> List[BehaviorEvent]:
    """Unsigned drivers are reported individually (suspicious); signed ones
    are aggregated into a single routine summary."""
    rule = rules[0]
    events = []
    signed_rowids = []
    for rowid, name, signed, last_write in _rows(
            ctx, "amcache",
            "SELECT rowid, driver_name, driver_signed, driver_last_write_time "
            "FROM InventoryDriverBinary"):
        is_signed = str(signed).strip() in ("1", "True", "true", "yes")
        if is_signed:
            signed_rowids.append(rowid)
            continue
        ts = normalize_ts(last_write)
        events.append(_mk(
            rule, ctx, ts, ("", "", ""),
            "An UNSIGNED hardware driver '{}' is present — unsigned drivers "
            "can be used to bypass security and deserve review".format(
                description.app_display_name(name)),
            [EvidenceRef(db="amcache", table="InventoryDriverBinary",
                         rowids=[rowid], count=1)],
            severity=SEV_SUSPICIOUS, details={"driver": name}))
    if signed_rowids:
        events.append(_mk(
            rule, ctx, None, ("System", "Windows", "driver inventory (amcache)"),
            "{} digitally-signed hardware drivers are installed (normal)".format(
                len(signed_rowids)),
            [EvidenceRef(db="amcache", table="InventoryDriverBinary",
                         rowids=signed_rowids[:50], count=len(signed_rowids))],
            count=len(signed_rowids)))
    return events


# Folders under ProgramData that only SYSTEM and administrators can write, by
# Microsoft's own ACLs (round D152-UBA6A, #1): a file there is not in a
# user-writable place. Each the folder's path under ProgramData (on the case's
# system drive, or written %ProgramData%), then one version folder and,
# optionally, an architecture folder, then the file itself - never a name
# alone, never a '.' or '..' folder.
RESTRICTED_PROGRAMDATA = (
    "microsoft\\windows defender\\platform",
)


# Files an administrator's installer writes under ProgramData, each by its
# full path there (round D152-UBA6A, #1): the Visual Studio Installer's WMI
# provider, which it registers in HKLM's Autorecover MOFs list.
KNOWN_PROGRAMDATA_FILES = (
    "microsoft\\visualstudio\\setupwmi\\microsoft.visualstudio.setup.management.mof",
)


def _paths_short_names() -> dict:
    from uba.engine import path_geometry as _geometry
    return _geometry._SHORT_NAMES


def _restricted_rx(ctx):
    from uba.engine.extractors import logs as _logs
    drive = _logs._system_drive(ctx) if ctx is not None else "c:"
    root = "(?:{}|%programdata%|%allusersprofile%)".format(re.escape(drive + "\\programdata"))
    folders = "|".join(re.escape(f) for f in RESTRICTED_PROGRAMDATA)
    files = "|".join(re.escape(f) for f in KNOWN_PROGRAMDATA_FILES)
    part = r"(?!\.\.?(?:\\|$))[^\\;\"\s]+"
    return re.compile(r"(?<![\w:]){}\\(?:(?:{})\\{}\\(?:(?:x86|x64|arm64)\\)?{}|(?:{}))(?![^;\"\s]*\\)".format(
        root, folders, part, part, files), re.I)


# An 8.3 short name ('PROGRA~3', 'APPDAT~1'): a whole folder or file name,
# a base of at most six characters, '~' and a number, an extension of at
# most three (round D152-UBA6A re-review, #4). The ones path_geometry knows
# are written long first (_long_names); any other says nothing about where
# it points, so it earns no exemption, and is no reason for red by itself.
_SHORT_NAME = re.compile(r"(?:^|(?<=[\\\s\"'=:]))[^\\\s\"'~.]{1,6}~\d{1,6}(?:\.[^\\\s\"'.~]{1,3})?"
                         r"(?=[\\\s\"',;]|$)")
_KNOWN_SHORT = re.compile(r"(?i)(?:^|(?<=[\\\s\"'=:]))({})(?=[\\\s\"',;]|$)".format(
    "|".join(re.escape(k) for k in sorted(_paths_short_names(), key=len, reverse=True))))


# At a drive's root DOCUME~1 is 'Documents and Settings' (the junction to
# the profiles), anywhere else the Documents folder; APPLIC~1 is the
# profile's 'Application Data' junction (round D152-UBA6D, #3). Read here
# only: path_geometry's own reading is left as its callers rely on it.
_JUNCTION_SHORT = {"docume~1": "documents and settings", "applic~1": "application data"}


def _long_names(text) -> str:
    """The short folder names path_geometry knows, written long
    (DOCUME~1 at a drive's root as 'Documents and Settings')."""
    def long(m):
        short = m.group(1).lower()
        before = m.string[max(0, m.start() - 3):m.start()]
        if short == "applic~1" or (short == "docume~1" and (before[-1:] == "\\" and before[-2:-1] == ":")):
            return _JUNCTION_SHORT[short]
        return _paths_short_names()[short]
    return _KNOWN_SHORT.sub(long, text)


def _writable_words(low) -> bool:
    # the profiles' old names (Documents and Settings, Application Data,
    # Local Settings) are the same folders (round D152-UBA6D, #3)
    return bool("appdata" in low or "\\temp\\" in low or "/temp/" in low
                or "programdata" in low or "\\downloads" in low
                or "\\documents and settings\\" in low or "\\application data\\" in low
                or "\\local settings\\" in low
                or ("\\users\\" in low and "\\appdata" not in low
                    and "system32" not in low))


# The log file a program writes, named after its own log switch: the one
# argument path that never runs (round D152-UBA6A review, #2). Firefox's
# background update task (--MOZ_LOG_FILE) and NVIDIA's container (-f) write
# theirs to ProgramData. Never for a script host or library loader, whose
# every argument can run, and never for a program in %windir% or named
# with no folder: Windows' own programs read a file after such a switch
# (netsh -f runs it as a script; the re-review, #2).
_LOG_EXTENSIONS = (".log", ".moz_log", ".etl")
_LOG_FLAGS = ("--moz_log_file", "--log", "-log", "--log-file", "--logfile", "-f")
_LOADERS = ("rundll32", "regsvr32", "mshta", "wscript", "cscript", "powershell", "powershell_ise", "pwsh",
            "cmd", "msiexec", "msbuild", "installutil", "regasm", "regsvcs", "odbcconf", "forfiles",
            "conhost", "bash", "wsl", "python", "pythonw", "node", "java", "javaw", "netsh")
_ARGUMENT = re.compile(r'"([^"]*)"|(\S+)')
# a token that names a path: a drive, a share, a %VARIABLE% or a rooted
# folder, slashes either way (review #6)
_PATH_TOKEN = re.compile(r"(?:^|[=:])(?:[a-z]:\\|\\\\|%[a-z_]+%\\|\\[^\\\s]+\\)")


def _command_parts(ctx, command):
    """A command as (its text, its program, its arguments): %VARIABLES%
    resolved from the evidence, slashes read as backslashes, the files of a
    ProgramData folder only SYSTEM and administrators write taken out; the
    program is the first token (command_program's reading of an unquoted
    path with spaces), each quoted argument kept whole."""
    raw = _expanded(ctx, command) if ctx is not None else str(command or "")
    text = _restricted_rx(ctx).sub(lambda m: m.group(0) if _SHORT_NAME.search(m.group(0)) else " ",
                                   _long_names(raw.replace("/", "\\")))
    program = _paths.command_program(text)
    if program:
        quoted = '"' + program + '"'
        rest = text.replace(quoted, " ", 1) if quoted in text else text.replace(program, " ", 1)
    else:
        tokens = _ARGUMENT.findall(text)
        if not tokens:
            return text, "", []
        program = tokens[0][0] or tokens[0][1]
        first = '"' + program + '"' if tokens[0][0] else program
        rest = text.replace(first, " ", 1)
    return text, program.strip(), [(q or b).strip() for q, b in _ARGUMENT.findall(rest)]


def _program_name(program) -> str:
    name = str(program or "").replace("/", "\\").rstrip("\\").split("\\")[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _in_windows(ctx, program) -> bool:
    """A program in %windir% on the case's system drive, or named with no
    folder (found on the PATH, Windows' own folders first)."""
    from uba.engine.extractors import logs as _logs
    low = str(program or "").strip().strip('"').lower()
    if "\\" not in low:
        return True
    if low.startswith("..") or "\\.." in low:
        # a path that climbs out of its folder says nothing about where it
        # ends (round D152-UBA6D, #4)
        return True
    drive = _logs._system_drive(ctx) if ctx is not None else "c:"
    return low.startswith((drive + "\\windows\\", "%windir%", "%systemroot%")) or bool(_SHORT_NAME.search(low))


def _log_argument(previous, arg) -> bool:
    if not arg.endswith(_LOG_EXTENSIONS) or _SHORT_NAME.search(arg):
        return False
    return previous in _LOG_FLAGS or any(arg.startswith(f + "=") or arg.startswith(f + ":") for f in _LOG_FLAGS)


# A command/image path in one of these areas is user-writable — a common
# malware persistence tell when something auto-starts from there (round
# D152-UBA6A, #1 and its review):
#   - a file in a ProgramData folder Microsoft locks to SYSTEM and
#     administrators, or a known installer's file there, is not;
#   - a command is judged by its program and by every argument path but the
#     log file it names after its own log switch; a script host's or
#     loader's arguments are all judged;
#   - a value with no program in it (a list of files) is judged whole;
#   - a short name path_geometry knows is read long; any other is never a
#     trusted place, and no reason for red by itself.
def _is_user_writable_path(path, ctx=None) -> bool:
    if not path:
        return False
    text, program, args = _command_parts(ctx, path)
    if not program:
        return _writable_words(text.lower())
    if _writable_words(program.lower()):
        return True
    # a log switch's file is exempt only for a program outside %windir%
    # that is no loader (the re-review, #2)
    exempt = _program_name(program) not in _LOADERS and not _in_windows(ctx, program)
    previous = ""
    for arg in args:
        low = arg.lower()
        if "\\" in low and not (exempt and _log_argument(previous, low)) and _writable_words(low):
            return True
        previous = low
    return False


# Places in a profile no application installs itself to: a program there is
# never an installed application's own (round D152-UBA6A review, #1 and #5).
_NOT_AN_APP_HOME = ("\\temp\\", "\\tmp\\", "\\downloads\\", "\\desktop\\", "\\documents\\",
                    "\\inetcache\\", "\\temporary internet files\\", "\\content.outlook\\",
                    "\\start menu\\", "\\startup\\", "\\appdata\\local\\microsoft\\windows\\",
                    "\\appdata\\roaming\\microsoft\\windows\\")
_SHARED_PROFILES = ("public", "default", "default user", "all users")


def _install_roots(ctx) -> dict:
    """The folders the case itself records as installed (round D152-UBA6A
    re-review, #1), lower case, written long, no trailing backslash, each
    with the record that says so ({source, path, name, publisher}; round
    D152-UBA6D, #5): an Uninstall entry's InstallLocation and its
    UninstallString's folder (InstalledSoftware: the machine's Uninstall
    keys, the ones the parser reads), and AmCache's InventoryApplication
    RootDirPath. Read once per context."""
    kept = getattr(ctx, "_uba6a_install_roots", None)
    if kept is not None:
        return kept if isinstance(kept, dict) else {k: {} for k in kept}
    roots = {}

    def add(value, source="", name="", publisher=""):
        v = _long_names(_expanded(ctx, value).replace("/", "\\")).strip().strip('"').strip().rstrip("\\").lower()
        if v and "\\" in v and not _SHORT_NAME.search(v) and v not in roots:
            record = {"source": source, "path": str(value).strip()}
            if name:
                record["name"] = str(name)
            if publisher:
                record["publisher"] = str(publisher)
            roots[v] = record

    pool = getattr(ctx, "pool", None)
    if pool is not None:
        def column(table, db, name):
            try:
                return name if pool.has_column(db, table, name) else "NULL"
            except Exception:
                return "NULL"
        try:
            cols = [c for c in ("install_location", "uninstall_string")
                    if pool.has_column("registry", "InstalledSoftware", c)]
        except Exception:
            cols = []
        if cols:
            sql = "SELECT {}, {}, {} FROM InstalledSoftware".format(
                column("InstalledSoftware", "registry", "display_name"),
                column("InstalledSoftware", "registry", "publisher"), ", ".join(cols))
            for row in _rows(ctx, "registry", sql):
                name, publisher = row[0], row[1]
                for col, value in zip(cols, row[2:]):
                    if not value:
                        continue
                    if col == "uninstall_string":
                        program = _paths.command_program(_expanded(ctx, value))
                        if program and "\\" in program:
                            add(program.rsplit("\\", 1)[0], "Uninstall entry (UninstallString)", name, publisher)
                    else:
                        add(value, "Uninstall entry (InstallLocation)", name, publisher)
        try:
            has_app = pool.has_table("amcache", "InventoryApplication") and \
                pool.has_column("amcache", "InventoryApplication", "root_dir_path")
        except Exception:
            has_app = False
        if has_app:
            sql = "SELECT root_dir_path, {}, {} FROM InventoryApplication".format(
                column("InventoryApplication", "amcache", "name"),
                column("InventoryApplication", "amcache", "publisher"))
            for value, name, publisher in _rows(ctx, "amcache", sql):
                if value:
                    add(value, "AmCache InventoryApplication (RootDirPath)", name, publisher)
    try:
        setattr(ctx, "_uba6a_install_roots", roots)
    except Exception:
        pass
    return roots


def _installed_here(ctx, home, program):
    """The install record (_install_roots) that says the program's folder
    was installed, or None: a recorded folder inside the vendor folder
    `home` that is the program's own folder, or its parent when that parent
    lies strictly inside the vendor folder - a record of the bare vendor
    folder never vouches for a folder below it (round D152-UBA6D, #2)."""
    folder = program.rsplit("\\", 1)[0]
    parent = folder.rsplit("\\", 1)[0]
    vendor = home.rstrip("\\")
    roots = _install_roots(ctx)
    if folder in roots and (folder == vendor or folder.startswith(vendor + "\\")):
        return dict(roots[folder])
    if parent in roots and parent.startswith(vendor + "\\"):
        return dict(roots[parent])
    return None


def _profile_app_home(ctx, command) -> str:
    return _profile_app_install(ctx, command)[0]


def _profile_app_install(ctx, command):
    """(the application folder, the install record that earned it) or ('',
    None). The application folder in a user's profile a start-up command's
    program is installed in ('AppData\\Local\\<Vendor>' or
    'AppData\\Roaming\\<Vendor>', at least one vendor folder deep), or ''.

    Only where the case itself records the folder as installed
    (_installed_here: an Uninstall entry or AmCache's application record;
    the re-review, #1); without that, red stays red. A generic layout rule,
    never a list (round D152-UBA6A review, #1): the
    program on the case's system drive (or written %LOCALAPPDATA% /
    %APPDATA%) under one person's profile - never Public, Default or All
    Users - in a vendor folder (AppData\\Local\\Programs\\<App> where an
    installer puts per-user programs), not Temp, Downloads, the Desktop, a cache or
    the Startup folder, never in AppData's root; no short name; not a script
    host or library loader; and no second path outside that same vendor
    folder."""
    from uba.engine.extractors import logs as _logs
    if not command:
        return "", None
    text, program, args = _command_parts(ctx, command)
    low = program.lower().strip('"')
    if not low or _SHORT_NAME.search(low) or _program_name(low) in _LOADERS or "\\.." in low \
            or "\\.\\" in low:
        return "", None
    drive = re.escape(_logs._system_drive(ctx) if ctx is not None else "c:")
    m = re.match(r"^(?:{}\\users\\(?P<user>[^\\]+)\\appdata\\(?P<root>local|roaming)"
                 r"|%(?P<var>localappdata|appdata)%)\\(?:programs\\)?(?P<vendor>[^\\]+)\\.*[^\\]$".format(drive),
                 low)
    if not m or (m.group("user") or "") in _SHARED_PROFILES or m.group("vendor") == "programs":
        return "", None
    if any(word in "\\" + low + "\\" for word in _NOT_AN_APP_HOME):
        return "", None
    home = low[:m.end("vendor")] + "\\"
    for arg in args:
        a = arg.lower()
        # a relative '..' out of the folder, as much as an absolute path
        # outside it (the re-review, #3)
        if re.search(r"(?:^|[\\=:])\.\.(?:\\|$)", a):
            return "", None
        if _PATH_TOKEN.search(a):
            path = re.split(r"(?<=[=:])(?=[a-z]:\\|\\\\|%)", a)[-1]
            if not path.startswith(home) or "\\.." in path:
                return "", None
    record = _installed_here(ctx, home, low)
    if record is None:
        return "", None
    shown = program.strip('"')
    return shown[:m.end("vendor")], record


# the shell-folder values that start programs: the Startup folders, and only
# when redirected away from their default place (round UBA-R4, revisions 17
# and 17b, A6 and A5)
_STARTUP_VALUES = ("startup", "common startup")
_DEFAULT_STARTUP = re.compile(r"(?i)\\microsoft\\windows\\start menu\\programs\\startup\\?$")


def _starts_programs(location, program_name, command) -> bool:
    """Whether an AutoStartPrograms row is an auto-start at all: a User Shell
    Folders (or Shell Folders) value is one only for a Startup folder moved
    away from its default place; Pictures, Documents, SendTo, the Start
    Menu's own folders and the like start nothing."""
    loc = str(location or "").lower()
    if "shell folders" not in loc:
        return True
    if str(program_name or "").strip().lower() not in _STARTUP_VALUES:
        return False
    return not _DEFAULT_STARTUP.search(str(command or "").strip().strip('"'))


# the registry parser's roll-up of a user's own CLSID InprocServer32 that
# overrides the computer's: "HKU\<host>\<user> COM InprocServer32"
_COM_OVERRIDE = re.compile(r"(?i)^(?:HKU\\(?P<owner>.+?) )?COM InprocServer32$")


def _com_override(location):
    """The user a "COM InprocServer32" auto-start row's location names (its
    last step: 'alice' for HKU\\PC\\alice), "a user" when it names none, and
    None for any other location (round D152-COMRED)."""
    m = _COM_OVERRIDE.match(str(location or "").strip())
    if not m:
        return None
    owner = (m.group("owner") or "").rstrip("\\").split("\\")[-1].strip()
    return owner or "a user"


def autostart_programs(ctx, rules) -> List[BehaviorEvent]:
    """Persistence: programs set to auto-run at startup (Run/RunOnce/Startup).

    Explorer records in StartupApproved whether each entry is actually allowed
    to launch, and the parser stores that as `startup_state`. This used not to
    read it, so an entry the user had switched OFF was reported as
    "is set to run automatically at startup" - and escalated to suspicious if
    its path was user-writable. Six of 331 entries on the reference system are
    disabled, and a disabled entry is a different fact: persistence that was
    configured and is not currently live.

    Three states, and `unknown` is not "probably enabled": it means this
    autostart location is not one StartupApproved governs at all. That is 319
    of the 331, so treating unknown as disabled would be just as wrong.
    """
    rule = rules[0]
    events = []
    unplaced = 0               # per-user Run values no one profile places
    has_state = ctx.pool.has_column("registry", "AutoStartPrograms",
                                    "startup_state")
    # The write time the parser records for every row with a key, and what
    # kind of time it is (round CE48-2, readiness step 2): "value (txn log)"
    # is the value's own write, anything else the key's last write, an upper
    # bound said "at or before" with CAVEAT_KEY_TIME. A case parsed before
    # the columns existed reads them as NULL and its rows stay timeless.
    written = ", last_written" if ctx.pool.has_column("registry", "AutoStartPrograms",
                                                      "last_written") else ", NULL"
    basis_col = ", time_basis" if ctx.pool.has_column("registry", "AutoStartPrograms",
                                                      "time_basis") else ", NULL"
    sql = ("SELECT rowid, location, program_name, command"
           + (", startup_state, disabled_at" if has_state else ", NULL, NULL")
           + written + basis_col + " FROM AutoStartPrograms")
    for rowid, location, program_name, command, state, disabled_at, last_written, basis in _rows(
            ctx, "registry", sql):
        if not _starts_programs(location, program_name, command):
            continue
        name = program_name or description.app_display_name(command)
        state = str(state or "").strip().lower()
        where = location or "an autostart key"
        user_writable = _is_user_writable_path(command, ctx)
        # an application's own folder in the profile: worth a look, not red
        # (round D152-UBA6A review, #1)
        app_home, install_record = _profile_app_install(ctx, command) if user_writable else ("", None)
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        # a user's own CLSID registration overriding the computer's (the
        # parser's "COM InprocServer32" roll-up): nothing starts with Windows,
        # a program that uses the object for that user loads the DLL, and the
        # key time is the computer's registration's (round D152-COMRED)
        com = _com_override(location) if state != "disabled" else None
        if com is not None:
            clsid = str(program_name or "").split("!", 1)[0].strip()
            library = str(command or "").strip().strip('"')

        if com is not None:
            text = ("{}'s own registration of the COM object {} overrides the computer's, so a program "
                    "that uses it for {} loads '{}' (via {})".format(com, clsid, com, library, where))
            if app_home:
                text += (" - it runs from an application's own folder in the "
                         "user's profile ({}), which the user can write to".format(app_home))
            elif user_writable:
                text += (" - it runs from a user-writable location, which is a "
                         "common persistence trick")
            severity = (SEV_NOTABLE if app_home else SEV_SUSPICIOUS) if user_writable else None
        elif state == "disabled":
            text = ("The program '{}' is registered to run at startup (via {}) "
                    "but Windows has it switched OFF, so it does not "
                    "run".format(name, where))
            if disabled_at:
                text += " - disabled at {}".format(disabled_at)
            # Not escalated: a user-writable path that cannot launch is not the
            # live persistence the suspicious flag is meant to raise.
            severity = None
        else:
            # said as set to start, never as the application's own doing
            # (round UBA-R4, revision 12, R12-1)
            text = "'{}' is set to start with Windows (via {})".format(name, where)
            if app_home:
                text += (" - it runs from an application's own folder in the "
                         "user's profile ({}), which the user can write to".format(app_home))
            elif user_writable:
                text += (" - it runs from a user-writable location, which is a "
                         "common persistence trick")
            severity = (SEV_NOTABLE if app_home else SEV_SUSPICIOUS) if user_writable else None
        if when and com is not None:
            text += " - the computer-wide registration of this object was last written {}".format(when)
        elif when:
            text += " - its registry entry was written {}".format(when)
        details = {"program": name, "location": location, "command": command,
                   "startup_state": state or "unknown",
                   "disabled_at": disabled_at or ""}
        if com is not None:
            details["clsid"] = clsid
            details["library"] = library
        if app_home:
            details["profile_app_home"] = app_home
            details["install_record"] = install_record
        if state == "disabled" and disabled_at:
            # the time the sentence says, said in the view's zone (round D152-UBA6A, #2)
            text_time(details, normalize_ts(disabled_at) or disabled_at, str(disabled_at))
        if ts:
            details["time_basis"] = basis or ""
        # %APPDATA%/%LOCALAPPDATA%/%USERPROFILE%: an HKCU Run value records no
        # owner, so its program is placed only when the case has one profile
        # (review L1, the lead's ruling of 12-10: never guess the user); in a
        # system or service account's own hive it is that account's folder
        # (round CE48-3, carried item 4)
        if _PER_USER_VAR.search(str(command or "")):
            program, not_placed = _run_value_program(ctx, location, command)
            if program:
                details["program_path"] = program
            if not_placed:
                unplaced += 1

        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="registry", table="AutoStartPrograms",
                         rowids=[rowid], count=1)],
            severity=severity, caveat=caveat,
            details=details,
            app_name=description.app_display_name(library if com is not None else name)))
    if unplaced:
        notes = getattr(ctx, "coverage_notes", None)
        if isinstance(notes, dict):
            notes[rule["id"]] = (None, (
                "%d Run value%s name%s a per-user folder (%%APPDATA%%, %%LOCALAPPDATA%% or "
                "%%USERPROFILE%%) and record%s no owner; with %s user profiles on this machine "
                "%s program is not placed in any one user's folder (the user is never guessed)."
                % (unplaced, "" if unplaced == 1 else "s", "s" if unplaced == 1 else "",
                   "s" if unplaced == 1 else "", _profile_count_words(ctx),
                   "its" if unplaced == 1 else "their")))
    return events


_PER_USER_VAR = re.compile(r"(?i)%(appdata|localappdata|userprofile)%")
_PER_USER_FOLDER = {"appdata": "\\AppData\\Roaming", "localappdata": "\\AppData\\Local",
                    "userprofile": ""}


def _profile_folders(ctx):
    """The case's user profile folders (UserProfiles, human accounts only),
    distinct, as recorded."""
    cached = getattr(ctx, "_uba_profile_folders", None)
    if cached is not None:
        return cached
    folders = {}
    if ctx.pool.has_table("registry", "UserProfiles"):
        cols = [c for c in ("profile_image_path", "profile_path")
                if ctx.pool.has_column("registry", "UserProfiles", c)]
        if cols:
            for row in _rows(ctx, "registry", "SELECT user_sid, %s FROM UserProfiles" % ", ".join(cols)):
                sid = sid_utils.normalize_sid(row[0])
                if not sid or sid_utils.classify_sid(sid) != "human_candidate":
                    continue
                folder = next((str(f).strip().rstrip("\\/") for f in row[1:] if f and str(f).strip()), "")
                if folder:
                    folders.setdefault(folder.lower(), folder)
    out = sorted(folders.values())
    try:
        ctx._uba_profile_folders = out
    except Exception:
        pass
    return out


def _profile_count_words(ctx):
    n = len(_profile_folders(ctx))
    return "no" if n == 0 else str(n)


# The HKEY_USERS hives that belong to no person, by the owner labels the
# registry parsers write into a row's location (Artifacts_Collectors/
# user_identity.py SYSTEM_ACCOUNT_LABELS), and each account's own profile
# folder under the system drive: a per-user variable in such a hive is that
# account's folder, never a person's (round CE48-3, carried item 4). The live
# collector's SYSTEM HKCU is a parser round (the lead's ruling 6a).
_SYSTEM_HIVE_FOLDERS = {
    "(LocalSystem)": "Windows\\System32\\config\\systemprofile",
    "(.DEFAULT profile)": "Windows\\System32\\config\\systemprofile",
    "(LocalService)": "Windows\\ServiceProfiles\\LocalService",
    "(NetworkService)": "Windows\\ServiceProfiles\\NetworkService",
}


def _system_hive_folder(ctx, location):
    """The account's own profile folder when a Run value's location is a
    system or service account's hive (HKU\\(LocalSystem) ...), else ''."""
    text = str(location or "").lower()
    for label, folder in _SYSTEM_HIVE_FOLDERS.items():
        if "\\" + label.lower() in text:
            drive = str(getattr(ctx, "system_drive", "") or "c:").strip().rstrip(":\\")[:1] or "c"
            return drive.upper() + ":\\" + folder
    return ""


def _run_value_program(ctx, location, command):
    """(program, unplaced) of a Run value naming a per-user folder: in a
    system or service account's hive, that account's own folder; else the
    case's one profile folder, unplaced with none or several."""
    home = _system_hive_folder(ctx, location)
    if home:
        text = _PER_USER_VAR.sub(lambda m: home + _PER_USER_FOLDER[m.group(1).lower()], str(command))
        return _paths.command_program(text) or "", False
    program = _per_user_program(ctx, command)
    return program, not program


def _per_user_program(ctx, command):
    """The program a per-user Run command starts, in the case's one profile
    folder; '' when the case has none or several (never guessed)."""
    folders = _profile_folders(ctx)
    if len(folders) != 1:
        return ""
    home = folders[0]
    text = _PER_USER_VAR.sub(lambda m: home + _PER_USER_FOLDER[m.group(1).lower()], str(command))
    return _paths.command_program(text) or ""



def autostart_service(ctx, rules) -> List[BehaviorEvent]:
    """Persistence via services: services set to start automatically. Auto-start
    services whose executable lives outside the Windows/Program-Files system
    dirs are flagged individually; the rest are summarized."""
    rule = rules[0]
    if not ctx.pool.has_table("registry", "SystemServices"):
        return []
    events = []
    normal_rowids = []
    for rowid, svc, disp, start_type, image_path in _rows(
            ctx, "registry",
            "SELECT rowid, service_name, display_name, start_type, image_path "
            "FROM SystemServices"):
        if str(start_type).strip() not in ("0", "1", "2"):
            continue                      # not an auto-start service
        name = disp or svc or "a service"
        if _is_user_writable_path(image_path, ctx):
            events.append(_mk(
                rule, ctx, None, ("", "", ""),
                "The auto-start service '{}' runs from a user-writable location "
                "({}) — an unusual place for a service and a persistence red flag"
                .format(name, image_path),
                [EvidenceRef(db="registry", table="SystemServices",
                             rowids=[rowid], count=1)],
                severity=SEV_SUSPICIOUS,
                details={"service": name, "image_path": image_path}))
        else:
            normal_rowids.append(rowid)
    if normal_rowids:
        events.append(_mk(
            rule, ctx, None, ("System", "Windows", "the services registry"),
            "{} services are set to start automatically with Windows (normal "
            "system/software services)".format(len(normal_rowids)),
            [EvidenceRef(db="registry", table="SystemServices",
                         rowids=normal_rowids[:50], count=len(normal_rowids))],
            count=len(normal_rowids), severity=None))
    return events


# MUICache stores shell property keys, e.g. the executable path with a
# '.FriendlyAppName' / '.ApplicationCompany' suffix. Strip that suffix back
# to the real binary path so it can be deduped and folder-bucketed.
_MUICACHE_SUFFIX_RE = re.compile(
    r"\.(FriendlyAppName|ApplicationCompany|FriendlyTypeName)$", re.I)


def _clean_muicache_path(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    return _MUICACHE_SUFFIX_RE.sub("", str(path))


def amcache_file_presence(ctx, rules) -> List[BehaviorEvent]:
    """Programs that were PRESENT on / available to run from this computer,
    from the standard execution-inventory artifacts AmCache
    InventoryApplicationFile + InventoryApplicationShortcut and the shell
    MUICache. Timeless (their timestamps are compile dates / caches, not
    activity times), folder-aggregated, presence confidence, wording
    "was present / available to run" — never "executed".

    Completes the default-Windows execution-evidence set alongside
    ShimCache/UserAssist/BAM/Prefetch: none of these six may be omitted.
    """
    rule = rules[0]
    # bucket -> {table -> [rowids]}, plus sample program names per bucket
    buckets = defaultdict(lambda: {"refs": defaultdict(list), "names": [],
                                   "count": 0})

    def add(path, rowid, table, name):
        if not path:
            return
        label = description.folder_label(path, _case_rules(ctx))
        b = buckets[label]
        b["refs"][table].append(rowid)
        b["count"] += 1
        if len(b["names"]) < 8:
            disp = description.app_display_name(name or path)
            if disp not in b["names"]:
                b["names"].append(disp)

    if ctx.pool.has_table("amcache", "InventoryApplicationFile"):
        for rowid, name, path in _rows(
                ctx, "amcache",
                "SELECT rowid, name, lower_case_long_path "
                "FROM InventoryApplicationFile"):
            add(path or name, rowid, "InventoryApplicationFile", name)

    if ctx.pool.has_table("amcache", "InventoryApplicationShortcut"):
        for rowid, target in _rows(
                ctx, "amcache",
                "SELECT rowid, shortcut_target_path FROM InventoryApplicationShortcut"):
            add(target, rowid, "InventoryApplicationShortcut", target)

    if ctx.pool.has_table("registry", "MUICache"):
        seen = set()
        for rowid, app_path, app_name in _rows(
                ctx, "registry",
                "SELECT rowid, app_path, app_name FROM MUICache"):
            clean = _clean_muicache_path(app_path)
            if not clean:
                continue
            key = clean.lower()
            if key in seen:
                continue
            seen.add(key)
            add(clean, rowid, "MUICache", app_name or clean)

    events = []
    for label, b in buckets.items():
        # System-area programs attribute to System; user areas stay EMPTY
        # (presence is not an action a specific person took).
        actor = ("System", "Windows", "the programs live in the Windows / "
                 "installed-programs system area") \
            if "Windows system area" in label or "installed-programs" in label \
            else ("", "", "")
        evidence = [EvidenceRef(db=("amcache" if t.startswith("Inventory") else "registry"),
                                table=t, rowids=ids[:50], count=len(ids))
                    for t, ids in b["refs"].items()]
        events.append(_mk(
            rule, ctx, None, actor,
            "{} program{} in {} {} present on this computer and available to "
            "run (presence evidence only — no run times)".format(
                b["count"], "s" if b["count"] != 1 else "", label,
                "were" if b["count"] != 1 else "was"),
            evidence, confidence=CONF_PRESENCE, count=b["count"],
            caveat=CAVEAT_PRESENCE,
            details={"folder": label, "sample_programs": b["names"]}))
    return events


# The writer of SRUM's network connectivity records (the Network Connectivity
# usage provider, {DD6636C4-8929-4683-974E-22C046A43763}), as the network
# session's details.provider. A program's own network usage SRUM records is
# a different provider and never carries this one.
SRUM_CONNECTIVITY_PROVIDER = "SRUM network connectivity"


def duration_words(value) -> str:
    """A connected time in words (round UBA-R4, revision 17, H): a number of
    seconds (82897) as '23 h 1 min'; a string the parser already wrote in
    words ('1m 29s') as it is."""
    s = str(value).strip() if value is not None else ""
    if not s:
        return ""
    try:
        seconds = int(float(s))
    except ValueError:
        return s
    if seconds < 60:
        return "{} s".format(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours and minutes:
        return "{} h {} min".format(hours, minutes)
    if hours:
        return "{} h".format(hours)
    return "{} min".format(minutes)


def srum_network_sessions(ctx, rules) -> List[BehaviorEvent]:
    """Machine network-online sessions from SRUM (srum_network_connectivity).
    connected_time is already a human string like '1m 29s'. System-level
    network presence — shows the computer was connected to a network."""
    rule = rules[0]
    events = []
    for rowid, ts, app_name, user_name, connected_time, connect_start in _rows(
            ctx, "srum",
            "SELECT rowid, timestamp, app_name, user_name, connected_time, "
            "connect_start_time FROM srum_network_connectivity"):
        start = normalize_ts(connect_start) or normalize_ts(ts)
        dur = duration_words(connected_time)
        text = "The computer was connected to a network"
        if dur:
            text += " for {}".format(dur)
        events.append(_mk(
            rule, ctx, start,
            ("System", "Windows", "recorded by the system resource monitor (SRUM)"),
            text,
            [EvidenceRef(db="srum", table="srum_network_connectivity",
                         rowids=[rowid], count=1)],
            # the record's writer as a key (round UA, round 11, R11-6): SRUM's
            # own network connectivity provider, which the Windows list's
            # self_records may name provider-only (it records no event ID)
            details={"connected_time": str(connected_time).strip() if connected_time else "",
                     "provider": SRUM_CONNECTIVITY_PROVIDER}))
    return events


def device_present(ctx, rules) -> List[BehaviorEvent]:
    """Hardware/peripherals seen by this computer (AmCache device inventory),
    aggregated by device class. Timeless, EMPTY actor (device inventory is
    not an action by a person). Highlights removable/communication classes
    (usb, bluetooth, net) which matter for data movement."""
    rule = rules[0]
    # Only classes that indicate data movement / peripherals a reviewer cares
    # about — internal hardware (processor, system, hidclass, volume…) is noise.
    _INTERESTING = {"usb", "bluetooth", "net", "wpd", "diskdrive", "media",
                    "image", "printqueue", "modem", "usbstor"}
    buckets = defaultdict(list)
    if ctx.pool.has_table("amcache", "InventoryDevicePnp"):
        for rowid, cls, model in _rows(
                ctx, "amcache",
                "SELECT rowid, class, model FROM InventoryDevicePnp"):
            cls_l = str(cls or "other").lower()
            if cls_l not in _INTERESTING:
                continue
            buckets[(cls_l, "InventoryDevicePnp")].append((rowid, model))
    events = []
    for (cls, table), items in buckets.items():
        rowids = [r for r, _ in items]
        names = [m for _, m in items if m][:6]
        severity = "notable" if cls in ("usb", "bluetooth", "usbstor") else rule["severity"]
        friendly = {"usb": "USB", "net": "network", "wpd": "portable/media",
                    "diskdrive": "disk-drive", "printqueue": "printer",
                    "usbstor": "USB storage"}.get(cls, cls)
        n = len(items)
        plural = n != 1
        if cls == "usbstor":
            # USB storage the inventory records as present: never folded
            # into Windows' own devices (round UBA-R4, revision 21, item 11)
            text = "{} USB storage device{} {} present".format(n, "s" if plural else "", "were" if plural else "was")
        else:
            text = "{} {} device{} {} connected to or installed on this computer".format(
                n, friendly, "s" if plural else "", "were" if plural else "was")
        events.append(_mk(
            rule, ctx, None, ("", "", ""),
            text,
            [EvidenceRef(db="amcache", table=table, rowids=rowids[:50],
                         count=len(rowids))],
            severity=severity, count=len(items),
            details={"class": cls, "sample_models": names}))
    return events

# --------------------------------------------------------------------- #
#  Behaviours the parsers collect that no rule used to read
#
#  Each of these reads a table that held rows in a real case while the
#  timeline showed nothing from it. Three of them also retire an entry from
#  `requires_collection` - the list the coverage panel shows as "Crow-Eye has
#  no parser for this" - which had gone stale and was telling examiners the
#  tool could not see things it now collects.
# --------------------------------------------------------------------- #


def _per_user_clsids(ctx):
    """{clsid (lower case, no braces): its per-user in-process server, ""
    when none is written} for every CLSID registered in a user's own classes
    (HKCU or UsrClass, clsid_inprocserver32), or {} when the table is absent."""
    out = {}
    if not ctx.pool.has_table("registry", "clsid_inprocserver32"):
        return out
    decoded = ctx.pool.has_column("registry", "clsid_inprocserver32", "data_decoded")
    for hive, key, data, dec in _rows(ctx, "registry",
                                      "SELECT hive, key_path, data, {} FROM clsid_inprocserver32".format(
                                          "data_decoded" if decoded else "NULL")):
        h = str(hive or "").strip().upper()
        k = str(key or "").replace("/", "\\")
        if not (h in ("HKCU", "HKEY_CURRENT_USER", "USRCLASS") or "usrclass" in k.lower()):
            continue
        import re as _re
        m = _re.search(r"CLSID\\\{?([0-9A-Fa-f-]{36})\}?", k, _re.I)
        if not m:
            continue
        out[m.group(1).lower()] = str(dec or data or "")
    return out


def scheduled_tasks(ctx, rules) -> List[BehaviorEvent]:
    """Task registration and last-run, from TaskCache.

    Serves two rules: `scheduled_task_registered` (when the task was created -
    filled on all 286 rows of the reference system) and `scheduled_task_run`
    (its last run, on 190 of them). Both are per-task times stored by the
    scheduler itself, not a key's write time, so neither carries the
    upper-bound hedge.

    Scheduled tasks are the classic persistence mechanism the timeline had no
    rule for at all, and "Scheduled task creation" was still sitting in
    requires_collection as something Crow-Eye could not see.
    """
    by_id = {r["id"]: r for r in rules}
    reg_rule = by_id.get("scheduled_task_registered")
    run_rule = by_id.get("scheduled_task_run")
    # A COM-handler task records no command: the parser keeps its handler's
    # CLSID and the server that CLSID resolves to (round UA, round 11, R11-6).
    # Cases parsed before the columns existed read them as NULL.
    clsid_col = _owner_column(ctx, "registry", "ScheduledTasks", "handler_clsid")
    server_col = _owner_column(ctx, "registry", "ScheduledTasks", "handler_path")
    # per-user registrations of a CLSID (HKCU, the user's UsrClass hive):
    # they take precedence over the machine's (round 12, R12-9)
    per_user = _per_user_clsids(ctx)
    events = []
    for rowid, path, command, args, ctxt, registered, last_run, result, clsid, server in _rows(
            ctx, "registry",
            "SELECT rowid, task_path, command, arguments, run_context, "
            "task_registered, last_run, last_result, {}, {} "
            "FROM ScheduledTasks".format(clsid_col, server_col)):
        name = (path or "").rstrip("\\").split("\\")[-1] or path or "a task"
        runs_as = ctxt or "an unnamed account"
        shown = _expanded(ctx, command)
        handler = {}
        if clsid:
            handler["handler_clsid"] = str(clsid)
            if server:
                handler["handler_path"] = _expanded(ctx, server)
            user_server = per_user.get(str(clsid).strip().strip("{}").lower())
            if user_server is not None:
                handler["handler_user_path"] = (_expanded(ctx, user_server) or user_server
                                                or "a per-user registration with no server written")
        runs = shown or (handler.get("handler_path") and
                         "the COM handler " + handler["handler_path"])
        user_writable = _is_user_writable_path(shown or command or handler.get("handler_path"), ctx)
        # an application's own folder in the profile: worth a look, not red
        # (round D152-UBA6A review, #1)
        app_home, install_record = _profile_app_install(ctx, shown or command or handler.get("handler_path")) \
            if user_writable else ("", None)
        if app_home:
            # the install record that earned it (round D152-UBA6D, #5)
            handler = dict(handler, profile_app_home=app_home, install_record=install_record)

        if reg_rule and normalize_ts(registered):
            text = ("The scheduled task '{}' was registered on this computer, "
                    "to run {} as {}".format(
                        name, runs or "a command", runs_as))
            if app_home:
                text += (" - it runs a program from an application's own folder in the "
                         "user's profile ({}), which the user can write to".format(app_home))
            elif user_writable:
                text += (" - it runs a program from a user-writable location, "
                         "which is a common persistence trick")
            events.append(_mk(
                reg_rule, ctx, normalize_ts(registered), ("", "", ""), text,
                [EvidenceRef(db="registry", table="ScheduledTasks",
                             rowids=[rowid], count=1)],
                severity=(SEV_NOTABLE if app_home else SEV_SUSPICIOUS) if user_writable else None,
                details=dict({"task": name, "task_path": path, "command": shown,
                              "arguments": args or "", "run_context": ctxt or ""}, **handler),
                app_name=description.app_display_name(shown or name)))

        if run_rule and normalize_ts(last_run):
            text = ("The scheduled task '{}' ran, as {}".format(name, runs_as))
            if str(result or "").strip() not in ("", "0", "0x0"):
                text += " - it finished with result {}".format(result)
            events.append(_mk(
                run_rule, ctx, normalize_ts(last_run), ("", "", ""), text,
                [EvidenceRef(db="registry", table="ScheduledTasks",
                             rowids=[rowid], count=1)],
                details=dict({"task": name, "task_path": path,
                              "command": shown, "last_result": result or ""}, **handler),
                app_name=description.app_display_name(shown or name)))
    return events


def defender_exclusion(ctx, rules) -> List[BehaviorEvent]:
    """Paths, processes and extensions Windows Defender was told to ignore.

    Stated as what the registry holds, deliberately. An exclusion is equally
    the work of an administrator setting up a forensics workstation and of an
    attacker clearing a path for a payload - on the reference system it is FTK
    Imager, excluded by the examiner. The rule describes; the analyst judges.
    """
    rule = rules[0]
    events = []
    # One event per exclusion (round D152-UBANOISE, #11): the same exclusion
    # read from several places (the local key and the policy key, a key
    # parsed twice) is one, holding every row. Its time is when the key was
    # last written - an upper bound, never the moment it was set - so the
    # sentence says "set at or before", and the event is the exclusion being
    # present, not an act at that time.
    found = {}
    for rowid, kind, value, source, key_path, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, exclusion_type, value, source, key_path, "
            "last_written, time_basis FROM DefenderExclusions"):
        key = (str(kind or "item").strip().lower(), str(value or "").strip().lower())
        ts = normalize_ts(last_written)
        exact = str(basis or "").strip() == BASIS_EXACT
        item = found.get(key)
        if item is None:
            found[key] = {"kind": kind, "value": value, "rowids": [rowid], "sources": [source or ""],
                          "key_path": key_path or "", "ts": ts, "basis": basis or "", "exact": exact}
            continue
        item["rowids"].append(rowid)
        if (source or "") not in item["sources"]:
            item["sources"].append(source or "")
        # the earliest upper bound is the tightest; an exact time wins
        if ts and (not item["ts"] or (exact and not item["exact"])
                   or (exact == item["exact"] and ts < item["ts"])):
            item.update(ts=ts, basis=basis or "", exact=exact, key_path=key_path or item["key_path"])
    for item in found.values():
        ts = item["ts"]
        if ts and item["exact"]:
            when, caveat = " (set at {})".format(ts), ""
        elif ts:
            when, caveat = " (set at or before {})".format(ts), CAVEAT_KEY_TIME
        else:
            when, caveat = "", ""
        text = ("Windows Defender is set to ignore the {} '{}'{}"
                .format(str(item["kind"] or "item").lower(), item["value"] or "(unnamed)", when))
        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="registry", table="DefenderExclusions",
                         rowids=item["rowids"], count=len(item["rowids"]))],
            caveat=caveat,
            details={"exclusion_type": item["kind"], "value": item["value"],
                     "source": item["sources"][0], "sources": item["sources"],
                     "key_path": item["key_path"], "time_basis": item["basis"],
                     "present_at": True}))
    return events


def security_posture_changed(ctx, rules) -> List[BehaviorEvent]:
    """Security settings that differ from the Windows default.

    Only rows the parser assessed as `changed` - a machine at its defaults
    produces no events here, which is the healthy answer and is exactly what
    the reference system gives. The fixture carries a changed row so this rule
    is seen to fire.
    """
    rule = rules[0]
    events = []
    for rowid, setting, raw, decoded, default, meaning, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, setting, value_raw, value_decoded, default_value, "
            "meaning, last_written, time_basis FROM SecurityPosture "
            "WHERE assessment = 'changed'"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        shown = decoded or raw
        text = ("The security setting '{}' is set to '{}', not the Windows "
                "default of '{}'{}{}".format(
                    setting, shown, default,
                    " - " + meaning if meaning else "",
                    " (" + when + ")" if when else ""))
        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="registry", table="SecurityPosture",
                         rowids=[rowid], count=1)],
            caveat=caveat,
            details={"setting": setting, "value": shown,
                     "default": default, "time_basis": basis or ""}))
    return events


def file_association_choice(ctx, rules) -> List[BehaviorEvent]:
    """Which program a user chose to open a file type with.

    Named for the artifact, not the technique. A UserChoice entry is how
    Windows records an ordinary "always open with" decision - all 181 on the
    reference system are exactly that - and calling the rule a hijack would put
    a verdict on the analyst's screen before they had looked.

    ONLY `UserChoice` rows. `file_exts` also holds `OpenWithList`, which is
    just the "Open with" menu and says nothing about the handler in force - on
    the reference system that is most of the 408 rows, so treating the two
    alike would report hundreds of hijacks where there are none.

    Retires "File-type hijacking (UserChoice)" from requires_collection.
    """
    rule = rules[0]
    events = []
    for rowid, user, ext, progid, key_path, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, user_name, extension, progid, key_path, "
            "last_written, time_basis FROM file_exts "
            "WHERE choice_type = 'UserChoice'"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        actor = _hive_actor(ctx, "the file-type choice record", user)
        who = actor[1] if actor[0] == "User" else (user or "a user")
        text = ("{} chose '{}' as the program that opens '{}' files{}"
                .format(who, progid or "(unnamed)", ext or "(unknown)",
                        " " + when if when else ""))
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="file_exts",
                         rowids=[rowid], count=1)],
            caveat=caveat,
            details={"extension": ext, "handler": progid, "user": who,
                     "time_basis": basis or ""}))
    return events


def com_inprocserver(ctx, rules) -> List[BehaviorEvent]:
    """CLSIDs whose in-process server points at a DLL.

    Named for the artifact, not the technique that abuses it - the same rule
    the table names follow (`clsid_inprocserver32`, not "com_hijack"). The
    sentence describes what the registry holds and lets the analyst judge.

    In particular it does NOT escalate on a user-writable path alone. Every
    per-user COM registration lives under AppData, so that test marks ordinary
    software as suspicious: on the reference system it flagged a WPS Office
    shell extension and the Python launcher, which is two false positives out
    of two rows. The location is reported as a fact instead.

    The same key stores `ThreadingModel`, so a row whose data reads "Apartment"
    is not a path at all - the parser learned to ask for the default value by
    name, and this keeps that distinction rather than reporting a threading
    model as a loaded library.
    """
    rule = rules[0]
    events = []
    has_decoded = ctx.pool.has_column("registry", "clsid_inprocserver32",
                                      "data_decoded")
    sql = ("SELECT rowid, hive, key_path, name, data"
           + (", data_decoded" if has_decoded else ", NULL")
           + " FROM clsid_inprocserver32")
    for rowid, hive, key_path, name, data, decoded in _rows(ctx, "registry", sql):
        path = decoded or data or ""
        if not path or "\\" not in path:
            continue              # ThreadingModel and friends, not a DLL path
        per_user = _is_user_writable_path(path, ctx)
        text = ("The COM object {} loads the library '{}' in-process ({})"
                .format(name or "(unnamed CLSID)", path, hive or "registry"))
        if per_user:
            text += (" - the library sits in a per-user, writable location, "
                     "which is normal for software installed by a user and is "
                     "also where COM hijacking puts a DLL")
        events.append(_mk(
            rule, ctx, None, ("", "", ""), text,
            [EvidenceRef(db="registry", table="clsid_inprocserver32",
                         rowids=[rowid], count=1)],
            # the hive as a key (round UA's third review): a registration in
            # the user's own hive is never Windows' (the full edition's reading of the user's hive)
            details={"clsid": name, "library": path, "key_path": key_path or "",
                     "user_writable_path": bool(per_user), "hive": str(hive or "")},
            app_name=description.app_display_name(path)))
    return events


_FEATURE_USAGE_WORDS = {
    "AppLaunch": "{who} started {app} from the taskbar {n} times",
    "AppSwitched": "{who} switched to {app} on the taskbar {n} times",
    "ShowJumpView": "{who} opened {app}'s jump list {n} times",
    "AppBadgeUpdated": "{app} showed a notification badge on {who}'s taskbar {n} times",
    "TrayButtonClicked": "{who} clicked the taskbar's {app} button {n} times",
}


def feature_usage(ctx, rules) -> List[BehaviorEvent]:
    """Explorer's own per-application usage counters."""
    rule = rules[0]
    events = []
    for rowid, user, usage_type, program, count, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, user_name, usage_type, program, count, "
            "last_written, time_basis FROM FeatureUsage"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        actor = _hive_actor(ctx, "the Explorer usage counter", user)
        who = actor[1] if actor[0] == "User" else (user or "a user")
        # a Store app by its friendly name, never its app id (round UBA-R4,
        # revision 7, ruling 8 b)
        shown = (description.aumid_display_name(program) or description.package_display_name(program)
                 or program) if program else ""
        resolved = _known_folder_path(program)
        app = "'{}'".format(shown) if shown else "an unnamed program"
        if str(usage_type or "") == "ShowJumpView" and shown:
            # a possessive names the app plainly, never "'X''s" nor a Known
            # Folder GUID: a path by its program's name (round UBA-R4,
            # revision 25, L16)
            app = _program_word(resolved or shown)
        n = count if count is not None else "some"
        pattern = _FEATURE_USAGE_WORDS.get(str(usage_type or ""))
        if pattern:
            times = "once" if n == 1 else ("twice" if n == 2 else "{} times".format(n))
            text = pattern.format(n=n, app=app, who=who).replace("{} times".format(n), times)
        else:
            text = "Explorer counted {} {} for {}, for {}".format(
                n, str(usage_type or "interactions").replace("_", " "), app, who)
        if when:
            text += " (counted " + when + ")"
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="FeatureUsage",
                         rowids=[rowid], count=1)],
            caveat=caveat,
            details=dict({"program": program, "usage_type": usage_type,
                          "count": count, "user": who, "time_basis": basis or ""},
                         **({"program_path": resolved} if resolved else {})),
            app_name=description.app_display_name(program)))
    return events


# a browser writing its own jump list, said as the browser's (the slim
# edition's words: no account named)
_JUMP_LIST_BROWSERS = {"chrome.exe": "Chrome", "msedge.exe": "Microsoft Edge"}


def _jump_list_words():
    """(the browsers, the words) of a browser's own jump-list write:
    Crow-Eye Sentinel's where it is present, else the slim edition's."""
    who_drove = private_module("who_drove")
    if who_drove is None:
        return _JUMP_LIST_BROWSERS, lambda browser, _who: (
            "{} updated its jump list (its recent and pinned items)".format(
                _JUMP_LIST_BROWSERS.get(browser, browser)))
    return who_drove.JUMP_LIST_BROWSERS, who_drove.jump_list_words


_KNOWN_FOLDER_PREFIX = re.compile(r"^\{([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\}"
                                  r"[\\/](.+)$")


def _known_folder_path(program) -> str:
    """A '{KNOWNFOLDER GUID}\\rest' program with its Known Folder's default
    location in place of the GUID ('%ProgramFiles%\\Epic Games\\...'), ''
    for any other value or a GUID the table does not name (round UBA-R4,
    revision 25, L16)."""
    m = _KNOWN_FOLDER_PREFIX.match(str(program or "").strip())
    if not m:
        return ""
    try:
        from uba.engine.who_drove import known_folders
        location = known_folders().get(m.group(1).upper(), "")
    except Exception:       # the table missing: the name still reads
        location = ""
    return (location.rstrip("\\/") + "\\" + m.group(2)) if location else m.group(2)


def _program_word(value) -> str:
    """A program as a possessive names it: a path or a file by its name
    without '.exe' ('EpicGamesLauncher'), any other value as it is."""
    s = str(value or "").strip().strip('"')
    if "\\" in s or "/" in s or s.lower().endswith(".exe"):
        s = s.replace("/", "\\").rsplit("\\", 1)[-1]
        if s.lower().endswith(".exe"):
            s = s[:-4]
    return s


def compat_assistant_execution(ctx, rules) -> List[BehaviorEvent]:
    """Programs the Program Compatibility Assistant recorded.

    Presence evidence: the Assistant records a program it has inspected. It
    does not carry a run time, so this is a timeless observation rather than a
    point on the timeline.
    """
    rule = rules[0]
    events = []
    for rowid, user, program_path, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, user_name, program_path, last_written, time_basis "
            "FROM CompatibilityAssistant"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        actor = _hive_actor(ctx, "the Compatibility Assistant record", user)
        who = actor[1] if actor[0] == "User" else (user or "a user")
        text = ("The Program Compatibility Assistant recorded '{}' on {}'s "
                "profile{}".format(program_path or "(unnamed)", who,
                                   " " + when if when else ""))
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="CompatibilityAssistant",
                         rowids=[rowid], count=1)],
            confidence=CONF_PRESENCE, caveat=caveat,
            details={"program": program_path, "user": who,
                     "time_basis": basis or ""},
            app_name=description.app_display_name(program_path)))
    return events


def file_dialog_history(ctx, rules) -> List[BehaviorEvent]:
    """Files opened or saved through a common File Open/Save dialog.

    This is the other half of the ShellBags story: `folder_browsing` says a
    folder was rendered in a dialog, and this says which FILE was chosen in
    one. An MRU carries no per-entry time, so the key's own write time is all
    there is - and it is an upper bound, marked as such.
    """
    rule = rules[0]
    events = []
    for rowid, file_name, file_path, ext, user, key_last_write in _rows(
            ctx, "registry",
            "SELECT rowid, file_name, file_path, extension, user_name, "
            "key_last_write FROM OpenSaveMRU"):
        if not file_name:
            continue
        ts = normalize_ts(key_last_write)
        actor = _hive_actor(ctx, "the user's Open/Save dialog history", owner=user or None)
        who = actor[1] or user or "A user"
        text = "{} chose '{}' in an Open/Save dialog".format(who, file_name)
        if file_path:
            text += " (in {})".format(file_path)
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="OpenSaveMRU",
                         rowids=[rowid], count=1)],
            caveat=CAVEAT_MRU_KEY_TIME,
            details={"file": file_name, "path": file_path or "",
                     "extension": ext or "", "user": who}))
    return events


def connected_device(ctx, rules) -> List[BehaviorEvent]:
    """Devices Windows recorded as having been connected."""
    rule = rules[0]
    events = []
    for rowid, kind, device_id, friendly, details, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, device_type, device_id, friendly_name, details, "
            "last_written, time_basis FROM ConnectedDevices"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        label = friendly or device_id or "an unnamed device"
        text = ("The {} '{}' was connected to this computer{}".format(
            str(kind or "device").lower(), label, " " + when if when else ""))
        events.append(_mk(
            rule, ctx, ts, ("", "", ""), text,
            [EvidenceRef(db="registry", table="ConnectedDevices",
                         rowids=[rowid], count=1)],
            caveat=caveat,
            details={"device": label, "device_type": kind or "",
                     "device_id": device_id or "", "info": details or "",
                     "time_basis": basis or ""}))
    return events


def _usb_volumes(ctx):
    """(volume GUIDs, drive letters) Windows recorded for USB storage
    (USBStorageVolumes, from MountedDevices): GUIDs lower case without
    braces, letters as one upper-case character."""
    guids, letters = set(), set()
    for guid, letter in _rows(
            ctx, "registry",
            "SELECT volume_guid, drive_letter FROM USBStorageVolumes"):
        g = str(guid or "").strip().strip("{}").lower()
        if g:
            guids.add(g)
        l = str(letter or "").strip().rstrip(":\\").upper()
        if len(l) == 1 and l.isalpha():
            letters.add(l)
    return guids, letters


def _volume_kind(mount_id, mount_type, usb_guids, usb_letters):
    """usb | network | internal_or_unknown for one MountPoints2 entry.

    MountPoints2 records EVERY volume the user's shell saw: the system disk,
    a second internal partition, a share. Only a volume Windows also
    recorded as USB storage is called one; a letter is compared with the
    letters USB storage was given, which a later internal volume can reuse,
    so a letter match is said with that caveat."""
    mid = str(mount_id or "").strip()
    kind = str(mount_type or "").lower()
    if mid.startswith("##") or "network" in kind or mid.startswith("\\\\"):
        return "network"
    if mid.startswith("{") and mid.strip("{}").lower() in usb_guids:
        return "usb"
    letter = mid.rstrip(":\\").upper()
    if len(letter) == 1 and letter in usb_letters and letter != "C":
        return "usb_letter"
    return "internal_or_unknown"


def mounted_volume(ctx, rules) -> List[BehaviorEvent]:
    """Volumes that appear in THIS user's MountPoints2.

    Machine-wide keys record every volume the computer saw; MountPoints2 is
    per-user and records the ones that account browsed. Retires "Per-user USB
    drive mapping" from requires_collection.

    NOT EVERY VOLUME IS A DEVICE. MountPoints2 lists the system disk, other
    internal partitions and shares too, and calling each "opened the volume"
    at notable severity put C: beside a USB stick. Each entry is classed
    against USBStorageVolumes: a USB storage volume stays notable, a share
    is said as a share, and anything else - C:, an internal partition's
    GUID, a letter no USB drive was given - is routine and said as an
    internal disk or a drive whose type was not recorded.
    """
    rule = rules[0]
    events = []
    usb_guids, usb_letters = _usb_volumes(ctx)
    for rowid, user, mount_id, mount_type, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, user_name, mount_id, mount_type, last_written, "
            "time_basis FROM MountPoints2"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        actor = _hive_actor(ctx, "the volumes-opened (MountPoints2) record", user)
        who = actor[1] if actor[0] == "User" else (user or "a user")
        name = mount_id or "(unnamed)"
        vkind = _volume_kind(mount_id, mount_type, usb_guids, usb_letters)
        severity = None
        if vkind == "network":
            what = "the network share '{}'".format(
                name.replace("#", "\\") if name.startswith("##") else name)
        elif vkind == "usb":
            what = "the USB storage volume '{}'".format(name)
        elif vkind == "usb_letter":
            what = ("the drive {}: (a letter Windows once gave a USB storage "
                    "drive)".format(name.rstrip(":\\").upper()))
        else:
            what = ("the volume '{}' ({}; an internal disk or a drive whose "
                    "type was not recorded, not known to be removable)"
                    .format(name, mount_type or "volume"))
            severity = "routine"
        # the volume appears in her MountPoints2, never "opened": the key
        # records a volume the account's Explorer saw (round UBA-R4,
        # revision 21, item 16)
        text = "{} appears in {}'s MountPoints2{}".format(what, who, " " + when if when else "")
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="MountPoints2",
                         rowids=[rowid], count=1)],
            caveat=caveat, severity=severity,
            details={"volume": mount_id, "mount_type": mount_type or "",
                     "volume_kind": vkind, "user": who,
                     "time_basis": basis or ""}))
    return events


def office_document(ctx, rules) -> List[BehaviorEvent]:
    """Documents an Office application recorded in its own MRU."""
    rule = rules[0]
    events = []
    for rowid, user, app, version, kind, document, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, user_name, application, version, kind, document, "
            "last_written, time_basis FROM OfficeDocuments"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        actor = _hive_actor(ctx, "the Office document history", user)
        who = actor[1] if actor[0] == "User" else (user or "a user")
        text = ("{} opened '{}' in {}{}{}".format(
            who, document or "(unnamed)", app or "an Office application",
            " " + str(version) if version else "",
            " " + when if when else ""))
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="OfficeDocuments",
                         rowids=[rowid], count=1)],
            caveat=caveat,
            details={"document": document, "application": app or "",
                     "kind": kind or "", "user": who,
                     "time_basis": basis or ""},
            app_name=description.app_display_name(app)))
    return events


def taskbar_pinned(ctx, rules) -> List[BehaviorEvent]:
    """What the user pinned to their taskbar.

    Read from the decoded form of Taskband's Favorites blob - the raw value is
    11 KB of shell item list, and the parser's decoder turns it into the names.
    Nothing to show if this case predates that decoder.
    """
    rule = rules[0]
    if not ctx.pool.has_column("registry", "system_configuration",
                               "value_decoded"):
        return []
    events = []
    for rowid, setting, decoded, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, setting, value_decoded, last_written, time_basis "
            "FROM system_configuration WHERE setting = 'Favorites' "
            "AND trim(ifnull(value_decoded, '')) <> ''"):
        ts = normalize_ts(last_written)
        when, caveat = _time_phrase(ts, basis)
        # The decoded value already reads "5 pinned: a, b, c" - prefixing
        # "pinned with" produced "The taskbar was pinned with: 5 pinned: ...".
        # Taskband lives only in a user's own hive. The table names no hive,
        # so the ladder decides: the only profile, or nobody.
        actor = _hive_actor(ctx, "the taskbar's pinned list")
        text = "The taskbar held {}{}".format(decoded,
                                              " " + when if when else "")
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="system_configuration",
                         rowids=[rowid], count=1)],
            caveat=caveat,
            details={"pinned": decoded, "time_basis": basis or ""}))
    return events


# --------------------------------------------------------------------- #
CAVEAT_CID_MRU = (
    "Windows keeps the order of these programs, not when each one used the "
    "window: only the most recent one takes the key's last-write time, and that "
    "is an upper bound ('at or before')."
)


def file_dialog_program(ctx, rules) -> List[BehaviorEvent]:
    """Programs that showed a common Open/Save window, from CIDSizeMRU.

    The other half of `file_dialog_history`: that one says which file was
    chosen; this says which program the window belonged to. Explorer keeps the
    programs in most-recent-first order under one key, so only the first entry
    can take the key's write time - the rest are timeless, never given a time
    they do not have.
    """
    rule = rules[0]
    events = []
    for rowid, user, position, application, last_written, basis in _rows(
            ctx, "registry",
            "SELECT rowid, user_name, position, application, last_written, time_basis "
            "FROM cid_size_mru ORDER BY user_name, position"):
        if not application:
            continue
        actor = _hive_actor(ctx, "the user's Open/Save window history (CIDSizeMRU)", user)
        who = actor[1] if actor[0] == "User" else (user or "A user")
        app = description.app_display_name(application)
        most_recent = str(position) == "0"
        ts = normalize_ts(last_written) if most_recent else None
        if ts:
            text = ("{} last used an Open/Save window in '{}' (the most recent program "
                    "to show one, at or before {})".format(who, app, ts))
        else:
            text = "{} has used an Open/Save window in '{}'".format(who, app)
        events.append(_mk(
            rule, ctx, ts, actor, text,
            [EvidenceRef(db="registry", table="cid_size_mru", rowids=[rowid], count=1)],
            caveat=CAVEAT_CID_MRU,
            details={"program": application, "mru_position": position,
                     "time_basis": (basis or "") if ts else ""},
            app_name=app))
    return events


# Partition/Diagnostic 1006 BusType values that are a drive someone connects:
# USB (7), SD (12) and MMC (13). Internal SATA / NVMe / virtual disks are logged
# at every boot and are not a connection.
_REMOVABLE_BUS = {"7": "USB", "12": "SD card", "13": "MMC card"}


def usb_storage_connection(ctx, rules) -> List[BehaviorEvent]:
    """Storage drives Windows' Partition log saw connected (Partition/Diagnostic 1006).

    The registry keeps a drive's first and last connection; this log keeps every
    one. A record with the partition table read is an arrival; the next record
    for the same disk with no capacity is its removal, which ends the event. The
    log names no account, so nobody is named.
    """
    rule = rules[0]
    if not ctx.pool.has_table("logs", "partition_diagnostic"):
        return []
    rows = _rows(ctx, "logs",
                 "SELECT rowid, EventTimestampUTC, BusType, Manufacturer, Model, SerialNumber, "
                 "Capacity, PartitionCount, DiskId FROM partition_diagnostic "
                 "ORDER BY EventTimestampUTC, rowid")
    events, open_by_disk = [], {}

    def _num(v):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0

    pairs = _adapter_pairs(ctx)
    first_seen = {}

    def _close(key, end_ts=None, end_rowid=None):
        start = open_by_disk.pop(key, None)
        if start is None:
            return
        rowid, ts, bus, maker, model, serial, capacity = start
        label = " ".join(x for x in (maker, model) if x and x != "NULL") or "a storage drive"
        details = {"device": label, "serial": serial if serial != "NULL" else "",
                   "bus": _REMOVABLE_BUS[bus], "bytes": capacity,
                   "removed": end_ts or "", "storage": "yes"}
        severity = None
        first = first_seen.get(key)
        # Round D152-UBANOISE (#10, and its review): a drive the case holds a
        # record of from before a BOOT (never a resume), arriving in that
        # boot, was attached when it started - the Partition log records
        # attached disks again at every boot - so it is routine. A first
        # sighting at a boot stays a connection.
        boot = _start_of(ctx, ts)
        if boot is not None and (
                (first and (epoch_seconds(first) or boot) < boot - 5) or _seen_before_boot(ctx, serial, boot)):
            details["present_at_start"] = True
            severity = "routine"
            text = ("The {} drive '{}' ({}) was attached when the computer started (first seen {}; "
                    "Windows records it again at every start)".format(
                        _REMOVABLE_BUS[bus], label, description.humanize_bytes(capacity), first))
            if first:
                # the time the sentence says, said in the view's zone (round D152-UBA6A, #2)
                text_time(details, first)
        else:
            text = "The {} drive '{}' ({}) was connected".format(
                _REMOVABLE_BUS[bus], label, description.humanize_bytes(capacity))
        if end_ts:
            text += " and removed {}".format(end_ts)
        rowids = [rowid] + ([end_rowid] if end_rowid else [])
        evidence = [EvidenceRef(db="logs", table="partition_diagnostic", rowids=rowids,
                                count=len(rowids))]
        # the USB adapter the disk is behind is the same device (#10): its
        # registry record joins this event, never one of its own
        adapter = pairs.get(rowid)
        if adapter:
            details["adapter"] = adapter[1]
            evidence.append(EvidenceRef(db="registry", table="USBDevices", rowids=[adapter[0]],
                                        count=1, role="corroborating"))
        events.append(_mk(
            rule, ctx, ts, Actor(), text, evidence,
            ts_end=end_ts or ts, confidence=CONF_LOG_ONLY, severity=severity,
            details=details))

    for rowid, ts, bus, maker, model, serial, capacity, parts, disk_id in rows:
        bus = str(bus or "").strip()
        if bus not in _REMOVABLE_BUS:
            continue
        ts = normalize_ts(ts)
        if not ts:
            continue
        key = disk_id or serial or model
        if _num(capacity) > 0:
            _close(key)                     # a second arrival with no removal between
            first_seen.setdefault(key, ts)
            open_by_disk[key] = (rowid, ts, bus, maker, model, serial, _num(capacity))
        else:
            _close(key, ts, rowid)
    for key in list(open_by_disk):
        _close(key)
    return events
