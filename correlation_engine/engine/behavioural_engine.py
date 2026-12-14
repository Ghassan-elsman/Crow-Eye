"""
Behavioural Engine

Runs Behaviour Wings over the behaviour events UBA produces for a case, one
person (SID) at a time. A Behaviour Wing names no Feathers: it is a set of
behaviour steps - each a UBA rule (built-in or analyst-created) or an
activity, with optional extra conditions and a minimum count - that must all
happen for one person, in order or in any order, inside a time range
(config/wing_config.py, BEHAVIOUR_FIELDS).

How a run works
---------------
1. Open the case's stored UBA analysis (``<case>/UBA/uba_events.db``) through
   ``BehaviorEngine.run_or_load()``: reused while fresh, rebuilt otherwise, so
   the User Behavior window, Eye and this engine read one answer.
2. Per Wing, select the events its steps (and its own advanced rules) name.
3. Split them by person key: events attributed to a profile carry its SID.
   Events no person is recorded for (a service the Service Control Manager
   installed, a program known from Prefetch, a USB device) are "machine"
   events, usable only by steps that say ``"actor": "machine"`` or ``"any"``.
4. Hand each person's rows to ``SemanticRuleEvaluator.evaluate_identity`` -
   the steps are compiled into its ``sequence`` rule (ordered or not,
   ``within_minutes``, per-step ``min_count``), and a Wing's own absence /
   threshold / sequence rules run as they are. No new rule format.
5. Store what fired in ``correlation_results.db`` (behaviour_hits,
   behaviour_actors, behaviour_runs) through ResultsDatabase.

Honesty
-------
- Every event the steps name is either evaluated or counted as not
  evaluated, with the reason: no time recorded, attributed to a name that
  matches no profile (no SID), or outside the run's time filter. Nothing is
  dropped silently.
- A step whose UBA rule is turned off in Settings is reported "not evaluated:
  rule X is turned off in Settings"; one whose rule has no data in this case
  (``unavailable``) is reported not evaluable. The Wing's other rules still run.
- An absence rule needs its source to be complete: when the rule it expects
  to be absent is unavailable, degraded or off, the absence is "not
  evaluable", never a hit.
- A hit is a POINTER to UBA events, which point at artifact rows. It is
  stored with kind 'pointer' and is not cited until those rows are re-read.

Every time is naive UTC ('YYYY-MM-DD HH:MM:SS', UBA's own format);
``hour_local`` is each event's local hour on the machine's clock, from the
case's time zone in the registry with its daylight-saving rule applied date by
date (uba.engine.case_time_zone and workday.Zone).

Headless: imports config.semantic_mapping / config.wing_config, the evaluator,
the engine registry, progress tracking and uba.engine - no Qt. The Sentinel
server imports it as it is (tests/test_behavioural_engine_is_headless.py).
"""

import hashlib
import hmac
import json
import logging
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..config.wing_config import (
    BEHAVIOUR_EVENT_FIELDS, UBA_SEVERITIES, WING_CATEGORY_BEHAVIOUR,
    WingConfig, behaviour_step_label,
)
from . import engine_registry
from .base_engine import BaseCorrelationEngine, EngineMetadata, FilterConfig
from .progress_tracking import (ProgressEvent, ProgressEventType, ProgressListener,
                                ProgressTracker)
from .semantic_rule_evaluator import SemanticRuleEvaluator

logger = logging.getLogger(__name__)

# UBA severity -> correlation severity (the alert scale).
SEVERITY_MAP = {"routine": "info", "notable": "low", "suspicious": "high",
                "critical": "critical"}
_UBA_RANK = {s: i for i, s in enumerate(UBA_SEVERITIES)}
# The UBA store's lanes (the full edition's actor lanes, round UA) and
# the two proven not the person's
_LANES = ("person", "ai", "computer", "apps", "undecided")
_NOT_THE_PERSON = ("computer", "apps")
_ALERT_RANK = {s: i for i, s in enumerate(("info", "low", "medium", "high", "critical"))}

PERSON, MACHINE, ANY = "person", "machine", "any"
# A hit resting only on events with no account recorded is capped here
# ('low' = UBA 'notable'): it describes the machine, not a person.
MACHINE_ONLY_MAX_SEVERITY = "low"
HIT_IS_A_POINTER = ("A pointer to UBA behaviour events, not evidence. Cite the artifact rows "
                    "its evidence references name, re-read from the case.")
_TS_FORMAT = "%Y-%m-%d %H:%M:%S"
# A row is quiet only at these UBA severities (round CE48-1)
_QUIET_SEVERITIES = ("routine", "notable")
_UNREAD = object()          # the case's path rules not read yet


_ALERT_NAMES = ("info", "low", "medium", "high", "critical")
# Ruling (b) of 12-09 (round CE48-2): a signal Wing joined on subject_path
# whose signal names a program or a file is not capped as machine-only - a
# new program is a fact about the machine, never an accusation of a person -
# and its severity is the Wing's own, at most this (the lead's ruling on Q4)
SIGNAL_SUBJECTS = ("program", "file")
SIGNAL_MAX_SEVERITY = "high"
# A "chain" signal Wing (round CE48-3, design 2.3) qualifies for ruling (b)
# only when its steps are, in this order, an optional arrival step, a run
# step, an auto-start step and an online step, each naming rule ids of that
# one stage only (the lead's ruling 3, 12-10). Auto-start rules that land
# later (WMI, IFEO) join CHAIN_AUTOSTART_RULES.
CHAIN_ARRIVAL_RULES = ("browser_download_executable", "browser_download_flagged",
                       "browser_download_risky_source", "program_first_seen")
CHAIN_RUN_RULES = ("program_run", "gui_app_launch")
CHAIN_AUTOSTART_RULES = ("service_installed", "scheduled_task_registered",
                         "autostart_persistence", "autostart_service", "com_inprocserver")
CHAIN_ONLINE_RULES = ("background_network_usage", "network_rhythm")
_CHAIN_STAGES = (CHAIN_ARRIVAL_RULES, CHAIN_RUN_RULES, CHAIN_AUTOSTART_RULES, CHAIN_ONLINE_RULES)
# A chain is at most this unless its arrival is one of these downloads (the
# lead's ruling on review M1, 12-10), its arrival's origin is risky or its
# program is unsigned (round CE48-5, provenance: _chain_lift): a ceiling
# applied last. The download-less chain has no arrival and keeps it (Q4)
CHAIN_PLAIN_MAX_SEVERITY = "medium"
CHAIN_HIGH_ARRIVAL_RULES = ("browser_download_flagged", "browser_download_risky_source")
# A chain is lifted (ruling b) only when its run row ran from one of these
# (review M2: decided from the hit's data, not the Wing's conditions)
CHAIN_USER_AREAS = ("downloads", "desktop", "temp", "app_data")

# A step flagged "untimed": "present" (round CE48-3) takes rows with no time
# of their own (no ts_start, or a Run value dated only by its key's last
# write) for presence only, never order; such a row carries this marker
UNTIMED_PRESENT = "present"
_UNTIMED_ROW = "_untimed"


# UBA's Run-value rule, timed since round CE48-2 (B10) by the value's own
# write or, failing that, by its key's last write ("key upper bound"). Before
# CE48-2 it had no time and joined no window; the lead's ruling on review M2
# (12-10) keeps it so when the key's last write is all there is. Every other
# rule keeps its timing exactly as before.
_RUN_VALUE_RULE = "autostart_persistence"
_KEY_UPPER_BOUND = "key upper bound"


def _upper_bound_only(ev: Dict[str, Any]) -> bool:
    """A Run-value event dated only by its key's last write."""
    if ev.get("rule_id") != _RUN_VALUE_RULE:
        return False
    raw = ev.get("details_json") or ""
    if _KEY_UPPER_BOUND not in raw:
        return False
    try:
        details = json.loads(raw)
    except ValueError:
        return False
    return isinstance(details, dict) and \
        str(details.get("time_basis") or "").strip().lower() == _KEY_UPPER_BOUND


def _join_key(row: Dict[str, Any], fields: List[str]):
    """A row's joined value (a tuple), None when any field has none: the
    evaluator's own key (trimmed, lower-case text), so the occurrence pools,
    the joinable-keys filter and the joined search agree on which rows are
    one program (round CE48-4)."""
    return SemanticRuleEvaluator._seq_join_key(row, fields)


