"""Core data model of the UBA engine."""

import hashlib
import json
from dataclasses import dataclass, field, asdict
from typing import List, Optional

# json.dumps(..., default=str, sort_keys=True), made once: dumps builds a new
# encoder on every call with arguments, twice per event (D152-PERF2). The
# same encoder, so the same text and the same event ids.
_ID_JSON = json.JSONEncoder(default=str, sort_keys=True).encode

# Behavior classes (who/what layer of the master matrix)
CLASS_USER = "user"
CLASS_APPLICATION = "application"
CLASS_SYSTEM_APP = "system_app"
CLASS_SYSTEM = "system"

# Severity ladder (manager-readable)
SEV_ROUTINE = "routine"
SEV_NOTABLE = "notable"
SEV_SUSPICIOUS = "suspicious"
SEV_CRITICAL = "critical"

# Confidence tiers (forensic honesty)
CONF_CORROBORATED = "corroborated"   # artifact + event log within delta
CONF_ARTIFACT_ONLY = "artifact-only"
CONF_LOG_ONLY = "log-only"
CONF_PRESENCE = "presence"           # shimcache-style existence evidence
CONF_INFERENCE = "inference"         # heuristic (e.g. copy detection)

# Actor types. EMPTY string = uncertain — shown as "Unattributed" in the UI.
ACTOR_USER = "User"
ACTOR_APPLICATION = "Application"
ACTOR_SYSTEM = "System"
ACTOR_EMPTY = ""


# The characters of the Unicode White_Space property, spelled out: U+0009-000D,
# 0020, 0085, 00A0, 1680, 2000-200A, 2028, 2029, 202F, 205F, 3000. str.strip()
# with no argument also takes U+001C-001F, which are not White_Space (round
# UBA-R2, revision 13, L4).
WHITE_SPACE = ("\u0009\u000a\u000b\u000c\u000d\x20\u0085\u00a0\u1680"
               "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
               "\u2028\u2029\u202f\u205f\u3000")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def is_user_type(actor_type) -> bool:
    """Whether a stored actor_type names a User: the value trimmed of exactly
    the Unicode White_Space characters (WHITE_SPACE) at both ends, then its
    ASCII letters lower-cased (no other letter changes, so 'u' + U+017F +
    'er' and U+0130 + 'user' are no user), equal to 'user'. None is no User.
    Any other value is read as its str(). The one meaning
    every engine comparison reads, the same as the full edition's is_user_type and
    the desktop page's tokens.isUserType (round UBA-R2, revision 13, L4)."""
    return actor_type_key(actor_type) == ACTOR_USER


_ACTOR_TYPE_KEYS = {"user": ACTOR_USER, "system": ACTOR_SYSTEM, "application": ACTOR_APPLICATION}


def actor_type_key(actor_type):
    """The one normaliser of a stored actor_type (round UBA-R2, revision 14,
    F8): 'User', 'System' or 'Application' when the value, trimmed of
    exactly the Unicode White_Space characters (WHITE_SPACE) at both ends and
    with its ASCII letters lower-cased, is 'user', 'system' or 'application';
    None for anything else (None, '', 'Service', 'system' + U+001C, ...).
    Every actor_type compare reads it, the same as the full edition's actor_type_key
    and the desktop page's tokens.actorTypeKey."""
    if actor_type is None:
        return None
    return _ACTOR_TYPE_KEYS.get(str(actor_type).strip(WHITE_SPACE).translate(_ASCII_LOWER))


@dataclass
class EvidenceRef:
    """Pointer to source rows backing a BehaviorEvent.

    Either a concrete rowid list (small evidence) or a rowid range plus
    count (bursts). ``role`` is 'primary' (the artifact that generated the
    event) or 'corroborating' (the matched event-log rows).
    """
    db: str                       # logical db name (see db_access.DB_CANDIDATES)
    table: str
    role: str = "primary"
    rowids: List[int] = field(default_factory=list)
    rowid_range: Optional[List[int]] = None   # [min, max] for bursts
    count: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        if not d.get("rowid_range"):
            d.pop("rowid_range", None)
        return d