def _number(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _signal_of(wing: WingConfig) -> Optional[Dict[str, Any]]:
    """The Wing's alert.signal block (round CE48-2), or None."""
    signal = (wing.alert or {}).get("signal")
    return signal if isinstance(signal, dict) else None


def _signal_lifts_cap(wing: WingConfig) -> bool:
    """Ruling (b): joined on subject_path, and a signal about a program or a
    file. Any other Wing keeps the machine-only cap as it is."""
    signal = _signal_of(wing)
    return bool(signal is not None and signal.get("subject") in SIGNAL_SUBJECTS
                and "subject_path" in (getattr(wing, "join_on", None) or []))


def _is_chain(wing: WingConfig) -> bool:
    """A "chain" signal Wing that qualifies (round CE48-3, the test author's
    decision, the lead's ruling 3): about a program or a file and joined on
    subject_path (ruling b), ordered, and its steps are, in order, an
    optional arrival step, a run step, an auto-start step and an online step,
    each naming rule ids of that one stage only (no activity). Anything else
    with a chain block is an ordinary Wing (step 2's M4 stays closed)."""
    signal = _signal_of(wing)
    if signal is None or signal.get("kind") != "chain" or not _signal_lifts_cap(wing):
        return False
    if wing.ordered is False or not wing.steps:
        return False
    stages = []
    for step in wing.steps:
        if not isinstance(step, dict) or step.get("activity"):
            return False
        ids = step.get("rule_id")
        ids = [ids] if isinstance(ids, str) else list(ids or [])
        if not ids:
            return False
        named = [i for i, stage in enumerate(_CHAIN_STAGES) if set(ids) <= set(stage)]
        if len(named) != 1:
            return False           # a step mixing two stages, or none of them
        stages.append(named[0])
    return stages in ([0, 1, 2, 3], [1, 2, 3])


def _chain_data_lifts(witness: List[Dict[str, Any]]) -> bool:
    """A chain hit is a signal (and lifted, ruling b) only when its data says
    so (round CE48-3, review M2): no witness row is quiet (a Windows program
    at its home), and its run rows ran from Downloads, the Desktop, Temp or
    AppData, whatever the Wing's own conditions say."""
    if any(r.get("quiet") is True for r in witness):
        return False
    runs = [r for r in witness if r.get("rule_id") in CHAIN_RUN_RULES]
    return bool(runs) and all(r.get("subject_area") in CHAIN_USER_AREAS for r in runs)


def _verified_home(rows: List[Dict[str, Any]]) -> bool:
    """Every row on the apps lane with a basis other than none or "name
    only": an application at its verified home (the lead's ruling on Q5)."""
    return bool(rows) and all(
        r.get("_lane") == "apps" and str(r.get("own_basis") or "").strip().lower()
        not in ("", "name only") for r in rows)


def _lower(severity: str) -> str:
    """One step lower on the alert scale (info stays info)."""
    if severity not in _ALERT_RANK:
        return severity
    return _ALERT_NAMES[max(0, _ALERT_RANK[severity] - 1)]


def _grading_age(row: Dict[str, Any]) -> Optional[float]:
    """The hours a signal row is graded by: its distance to the newest $FN
    time when it was born after the newest system-clock record (its age
    cannot be measured from the clock; round CE48-3, re-review M-2), else
    its age."""
    fn_age = _number(row.get("details.fn_age_hours"))
    return fn_age if fn_age is not None else _number(row.get("details.age_hours"))


def _raise(severity: str) -> str:
    """One step higher on the alert scale (critical stays critical)."""
    if severity not in _ALERT_RANK:
        return severity
    return _ALERT_NAMES[min(len(_ALERT_NAMES) - 1, _ALERT_RANK[severity] + 1)]


# The first-seen rows that carry their program's origin (round CE48-5)
_FIRST_SEEN_RULES = ("program_first_seen", "persistence_first_seen")


def _row_origin(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A first-seen row's details.origin (round CE48-5) as a dict: the
    evaluator's row keeps a nested value as JSON text. None when none."""
    value = row.get("details.origin")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) and value.get("kind") else None


def _download_origin(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A browser download arrival row as an origin: its host (never its URL)
    and risky when UBA read it flagged or from a risky source."""
    rule_id = str(row.get("rule_id") or "")
    if rule_id not in CHAIN_ARRIVAL_RULES or not rule_id.startswith("browser_download"):
        return None
    host = str(row.get("details.host") or "").rsplit("@", 1)[-1].strip()
    risky = rule_id in CHAIN_HIGH_ARRIVAL_RULES
    words = "Downloaded by %s from %s" % (row.get("details.browser") or "a browser", host or "an unknown host")
    words += (": the browser flagged it or it came from a risky source." if risky else ".")
    return {"kind": "browser_download", "risky": risky, "host": host, "words": words}


def _witness_origin(witness: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Where a signal hit's program came from (round CE48-5): its first-seen
    rows' origin (a risky one first), else its arrival download's; None when
    no origin was read (the download-less chain)."""
    found = [o for o in (_row_origin(r) for r in witness if r.get("rule_id") in _FIRST_SEEN_RULES) if o]
    if not found:
        found = [o for o in (_download_origin(r) for r in witness) if o]
    if not found:
        return None
    return next((o for o in found if o.get("risky")), found[0])


def _set_to_start(origin: Dict[str, Any], witness: List[Dict[str, Any]]) -> bool:
    """An installer's file that is also set to start (the lead's ruling Q3):
    its origin says so, or the hit joins its persistence_first_seen row."""
    return bool(origin.get("set_to_start")) or any(
        r.get("rule_id") == "persistence_first_seen" for r in witness)


def _signatures():
    """Crow-Eye Sentinel's predicate, which reads a program's Authenticode
    signature and decides what is Windows' own, or None in the slim edition
    (uba/edition.py), which reads no signer and decides nothing."""
    try:
        from uba.engine import computer_own
    except ImportError:
        return None
    return computer_own


def _signal_path(witness: List[Dict[str, Any]]) -> Optional[str]:
    return next((r.get("subject_path") for r in witness if r.get("subject_path")), None)


def _home_grade(severity: str, witness: List[Dict[str, Any]], rules,
                origin: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """(severity, note) of a signal's program at an application's home (round
    CE48-5, the lead's ruling Q1), judged by the program (its subject_path):

    - a risky origin: never info, the home lowers nothing;
    - a case with no signature data (no authenticode.db, an empty table;
      AmCache is none): path and name, info, "signer not checked on this case";
    - its file's latest Authenticode status valid, with a signer: info, the
      note names the signer;
    - unsigned or a signature that does not verify (invalid:*): not
      lowered;
    - valid under a Windows signer's name without the Windows component
      EKU (the signer reading gives it no signer): not lowered, and the note says
      it is "signed under a Windows name it is not entitled to" (review of
      b25e5b4, L-2);
    - no verification of the file, or catalog_unverified_offline: one step
      lower, never info."""
    if origin is not None and origin.get("risky"):
        return severity, HOME_RISKY_NOTE
    signatures = _signatures()
    if signatures is None or not signatures.has_signature_data(rules):
        return "info", HOME_NOTE
    status, signer = signatures.signature_of(_signal_path(witness), rules) or ("", "")
    if status == "valid" and signer:
        return "info", HOME_SIGNED_NOTE.format(signer=signer)
    if status == "valid":
        return severity, HOME_UNENTITLED_NOTE
    if status == "unsigned" or status.startswith("invalid"):
        said = "unsigned" if status == "unsigned" else "signed, but the signature does not verify"
        return severity, HOME_UNSIGNED_NOTE.format(said=said, status=status)
    lowered = _lower(severity)
    why = ("its catalog signature was not checked (offline)" if status == "catalog_unverified_offline"
           else "no signature is recorded for this file")
    return lowered, HOME_UNVERIFIED_NOTE.format(lowered=lowered, why=why)


def _signal_severity(severity: str, signal: Dict[str, Any], witness: List[Dict[str, Any]],
                     rules=None) -> Tuple[str, List[str]]:
    """(severity, notes) of a signal hit: the Wing's alert, one step lower
    for each of its decay_hours the item's age is past (medium under 24 h,
    low to 7 days: design 2.1). An application at its verified home (lane
    apps with a basis other than none or "name only"; the lead's ruling on
    Q5) is graded by its signer (_home_grade, round CE48-5). For a chain the
    home is judged on the program's own rows (arrival, run, online): an
    auto-start row with no lane basis says nothing about the program's home
    (round CE48-3, review H2). An item born after the newest system-clock
    record is graded by its distance to the newest $FN time
    (details.fn_age_hours; re-review M-2).

    A first-seen hit is then moved by its provenance (round CE48-5, the
    lead's rulings Q2 and Q3): a risky origin one step higher, an
    installer's file one step lower unless the program is set to start.
    Provenance never raises an alert alone: it only moves a hit's grade."""
    notes = []
    ages = [a for a in (_grading_age(r) for r in witness) if a is not None]
    bands = sorted(h for h in (_number(x) for x in (signal.get("decay_hours") or [])) if h is not None)
    if ages and bands and severity in _ALERT_RANK:
        age = min(ages)
        severity = _ALERT_NAMES[max(0, _ALERT_RANK[severity] - sum(1 for h in bands if age > h))]
    origin = _witness_origin(witness)
    if _signal_at_home(signal, witness):
        severity, note = _home_grade(severity, witness, rules, origin)
        notes.append(note)
    if signal.get("kind") != "chain" and origin is not None:
        if origin.get("risky"):
            raised = _raise(severity)
            notes.append(f"One step higher ('{raised}', not '{severity}'): where it came from is "
                         f"risky. {origin.get('words') or ''}".strip())
            severity = raised
        elif origin.get("kind") == "installer" and not _set_to_start(origin, witness):
            lowered = _lower(severity)
            notes.append(f"One step lower ('{lowered}', not '{severity}'): an installer's own file "
                         f"(born in a Temp\\{{GUID}} folder), not set to start.")
            severity = lowered
    return severity, notes


def _signal_at_home(signal: Dict[str, Any], witness: List[Dict[str, Any]]) -> bool:
    """A signal's program at its verified home (judged on the program's own
    rows for a chain: review H2 of CE48-3)."""
    judged = witness
    if signal.get("kind") == "chain":
        judged = [r for r in witness if not (
            r.get("rule_id") in CHAIN_AUTOSTART_RULES
            and str(r.get("own_basis") or "").strip().lower() in ("", "name only"))]
    return _verified_home(judged)


def _chain_lift(witness: List[Dict[str, Any]], rules) -> str:
    """Why a full chain may be above CHAIN_PLAIN_MAX_SEVERITY, '' when it may
    not: it arrived by a download the browser flagged or one from a risky
    source (review M1), its arrival's origin is risky or a web mark (a web
    mark is noted, not risky, on first seen, but it is an arrival: review of
    b25e5b4, H-1), or its program's latest Authenticode status is unsigned,
    invalid, or valid under a Windows name it is not entitled to (L-2).
    Only a chain with an arrival row: the download-less chain keeps the cap
    (the lead's ruling Q4)."""
    arrivals = [r for r in witness if r.get("rule_id") in CHAIN_ARRIVAL_RULES]
    if not arrivals:
        return ""
    if any(r.get("rule_id") in CHAIN_HIGH_ARRIVAL_RULES for r in arrivals):
        return "flagged"
    origins = [o for o in (_row_origin(r) for r in arrivals) if o]
    if any(o.get("risky") for o in origins):
        return "it arrived from a risky origin"
    if any(o.get("kind") == WEB_MARK for o in origins):
        return "it arrived with a web mark (a Zone.Identifier stream)"
    signatures = _signatures()
    status, signer = (signatures.signature_of(_signal_path(witness), rules) if signatures is not None
                      else None) or ("", "")
    if status == "unsigned":
        return "its program is unsigned"
    if status.startswith("invalid"):
        return "its program's signature does not verify"
    if status == "valid" and not signer:
        return "its program is signed under a Windows name it is not entitled to"
    return ""


# The origin kind of a web mark (round CE48-5): noted, an arrival for a chain
WEB_MARK = "mark_of_the_web"


# What "home" rests on (round CE48-4; round CE48-5 for the signer)
HOME_NOTE = ("Listed at 'info': an application at its home, judged by its path and name only "
             "(where it ran from and what it is called): signer not checked on this case, which "
             "holds no signature data, so a program that copies a known application's name and "
             "folder would read as at home too.")
HOME_SIGNED_NOTE = ("Listed at 'info': an application at its home, and its file's Authenticode "
                    "signature is valid, signed by {signer}.")
HOME_UNSIGNED_NOTE = ("Not lowered for its home: it is at an application's home by its path and "
                      "name, but its file is {said} ({status}), so it may be a planted copy.")
HOME_UNVERIFIED_NOTE = ("One step lower ('{lowered}'), not 'info': at an application's home by its "
                        "path and name only; no signer vouches for it ({why}).")
HOME_UNENTITLED_NOTE = ("Not lowered for its home: it is at an application's home by its path "
                        "and name, but its file is signed under a Windows name it is not entitled "
                        "to (no Windows component mark), so it may be a planted copy.")
HOME_RISKY_NOTE = ("Not lowered for its home: it is at an application's home by its path and "
                   "name, but where it came from is risky.")

# A signal Wing's hit on events with no account recorded (review of bce6776:
# the plain words, no field names)
SIGNAL_MACHINE_FACT = ("No account is recorded for these events. That is expected: a program "
                       "staged on this machine is a fact about the machine, not about a person.")
# ... and for a first-seen hit, which stages nothing (the lead's ruling on
# L-d, 12-10)
SIGNAL_MACHINE_FACT_NEW = ("No account is recorded for these events. That is expected: a new "
                           "program on this machine is a fact about the machine, not about a "
                           "person.")

# The correlation scale on UBA's (the Behaviour Results view's
# CORRELATION_TO_UBA; the engine is headless, so it keeps its own copy): a
# signal hit's uba_severity is its own grade (review of bce6776, colour)
CORRELATION_TO_UBA = {"info": "routine", "low": "notable", "medium": "notable",
                      "high": "suspicious", "critical": "critical"}


def _age_words(hours: Optional[float]) -> str:
    """'5 hours ago', '4 days ago': hours under 48, else days."""
    if hours is None:
        return "recently"
    if hours < 1:
        return "less than an hour ago"
    if hours < 48:
        n = int(round(hours))
        return "%d hour%s ago" % (n, "" if n == 1 else "s")
    n = int(round(hours / 24.0))
    return "%d day%s ago" % (n, "" if n == 1 else "s")


_PROFILE_FOLDER = re.compile(r"(?i)^[a-z]:\\(?:users|documents and settings)\\[^\\]+\\(.+)$")


def _first_seen_sentence(witness: List[Dict[str, Any]], sid: str, name: str) -> str:
    """The design's sentence (2.1, "Alert"): "update.exe in AppData\\Local\\X
    was first seen on this machine 5 hours ago (born 14:02 by its MFT
    record). It ran 3 times since, and nothing shows a person starting it."
    The youngest of the hit's signal rows speaks; a person's item names the
    person, an AI agent's says so."""
    rows = [r for r in witness if _grading_age(r) is not None] or list(witness)
    if not rows:
        return ""
    row = min(rows, key=lambda r: _grading_age(r) or 0.0)
    path = str(row.get("details.program_path") or row.get("subject_path") or row.get("app_name") or "")
    path = path.replace("/", "\\").rstrip("\\")
    folder, app = path.rsplit("\\", 1) if "\\" in path else ("", path)
    shown = folder
    m = _PROFILE_FOLDER.match(folder)
    if m:
        shown = m.group(1)
    where = f" in {shown}" if shown else ""
    born, words = row.get("details.birth_ts"), row.get("details.birth_words")
    clock = row.get("details.clock_time")
    if born and clock:
        # born after the newest system-clock record: no age is said, the
        # clock cannot measure it (round CE48-3, re-review M-1)
        text = (f"{app}{where} was born {str(born)[:16]} UTC, after the newest system-clock record "
                f"({str(clock)[:16]} UTC); its age cannot be measured from the clock")
        if words:
            text += f" (born by its {words})"
    else:
        text = f"{app}{where} was first seen on this machine {_age_words(_number(row.get('details.age_hours')))}"
        if born and words:
            text += f" (born {str(born)[:16]} UTC by its {words})"
    text += "."
    lanes = {r.get("_lane") or "undecided" for r in witness}
    if "ai" in lanes:
        who = "an AI agent started it"
    elif sid and (lanes == {"person"} or any(r.get("details.started_by") for r in witness)):
        who = f"{name} started it"
    else:
        who = "nothing shows a person starting it"
    runs = _number(row.get("details.runs"))
    if runs and runs >= 1:
        ran = "It ran once since" if int(runs) == 1 else f"It ran {int(runs)} times since"
        return f"{text} {ran}, and {who}."
    return f"{text} {who[:1].upper()}{who[1:]}."


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).strftime(_TS_FORMAT)


def _naive_utc_text(value) -> Optional[str]:
    """A filter boundary as UBA's naive-UTC text, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.strftime(_TS_FORMAT)
    return None


def wing_hash(wing: WingConfig) -> str:
    """SHA-256 of what the Wing says (its dict without save times)."""
    data = wing.to_dict()
    for volatile in ("created_date", "last_modified"):
        data.pop(volatile, None)
    text = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _NoSharedRules:
    """The evaluator's rule manager for this engine: a Behaviour Wing's rules
    are its own (wing_rules_only), never the global or pipeline rule sets,
    and building the real manager would read and write rule files."""

    def get_rules(self, *args, **kwargs):
        return []


@dataclass
class BehaviourWingResult:
    """What one Behaviour Wing found in one run."""
    wing_id: str
    wing_name: str
    wing_hash: str = ""
    status: str = "COMPLETED"           # COMPLETED | NOT_EVALUABLE | CANCELLED | FAILED
    hits: List[Dict[str, Any]] = field(default_factory=list)
    people: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)            # not evaluable / degraded
    not_evaluated: Dict[str, int] = field(default_factory=dict)
    events_selected: int = 0
    events_evaluated: int = 0
    people_evaluated: int = 0
    duration_seconds: float = 0.0
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    result_id: Optional[int] = None

    # What PipelineExecutor reads off any engine's result.
    @property
    def matches(self) -> List[Dict[str, Any]]:
        return self.hits

    @property
    def total_matches(self) -> int:
        return len(self.hits)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "wing_id": self.wing_id, "wing_name": self.wing_name,
            "wing_hash": self.wing_hash, "status": self.status,
            "hits": self.hits, "notes": self.notes,
            "not_evaluated": self.not_evaluated,
            "events_selected": self.events_selected,
            "events_evaluated": self.events_evaluated,
            "people_evaluated": self.people_evaluated,
            "duration_seconds": self.duration_seconds,
            "errors": self.errors, "warnings": self.warnings,
        }


class BehaviouralEngine(BaseCorrelationEngine):
    """Evaluates Behaviour Wings over UBA's behaviour events, keyed by SID."""

    ENGINE_TYPE = engine_registry.BEHAVIOURAL
    SUPPORTS_STREAMING = False

    def __init__(self, config: Any = None, filters: Optional[FilterConfig] = None, *,
                 case_dir: Optional[str] = None, artifacts_dir: Optional[str] = None,
                 output_dir: Optional[str] = None, uba_store_path: Optional[str] = None,
                 disabled_rules: Optional[Iterable[str]] = None,
                 write_ledger: bool = True, debug_mode: bool = False):
        super().__init__(config, filters)
        self.debug_mode = debug_mode
        self.case_dir, self.artifacts_dir = self._resolve_case(config, case_dir, artifacts_dir)
        self.output_dir = output_dir or getattr(config, "output_directory", None) or None
        self.uba_store_path = uba_store_path
        self._disabled_rules = None if disabled_rules is None else list(disabled_rules)
        self.write_ledger = write_ledger
        self._cancelled = False
        self._cancel_reason = ""
        self.progress_tracker = ProgressTracker(debug_mode=debug_mode)
        self.evaluator = SemanticRuleEvaluator(semantic_manager=_NoSharedRules(),
                                               enable_parallel=False)
        self.evaluator.keep_witness_rows = True
        # A Wing whose rule fails inside the evaluator is FAILED with the
        # reason (execute_wing), never COMPLETED with no hit (round CE48-2)
        self.evaluator.raise_rule_errors = True
        self.uba = None                      # uba.engine.behavior_engine.BehaviorEngine
        self.results: List[BehaviourWingResult] = []
        self.execution_id: Optional[int] = None
        self.run_record: Dict[str, Any] = {}
        self.statistics: Dict[str, Any] = {}
        self._tz_offset_minutes: Optional[int] = None
        self._tz_note = ""
        self._tz_zone = None                  # uba.engine.workday.Zone (round AUD-E, E2)
        self._rule_status: Dict[str, str] = {}
        self._rule_notes: Dict[str, str] = {}
        self._rules_by_activity: Dict[str, List[str]] = {}
        self._rule_classes: Dict[str, str] = {}   # rule id -> UBA behavior_class

    # ------------------------------------------------------------ contract --
    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="Behavioural Engine",
            version="1.0.0",
            description=("Runs Behaviour Wings - behaviour steps in order or in any "
                         "order within a time range - over UBA's behaviour events, "
                         "one person (SID) at a time."),
            complexity="O(E log E) per person",
            best_for=["Per-person behaviour sequences", "Thresholds over bursts",
                      "Absence of expected behaviour"],
            supports_identity_filter=False,
        )

    def set_output_directory(self, output_dir: str, execution_id: int = None):
        self.output_dir = output_dir
        if execution_id is not None:
            self.execution_id = execution_id

    def register_progress_listener(self, listener):
        if hasattr(listener, "on_progress_event"):
            self.progress_tracker.add_listener(listener)
            return

        class _Callable(ProgressListener):
            def __init__(self, callback):
                self.callback = callback

            def on_progress_event(self, event):
                self.callback(event)

        self.progress_tracker.add_listener(_Callable(listener))

    def request_cancellation(self, reason: Optional[str] = None):
        self._cancelled = True
        self._cancel_reason = reason or "Cancelled"
        logger.info("[Behavioural Engine] cancellation requested: %s", self._cancel_reason)

    def get_results(self) -> List[BehaviourWingResult]:
        return list(self.results)

    def get_statistics(self) -> Dict[str, Any]:
        return dict(self.statistics)

    # ------------------------------------------------------------ helpers --
    @staticmethod
    def _resolve_case(config, case_dir, artifacts_dir) -> Tuple[Optional[str], Optional[str]]:
        """(case folder, Target_Artifacts folder) from what was given."""
        if artifacts_dir:
            artifacts_dir = os.path.abspath(artifacts_dir)
            if not case_dir:
                parent = os.path.dirname(artifacts_dir.rstrip("\\/"))
                case_dir = parent if os.path.basename(
                    artifacts_dir.rstrip("\\/")).lower() == "target_artifacts" else None
            return case_dir, artifacts_dir
        if not case_dir:
            case_dir = getattr(config, "case_directory", None) or None
        if not case_dir:
            out = getattr(config, "output_directory", None) or ""
            if out:
                path = os.path.abspath(out)
                # <case>/Correlation/output -> <case>
                while path and os.path.basename(path).lower() != "correlation":
                    parent = os.path.dirname(path)
                    if parent == path:
                        path = ""
                        break
                    path = parent
                if path:
                    case_dir = os.path.dirname(path)
        if case_dir:
            case_dir = os.path.abspath(case_dir)
            return case_dir, os.path.join(case_dir, "Target_Artifacts")
        return None, None

    def _emit_phase_progress(self, label: str, done, total, unit: str = "items"):
        """The phase the analyst sees: the log line and a WINDOW_PROGRESS event
        carrying additional_data['phase_progress'] (the GUI's phase bar)."""
        pct = (done / total * 100.0) if total else 0.0
        print(f"[Behavioural Engine] {label}: {done:,}/{total:,} {unit} ({pct:.0f}%)")
        try:
            event = ProgressEvent(
                event_type=ProgressEventType.WINDOW_PROGRESS,
                timestamp=datetime.now(),
                overall_progress=self.progress_tracker._create_overall_progress(),
                message=label,
                additional_data={"phase_progress": {
                    "label": label, "done": int(done), "total": int(total), "unit": unit}},
            )
            self.progress_tracker._emit_event(event)
        except Exception as e:                       # pragma: no cover - display only
            logger.debug("[Behavioural Engine] phase progress not emitted: %s", e)

    # ----------------------------------------------------------------- UBA --
    def open_uba(self):
        """The case's UBA analysis, loaded from its store or rebuilt."""
        if self.uba is not None:
            return self.uba
        if not self.artifacts_dir or not os.path.isdir(self.artifacts_dir):
            raise FileNotFoundError(
                f"No Target_Artifacts folder for this case ({self.artifacts_dir!r}); "
                f"the Behavioural engine reads UBA's behaviour events from it.")
        from uba.engine.behavior_engine import BehaviorEngine
        uba = BehaviorEngine(self.artifacts_dir, disabled_rules=self._disabled_rules,
                             store_path=self.uba_store_path)
        uba.run_or_load(progress_cb=lambda pct, label: self._emit_phase_progress(
            f"User behaviour: {label}", pct, 100, unit="%"))
        self.uba = uba
        self._index_rules()
        self._read_case_time_zone()
        self._path_rules = _UNREAD
        return uba

    def attach_uba(self, uba):
        """Use a UBA analysis another run of this case already opened.

        The Execution tab runs each Wing in its own executor; without this
        every Behaviour Wing re-loaded the same stored analysis. ``uba`` must
        be for this engine's Target_Artifacts folder and rule switches.
        """
        self.uba = uba
        self._index_rules()
        self._read_case_time_zone()
        self._path_rules = _UNREAD
        return uba

    def _case_path_rules(self):
        """the case's path rules for this case's paths (its system drive and
        volume map), read once per analysis: the UBA run's own resolution
        (BehaviorEngine.reading_rules), else its cached rules; None when
        neither reads, and the full edition's predicate then uses its shipped rules (C:, no
        volume map: a device path stays its own volume, never a guessed
        drive)."""
        rules = getattr(self, "_path_rules", _UNREAD)
        if rules is not _UNREAD:
            return rules
        rules = None
        reader = getattr(self.uba, "reading_rules", None)
        if callable(reader):
            try:
                rules = reader()
            except Exception as e:
                logger.info("[Behavioural Engine] the case's path rules were not read (%s); "
                            "the shipped ones are used", type(e).__name__)
        if rules is None:
            rules = getattr(self.uba, "_case_rules_cache", None)
        self._path_rules = rules
        return rules

    def _index_rules(self):
        """Every rule the analysis knows (built-in, analyst-created, coverage),
        with its coverage status, so a step can be checked before it runs."""
        uba = self.uba
        status, notes, by_activity = {}, {}, defaultdict(list)
        classes = {}
        for rule in (uba.rules_config or {}).get("rules", []) or []:
            rid = str(rule.get("id"))
            classes[rid] = str(rule.get("behavior_class") or "")
            status.setdefault(rid, "active")
            by_activity[str(rule.get("activity") or "")].append(rid)
        for entry in (uba.coverage_report or {}).get("rules", []) or []:
            rid = str(entry.get("rule_id"))
            status[rid] = entry.get("status") or status.get(rid, "active")
            notes[rid] = entry.get("note") or ""
            act = str(entry.get("activity") or "")
            if rid not in by_activity[act]:
                by_activity[act].append(rid)
        for rid in uba.disabled_rules or ():
            if rid in status:
                status[rid] = "off"
        try:
            for (rid, act) in uba.store.conn.execute(
                    "SELECT DISTINCT rule_id, activity FROM events"):
                status.setdefault(rid, "active")
                if rid not in by_activity[act]:
                    by_activity[act].append(rid)
        except Exception as e:                       # pragma: no cover
            logger.debug("[Behavioural Engine] rule index from events failed: %s", e)
        self._rule_status, self._rule_notes = status, notes
        self._rules_by_activity = dict(by_activity)
        self._rule_classes = classes

    def _read_case_time_zone(self):
        """The case's UTC offset in minutes at collection: the offset in force
        then (ActiveTimeBias), as case_time_zone.from_connection answers it
        (its "active_offset_minutes"): one source and one order for the
        Behavioural engine and the User Behavior window (round UBA-R2,
        revision 14, F2). UTC = local + bias; a bias case_time_zone cannot use
        is unknown, never UTC.

        Each event's hour_local is its own local hour (round AUD-E, E2): the
        same answer read through uba.engine.workday.Zone(...).local(dt), the
        machine's daylight-saving rule (and its year-by-year rules) applied
        date by date, kept as self._tz_zone. _tz_offset_minutes stays the
        offset at collection; with no zone read, _event_row uses it as set.
        Values present but none usable say so (E3), never "not found"."""
        from uba.engine import case_time_zone
        self._tz_offset_minutes, self._tz_note = None, ""
        self._tz_zone = None
        pool = getattr(self.uba, "db_pool", None)
        bias = None
        state_unknown = False
        unusable = False
        zone = {}
        try:
            conn = pool.get("registry") if pool is not None else None
            if conn is not None:
                zone = case_time_zone.from_connection(conn)
                offset = zone.get("active_offset_minutes") if zone.get("known") else None
                if isinstance(offset, int) and not isinstance(offset, bool):
                    bias = -offset
                # the daylight-saving state at collection not known (round
                # UBA-R2, revision 16, L3): said in the note, never implied;
                # read from case_time_zone's explicit flag, not the note's
                # words (revision 17, note 2)
                state_unknown = zone.get("active_state_unknown") is True
                unusable = zone.get("unusable") is True
        except Exception as e:
            logger.warning("[Behavioural Engine] case time zone not read: %s", e)
        if bias is None:
            if unusable:
                self._tz_note = ("The case's time zone values are in the registry but none gives a "
                                 "usable offset, so hour_local is empty and a step conditioned on it "
                                 "cannot match.")
            else:
                self._tz_note = ("The case's time zone was not found in the registry, so "
                                 "hour_local is empty and a step conditioned on it cannot match.")
            return
        self._tz_offset_minutes = -bias
        rule_held = bool(zone.get("dst") or zone.get("years"))
        try:
            from uba.engine.workday import Zone
            self._tz_zone = Zone(dict(zone, kind="machine"))
            if not self._tz_zone.known:
                self._tz_zone = None
        except Exception as e:
            logger.warning("[Behavioural Engine] the case's zone rule not read: %s", type(e).__name__)
            self._tz_zone, rule_held = None, False
        def utc_label(east):
            return f"UTC{'+' if east >= 0 else '-'}{abs(east) // 60:02d}:{abs(east) % 60:02d}"

        label = utc_label(-bias)
        standard = zone.get("offset_minutes")
        standard = standard if isinstance(standard, int) and not isinstance(standard, bool) else -bias
        std_label = utc_label(standard)
        # the standard offset the hours use while the state at collection is
        # not known, never one stated as the offset at collection (round
        # AUD-E revision 3, R3-Z)
        standard_unknown_note = (
            f"hour_local uses the case's standard offset ({std_label}): whether "
            f"daylight saving was in force at collection is not known (the "
            f"registry's ActiveTimeBias could not be read), so an hour may be "
            f"one off; daylight-saving changes before then are not applied.")
        if self._tz_zone is None and state_unknown:
            # no Zone to read by and the state at collection not known: the
            # hours fall back to the offset case_time_zone gives, which is
            # then the standard one, and the note states no offset at
            # collection as fact (round AUD-E revision 5, R5-F1)
            self._tz_note = standard_unknown_note
        elif self._tz_zone is None:
            # no Zone to read by (it could not be built): hour_local falls
            # back to the offset at collection, and the note says so, never
            # the standard offset it does not use (round AUD-E revision 2,
            # R2-F3)
            self._tz_note = (f"hour_local uses the case's time zone bias at collection "
                             f"({label}); daylight-saving changes before then are not applied.")
        elif rule_held and state_unknown:
            # the rule held, the state at collection not known: the hours
            # follow the rule, and no offset at collection is stated as fact
            # (round AUD-E revision 3, R3-Z)
            self._tz_note = ("hour_local is each event's local hour on the machine's clock, with "
                             "its daylight-saving rule applied date by date; whether daylight "
                             "saving was in force at collection is not known (the registry's "
                             "ActiveTimeBias could not be read).")
        elif rule_held:
            # the rule held: every hour is read date by date (E2), so
            # nothing is left unapplied
            self._tz_note = (f"hour_local is each event's local hour on the machine's clock, with "
                             f"its daylight-saving rule applied date by date (the offset at "
                             f"collection was {label}).")
        elif state_unknown:
            self._tz_note = standard_unknown_note
        elif zone.get("dst_rule_missing") is True:
            # the note says what hour_local reads (revision 1, R1-E2): the
            # standard offset, every day of the year, as Zone does
            self._tz_note = (f"hour_local uses the case's standard offset ({std_label}) on every "
                             f"date: the case keeps no daylight-saving rule for this zone, so an "
                             f"hour in summer may be one off (the offset at collection was "
                             f"{label}).")
        elif standard != -bias:
            self._tz_note = (f"hour_local uses the case's standard offset ({std_label}) on every "
                             f"date (the offset at collection was {label}).")
        else:
            self._tz_note = (f"hour_local uses the case's time zone bias at collection "
                             f"({label}); daylight-saving changes before then are not applied.")

    # ----------------------------------------------------------- compiling --
    def _step_rule_ids(self, step: Dict[str, Any]) -> Tuple[List[str], List[str]]:
        """(rule ids, activities) a step names."""
        def as_list(value):
            if value is None or value == "":
                return []
            return [str(v) for v in value] if isinstance(value, (list, tuple)) else [str(value)]
        return as_list(step.get("rule_id")), as_list(step.get("activity"))

    def _untimed_rule_ids(self, wing: WingConfig) -> set:
        """The rule ids of the Wing's steps flagged "untimed": "present"
        (round CE48-3): the only rows kept with no time of their own."""
        ids = set()
        for step in wing.steps or []:
            if isinstance(step, dict) and step.get("untimed") == UNTIMED_PRESENT:
                rule_ids, activities = self._step_rule_ids(step)
                ids.update(rule_ids)
                for act in activities:
                    ids.update(self._rules_by_activity.get(act, []))
        return ids

    def _is_signal_wing(self, wing: WingConfig) -> bool:
        """A signal Wing (round CE48-2, review M4): an alert.signal block, and
        every rule every step names is a UBA signal rule (behavior_class
        "signal"). A Wing that only adds the block over other rules is an
        ordinary Wing: no grading by age, no lift of the machine-only cap.
        A "chain" block (round CE48-3) qualifies by its stages instead
        (_is_chain)."""
        signal = _signal_of(wing)
        if signal is None or not wing.steps:
            return False
        if signal.get("kind") == "chain":
            return _is_chain(wing)
        for step in wing.steps:
            rule_ids, activities = self._step_rule_ids(step)
            ids = list(rule_ids)
            for act in activities:
                ids.extend(self._rules_by_activity.get(act, []))
            if not ids or any(self._rule_classes.get(rid) != "signal" for rid in ids):
                return False
        return True

    def _step_availability(self, step: Dict[str, Any], index: int) -> Tuple[bool, List[str]]:
        """(can it run, notes). Off / unavailable / unknown rules make a step
        not evaluable; a degraded one runs with a note."""
        rule_ids, activities = self._step_rule_ids(step)
        label = behaviour_step_label(step, index)
        notes: List[str] = []
        candidates: List[str] = list(rule_ids)
        for act in activities:
            found = self._rules_by_activity.get(act, [])
            if not found:
                notes.append(f"{label} is not evaluable: no UBA rule records the "
                             f"activity '{act}'.")
                return False, notes
            candidates.extend(found)
        usable = []
        for rid in candidates:
            status = self._rule_status.get(rid)
            if status is None:
                notes.append(f"{label} is not evaluable: there is no UBA rule '{rid}' "
                             f"(built-in or analyst-created).")
            elif status == "off":
                notes.append(f"{label} not evaluated: rule {rid} is turned off in Settings.")
            elif status == "unavailable":
                why = self._rule_notes.get(rid) or "its data was not parsed for this case"
                notes.append(f"{label} is not evaluable: rule {rid} is unavailable ({why}).")
            else:
                if status == "degraded":
                    why = self._rule_notes.get(rid) or "part of its data is missing"
                    notes.append(f"{label}: rule {rid} is degraded ({why}); a hit still "
                                 f"stands, but no hit is not evidence it did not happen.")
                usable.append(rid)
        return bool(usable), notes

    def _compile_step(self, step: Dict[str, Any]) -> Dict[str, Any]:
        """A Behaviour Wing step as an evaluator sequence step (AND conditions
        on one feather: person, machine or any)."""
        fid = step.get("actor", PERSON) or PERSON
        rule_ids, activities = self._step_rule_ids(step)
        conds = []

        def one_of(field_name, values):
            if len(values) == 1:
                return {"feather_id": fid, "field_name": field_name,
                        "operator": "equals", "value": values[0]}
            return {"feather_id": fid, "field_name": field_name, "operator": "regex",
                    "value": "^(?:" + "|".join(re.escape(v) for v in values) + ")$"}

        if rule_ids:
            conds.append(one_of("rule_id", rule_ids))
        if activities:
            conds.append(one_of("activity", activities))
        min_sev = step.get("min_severity")
        if min_sev in _UBA_RANK:
            allowed = [s for s in UBA_SEVERITIES if _UBA_RANK[s] >= _UBA_RANK[min_sev]]
            conds.append(one_of("severity", allowed))
        for c in step.get("conditions") or []:
            cond = {"feather_id": fid, "field_name": c.get("field_name"),
                    "operator": c.get("operator", "equals"), "value": c.get("value")}
            if c.get("negate"):
                cond["negate"] = True
            conds.append(cond)
        compiled = {"conditions": conds, "logic_operator": "AND",
                    "min_count": int(step.get("min_count", 1) or 1),
                    "count_field": "aggregate_count"}
        # round CE48-3: a flagged step takes rows with no time for presence
        # only; a step without the flag compiles exactly as before
        if step.get("untimed") == UNTIMED_PRESENT:
            compiled["untimed"] = UNTIMED_PRESENT
        return compiled

    def _steps_rule(self, wing: WingConfig) -> Dict[str, Any]:
        alert = wing.alert or {}
        spec = {
            "steps": [self._compile_step(s) for s in wing.steps],
            "ordered": wing.ordered is not False,
            "within_minutes": wing.within_minutes,
            "count_field": "aggregate_count",
            "end_field": "ts_end",      # a burst lasts from ts_start to ts_end
        }
        if wing.ordered is not False and wing.max_gap_minutes is not None:
            spec["max_gap_minutes"] = wing.max_gap_minutes
        # Every step's rows must agree on these (round CE48-1): only when the
        # Wing sets join_on, so a Wing without one compiles as before
        join_on = getattr(wing, "join_on", None)
        if join_on:
            spec["join_fields"] = list(join_on)
        return {
            "rule_id": f"{wing.wing_id}:steps",
            "name": wing.wing_name,
            "semantic_value": wing.proves or wing.wing_name,
            "description": wing.description,
            "rule_type": "sequence",
            "sequence": spec,
            "scope": "wing",
            "severity": alert.get("severity") or "info",
            "technique_id": list(alert.get("technique_id") or []),
            "tactic": list(alert.get("tactic") or []),
        }

    @staticmethod
    def _steps_rule_type(wing: WingConfig) -> str:
        if len(wing.steps) == 1:
            return "threshold" if int(wing.steps[0].get("min_count", 1) or 1) > 1 else "match"
        return "sequence" if wing.ordered is not False else "unordered"

    def _referenced_rules(self, rule: Dict[str, Any], keys=("require_absent",)) -> Tuple[List[str], bool]:
        """UBA rule ids an advanced rule's blocks name through rule_id /
        activity conditions, and whether every such block named one."""
        found: List[str] = []
        all_named = True
        absence = rule.get("absence") or {}
        for key in keys:
            for cond in absence.get(key, []) or []:
                field_name = str(cond.get("field_name") or "")
                value = str(cond.get("value") or "")
                op = cond.get("operator", "equals")
                if field_name not in ("rule_id", "activity") or op not in ("equals", "regex"):
                    all_named = False
                    continue
                names = ([value] if op == "equals"
                         else [v for v in re.findall(r"[A-Za-z0-9_]+", value)])
                for name in names:
                    if field_name == "rule_id":
                        found.append(name)
                    else:
                        found.extend(self._rules_by_activity.get(name, []))
        return found, all_named

    def _absence_problems(self, rule: Dict[str, Any]) -> List[str]:
        """Why an absence rule cannot be evaluated on this case (empty = it can)."""
        rid = rule.get("rule_id", "?")
        names, all_named = self._referenced_rules(rule)
        problems = []
        if not names:
            problems.append(f"Absence rule '{rid}' is not evaluable: its required-absent "
                            f"behaviour names no UBA rule or activity, so its coverage "
                            f"cannot be checked.")
            return problems
        for name in names:
            status = self._rule_status.get(name)
            if status is None:
                problems.append(f"Absence rule '{rid}' is not evaluable: there is no UBA "
                                f"rule '{name}'.")
            elif status == "off":
                problems.append(f"Absence rule '{rid}' is not evaluable: rule {name} is "
                                f"turned off in Settings, so its absence says nothing.")
            elif status in ("unavailable", "degraded"):
                problems.append(f"Absence rule '{rid}' is not evaluable: rule {name} is "
                                f"{status} on this case ({self._rule_notes.get(name) or 'its data is incomplete'}), "
                                f"so its absence says nothing.")
        if not all_named and not problems:
            problems.append(f"Absence rule '{rid}' is not evaluable: one of its "
                            f"required-absent conditions names no UBA rule or activity.")
        return problems

    # --------------------------------------------------------------- events --
    def _select_events(self, rule_ids: List[str], activities: List[str],
                       everything: bool, detail_keys: Iterable[str] = ()) -> List[Dict[str, Any]]:
        """The events the Wing's rules can read: by rule id, by activity, or
        by a details key they name. ``everything`` when a rule names none."""
        conn = self.uba.store.conn
        if everything:
            cursor = conn.execute("SELECT * FROM events")
        else:
            where, params = [], []
            if rule_ids:
                where.append("rule_id IN ({})".format(",".join("?" for _ in rule_ids)))
                params.extend(rule_ids)
            if activities:
                where.append("activity IN ({})".format(",".join("?" for _ in activities)))
                params.extend(activities)
            for key in sorted(set(detail_keys)):
                # LIKE's '_' matches any one character: a superset, never a miss.
                where.append("details_json LIKE ?")
                params.append('%"' + key.replace('%', '') + '":%')
            if not where:
                return []
            cursor = conn.execute("SELECT * FROM events WHERE " + " OR ".join(where), params)
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]

    def _event_row(self, ev: Dict[str, Any], extra_fields: Iterable[str]) -> Dict[str, Any]:
        """An event as the evaluator's row: its fields, the hours, details.*"""
        row = {k: ev.get(k) for k in BEHAVIOUR_EVENT_FIELDS if k in ev}
        ts = ev.get("ts_start")
        row["timestamp"] = ts
        row["hour_utc"] = row["hour_local"] = None
        if ts:
            try:
                dt = datetime.strptime(ts[:19], _TS_FORMAT)
                row["hour_utc"] = dt.hour
                zone = getattr(self, "_tz_zone", None)
                if zone is not None:
                    # the event's own local hour (round AUD-E, E2)
                    row["hour_local"] = zone.local(dt).hour
                elif self._tz_offset_minutes is not None:
                    row["hour_local"] = (dt + timedelta(minutes=self._tz_offset_minutes)).hour
            except ValueError:
                pass
        try:
            details = json.loads(ev.get("details_json") or "{}")
        except ValueError:
            details = {}
        if not isinstance(details, dict):
            details = {}
        for key, value in details.items():
            if isinstance(value, (dict, list, tuple)):
                value = json.dumps(value, default=str)
            row[f"details.{key}"] = value
        # The row's one lane as the UBA store keeps it (round UA, round 7):
        # a person step never takes a row proven someone else's
        lane = ev.get("actor") if ev.get("actor") in _LANES else "undecided"
        self._subject_fields(row, ev, details, lane)
        for name in extra_fields:
            row.setdefault(name, None)
        try:
            row["_evidence"] = json.loads(ev.get("evidence_json") or "[]")
        except ValueError:
            row["_evidence"] = []
        row["_lane"] = lane
        if ev.get(_UNTIMED_ROW):
            row[_UNTIMED_ROW] = True        # presence only (round CE48-3)
        return row

    def _subject_fields(self, row: Dict[str, Any], ev: Dict[str, Any],
                        details: Dict[str, Any], lane: str) -> None:
        """The six fields every row carries (round CE48-1), each always
        present, None included, so a condition or a join never falls through
        to the evaluator's fuzzy field lookup:

        - subject_path, subject_area: the program the row is about
          (the full edition's subject_of, through the case's path rules);
        - lane, own_basis, operator: the stored columns, as stored (lane
          "undecided" for anything but the five lanes);
        - quiet: a Windows program's row with nothing to review - lane
          computer, a basis other
          than "name only", severity routine or notable, not held for review
          and no attack command. A slim store leaves the lane blank, so it is
          false there: the desktop errs towards more signal, never less."""
        from uba.engine import path_geometry
        rules = self._case_path_rules()
        event = dict(ev, details=details)      # the stored row, its details read once
        row["subject_path"], row["subject_area"] = path_geometry.reader().subject_of(event, rules)
        if row["subject_path"] and "~" in row["subject_path"]:
            row["subject_path"] = self._long_profile(row["subject_path"])
        row["lane"] = lane
        row["own_basis"] = ev.get("own_basis")
        row["operator"] = ev.get("operator")
        quiet = False
        computer_own = _signatures()
        if (computer_own is not None and lane == "computer"
                and str(ev.get("own_basis") or "").strip().lower() != computer_own.NAME_ONLY
                and str(ev.get("severity") or "").strip().lower() in _QUIET_SEVERITIES
                and not computer_own.held_for_review(ev)):
            quiet = not computer_own.attack_command(event, rules)
        row["quiet"] = quiet

    def _long_profile(self, key: str) -> str:
        """A path key whose profile folder is an 8.3 short name
        ('c:\\users\\alices~1\\...') with the folder's long name, when
        exactly one of the case's profile folders (ProfileList, through UBA's
        ActorResolver) gives that short name (round CE48-5, the lead's ruling
        Q5) and no other folder the case's MFT lists under \\Users gives it
        too (review of b25e5b4, L-3); the key as it is otherwise, so an
        ambiguous one never joins."""
        m = _SHORT_PROFILE.match(key)
        if not m:
            return key
        folder = self._short_profiles().get(m.group(2).lower())
        return m.group(1) + folder + key[m.end():] if folder else key

    def _short_profiles(self) -> Dict[str, str]:
        """{short name: the one profile folder giving it}, lower case, read
        once per resolver."""
        from uba.engine.path_geometry import reader
        computer_own = reader()
        resolver = getattr(self.uba, "resolver", None)
        cached = getattr(self, "_short_profile_cache", None)
        if cached is not None and cached[0] is resolver:
            return cached[1]
        found: Dict[str, set] = {}
        folders = {}
        try:
            if resolver is not None and hasattr(resolver, "profile_folders_by_sid"):
                folders = resolver.profile_folders_by_sid() or {}
        except Exception as e:                   # a case with no ProfileList
            logger.debug("profile folders unavailable: %s", e)
        # every folder under \\Users the case's MFT lists too (review of
        # b25e5b4, L-3): a stale folder that shortens alike leaves the short
        # name unresolved
        listed = [n for names in folders.values() for n in (names or ())] + self._mft_users_folders()
        for name in listed:
            short = computer_own.short_name(name)
            if short:
                found.setdefault(short.lower(), set()).add(str(name).strip().lower())
        out = {short: next(iter(names)) for short, names in found.items() if len(names) == 1}
        self._short_profile_cache = (resolver, out)
        return out

    def _mft_users_folders(self) -> List[str]:
        """The folders directly under \\Users the case's correlated MFT
        lists (mft_usn_correlated, is_directory 1, './Users/<name>'); [] when
        the case has no such table or no UBA database pool. The table has
        millions of rows on a real disk: it is read by a range on its path
        index (idx_corr_path), './Users/' up to './Users0' ('0' follows '/'),
        never lower() or a leading '%' (round CE48-5, L-3). The correlator
        writes every path from the root as './'."""
        pool = getattr(self.uba, "db_pool", None)
        out = []
        try:
            if pool is None or not pool.has_table("mft_usn_correlated", "mft_usn_correlated"):
                return out
            conn = pool.get("mft_usn_correlated")
            if conn is None:
                return out
            rows = conn.execute(
                "SELECT DISTINCT reconstructed_path FROM mft_usn_correlated "
                "WHERE ((reconstructed_path >= './Users/' AND reconstructed_path < './Users0') "
                "OR (reconstructed_path >= './users/' AND reconstructed_path < './users0')) "
                "AND is_directory = 1 AND reconstructed_path NOT LIKE './%/%/%'")
            for (path,) in rows:
                segs = [x for x in str(path or "").replace("\\", "/").split("/") if x and x != "."]
                if segs and segs[0].endswith(":"):
                    segs = segs[1:]
                if len(segs) == 2 and segs[0].lower() == "users":
                    out.append(segs[1])
        except Exception as e:                   # an unreadable table is no folder
            logger.debug("MFT folders under Users unavailable: %s", e)
        return out

    @staticmethod
    def _condition_fields(rules: List[Dict[str, Any]]) -> List[str]:
        """Every field a compiled rule's conditions name, so each row carries it
        (an absent key would send the evaluator to its fuzzy field matching)."""
        names = set()

        def walk(obj):
            if isinstance(obj, dict):
                if "field_name" in obj and obj.get("field_name"):
                    names.add(str(obj["field_name"]))
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)
        for rule in rules:
            walk(rule)
        return sorted(names)

    def _subjects(self, wing: WingConfig, person_sids: Dict[str, Counter]) -> Tuple[List[str], List[str]]:
        """(SIDs to evaluate, notes) for the Wing's subject."""
        subject = wing.subject or {}
        scope = subject.get("scope", "everyone") or "everyone"
        notes: List[str] = []
        known = dict(getattr(getattr(self.uba, "resolver", None), "known_users", {}) or {})
        if scope == "everyone":
            return sorted(person_sids), notes
        if scope == "sids":
            wanted = {str(s).split(" ")[0].upper() for s in subject.get("sids") or []}
            return sorted(s for s in set(person_sids) | set(known) if s.upper() in wanted), notes
        if scope == "accounts":
            wanted = {str(a).split("\\")[-1].lower() for a in subject.get("accounts") or []}
            sids = set()
            for sid, names in person_sids.items():
                if any(str(n).split("\\")[-1].lower() in wanted for n in names):
                    sids.add(sid)
            for sid, name in known.items():
                if str(name).lower() in wanted:
                    sids.add(sid)
            return sorted(sids), notes
        if scope == "groups":
            wanted = {str(g).lower() for g in subject.get("groups") or []}
            pool = self.uba.db_pool
            if not pool.has_table("registry", "local_groups"):
                notes.append("Subject is a group, but this case has no parsed local group "
                             "membership (registry local_groups): nobody was evaluated.")
                return [], notes
            sids = set()
            try:
                for name, member in pool.get("registry").execute(
                        "SELECT group_name, member_sid FROM local_groups"):
                    if str(name or "").lower() in wanted and member:
                        sids.add(str(member).split(" ")[0])
            except Exception as e:
                notes.append(f"Group membership could not be read ({e}): nobody was evaluated.")
                return [], notes
            return sorted(sids), notes
        notes.append(f"Unknown subject scope '{scope}': nobody was evaluated.")
        return [], notes

    # ----------------------------------------------------------------- run --
    def execute_wing(self, wing, feather_paths: Optional[Dict[str, str]] = None) -> BehaviourWingResult:
        """Run one Behaviour Wing. ``wing`` is its WingConfig (or the dict a
        Wing file holds) - never the executor's converted ``Wing``, which does
        not carry what a Behaviour Wing is made of."""
        wing = self._as_wing_config(wing)
        started = time.time()
        result = BehaviourWingResult(wing_id=wing.wing_id, wing_name=wing.wing_name,
                                     wing_hash=wing_hash(wing))
        ok, reason = engine_registry.check_wing(wing, self.ENGINE_TYPE)
        if not ok:
            result.status = "SKIPPED"
            result.notes.append(reason)
            return result
        problems = wing.category_problems()
        if problems:
            result.status = "NOT_EVALUABLE"
            result.notes.extend(f"Wing '{wing.wing_name}' cannot run: {p}" for p in problems)
            return result
        try:
            self.open_uba()
        except Exception as e:
            result.status = "FAILED"
            result.errors.append(f"User behaviour analysis unavailable: {e}")
            return result
        try:
            self._evaluate_wing(wing, result)
        except Exception as e:
            logger.exception("[Behavioural Engine] Wing %s failed", wing.wing_name)
            result.status = "FAILED"
            result.errors.append(f"Wing '{wing.wing_name}' failed: {e}")
        if self._cancelled and result.status == "COMPLETED":
            result.status = "CANCELLED"
        result.duration_seconds = round(time.time() - started, 3)
        return result

    @staticmethod
    def _as_wing_config(wing) -> WingConfig:
        if isinstance(wing, WingConfig):
            return wing
        if isinstance(wing, dict):
            import contextlib, io
            with contextlib.redirect_stdout(io.StringIO()):   # from_dict prints its steps
                return WingConfig.from_dict(dict(wing))
        raise TypeError(
            f"The Behavioural engine runs a WingConfig (or a Wing file's dict), not a "
            f"{type(wing).__name__}: the converted Wing does not carry a Behaviour "
            f"Wing's steps, time range and subject.")

    def _evaluate_wing(self, wing: WingConfig, result: BehaviourWingResult):
        # Compiled rules are cached by rule id; a Wing edited between two runs
        # of one engine must not reuse its old steps.
        self.evaluator.clear_cache()
        self.evaluator.search_limit_rules = set()
        include_service = bool((wing.subject or {}).get("include_service_accounts"))
        rules: List[Dict[str, Any]] = []
        rule_types: Dict[str, str] = {}
        machine_capable = False
        person_capable = False

        # The steps, if every one of them can run.
        rule_ids, activities = [], []
        if wing.steps:
            runnable = True
            for i, step in enumerate(wing.steps):
                ok, notes = self._step_availability(step, i)
                result.notes.extend(notes)
                runnable = runnable and ok
                ids, acts = self._step_rule_ids(step)
                rule_ids.extend(ids)
                activities.extend(acts)
            if runnable:
                compiled = self._steps_rule(wing)
                rules.append(compiled)
                rule_types[compiled["rule_id"]] = self._steps_rule_type(wing)
                actors = {s.get("actor", PERSON) or PERSON for s in wing.steps}
                machine_capable = machine_capable or bool(actors & {MACHINE, ANY})
                person_capable = person_capable or bool(actors & {PERSON, ANY})
            else:
                result.notes.append(
                    f"The steps of '{wing.wing_name}' were not evaluated: every step must be "
                    f"able to run for the set to be found. The Wing's other rules still ran.")

        # The Wing's own advanced rules (absence / threshold / sequence).
        select_everything = False
        detail_keys: List[str] = []
        for rule in wing.semantic_rules or []:
            rtype = str(rule.get("rule_type", "match") or "match").lower()
            rid = rule.get("rule_id", "?")
            if rtype == "match":
                result.notes.append(f"Rule '{rid}' was not evaluated: in a Behaviour Wing a "
                                    f"single behaviour is written as a step.")
                continue
            if rtype == "absence":
                problems = self._absence_problems(rule)
                if problems:
                    result.notes.extend(problems)
                    continue
            rules.append(rule)
            rule_types[rid] = rtype
            fids = set(self._feathers_of(rule))
            machine_capable = machine_capable or bool(fids & {MACHINE, ANY})
            person_capable = person_capable or bool(fids & {PERSON, ANY})
            ids, acts, keys, everything = self._selectors_of_rule(rule)
            rule_ids.extend(ids)
            activities.extend(acts)
            detail_keys.extend(keys)
            select_everything = select_everything or everything

        if not rules:
            result.status = "NOT_EVALUABLE"
            return

        extra_fields = self._condition_fields(rules)
        events = self._select_events(sorted(set(rule_ids)), sorted(set(activities)),
                                     select_everything, detail_keys)
        result.events_selected = len(events)
        start = _naive_utc_text(getattr(self.filters, "time_period_start", None))
        end = _naive_utc_text(getattr(self.filters, "time_period_end", None))

        person_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        names_by_sid: Dict[str, Counter] = defaultdict(Counter)
        machine_rows: List[Dict[str, Any]] = []
        timeless: Counter = Counter()
        outside: Counter = Counter()
        no_sid = 0
        bounded = 0
        # Rows a flagged step may take with no time (round CE48-3): only a
        # Wing with a flagged step keeps them, and only for those steps' rules
        untimed_ids = self._untimed_rule_ids(wing) if rules and rules[0].get(
            "rule_id") == f"{wing.wing_id}:steps" else set()
        # actor_type read through the one normaliser (round UBA-R2, revision
        # 14, F8): ' user ' is a User, 'system' + U+001C is no System
        from uba.engine.models import ACTOR_SYSTEM, ACTOR_USER, actor_type_key
        for ev in events:
            sid = ev.get("actor_sid") or ""
            kind = actor_type_key(ev.get("actor_type"))
            is_person = (kind == ACTOR_USER and sid) or (
                include_service and sid and kind == ACTOR_SYSTEM)
            key = sid if is_person else ""
            ts = ev.get("ts_start")
            upper_bound = bool(ts) and _upper_bound_only(ev)
            if upper_bound:
                # a Run value dated only by its key's last write (review M2):
                # untimed for a window, as it was before CE48-2 timed it
                ts = None
            untimed = False
            if not ts:
                if ev.get("rule_id") not in untimed_ids:
                    bounded += 1 if upper_bound else 0
                    timeless[key] += 1
                    continue
                # presence only: not placed in time, never filtered by it
                untimed = True
            elif (start and (ev.get("ts_end") or ts) < start) or (end and ts > end):
                outside[key] += 1
                continue
            if untimed:
                ev = dict(ev, ts_start=None, ts_end=None, **{_UNTIMED_ROW: True})
            # A person's step takes the account's rows on the person's lane or
            # the undecided one; a row proven not the person's (lane computer or
            # apps, round UA's lanes) is the machine's, under
            # whatever account it ran (round 7, R4: detection never weakens,
            # and no account makes the computer's work a person's)
            if is_person and ev.get("actor") in _NOT_THE_PERSON:
                machine_rows.append(self._event_row(ev, extra_fields))
                continue
            if is_person:
                row = self._event_row(ev, extra_fields)
                person_rows[sid].append(row)
                if ev.get("actor_name"):
                    names_by_sid[sid][ev["actor_name"]] += 1
            elif kind == ACTOR_USER:
                no_sid += 1               # a name that matches no profile: not a person key
            else:
                machine_rows.append(self._event_row(ev, extra_fields))
        result.not_evaluated = {
            "timeless": sum(timeless.values()),
            "no_sid": no_sid,
            "outside_time_filter": sum(outside.values()),
        }
        if no_sid:
            result.notes.append(
                f"{no_sid} event(s) were not evaluated: they name a person whose account "
                f"matches no profile on this computer, so they carry no SID.")
        if result.not_evaluated["timeless"]:
            result.notes.append(
                f"{result.not_evaluated['timeless']} event(s) were not evaluated: they have "
                f"no recorded time, so they cannot be placed in a time range.")
        if bounded:
            result.notes.append(
                f"{bounded} of them are Run values whose only time is their registry key's last "
                f"write, an upper bound on every value under the key, not when the value was set.")
        if result.not_evaluated["outside_time_filter"]:
            result.notes.append(
                f"{result.not_evaluated['outside_time_filter']} event(s) fall outside the "
                f"run's time filter and were not evaluated.")
        if self._tz_offset_minutes is None and any(f == "hour_local" for f in extra_fields):
            result.notes.append(self._tz_note)

        sids, subject_notes = self._subjects(wing, names_by_sid)
        result.notes.extend(subject_notes)
        subjects: List[Tuple[str, List[Dict[str, Any]]]] = []
        if person_capable:
            subjects.extend((sid, person_rows.get(sid, [])) for sid in sids)
        if machine_capable:
            subjects.append(("", []))          # the machine itself: no person's events
        machine_ids = {id(r) for r in machine_rows}
        result.events_evaluated = (sum(len(person_rows.get(s, [])) for s in sids)
                                   + (len(machine_rows) if machine_capable else 0))
        # Every selected event is evaluated or counted with its reason.
        if machine_rows and not machine_capable:
            result.not_evaluated["no_person"] = len(machine_rows)
            result.notes.append(
                f"{len(machine_rows)} event(s) were not evaluated: they name no person "
                f"(the system, a program, or no account recorded), and this Wing's steps "
                f"take only a person's own events.")
        watched = set(sids) if person_capable else set()
        outside_subject = sum(len(rows) for sid, rows in person_rows.items()
                              if sid not in watched)
        if outside_subject:
            result.not_evaluated["outside_subject"] = outside_subject
            result.notes.append(
                f"{outside_subject} event(s) belong to people outside this Wing's subject "
                f"and were not evaluated.")

        total = len(subjects)
        for done, (sid, rows) in enumerate(subjects, 1):
            if self._cancelled:
                result.status = "CANCELLED"
                result.notes.append(f"Cancelled ({self._cancel_reason}) after "
                                    f"{done - 1} of {total} people.")
                break
            name = self._display_name(sid, names_by_sid.get(sid))
            entry = result.people.setdefault(sid, {
                "actor_sid": sid, "actor_name": name,
                "names": sorted(names_by_sid.get(sid, {})),
                # The machine subject is evaluated over the machine events.
                "events_evaluated": len(rows) if sid else len(machine_rows),
                "events_timeless": timeless.get(sid, 0),
                "events_outside_time_filter": outside.get(sid, 0), "hits": 0})
            capped = False
            capped_joined = False
            ceiling_left = 0              # occurrences past the ceiling, not listed
            for rule in rules:
                join = self._rule_join(wing, rule)
                matches = self._occurrences(wing, sid, rule, rows, machine_rows, machine_ids)
                if join:
                    # a Wing joined on its program counts the cap per program
                    # (the lead's ruling Q1, round CE48-4): with more programs
                    # than the cap, the newest is never the one lost
                    per_key: Counter = Counter()
                    kept = []
                    for match in matches:
                        witness = match.witness or []
                        key = _join_key(witness[0], join) if witness else None
                        if per_key[key] >= self.OCCURRENCE_CAP:
                            capped_joined = True
                            continue
                        per_key[key] += 1
                        kept.append(match)
                    # the backstop (review of bce6776, M-1): at most
                    # HIT_CEILING hits per Wing per person; past it the
                    # newest are kept, the earliest are not listed
                    room = max(self.HIT_CEILING - entry["hits"], 0)
                    if len(kept) > room:
                        ceiling_left += len(kept) - room
                        kept = kept[len(kept) - room:] if room else []
                    matches = kept
                for match in matches:
                    if not join and entry["hits"] >= self.OCCURRENCE_CAP:
                        capped = True
                        break
                    hit = self._hit(wing, result, match, sid, name, rule_types, machine_ids)
                    hit["occurrence"] = entry["hits"] + 1
                    result.hits.append(hit)
                    entry["hits"] += 1
                if capped:
                    break
            if ceiling_left:
                # "for one person" only when it is one (review L-b): the
                # machine's events are no person's
                whose = " for one person" if sid else ""
                text = (f"{name}: '{wing.wing_name}' reached its ceiling of "
                        f"{self.HIT_CEILING:,} hits{whose}; the {ceiling_left:,} "
                        f"earliest occurrence(s) beyond it are not listed (hit ceiling).")
                entry["note"] = text
                result.notes.append(text)
            if capped_joined and not capped:
                text = (f"{name}: the first {self.OCCURRENCE_CAP} occurrences of "
                        f"'{wing.wing_name}' for one program are listed; its later ones were "
                        f"not searched (occurrence cap, counted per program).")
                entry["note"] = text
                result.notes.append(text)
            if capped:
                text = (f"{name}: the first {self.OCCURRENCE_CAP} occurrences of "
                        f"'{wing.wing_name}' are listed; later ones were not searched "
                        f"(occurrence cap).")
                entry["note"] = text
                result.notes.append(text)
            self._emit_phase_progress(f"Behaviour Wing '{wing.wing_name}'", done, total,
                                      unit="people")
        result.people_evaluated = len([s for s, _ in subjects if s])
        # A search that spent its node budget is said, never a silent no-match
        # (round CE48-3, review H1)
        if getattr(self.evaluator, "search_limit_rules", None):
            result.notes.append(
                f"Search limit reached: the search for '{wing.wing_name}' stopped after "
                f"{self.evaluator._STEP_SET_SEARCH_LIMIT:,} steps without a result at least once, "
                f"so a set it did not reach may exist; no hit there is not evidence it did not "
                f"happen.")

    # Every non-overlapping occurrence of a Wing's rule for one person is its
    # own hit, up to this many per Wing per person, or per program for a Wing
    # joined on its program (round CE48-4, ruling Q1); a cap reached is noted
    # on the Wing's result and the person's behaviour_actors row.
    OCCURRENCE_CAP = 100
    # A joined Wing's backstop: at most this many hits per Wing per person,
    # whatever the number of programs (review of bce6776, M-1); a ceiling
    # reached is noted, naming it
    HIT_CEILING = 2000

    @staticmethod
    def _rule_join(wing: WingConfig, rule: Dict[str, Any]) -> List[str]:
        """The fields a Wing's steps rule is joined on ([] for any other rule
        or a Wing without join_on)."""
        if rule.get("rule_id") != f"{wing.wing_id}:steps":
            return []
        return list(getattr(wing, "join_on", None) or [])

    def _occurrences(self, wing: WingConfig, sid: str, rule: Dict[str, Any],
                     rows: List[Dict[str, Any]], machine_rows: List[Dict[str, Any]],
                     machine_ids: set):
        """Each non-overlapping occurrence of ``rule`` for one person, earliest
        first: evaluate, keep the hit, take its events out of the pool, look
        again.

        Step sets and sequences find the earliest set first, so everything that
        starts at or before a hit's end is dropped before the next search: the
        next occurrence starts after it. A threshold reports its busiest window,
        so only the rows inside that window are dropped, and a later window that
        would overlap an earlier one is not counted twice. An absence is one
        statement per person. A person's occurrence that rests only on machine
        events is not theirs; it is skipped (the machine row reports it).

        A Wing joined on fields (join_on, round CE48-1) has occurrences per
        joined value (round CE48-2): a hit about one program takes only that
        program's rows out of the pool and overlaps only its own earlier
        hits, so two programs first seen in the same hour are two hits. A
        Wing without join_on runs exactly as before.
        """
        rtype = str(rule.get("rule_type", "match") or "match").lower()
        forward = rtype == "sequence"
        person_pool, machine_pool = list(rows), list(machine_rows)
        join = self._rule_join(wing, rule)
        if join:
            # only a joined value with a row for every step can ever be a
            # hit: the rest never enter a search (round CE48-3, review H1)
            keep_keys = self._joinable_keys(wing, join, person_pool + machine_pool)
            if keep_keys is not None:
                person_pool = [r for r in person_pool if _join_key(r, join) in keep_keys]
                machine_pool = [r for r in machine_pool if _join_key(r, join) in keep_keys]
        if not join:
            yield from self._occurrence_loop(wing, sid, rule, rtype, forward, join,
                                             person_pool, machine_pool, machine_ids)
            return
        # Linear (review of bce6776, M-1): the pool is grouped by its joined
        # value once and each value is searched over its own rows only; a
        # row with no joined value joins no set. A join key that spent its
        # search budget stays spent for the rest of its loop (final check
        # M-a). The occurrences come back earliest first across programs.
        groups: Dict[Any, Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]] = {}
        for pool, side in ((person_pool, 0), (machine_pool, 1)):
            for r in pool:
                key = _join_key(r, join)
                if key is None:
                    continue
                groups.setdefault(key, ([], []))[side].append(r)
        found = []
        for key in sorted(groups):
            own_person, own_machine = groups[key]
            self.evaluator.spent_join_keys = set()
            try:
                for match in self._occurrence_loop(wing, sid, rule, rtype, forward, join,
                                                   own_person, own_machine, machine_ids):
                    witness = match.witness or []
                    start = min((r.get("ts_start") for r in witness if r.get("ts_start")),
                                default="")
                    found.append((str(start), len(found), match))
            finally:
                self.evaluator.spent_join_keys = None
        found.sort(key=lambda f: (f[0], f[1]))
        for _start, _n, match in found:
            yield match

    def _occurrence_loop(self, wing: WingConfig, sid: str, rule: Dict[str, Any], rtype: str,
                         forward: bool, join: List[str], person_pool: List[Dict[str, Any]],
                         machine_pool: List[Dict[str, Any]], machine_ids: set):
        """_occurrences' search loop (its docstring)."""
        spans: Dict[Any, List[Tuple[str, str]]] = defaultdict(list)
        # occurrences found, per joined program (one count, None, unjoined):
        # a joined Wing's cap is per program (the lead's ruling Q1, CE48-4)
        found: Counter = Counter()
        dropped = 0
        rounds = self.OCCURRENCE_CAP * 4
        if join:
            # every round takes rows out of the pool or ends the loop
            rounds = max(rounds, len(person_pool) + len(machine_pool) + 1)
        for _ in range(rounds):
            if join and not person_pool and not machine_pool:
                return                # a joined set needs rows: none left
            evidence = ([{"feather_id": PERSON, "data": r} for r in person_pool]
                        + [{"feather_id": MACHINE, "data": r} for r in machine_pool]
                        + [{"feather_id": ANY, "data": r} for r in person_pool + machine_pool])
            matches = self.evaluator.evaluate_identity(
                {"identity_type": "person", "identity_value": sid, "evidence": evidence},
                wing_id=wing.wing_id, wing_rules=[rule], allow_advanced=True,
                wing_rules_only=True)
            spent = self.evaluator.spent_join_keys if join else None
            if spent and len(spent) > dropped:
                dropped = len(spent)
                gone = lambda r: SemanticRuleEvaluator._seq_join_key(r, join) in spent
                person_pool = [r for r in person_pool if not gone(r)]
                machine_pool = [r for r in machine_pool if not gone(r)]
            if not matches:
                return
            match = matches[0]
            witness = match.witness or []
            starts = [r.get("ts_start") for r in witness if r.get("ts_start")]
            ends = [r.get("ts_end") or r.get("ts_start") for r in witness if r.get("ts_start")]
            span = (min(starts), max(ends)) if starts else None
            machine_only = bool(witness) and all(id(r) in machine_ids for r in witness)
            # the joined value this occurrence is about (None: not joined)
            key = _join_key(witness[0], join) if (join and witness) else None
            overlaps = span is not None and any(
                not (span[1] < a or span[0] > b) for a, b in spans[key])
            if not (sid and machine_only) and not overlaps:
                found[key] += 1
                if span is not None:
                    spans[key].append(span)
                yield match
                if found[key] > self.OCCURRENCE_CAP:
                    if not join:
                        return        # one past the cap: enough to say the cap was reached
                    # one past this program's cap: its rows leave the pool,
                    # the other programs are still searched
                    before = len(person_pool) + len(machine_pool)
                    person_pool = [r for r in person_pool if _join_key(r, join) != key]
                    machine_pool = [r for r in machine_pool if _join_key(r, join) != key]
                    if len(person_pool) + len(machine_pool) == before:
                        return
                    continue
            if rtype == "absence" or span is None:
                return
            before = len(person_pool) + len(machine_pool)
            if forward:
                taken = lambda r: (r.get("ts_start") or "") <= span[1]
            else:
                taken = lambda r: span[0] <= (r.get("ts_start") or "") <= span[1]
            if key is None:
                keep = lambda r: not taken(r)
            else:
                # another program's rows stay for its own occurrence
                keep = lambda r: not taken(r) or _join_key(r, join) not in (None, key)
            person_pool = [r for r in person_pool if keep(r)]
            machine_pool = [r for r in machine_pool if keep(r)]
            if len(person_pool) + len(machine_pool) == before:
                return                # nothing left to take: no further occurrence

    def _joinable_keys(self, wing: WingConfig, join: List[str],
                       rows: List[Dict[str, Any]]) -> Optional[set]:
        """The joined values that have a row of every step's rules (by rule
        id or activity: a superset of what the step's conditions take), or
        None when a step names neither (nothing can be ruled out)."""
        per_step = []
        for step in wing.steps or []:
            ids, acts = self._step_rule_ids(step)
            ids, acts = set(ids), set(acts)
            if not ids and not acts:
                return None
            per_step.append((ids, acts))
        if not per_step:
            return None
        found = [set() for _ in per_step]
        for r in rows:
            key = _join_key(r, join)
            if key is None:
                continue
            rid, act = r.get("rule_id"), r.get("activity")
            for i, (ids, acts) in enumerate(per_step):
                if rid in ids or act in acts:
                    found[i].add(key)
        return set.intersection(*found)

    @staticmethod
    def _feathers_of(rule: Dict[str, Any]) -> List[str]:
        from ..config.wing_config import _rule_feather_ids
        return _rule_feather_ids(rule)

    def _selectors_of_rule(self, rule: Dict[str, Any]) -> Tuple[List[str], List[str], List[str], bool]:
        """(rule ids, activities, details keys, everything) an advanced rule
        reads. Each condition block (an absence condition, a threshold
        condition, a sequence step) must name a rule id, an activity or a
        details key; one that names none means every event is read."""
        ids: List[str] = []
        acts: List[str] = []
        keys: List[str] = []
        everything = False

        def narrow(cond) -> bool:
            if not isinstance(cond, dict):
                return False
            field_name = str(cond.get("field_name") or "")
            op = cond.get("operator", "equals")
            value = str(cond.get("value") or "")
            if cond.get("negate") or op in ("not_equals",):
                return False
            if field_name in ("rule_id", "activity"):
                names = [value] if op == "equals" else re.findall(r"[A-Za-z][A-Za-z0-9_]*", value)
                if not names:
                    return False
                if field_name == "rule_id":
                    ids.extend(names)
                else:
                    acts.extend(names)
                    for name in names:
                        ids.extend(self._rules_by_activity.get(name, []))
                return True
            if field_name.startswith("details."):
                keys.append(field_name[len("details."):])
                return True
            return False

        blocks: List[Tuple[List[Dict[str, Any]], bool]] = []   # (conditions, AND?)
        absence = rule.get("absence") or {}
        for key in ("expect_present", "require_absent"):
            for cond in absence.get(key, []) or []:
                blocks.append(([cond], False))
        threshold = rule.get("threshold") or {}
        if threshold.get("condition"):
            blocks.append(([threshold["condition"]], False))
        if threshold.get("conditions"):
            blocks.append((list(threshold["conditions"]),
                           str(threshold.get("logic_operator", "") or "").upper() == "AND"))
        for st in (rule.get("sequence") or {}).get("steps", []) or []:
            conds = st.get("conditions") or ([st] if "field_name" in st else [])
            and_mode = str(st.get("logic_operator", "") or "").upper() == "AND"
            blocks.append((conds, and_mode))
        if not blocks:
            return ids, acts, keys, True
        for conds, and_mode in blocks:
            if and_mode:
                # Every condition must hold, so ONE narrowing condition selects
                # a superset - the most specific: a rule or activity first.
                ranked = sorted(conds, key=lambda c: 0 if isinstance(c, dict) and str(
                    c.get("field_name") or "") in ("rule_id", "activity") else 1)
                ok = any(narrow(c) for c in ranked)   # stops at the first that narrows
            else:
                results = [narrow(c) for c in conds]
                ok = bool(results) and all(results)
            if not ok:
                everything = True
        return ids, acts, keys, everything

    def _display_name(self, sid: str, names: Optional[Counter]) -> str:
        if not sid:
            return "(no account recorded)"
        known = getattr(getattr(self.uba, "resolver", None), "known_users", {}) or {}
        if sid in known:
            return str(known[sid])
        if names:
            return names.most_common(1)[0][0]
        return sid

    def _hit(self, wing: WingConfig, result: BehaviourWingResult, match, sid: str,
             name: str, rule_types: Dict[str, str], machine_ids: set) -> Dict[str, Any]:
        witness = match.witness or []
        steps_rows = match.witness_steps or [witness]
        event_ids = list(dict.fromkeys(r.get("event_id") for r in witness if r.get("event_id")))
        refs: Dict[tuple, Dict[str, Any]] = {}
        for row in witness:
            for ref in row.get("_evidence") or []:
                key = (ref.get("db"), ref.get("table"), ref.get("role", "primary"))
                merged = refs.setdefault(key, {"db": key[0], "table": key[1], "role": key[2],
                                               "rowids": [], "count": 0, "event_ids": []})
                for rid in ref.get("rowids") or []:
                    if rid not in merged["rowids"]:
                        merged["rowids"].append(rid)
                if ref.get("rowid_range"):
                    merged.setdefault("rowid_ranges", []).append(ref["rowid_range"])
                merged["count"] += int(ref.get("count") or len(ref.get("rowids") or []))
                if row.get("event_id") and row["event_id"] not in merged["event_ids"]:
                    merged["event_ids"].append(row["event_id"])
        starts = [r.get("ts_start") for r in witness if r.get("ts_start")]
        ends = [r.get("ts_end") or r.get("ts_start") for r in witness if r.get("ts_start")]
        uba_sev = max((r.get("severity") for r in witness if r.get("severity") in _UBA_RANK),
                      key=lambda s: _UBA_RANK[s], default="routine")
        is_steps = match.rule_id == f"{wing.wing_id}:steps"
        alert = wing.alert or {}
        severity = (alert.get("severity") if is_steps else match.severity) or ""
        if severity not in _ALERT_RANK:
            severity = SEVERITY_MAP.get(uba_sev, "info")
        alert_says = severity           # what the cap note names (review L2)
        # A signal Wing's alert (round CE48-2): graded by the item's age and
        # lowered to info for an application at its verified home
        # (only a Wing whose every step is signal rules: review M4)
        signal = _signal_of(wing) if is_steps and self._is_signal_wing(wing) else None
        # a chain is a signal only when its data says so (round CE48-3,
        # review M2): no quiet row, and it ran from a user folder
        if signal is not None and signal.get("kind") == "chain" and not _chain_data_lifts(witness):
            signal = None
        chain = signal is not None and signal.get("kind") == "chain"
        home_note = ""
        rules = self._case_path_rules() if signal is not None else None
        if signal is not None:
            severity, graded = _signal_severity(severity, signal, witness, rules)
            home_note = " ".join(graded)
        clamped = None
        if signal is not None:
            # a signal Wing never raises critical, whoever's rows (Q4, L2);
            # clamped before an untimed link lowers it (review L1)
            if _ALERT_RANK[severity] > _ALERT_RANK[SIGNAL_MAX_SEVERITY]:
                clamped, severity = severity, SIGNAL_MAX_SEVERITY
        clamp_note = (f" A signal is never '{clamped}': it is listed at '{SIGNAL_MAX_SEVERITY}', "
                      f"the most a signal Wing raises." if clamped else "")
        # A flagged step filled by rows with no time of their own (round
        # CE48-3): presence only, the hit says so and is one step lower
        flagged = is_steps and any(isinstance(s, dict) and s.get("untimed") == UNTIMED_PRESENT
                                   for s in wing.steps)
        untimed_steps = []
        if flagged:
            for i, rows in enumerate(steps_rows):
                if i < len(wing.steps) and rows and all(r.get(_UNTIMED_ROW) for r in rows):
                    untimed_steps.append(i)
        untimed_note = ""
        if untimed_steps:
            lowered = _lower(severity)
            named = ", ".join(behaviour_step_label(wing.steps[i], i) for i in untimed_steps)
            untimed_note = (f"{named}: present, time not recorded (the row has no time of its own, "
                            f"or only its registry key's last write). It fills the step by presence, "
                            f"never by order, and the hit is one step lower ('{lowered}', not "
                            f"'{severity}').")
            severity = lowered
        # A chain is at most medium unless it arrived by a flagged or risky
        # download (the lead's ruling on review M1), from a risky origin, or
        # its program is unsigned (round CE48-5): a ceiling, applied last
        if chain and _ALERT_RANK[severity] > _ALERT_RANK[CHAIN_PLAIN_MAX_SEVERITY]:
            lift = _chain_lift(witness, rules)
            if not lift:
                untimed_note = (f"{untimed_note} " if untimed_note else "") + (
                    f"A chain is listed at most '{CHAIN_PLAIN_MAX_SEVERITY}' (the Wing's alert says "
                    f"'{severity}') unless it arrived by a download the browser flagged or one from a "
                    f"risky source, arrived from a risky origin, or its program is unsigned.")
                severity = CHAIN_PLAIN_MAX_SEVERITY
            elif lift != "flagged":
                untimed_note = (f"{untimed_note} " if untimed_note else "") + (
                    f"Listed at '{severity}', above the '{CHAIN_PLAIN_MAX_SEVERITY}' a chain is held "
                    f"to otherwise: {lift}.")
        # Nobody's account is recorded on any of its events: such a hit is
        # context about the machine, never an accusation - at most 'low'
        # (UBA's 'notable').
        machine_only = not sid or (bool(witness) and all(id(r) in machine_ids for r in witness))
        note = None
        if machine_only and signal is not None and _signal_lifts_cap(wing):
            # ruling (b): a program or a file first seen is the machine's own
            # fact, so the cap does not apply (the plain words: review of
            # bce6776)
            fact = (SIGNAL_MACHINE_FACT if signal.get("kind") == "chain"
                    else SIGNAL_MACHINE_FACT_NEW)
            note = f"{fact}{clamp_note}"
        elif clamped and not machine_only:
            note = clamp_note.strip()
        elif machine_only:
            if _ALERT_RANK[severity] > _ALERT_RANK[MACHINE_ONLY_MAX_SEVERITY]:
                note = (f"Rests only on events with no account recorded: severity capped at "
                        f"'{MACHINE_ONLY_MAX_SEVERITY}' (the Wing's alert says '{alert_says}').")
                severity = MACHINE_ONLY_MAX_SEVERITY
        if untimed_note:
            note = f"{note} {untimed_note}" if note else untimed_note
        if home_note:
            note = f"{note} {home_note}" if note else home_note
        steps = []
        for i, rows in enumerate(steps_rows):
            if is_steps and i < len(wing.steps):
                label = behaviour_step_label(wing.steps[i], i)
            elif len(steps_rows) > 1:
                label = f"Step {i + 1} of rule {match.rule_id}"
            else:
                label = f"Events that met rule {match.rule_id}"
            steps.append({
                "step": i + 1, "label": label,
                "actor": (wing.steps[i].get("actor", PERSON) if is_steps and i < len(wing.steps)
                          else None),
                "event_ids": [r.get("event_id") for r in rows],
                "rule_ids": sorted({r.get("rule_id") for r in rows if r.get("rule_id")}),
                "first_ts": min((r.get("ts_start") for r in rows if r.get("ts_start")), default=None),
                "machine_events": all(id(r) in machine_ids for r in rows) if rows else False,
                "count": sum(int(r.get("aggregate_count") or 1) for r in rows),
                # the lanes of the step's rows (round UA, round 7)
                "lanes": sorted({r.get("_lane") or "undecided" for r in rows}),
            })
            if flagged:
                # only a Wing with a flagged step says which step had no time
                steps[-1]["untimed"] = i in untimed_steps
        # Who, said by the lanes (round 7, R4): "<person> did it" only when
        # every row is on the person's lane, else "on <person>'s account"
        lanes = {r.get("_lane") or "undecided" for r in witness}
        if not sid:
            who = "on no person's account"
        elif witness and lanes == {"person"}:
            who = "%s did it" % name
        else:
            who = "on %s's account" % name
        hosts = [r.get("host") for r in witness if r.get("host")]
        if signal is not None:
            # a signal hit is graded by the signal (age, home, chain), not by
            # its rows' UBA severity: it is shown in its own grade, as the
            # Signals tab shows its alert (review of bce6776, colour)
            uba_sev = CORRELATION_TO_UBA.get(severity, uba_sev)
        hit = {
            "wing_id": wing.wing_id, "wing_name": wing.wing_name,
            "rule": match.rule_id, "rule_name": match.rule_name,
            "rule_type": rule_types.get(match.rule_id, match.rule_type),
            "actor_sid": sid, "actor_name": name, "who": who,
            "host": hosts[0] if hosts else (getattr(self.uba, "host", "") or ""),
            "first_ts": min(starts) if starts else None,
            "last_ts": max(ends) if ends else None,
            "severity": severity, "uba_severity": uba_sev,
            "technique_id": list((alert.get("technique_id") if is_steps else match.technique_id) or []),
            "tactic": list((alert.get("tactic") if is_steps else match.tactic) or []),
            "event_ids": event_ids,
            "steps": steps,
            "evidence_refs": list(refs.values()),
            "conditions": list(match.conditions or []),
            "machine_steps": sum(1 for s in steps if s["machine_events"]),
            "uba_rules_hash": self._uba_rules_hash(),
            "wing_hash": result.wing_hash,
            "machine_only": machine_only,
            "note": (f"{HIT_IS_A_POINTER} {note}" if note else None),
        }
        # a signal hit names its program and its kind, for the one alert per
        # program (round CE48-3); an ordinary Wing's hit carries neither
        if signal is not None:
            hit["subject_path"] = next((r.get("subject_path") for r in witness
                                        if r.get("subject_path")), None)
            hit["signal_kind"] = signal.get("kind")
            hit["signal_subject"] = signal.get("subject")
            # where the program came from (round CE48-5): kind, risky, host
            # and words, never a URL; None when no origin was read
            origin = _witness_origin(witness)
            hit["origin"] = ({k: origin.get(k) for k in ("kind", "risky", "host", "words")
                              if origin.get(k) is not None} if origin else None)
        # a first-seen signal hit says what it found in one sentence (design
        # 2.1, "Alert"); any other Wing's hit is as before
        if signal is not None and signal.get("kind") == "first_seen":
            hit["sentence"] = _first_seen_sentence(witness, sid, name)
        return hit

    def _uba_rules_hash(self) -> str:
        stamp = getattr(self.uba, "stamp", None) or {}
        rules_sha = stamp.get("rules_sha256") or ""
        user = stamp.get("user_rules_hash") or ""
        if not user:
            return rules_sha
        return hashlib.sha256(f"{rules_sha}:{user}".encode("utf-8")).hexdigest()

    # ------------------------------------------------------------- execute --
    def execute(self, wing_configs: List[Any]) -> Dict[str, Any]:
        """Run every Behaviour Wing given; store the run when an output folder
        is known. A Wing of another category is recorded SKIPPED with its
        reason, never dropped."""
        started_utc = _utc_now_text()
        t0 = time.time()
        self.results = []
        errors: List[str] = []
        warnings: List[str] = []
        wings = [self._as_wing_config(w) for w in (wing_configs or [])]
        # A run holding only Wings of other categories records them SKIPPED;
        # it has no reason to open (or rebuild) the case's UBA analysis.
        if any(engine_registry.check_wing(w, self.ENGINE_TYPE)[0] for w in wings):
            try:
                self.open_uba()
            except Exception as e:
                errors.append(f"User behaviour analysis unavailable: {e}")

        db = None
        hit_ids: Dict[int, int] = {}            # id(hit) -> its behaviour_hits row
        alerts: List[Dict[str, Any]] = []
        if self.output_dir:
            os.makedirs(self.output_dir, exist_ok=True)
            from .database_persistence import ResultsDatabase, SignalRefKeyDamaged, stored_wing_config
            db = ResultsDatabase(os.path.join(self.output_dir, "correlation_results.db"))
            if self.execution_id is None:
                self.execution_id = db.create_execution_placeholder(
                    # the wing and its place in the run, as every wing's
                    # execution keeps them (D152-CEBAR3)
                    wing_config=stored_wing_config(self.config),
                    pipeline_name=getattr(self.config, "pipeline_name", None) or "Behaviour Wings",
                    output_dir=self.output_dir,
                    case_name=getattr(self.config, "case_name", "") or "",
                    investigator=getattr(self.config, "investigator", "") or "",
                    engine_type=self.ENGINE_TYPE,
                    pipeline_config=(self.config.to_dict() if hasattr(self.config, "to_dict") else None),
                    time_period_start=_naive_utc_text(getattr(self.filters, "time_period_start", None)),
                    time_period_end=_naive_utc_text(getattr(self.filters, "time_period_end", None)),
                    run_group_id=getattr(self.config, "run_group_id", None))
        try:
            for wing in wings:
                if self._cancelled:
                    warnings.append(f"Cancelled ({self._cancel_reason}) before Wing "
                                    f"'{wing.wing_name}'.")
                    break
                ok, reason = engine_registry.check_wing(wing, self.ENGINE_TYPE)
                if not ok:
                    warnings.append(reason)
                    print(f"[WARN] {reason}")
                    if db is not None:
                        db.record_skipped_wing(self.execution_id, {
                            "wing_id": wing.wing_id, "wing_name": wing.wing_name,
                            "wing_category": wing.wing_category,
                            "engine_type": self.ENGINE_TYPE, "reason": reason})
                    continue
                if errors and self.uba is None:
                    res = BehaviourWingResult(wing_id=wing.wing_id, wing_name=wing.wing_name,
                                              wing_hash=wing_hash(wing), status="FAILED",
                                              errors=list(errors))
                else:
                    res = self.execute_wing(wing)
                self.results.append(res)
                for note in res.notes:
                    logger.info("[Behavioural Engine] %s: %s", wing.wing_name, note)
                errors.extend(res.errors)
                if db is not None:
                    res.result_id = db.save_behaviour_result(
                        self.execution_id, wing.wing_id, wing.wing_name,
                        total_hits=len(res.hits), events_evaluated=res.events_evaluated,
                        duration_seconds=res.duration_seconds, status=res.status,
                        info={"notes": res.notes, "not_evaluated": res.not_evaluated,
                              "events_selected": res.events_selected,
                              "people_evaluated": res.people_evaluated,
                              "wing_hash": res.wing_hash, "wing_category": WING_CATEGORY_BEHAVIOUR},
                        filters={"time_period_start": _naive_utc_text(
                                     getattr(self.filters, "time_period_start", None)),
                                 "time_period_end": _naive_utc_text(
                                     getattr(self.filters, "time_period_end", None))})
                    db.save_behaviour_hits(self.execution_id, res.result_id, res.hits,
                                           hit_ids=hit_ids)
            finished_utc = _utc_now_text()
            self.run_record = self._run_record(wings, started_utc, finished_utc, errors)
            actors = self._actor_rows()
            # one alert per program and kind (round CE48-3), masked by the
            # case's profile and account names and keyed by the case's
            # secret, stored with the run (round CE48-4)
            names = profile_names(getattr(self.uba, "resolver", None))
            secret = None
            if db is not None:
                try:
                    secret = db.signal_ref_secret()
                except SignalRefKeyDamaged as e:
                    # never rotated silently: a new key would store every
                    # alert of the case again under a new ref (review L-1)
                    # plain words (review L-c)
                    text = (f"This case's secret key file for signals ({e.path.name}) is "
                            f"damaged, so this run's signals were not saved. The file was left "
                            f"as it is. Removing it starts fresh, and every signal will then be "
                            f"listed again.")
                    logger.warning("Behavioural engine: %s (%s)", text, e)
                    warnings.append(text)
            if secret is not None:
                groups = _signal_alert_groups(self.results, secret, names)
                for alert, joined in groups:
                    alert["hit_ids"] = [hit_ids[id(h)] for h in joined if id(h) in hit_ids]
                alerts = db.save_signal_alerts(self.execution_id, [a for a, _ in groups])
            else:
                alerts = signal_alerts(self.results, None, names)
            if db is not None:
                db.save_behaviour_actors(self.execution_id, actors)
                db.save_behaviour_run(self.execution_id, self.run_record)
                db.update_execution_stats(self.execution_id, execution_duration=time.time() - t0,
                                          errors=errors, warnings=warnings)
        finally:
            if db is not None:
                db.close()
        self.statistics = {
            "wings": len(self.results),
            "hits": sum(len(r.hits) for r in self.results),
            "people": len({sid for r in self.results for sid in r.people if sid}),
            "execution_time": round(time.time() - t0, 3),
            "cancelled": self._cancelled,
        }
        self._ledger()
        return {"result": self.results, "engine_type": self.ENGINE_TYPE,
                "execution_id": self.execution_id, "errors": errors, "warnings": warnings,
                "statistics": self.statistics,
                # one alert per program and kind (round CE48-3); with an
                # output folder, the rows stored (CE48-4: alert_id,
                # peak_severity and hit_ids beside the alert's own fields)
                "signal_alerts": alerts,
                "filters_applied": {
                    "time_period_start": _naive_utc_text(getattr(self.filters, "time_period_start", None)),
                    "time_period_end": _naive_utc_text(getattr(self.filters, "time_period_end", None))}}

    def _actor_rows(self) -> List[Dict[str, Any]]:
        """One row per person across the run's Wings."""
        people: Dict[str, Dict[str, Any]] = {}
        no_sid = 0
        for res in self.results:
            no_sid += int(res.not_evaluated.get("no_sid") or 0)
            for sid, p in res.people.items():
                entry = people.setdefault(sid, {
                    "actor_sid": sid, "actor_name": p["actor_name"], "names": set(),
                    "host": getattr(self.uba, "host", "") or "",
                    "events_evaluated": 0, "events_timeless": 0,
                    "events_outside_time_filter": 0, "hits": 0, "wings": {}})
                entry["names"].update(p.get("names") or [])
                entry["events_evaluated"] += p["events_evaluated"]
                entry["events_timeless"] += p["events_timeless"]
                entry["events_outside_time_filter"] += p["events_outside_time_filter"]
                entry["hits"] += p["hits"]
                entry["wings"][res.wing_id] = {"events_evaluated": p["events_evaluated"],
                                               "hits": p["hits"]}
                if not sid:
                    entry["note"] = ("Events no person is recorded for (machine events), "
                                     "evaluated by machine steps only; hits on them are "
                                     f"capped at '{MACHINE_ONLY_MAX_SEVERITY}'.")
                if p.get("note"):                      # the occurrence cap was reached
                    entry["wings"][res.wing_id]["note"] = p["note"]
                    entry["note"] = " ".join(x for x in (entry.get("note"), p["note"]) if x)
        out = []
        for entry in people.values():
            entry["names"] = sorted(entry["names"])
            out.append(entry)
        if no_sid:
            out.append({"actor_sid": "", "actor_name": "(name without a profile)",
                        "names": [], "host": getattr(self.uba, "host", "") or "",
                        "events_evaluated": 0, "events_timeless": 0,
                        "events_outside_time_filter": 0, "hits": 0, "wings": {},
                        "note": f"{no_sid} event(s) not evaluated: attributed to an account "
                                f"name that matches no profile, so they carry no SID."})
        return out

    def _run_record(self, wings: List[WingConfig], started: str, finished: str,
                    errors: List[str]) -> Dict[str, Any]:
        """The run's custody record: what was read, under which rules, when."""
        uba = self.uba
        stamp = (getattr(uba, "stamp", None) or {}) if uba is not None else {}
        sources = stamp.get("sources") or {}
        status = "CANCELLED" if self._cancelled else ("FAILED" if errors and not self.results
                                                    else "COMPLETED")
        evidence_tables = sorted({(ref.get("db"), ref.get("table"))
                                  for res in self.results for hit in res.hits
                                  for ref in hit.get("evidence_refs") or []})
        return {
            "status": status,
            "started_utc": started, "finished_utc": finished,
            "engine": self.ENGINE_TYPE, "engine_version": self.metadata.version,
            "case_directory": self.case_dir, "artifacts_directory": self.artifacts_dir,
            "uba_store_path": getattr(uba, "store_path", None),
            "uba_built_at_utc": getattr(uba, "built_at_utc", None),
            "uba_loaded_from_store": bool(getattr(uba, "loaded_from_store", False)),
            "uba_rules_version": stamp.get("rules_version"),
            "uba_rules_sha256": stamp.get("rules_sha256"),
            "uba_rules_count": stamp.get("rules_count"),
            "uba_engine_code": stamp.get("engine_code"),
            "uba_disabled_rules": sorted(getattr(uba, "disabled_rules", ()) or ()),
            "uba_user_rules_hash": stamp.get("user_rules_hash") or "",
            "wing_hashes": {r.wing_id: r.wing_hash for r in self.results},
            "wings": [{"wing_id": r.wing_id, "wing_name": r.wing_name, "status": r.status,
                       "hits": len(r.hits), "notes": r.notes} for r in self.results],
            "source_tables": {"uba_sources": sources,
                              "evidence_tables": [f"{db}/{table}" for db, table in evidence_tables]},
            "not_evaluated": {r.wing_id: r.not_evaluated for r in self.results},
            "time_zone": self._tz_note,
            "filters": {"time_period_start": _naive_utc_text(getattr(self.filters, "time_period_start", None)),
                        "time_period_end": _naive_utc_text(getattr(self.filters, "time_period_end", None))},
            "execution_id": self.execution_id,
            "hits_are": "pointers to UBA events; cite the artifact rows they name",
        }

    def _ledger(self):
        """One line in the case's custody ledger (utils/custody.py) when the
        desktop's custody module is present and the case is known."""
        if not self.write_ledger or not self.case_dir:
            return
        try:
            from utils import custody
        except Exception:                            # headless host: no ledger here
            return
        record = self.run_record or {}
        custody.ledger(self.case_dir, "behaviour engine run",
                       execution_id=self.execution_id,
                       results_db=(os.path.join(self.output_dir, "correlation_results.db")
                                   if self.output_dir else None),
                       status=record.get("status"),
                       wings=[{"wing_id": w.get("wing_id"), "hits": w.get("hits"),
                               "status": w.get("status")} for w in record.get("wings", [])],
                       wing_hashes=record.get("wing_hashes"),
                       uba_rules_sha256=record.get("uba_rules_sha256"),
                       uba_store=record.get("uba_store_path"),
                       uba_built_at_utc=record.get("uba_built_at_utc"),
                       started_utc=record.get("started_utc"),
                       finished_utc=record.get("finished_utc"))


# A profile folder named by its 8.3 short name in a path key (round CE48-5)
_SHORT_PROFILE = re.compile(r"(?i)^(.*?\\(?:users|documents and settings)\\)([^\\]*~\d+[^\\]*)(?=\\)")

# A profile folder's name in a path (c:\users\alice\...): masked in an alert
_PROFILE_SEGMENT = re.compile(r"(?i)(\\(?:users|documents and settings)\\)([^\\]+)(?=\\)")

# The folders under \Users that are no person's profile (review of bce6776,
# M-3): c:\users\public\desktop\x.exe stays as it is
USERS_SYSTEM_FOLDERS = frozenset({"public", "default", "default user", "all users",
                                  "defaultapppool"})

# Well-known Windows folder names: a segment equal to one is never masked as
# an account or profile name (review of bce6776, the coordinator's addition):
# an account called "temp" leaves c:\windows\temp as it is
WINDOWS_FOLDER_NAMES = frozenset({
    "windows", "system32", "syswow64", "sysnative", "winsxs", "temp", "tmp", "program files",
    "program files (x86)", "programdata", "appdata", "local", "locallow", "roaming",
    "application data", "local settings", "users", "documents and settings", "public",
    "default", "default user", "all users", "desktop", "documents", "my documents", "downloads",
    "music", "pictures", "videos", "favorites", "links", "saved games", "contacts", "searches",
    "onedrive", "microsoft", "start menu", "programs", "startup", "recent", "drivers", "config",
    "prefetch", "tasks", "fonts", "installer", "logs", "boot", "recovery", "perflogs", "inetpub",
    "packages", "assembly", "servicing", "softwaredistribution", "system", "system volume information",
    "$recycle.bin", "common files", "windowsapps", "intel", "cache", "bin",
})