@dataclass
class BehaviorEvent:
    """One manager-readable activity, fully sourced."""
    rule_id: str
    behavior_class: str
    activity: str
    ts_start: Optional[str]       # UTC 'YYYY-MM-DD HH:MM:SS'; None = timeless
    ts_end: Optional[str]
    actor_type: str               # 'User' | 'Application' | 'System' | ''
    actor_name: str
    actor_basis: str              # why the attribution holds ('' when actor empty)
    description: str              # plain English for HR/managers
    severity: str
    confidence: str
    session_context: str = ""     # annotation only, never attribution
    caveat: str = ""              # evidentiary limit of the artifact (e.g. can be app-generated)
    session_user: str = ""        # interactive user logged on at ts_start — labelled, NOT proof
    app_name: str = ""            # the specific program this activity concerns (for the app filter)
    # The person key. The SID of the account the actor resolved to - set only
    # when the evidence binds the actor to exactly one profile (or to a
    # well-known system SID); '' otherwise, never a guess. actor_name is for
    # reading, actor_sid is for grouping: one person can appear under several
    # names (Alice, alice, PC\alice, a Microsoft-account e-mail).
    actor_sid: str = ""
    host: str = ""                # the case's computer name (ComputerName)
    # True for an event an analyst-created rule produced (uba_user_rules.json);
    # the window draws such events with the "Your rule" icon, and Eye says so.
    user_rule: bool = False
    aggregate_count: int = 1
    details: dict = field(default_factory=dict)   # small extras for the card
    evidence: List[EvidenceRef] = field(default_factory=list)
    event_id: str = ""            # stable hash, filled in __post_init__
    # Who drove it (the full edition, after every rule): person | remote_person |
    # program | automation | unknown, the kind of automation (script |
    # ai_agent) and the facts behind it. Not part of event_id.
    operator: str = ""
    operator_kind: str = ""
    operator_basis: str = ""
    # Whether the program a program activity names was the window in front
    # (foreground) or running behind (background) then, and why (time in front).
    app_state: str = ""
    app_state_basis: str = ""

    def __post_init__(self):
        if not self.event_id:
            # What the event IS, not how it is worded: the sentence used to be
            # part of the id, so improving a sentence changed every id a
            # Behaviour Wing or the Eye pointed at (2026-11-03). The facts the
            # sentence is built from (details) stay in, so two events from the
            # same rows that say different things still differ.
            basis = _ID_JSON([
                self.rule_id, self.ts_start, self.ts_end, self.activity,
                self.actor_name, self.actor_sid, self.app_name,
                _ID_JSON(self.details),
                [(e.db, e.table, e.rowids[:5], e.rowid_range) for e in self.evidence],
            ])
            self.event_id = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    def to_row(self) -> dict:
        """Flatten for the derived SQLite event store."""
        return {
            "event_id": self.event_id,
            "rule_id": self.rule_id,
            "behavior_class": self.behavior_class,
            "activity": self.activity,
            "ts_start": self.ts_start,
            "ts_end": self.ts_end or self.ts_start,
            "actor_type": self.actor_type,
            "actor_name": self.actor_name,
            "actor_basis": self.actor_basis,
            "description": self.description,
            "severity": self.severity,
            "confidence": self.confidence,
            "session_context": self.session_context,
            "caveat": self.caveat,
            "session_user": self.session_user,
            "app_name": self.app_name,
            "actor_sid": self.actor_sid,
            "host": self.host,
            "user_rule": 1 if self.user_rule else 0,
            "aggregate_count": self.aggregate_count,
            "details_json": json.dumps(self.details, default=str),
            "evidence_json": json.dumps([e.to_dict() for e in self.evidence]),
            "operator": self.operator,
            "operator_kind": self.operator_kind,
            "operator_basis": self.operator_basis,
            "app_state": self.app_state,
            "app_state_basis": self.app_state_basis,
        }