_WINDOWS_SHORT_NAMES = []


def _windows_short_names():
    """The 8.3 short forms of WINDOWS_FOLDER_NAMES ('progra~1'), read once:
    never masked either."""
    if not _WINDOWS_SHORT_NAMES:
        from uba.engine.path_geometry import reader
        computer_own = reader()
        _WINDOWS_SHORT_NAMES.append(frozenset(
            short.lower() for short in (computer_own.short_name(n) for n in WINDOWS_FOLDER_NAMES) if short))
    return _WINDOWS_SHORT_NAMES[0]


def _mask_profile_folder(m) -> str:
    return m.group(0) if m.group(2).strip().lower() in USERS_SYSTEM_FOLDERS else (
        m.group(1) + USER_MASK)


USER_MASK = "<user>"

# A run with no case (no output folder) keys its refs with a secret of its
# own process (round CE48-4, ruling Q3): the same within the process, never
# anyone else's
_PROCESS_REF_SECRET = os.urandom(32)


def mask_profile_names(path: str, names: Iterable[str] = ()) -> str:
    """A program's path with no person in it (round CE48-4, ruling Q2): the
    folder under \\Users or \\Documents and Settings, and any whole segment
    equal (case-insensitive) to one of the case's profile folder names or
    account names, wherever it is, become <user>. Part of a segment never is.
    Never masked (review of bce6776): Public, Default, Default User and All
    Users under \\Users (no person's profile), and a name that is a
    well-known Windows folder name (an account called "temp"). A name's 8.3
    short form ('alices~1' for 'Alice Smith') is masked like the name
    (round CE48-5, ruling Q5)."""
    masked = _PROFILE_SEGMENT.sub(_mask_profile_folder, str(path))
    known = {str(n).strip().lower() for n in names or () if str(n or "").strip()}
    known -= WINDOWS_FOLDER_NAMES
    # a name's 8.3 short form is the name (round CE48-5, the lead's ruling
    # Q5): alices~1 is Alice Smith's; another name's short form stays
    from uba.engine.path_geometry import reader
    computer_own = reader()
    known |= {short.lower() for short in (computer_own.short_name(n) for n in known) if short}
    known -= _windows_short_names()
    if not known:
        return masked
    return "\\".join(USER_MASK if seg.strip().lower() in known else seg
                     for seg in masked.split("\\"))


# The profile segment in any written form (review of CE48-ID 61f2fdf90, H3):
# "\", "/" or a doubled "\\" (JSON-escaped) around Users / Documents and
# Settings - so file:///C:/Users/x/... and the correlator's ./Users/x/... too -
# and a profile segment that ends the text or a quoted string.
_ANY_SEP = r"(?:\\\\|\\|/)"
_PROFILE_ANY_FORM = re.compile(
    r"(?i)(%s(?:users|documents and settings)%s)([^\\/\"'\r\n]+?)(?=\\|/|\"|'|\r|\n|$)"
    % (_ANY_SEP, _ANY_SEP))
_ANY_SEGMENT_SPLIT = re.compile(r"((?:\\|/|\"|'|\r|\n)+)")
# Where a path starts (the re-review of dd48cfa7d): the text since the last
# quote, line break or Office MRU "*", and in it a root - a drive (also as
# file:///C:/, \\?\C:\, \??\C:\ or \\.\C:\), a volume (\Device\HarddiskVolumeN,
# \\?\GLOBALROOT\Device\HarddiskVolumeN, \VOLUME{..}, \\?\Volume{..}), a UNC
# or the correlator's ./ - at its start or
# after a space or a punctuation mark (never inside a word: https://).
_PATH_TOKEN_START = re.compile(r"[\"'\r\n*][^\"'\r\n*]*$")
# A UNC root, plain (\\server\share) or JSON-escaped (\\\\server\\share),
# and the long form \\?\UNC\server\share (the final re-check of 4484b2f29, L2)
_UNC_PART = r"[^\\/\s\"'*?<>|:]+"
_UNC_LONG = r"\\{1,4}\?\\{1,2}unc\\{1,2}%s\\{1,2}%s" % (_UNC_PART, _UNC_PART)
_UNC_SHORT = r"\\{2}(?:\\{2})?%s\\{1,2}%s" % (_UNC_PART, _UNC_PART)
# The device-namespace prefixes \\?\, \??\ and \\.\ (plain or JSON-escaped),
# and a volume as \Device\HarddiskVolumeN or \\?\GLOBALROOT\Device\
# HarddiskVolumeN (the last re-check of 5723cc12a, L2)
_DEVICE_PREFIX = r"(?:\\{1,4}(?:\?\?|\?|\.)\\{1,2})?"
_VOLUME_DEVICE = r"(?:globalroot)?\\{1,2}device\\{1,2}harddiskvolume\d+"
_PATH_ROOT = re.compile(
    r"(?i)(?:^|[\s=(\[<,;:])(?:file:///)?(?:%s\\{1,2}|%s"
    r"(?:[a-z]:(?:\\|/)|%s|\\{0,2}volume\{[^}]*\}|\.(?:\\|/)"
    r"|%s\\{1,2}))" % (_UNC_LONG, _DEVICE_PREFIX, _VOLUME_DEVICE, _UNC_SHORT))   # ... or a UNC
_HAS_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,8}$")
# Users (or Documents and Settings) right under the root (CE48-ID-2's (c)):
# what comes before it in the path is only a root - C:, \VOLUME{..},
# \Device\HarddiskVolumeN, \\?\C:, file:///C:, the correlator's ".", a UNC
_ROOT_BEFORE_USERS = re.compile(
    r"(?i)(?:^|[\s=(\[<,;:])(?:file:///)?(?:%s|%s"
    r"(?:[a-z]:|%s|\\{0,2}volume\{[^}]*\}|\."
    r"|%s))$" % (_UNC_LONG, _DEVICE_PREFIX, _VOLUME_DEVICE, _UNC_SHORT))
# The files Windows keeps directly under Users: never a profile
_USERS_KNOWN_FILE = re.compile(r"(?i)^(?:desktop\.ini|ntuser\.dat.*|ntuser\.ini|ntuser\.pol|thumbs\.db)$")
_LEADING_WORD = re.compile(r"\S+")
_WHITESPACE = re.compile(r"\s")


def _token_head(text: str, at: int) -> str:
    """The path token the text holds up to `at`: since the last quote, line
    break or Office MRU "*"."""
    head = text[:at]
    m = _PATH_TOKEN_START.search(head)
    return head[m.start() + 1:] if m else head


def _rooted(text: str, at: int) -> bool:
    """The path the text holds at `at` starts at a drive, a volume or ./."""
    return _PATH_ROOT.search(_token_head(text, at)) is not None


# A common file type right under Users is a file, not a profile (the review
# of 8668ce35e, M1): C:\Users\payload.exe, C:\Users\UsrClass.dat
_USERS_COMMON_FILE = re.compile(
    r"(?i)\.(?:exe|dll|sys|ps1|bat|cmd|vbs|js|msi|lnk|zip|7z|rar|iso|doc[xm]?|dot[xm]?|xls[xmb]?|xlt[xm]?"
    r"|ppt[xm]?|pdf|txt|log|tmp|dat|db|ini)$")      # anchored: john.docherty is a person


def _known_name_at(run: str, names: Sequence[str]) -> Optional[int]:
    """The length of the LONGEST case name `run` starts with, a whole word
    or words (case-insensitive); None for none."""
    low = run.lower()
    for name in names:                    # longest first
        if low.startswith(name) and (len(low) == len(name) or low[len(name)].isspace()):
            return len(name)
    return None


def _mask_end_segment(m, run_end: int, names: Sequence[str] = ()) -> Optional[str]:
    r"""A profile segment that ends the path, masked; None to keep it. Only
    on a rooted path. Its run is m.group(2) up to `run_end` (a quote, a line
    end, the text's end, or whitespace before another rooted path).

    - Right under the root's Users it is a profile, dot or not, unless it
      is one of Windows' own files there (desktop.ini, ntuser.dat*,
      ntuser.ini, ntuser.pol, thumbs.db) or a common file type, its
      extension exact (_USERS_COMMON_FILE: john.docherty is a person); under
      a deeper "users" folder only with no extension (D:/Data/users/list.csv).
      A UNC \\server\share is a root too, also as \\?\UNC\server\share
      and JSON-escaped (\\\\server\\share).
    - The words after it stay only when the case's names say where the
      name ends: the LONGEST name the run starts with is masked (H1,
      privacy first). With no name known the whole run is masked, before
      another rooted path too, and no word list guesses where a name ends
      ("C:\Users\Alice Smith" -> "C:\Users\<user>"; "C:\Users\bob was
      copied to D:\x" -> "C:\Users\<user> D:\x")."""
    text, seg = m.string, m.group(2)
    run = text[m.start(2):run_end]
    rest = text[run_end:m.end()]
    low = run.lower()
    for folder in USERS_SYSTEM_FOLDERS:
        if low.startswith(folder) and (len(low) == len(folder) or low[len(folder)].isspace()):
            return None
    word = _LEADING_WORD.match(run)
    if not word or not _rooted(text, m.end(1)):
        return None
    first = word.group(0)
    if _ROOT_BEFORE_USERS.search(_token_head(text, m.start(1))):
        if any(_USERS_KNOWN_FILE.match(w) or _USERS_COMMON_FILE.search(w) for w in (first, run.strip())):
            return None
    elif _HAS_EXTENSION.search(first) or _HAS_EXTENSION.search(run.strip()):
        return None
    head = m.group(1) + USER_MASK
    known = _known_name_at(run, names)
    if known is not None:
        return head + run[known:] + rest
    return head + (" " + rest.lstrip() if rest else "")


def _mask_profile_any(m, names: Sequence[str] = ()) -> str:
    r"""One profile segment: masked like mask_profile_names on a "\\" path
    with a folder below it; a "/" form only on a drive- or ./-rooted path;
    a segment that ends the path (the text, a quote, a line, or whitespace
    before another path) as _mask_end_segment says."""
    text, end = m.string, m.end()
    seg = m.group(2)
    if seg.strip().lower() in USERS_SYSTEM_FOLDERS:
        return m.group(0)
    follows = text[end:end + 1]
    if follows in ("\\", "/"):
        space = _WHITESPACE.search(seg)
        root = _PATH_ROOT.search(text, m.start(2) + space.start(), end + 1) if space else None
        if root:
            # "C:\Users\bob was copied to D:\x": bob's path ends before D:\x
            masked = _mask_end_segment(m, root.start(), names)
            return m.group(0) if masked is None else masked
        backslashes = "/" not in m.group(1) and follows == "\\"
        if backslashes or _rooted(text, m.end(1)):
            return m.group(1) + USER_MASK
        return m.group(0)
    masked = _mask_end_segment(m, m.end(), names)
    return m.group(0) if masked is None else masked


def mask_text(text, names: Iterable[str] = ()) -> str:
    r"""Any shown text with no person in it (review of CE48-ID 61f2fdf90, H3,
    and its re-review), beside mask_profile_names (CE48-4's, unchanged): the
    segment after Users or Documents and Settings and the case's names
    (whole segments, any separator) become <user>.

    - "\\" or doubled "\\\\" (JSON) with a folder below the profile: always,
      as mask_profile_names does on a plain "\\" path;
    - "/" (C:/Users/x/, file:///C:/Users/x/, ./Users/x/): only on a path
      rooted at a drive or ./ (https://example.com/users/12345/ is no profile);
    - a segment that ends the path (the text, a quote, a line, or
      whitespace before another rooted path): only on a path rooted at a
      drive, a volume or ./. Privacy first: the words after it stay only
      when one of `names` says where the name ends (the longest one wins:
      "Folder C:\Users\Alice Smith was used" with "Alice Smith" keeps "was
      used"); with none it is masked to the end of its run ("C:\Users\Alice
      Smith" -> "C:\Users\<user>"). Right under the root's Users it is a
      profile, dot or not (C:\Users\john.smith, {"folder_path":
      "C:\\Users\\j.doe"}), unless it is desktop.ini, ntuser.dat*,
      ntuser.ini, ntuser.pol, thumbs.db or a common file type
      (C:\Users\payload.exe); under a deeper "users" folder only with no
      extension (D:/Data/users/list.csv is kept).

    Its exceptions are mask_profile_names': Public, Default, Default User,
    All Users and DefaultAppPool are never masked, a Windows folder name is
    never a name, part of a segment never is."""
    text = "" if text is None else str(text)
    if not text:
        return text
    known = {str(n).strip().lower() for n in names or () if str(n or "").strip()}
    known -= WINDOWS_FOLDER_NAMES
    longest_first = sorted(known, key=len, reverse=True)
    masked = _PROFILE_ANY_FORM.sub(lambda m: _mask_profile_any(m, longest_first), text)
    if not known:
        return masked
    parts = _ANY_SEGMENT_SPLIT.split(masked)
    return "".join(USER_MASK if (i % 2 == 0 and part.strip().lower() in known) else part
                   for i, part in enumerate(parts))


def profile_names(resolver) -> List[str]:
    """The names to mask: ProfileList's profile folder names and the human
    account names an ActorResolver knows (none without one)."""
    names = set()
    if resolver is None:
        return []
    try:
        folders = resolver.profile_folders_by_sid() if hasattr(resolver, "profile_folders_by_sid") else {}
        for found in (folders or {}).values():
            names.update(str(f) for f in (found or ()) if f)
    except Exception as e:                       # a case with no ProfileList
        logger.debug("profile folders unavailable: %s", e)
    try:
        names.update(str(n) for n in (getattr(resolver, "known_users", None) or {}).values() if n)
    except Exception as e:
        logger.debug("account names unavailable: %s", e)
    return sorted(names)


def _alert_ref(key: tuple, secret: Optional[bytes] = None) -> str:
    """An alert's reference: an HMAC-SHA256 of its full grouping key (host,
    kind, the unmasked path) under the case's secret (round CE48-4, ruling
    Q3). Two profiles' programs that mask to one subject_path stay two
    alerts told apart (CE48-3 L5), the ref is the same within a case, and
    nobody without the case's secret can recompute it from a guessed path:
    it is no plain hash and names no one."""
    text = "\x1f".join(str(part) for part in key)
    return hmac.new(secret or _PROCESS_REF_SECRET, text.encode("utf-8"),
                    hashlib.sha256).hexdigest()[:20]


def signal_alerts(results: Iterable[BehaviourWingResult], secret: Optional[bytes] = None,
                  mask_names: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """One alert per (host, kind, program) over a run's signal hits (round
    CE48-3, design 2.3 "Alert"): when both chain Wings fire on one program it
    is one alert, at the highest severity of the hits it joins, naming every
    Wing that found it. An alert names the program, never a person: no SID,
    no account name, no "who" (the hits it points to keep those). Hits of
    ordinary Wings raise none. ``secret`` keys the refs (the case's; this
    process's when None) and ``mask_names`` are the case's profile folder
    and account names (round CE48-4)."""
    return [alert for alert, _hits in _signal_alert_groups(results, secret, mask_names)]


def _signal_alert_groups(results, secret=None, mask_names=()):
    """[(alert, the hits it joins)], in signal_alerts' order."""
    names = list(mask_names or ())
    alerts: Dict[tuple, Dict[str, Any]] = {}
    joined: Dict[tuple, List[Dict[str, Any]]] = {}
    for res in results or []:
        for hit in getattr(res, "hits", None) or []:
            kind, path = hit.get("signal_kind"), hit.get("subject_path")
            if not kind or not path:
                continue
            key = (hit.get("host") or "", kind, path)
            alert = alerts.get(key)
            if alert is None:
                alert = alerts[key] = {
                    "kind": kind, "subject": hit.get("signal_subject") or "program",
                    # the program, never whose profile it is in (review L5,
                    # ruling Q2); the hits it points to keep the full path
                    "subject_path": mask_profile_names(path, names),
                    "ref": _alert_ref(key, secret),
                    "severity": hit.get("severity") or "info",
                    "wing_ids": [], "host": key[0], "hits": 0,
                    "first_ts": hit.get("first_ts"), "last_ts": hit.get("last_ts"),
                    "origin": None}
                joined[key] = []
            # the program's origin (round CE48-5): a risky one first
            origin = hit.get("origin")
            if isinstance(origin, dict) and origin.get("kind") and (
                    alert["origin"] is None or (origin.get("risky") and not alert["origin"].get("risky"))):
                alert["origin"] = dict(origin)
            joined[key].append(hit)
            if _ALERT_RANK.get(hit.get("severity"), -1) > _ALERT_RANK.get(alert["severity"], -1):
                alert["severity"] = hit["severity"]
            if hit.get("wing_id") and hit["wing_id"] not in alert["wing_ids"]:
                alert["wing_ids"].append(hit["wing_id"])
            alert["hits"] += 1
            for name, pick in (("first_ts", min), ("last_ts", max)):
                times = [t for t in (alert[name], hit.get(name)) if t]
                alert[name] = pick(times) if times else None
    out = []
    for key in sorted(alerts):
        alert = alerts[key]
        alert["wing_ids"] = sorted(alert["wing_ids"])
        out.append((alert, joined[key]))
    return out


def run_behaviour_wings(case_dir: str, wings: Optional[List[Any]] = None,
                        output_dir: Optional[str] = None, **kwargs) -> Dict[str, Any]:
    """Run Behaviour Wings on a case (all shipped ones when ``wings`` is None)
    and store the run under ``<case>/Correlation/output`` unless told otherwise."""
    if wings is None:
        wings = shipped_behaviour_wings()
    engine = BehaviouralEngine(
        case_dir=case_dir,
        output_dir=output_dir or os.path.join(case_dir, "Correlation", "output"),
        **kwargs)
    return engine.execute(wings)


def shipped_behaviour_wings() -> List[WingConfig]:
    """The Behaviour Wings shipped in integration/default_wings."""
    import contextlib, io
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "integration", "default_wings")
    out = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            data = json.load(fh)
        if str(data.get("wing_category") or "").lower() != WING_CATEGORY_BEHAVIOUR:
            continue
        with contextlib.redirect_stdout(io.StringIO()):
            out.append(WingConfig.from_dict(data, strict=True))
    return out
