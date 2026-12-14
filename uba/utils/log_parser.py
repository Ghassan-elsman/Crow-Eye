"""
Extraction of structured fields from parsed Windows event-log rows.

The WinLog parser stores each event's EventData values as a comma-joined
string in the ``Keywords`` column (the ``EventDescription`` column only
holds the template sentence, e.g. "An account was successfully logged on.").
Field meaning is therefore positional per Event ID, matching the EventData
order of that event type. Verified against real case rows:

  4624: S-1-5-18,WORKSTATION-01$,WORKGROUP,0x3e7,S-1-5-18,SYSTEM,NT AUTHORITY,0x3e7,5,...
  4634: S-1-5-21-...-1001,analyst,WORKSTATION-01,0x5fc1d,7
  4688: S-1-5-18,-,-,0x3e7,0x398,C:\\Windows\\System32\\lsass.exe,%%1936,...

Fields that can themselves contain commas (command lines, privilege lists)
are only ever recovered by anchoring from the payload's stable head/tail —
positions after such a field are never trusted blindly. Any parse failure
returns an empty dict; callers treat that as "no attribution" (never guess).
"""

import logging
import re
from typing import Dict, List

logger = logging.getLogger(__name__)

LOGON_TYPE_LABELS = {
    "2": "local interactive logon",
    "3": "network logon",
    "4": "scheduled batch logon",
    "5": "service logon",
    "7": "workstation unlock",
    "8": "network cleartext logon",
    "9": "run-as with new credentials",
    "10": "remote desktop logon",
    "11": "cached interactive logon",
}

# Logon types that prove a human was at the keyboard / remote console.
INTERACTIVE_LOGON_TYPES = {"2", "7", "10", "11"}


def _split(keywords) -> List[str]:
    if not keywords or keywords in ("N/A", "-"):
        return []
    return [p.strip() for p in str(keywords).split(",")]


def parse_4624(keywords) -> Dict[str, str]:
    """Successful logon. Returns target account + logon type + logon id."""
    parts = _split(keywords)
    if len(parts) < 9:
        return {}
    info = {
        "subject_sid": parts[0],
        "target_sid": parts[4],
        "target_user": parts[5],
        "target_domain": parts[6],
        "logon_id": parts[7],
        "logon_type": parts[8],
        "logon_type_label": LOGON_TYPE_LABELS.get(parts[8], "logon type {}".format(parts[8])),
    }
    # LogonProcessName (9): User32 for a console / unlock sign-in, Advapi for a
    # service or a program's LogonUser call (round UA, round 12, R12-6).
    if len(parts) > 9 and parts[9]:
        info["logon_process"] = parts[9]
    # ProcessName sits at a stable position before any comma-capable field.
    if len(parts) > 17 and ("\\" in parts[17] or parts[17] == "-"):
        info["process_name"] = parts[17]
    return info


def parse_4634(keywords) -> Dict[str, str]:
    """Logoff. Payload: TargetUserSid, TargetUserName, TargetDomainName,
    TargetLogonId, LogonType."""
    parts = _split(keywords)
    if len(parts) < 5:
        return {}
    return {
        "target_sid": parts[0],
        "target_user": parts[1],
        "target_domain": parts[2],
        "logon_id": parts[3],
        "logon_type": parts[4],
    }


def parse_4647(keywords) -> Dict[str, str]:
    """User-initiated logoff ("Sign out"). Payload: TargetUserSid,
    TargetUserName, TargetDomainName, TargetLogonId — FOUR fields, with no
    LogonType. Parsing it with the 4634 layout (which requires five) returned
    {} for every row, so every 4647 was silently dropped."""
    parts = _split(keywords)
    if len(parts) < 4:
        return {}
    return {
        "target_sid": parts[0],
        "target_user": parts[1],
        "target_domain": parts[2],
        "logon_id": parts[3],
    }


def parse_lock(keywords) -> Dict[str, str]:
    """Workstation locked (4800) / unlocked (4801). Payload: TargetUserSid,
    TargetUserName, TargetDomainName, TargetLogonId, SessionId."""
    parts = _split(keywords)
    if len(parts) < 4:
        return {}
    out = {
        "target_sid": parts[0],
        "target_user": parts[1],
        "target_domain": parts[2],
        "logon_id": parts[3],
    }
    if len(parts) > 4:
        out["session_id"] = parts[4]
    return out


def parse_4625(keywords) -> Dict[str, str]:
    """Failed logon. Payload: SubjectUserSid, SubjectUserName,
    SubjectDomainName, SubjectLogonId, TargetUserSid, TargetUserName,
    TargetDomainName, Status, FailureReason, SubStatus, LogonType,
    LogonProcessName, AuthenticationPackageName, WorkstationName, ...

    TargetUserSid is S-1-0-0 on a failure (the account was never logged on),
    so the account is identified by name only — callers must not expect a
    resolvable SID here."""
    parts = _split(keywords)
    if len(parts) < 11:
        return {}
    info = {
        "subject_sid": parts[0],
        "target_sid": parts[4],
        "target_user": parts[5],
        "target_domain": parts[6],
        "status": parts[7],
        "failure_reason": parts[8],
        "sub_status": parts[9],
        "logon_type": parts[10],
        "logon_type_label": LOGON_TYPE_LABELS.get(
            parts[10], "logon type {}".format(parts[10])),
    }
    if len(parts) > 13:
        info["workstation"] = parts[13]
    # LogonProcessName (11) and ProcessName (18): which Windows component
    # submitted the attempt - User32 by winlogon/LogonUI at the console,
    # Advapi by a service or a program (round UA, round 12, R12-6). Both sit
    # before IpAddress, the first field that can carry text of its own.
    if len(parts) > 11 and parts[11]:
        info["logon_process"] = parts[11]
    if len(parts) > 18 and ("\\" in parts[18] or parts[18] == "-"):
        info["process_name"] = parts[18]
    return info


def parse_4688(keywords) -> Dict[str, str]:
    """Process creation. CommandLine (idx 8) may contain commas, so the
    fields after it are anchored from the tail: the payload ends with
    TargetUserSid, TargetUserName, TargetDomainName, TargetLogonId,
    ParentProcessName, MandatoryLabel (6 fields)."""
    parts = _split(keywords)
    if len(parts) < 15:
        return {}
    info = {
        "subject_sid": parts[0],
        "subject_user": parts[1],
        "subject_domain": parts[2],
        "logon_id": parts[3],
        "new_process_name": parts[5],
        "command_line": ",".join(parts[8:-6]).strip(),
        "parent_process_name": parts[-2],
    }
    # Sanity: process paths must look like paths (or be empty placeholders).
    for key in ("new_process_name", "parent_process_name"):
        value = info.get(key, "")
        if value and value != "-" and "\\" not in value and "/" not in value:
            info.pop(key, None)
    return info


def parse_4648(keywords) -> Dict[str, str]:
    """Explicit-credential logon (run-as)."""
    parts = _split(keywords)
    if len(parts) < 7:
        return {}
    info = {
        "subject_sid": parts[0],
        "subject_user": parts[1],
        "subject_domain": parts[2],
        "target_user": parts[5],
        "target_domain": parts[6],
    }
    # ProcessName (11), after ProcessId (10): the program that asked for the
    # credentials (round UBA-R2, R2-1). Only a path-shaped value or '-'.
    if len(parts) > 11 and ("\\" in parts[11] or parts[11] == "-"):
        info["process_name"] = parts[11]
    return info


def parse_4616(keywords) -> Dict[str, str]:
    """The system time was changed. Payload: SubjectUserSid,
    SubjectUserName, SubjectDomainName, SubjectLogonId, PreviousTime,
    NewTime, ProcessId, ProcessName (round UBA-R2, R2-1)."""
    parts = _split(keywords)
    if len(parts) < 4:
        return {}
    info = {
        "subject_sid": parts[0],
        "subject_user": parts[1],
        "subject_domain": parts[2],
    }
    if len(parts) > 7 and ("\\" in parts[7] or parts[7] == "-"):
        info["process_name"] = parts[7]
    return info


def parse_kernel_time_change(keywords, description=None) -> Dict[str, object]:
    """The kernel's clock record (Microsoft-Windows-Kernel-General, event 1;
    round UBA-R2, R2-2): {"reason": int, "process_name": str}, either key
    only when recorded.

    The offline parser keeps the EventData named in the description
    ("NewTime: ...; OldTime: ...; Reason: 2; ProcessName: ...; ProcessID:
    ..."); the live parser keeps the values comma-joined in Keywords:
    NewTime, OldTime, the change in milliseconds, the reason code, then
    ProcessName and ProcessID on the builds that record them (round UBA-R4,
    revision 20, R3: "new_time", "old_time", "delta_ms" and "reason_code";
    "reason" only from the description's named field). A three-value
    Keywords is NewTime, OldTime and the size of the change, never a reason
    (revision 21, item 14). Reason 1 is an application or component, 2 the
    hardware clock (start and resume), 3 a new time zone (Microsoft's
    manifest; verified read-only on real data during the lead's real-data
    UBA check before ship). Anything unreadable gives {}."""
    out: Dict[str, object] = {}
    text = str(description or "")
    if " | " in text:
        text = text.split(" | ", 1)[1]
    named = {}
    if ":" in text:
        for chunk in text.split(";"):
            name, sep, value = chunk.partition(":")
            if sep:
                named[name.strip().lower()] = value.strip()
    if "reason" in named:
        # the description names its fields: Reason is the reason code
        try:
            out["reason_code"] = int(named["reason"])
            out["reason"] = out["reason_code"]
        except ValueError:
            pass
        proc = named.get("processname", "")
        if proc and ("\\" in proc or "/" in proc):
            out["process_name"] = proc
        return out
    parts = _split(keywords)
    if len(parts) >= 4 and parts[2].lstrip("-").isdigit() and parts[3].lstrip("-").isdigit():
        # Kernel-General event 1's data fields (round UBA-R4, revision 20,
        # R3): NewTime, OldTime, the change in milliseconds, then the reason
        # code, then ProcessName and ProcessID on the builds that record
        # them. The third value is the size of the change, never the reason.
        out["new_time"] = parts[0]
        out["old_time"] = parts[1]
        out["delta_ms"] = int(parts[2])
        out["reason_code"] = int(parts[3])
        if len(parts) > 4 and ("\\" in parts[4] or "/" in parts[4]):
            out["process_name"] = parts[4]
        return out
    if len(parts) >= 3 and parts[2].lstrip("-").isdigit():
        # three values: NewTime, OldTime and the size of the change; no
        # reason is recorded (revision 21, item 14)
        out["new_time"] = parts[0]
        out["old_time"] = parts[1]
        out["delta_ms"] = int(parts[2])
        if len(parts) > 3 and ("\\" in parts[3] or "/" in parts[3]):
            out["process_name"] = parts[3]
    return out


# the user read whole up to the reason, "NT AUTHORITY\\SYSTEM" with its space
# included (revision 21, item 16)
_1074_TEXT = re.compile(r"The process (.+?) \([^)]*\) has initiated the (.+?) of computer \S+ on behalf of user "
                        r"(.+?)(?:\s+for the following reason\b|\s*$)", re.I | re.S)


def parse_1074(keywords, description=None, user=None) -> Dict[str, str]:
    """User32 event 1074, a shutdown or restart someone asked for (round
    UBA-R4, revision 20, R11): {"process_path", "user", "user_sid",
    "shutdown_type", "reason"}, each only when recorded. The live parser
    keeps the payload comma-joined in Keywords: the process with the
    computer in brackets, the computer, the reason, its code, the shutdown
    type, the comment, then the user; the description's sentence names the
    same process and user. Read by position: the first five fields from
    the start and the user from the end, so a comment holding a comma never
    moves them (revision 21, item 16)."""
    out: Dict[str, str] = {}
    parts = _split(keywords)
    if len(parts) >= 7:
        proc = re.sub(r"\s*\([^)]*\)\s*$", "", parts[0]).strip()
        if proc:
            out["process_path"] = proc
        if parts[2]:
            out["reason"] = parts[2]
        if parts[4]:
            out["shutdown_type"] = parts[4]
        comment = ",".join(parts[5:-1]).strip()
        if comment:
            out["comment"] = comment
        if parts[-1] and parts[-1] not in ("N/A", "-"):
            out["user"] = parts[-1]
    m = _1074_TEXT.search(str(description or ""))
    if m:
        out.setdefault("process_path", m.group(1).strip())
        out.setdefault("shutdown_type", m.group(2).strip())
        out.setdefault("user", m.group(3).strip())
    sid = str(user or "").strip()
    if sid and sid.upper().startswith("S-1-"):
        out["user_sid"] = sid
    return out


def parse_4672(keywords) -> Dict[str, str]:
    """Special privileges assigned to new logon."""
    parts = _split(keywords)
    if len(parts) < 4:
        return {}
    return {
        "subject_sid": parts[0],
        "subject_user": parts[1],
        "subject_domain": parts[2],
        "logon_id": parts[3],
    }


def parse_4798_4799(keywords) -> Dict[str, str]:
    """User's local group membership / security group membership enumerated.
    Payload: TargetUserName, TargetDomainName, TargetSid, SubjectUserSid,
    SubjectUserName, SubjectDomainName, SubjectLogonId, CallerProcessId,
    CallerProcessName."""
    parts = _split(keywords)
    if len(parts) < 7:
        return {}
    info = {
        "target_user": parts[0],
        "subject_sid": parts[3],
        "subject_user": parts[4],
    }
    if len(parts) >= 9 and ("\\" in parts[-1] or parts[-1] == "-"):
        info["caller_process"] = parts[-1]
    return info


_ACCOUNT_SID_RE = None  # lazy


def parse_account_target(keywords) -> Dict[str, str]:
    """Account-management events that name a target account and the subject
    who acted on it (4720 created, 4722 enabled, 4724 password-reset,
    4725 disabled, 4726 deleted, 4738 changed).

    The field order differs between events (4738 carries a leading dummy
    field that 4720/4724 do not), so anchor on the SIDs instead of fixed
    positions: TargetSid is the first account/well-known SID; TargetUserName
    is two tokens before it; SubjectUserSid is the next SID after it and
    SubjectUserName the token following that. Verified against real 4720
    (`analyst,WORKSTATION-01,S-1-5-21-…-1001,S-1-5-18,WORKSTATION-01$,…`) and 4738
    (`-,analyst,WORKSTATION-01,S-1-5-21-…-1001,S-1-5-18,WORKSTATION-01$,…`)."""
    parts = _split(keywords)
    if len(parts) < 5:
        return {}
    import re
    sid_re = re.compile(r"^S-1-\d")
    sid_idx = [i for i, p in enumerate(parts) if sid_re.match(p)]
    if len(sid_idx) < 2:
        # Fall back to the simple layout.
        return {"target_user": parts[0], "target_sid": parts[2] if len(parts) > 2 else "",
                "subject_sid": parts[3] if len(parts) > 3 else "",
                "subject_user": parts[4] if len(parts) > 4 else ""}
    t_sid_i = sid_idx[0]
    s_sid_i = sid_idx[1]
    return {
        "target_user": parts[t_sid_i - 2] if t_sid_i >= 2 else "",
        "target_sid": parts[t_sid_i],
        "subject_sid": parts[s_sid_i],
        "subject_user": parts[s_sid_i + 1] if s_sid_i + 1 < len(parts) else "",
    }


def parse_group_member(keywords) -> Dict[str, str]:
    """Member added to a group (4732 local, 4728 global).

    Payload (verified): MemberName, MemberSid, TargetGroupName,
    TargetDomainName, TargetSid, SubjectUserSid, SubjectUserName, ...
    e.g. '-,S-1-5-21-…-1001,Administrators,Builtin,S-1-5-32-544,S-1-5-18,WORKSTATION-01$,…'
    """
    parts = _split(keywords)
    if len(parts) < 7:
        return {}
    return {
        "member_name": parts[0],
        "member_sid": parts[1],
        "group_name": parts[2],
        "subject_sid": parts[5],
        "subject_user": parts[6],
    }


# ------------------------------------------------------------------ #
# Offline ("named") payloads.
#
# The two event-log parsers do NOT agree on what Keywords means:
#   live    (WinLog_Claw.py)         Keywords = comma-joined EventData VALUES
#   offline (offline_WinLog_Claw.py) Keywords = the <System><Keywords> BITMASK,
#                                    and EventData lands in EventDescription as
#                                    "Name: value; Name: value; ..."
# So on an image-imported case every positional parser above sees a bitmask and
# returns {} — no actor, no logon type, no LogonId — and the whole sign-in story
# disappears with no error anywhere. The named form is parsed here instead, and
# is preferred whenever it is present: names beat positions.
# ------------------------------------------------------------------ #

# Windows EventData field name -> the key the positional parsers already return.
_NAMED_FIELDS = {
    "subjectusersid": "subject_sid",
    "subjectusername": "subject_user",
    "subjectdomainname": "subject_domain",
    "targetusersid": "target_sid",
    "targetsid": "target_sid",
    "targetusername": "target_user",
    "targetdomainname": "target_domain",
    "logontype": "logon_type",
    "processname": "process_name",
    "logonprocessname": "logon_process",
    "newprocessname": "new_process_name",
    "parentprocessname": "parent_process_name",
    "commandline": "command_line",
    "membername": "member_name",
    "membersid": "member_sid",
    "targetgroupname": "group_name",
    "callerprocessname": "caller_process",
    "status": "status",
    "substatus": "sub_status",
    "failurereason": "failure_reason",
    "workstationname": "workstation",
    "ipaddress": "ip_address",
}


def parse_named_payload(description) -> Dict[str, str]:
    """Parse an offline 'Name: value; Name: value' EventData rendering.

    Returns {} when the text is not a named payload — a live EventDescription
    holds the template sentence ("An account was successfully logged on."), so
    callers fall back to the positional split. A result is only accepted when at
    least one field name was recognised, so prose that happens to contain a
    colon can never be mistaken for a payload.
    """
    if not description:
        return {}
    text = str(description)
    # Offline rows now carry the event's sentence first:
    # "An account was successfully logged on. | SubjectUserSid: ...; ..."
    # (utils/event_descriptions). The payload is what follows the bar.
    if " | " in text:
        text = text.split(" | ", 1)[1]
    if ":" not in text:
        return {}
    info: Dict[str, str] = {}
    logon_ids: Dict[str, str] = {}
    for chunk in text.split(";"):
        name, sep, value = chunk.partition(":")
        if not sep:
            continue
        key = name.strip().lower()
        value = value.strip()
        # LogonId is ambiguous: 4624 carries both Subject and Target. The
        # positional parser maps logon_id to TargetLogonId, so keep that
        # precedence and fall back to Subject (4672/4688 carry only Subject).
        if key in ("targetlogonid", "subjectlogonid"):
            logon_ids[key] = value
            continue
        mapped = _NAMED_FIELDS.get(key)
        if mapped and mapped not in info:
            info[mapped] = value
    if logon_ids:
        info["logon_id"] = (logon_ids.get("targetlogonid")
                            or logon_ids.get("subjectlogonid", ""))
    if not info:
        return {}
    if info.get("logon_type"):
        info["logon_type_label"] = LOGON_TYPE_LABELS.get(
            info["logon_type"], "logon type {}".format(info["logon_type"]))
    return info


PARSERS = {
    4624: parse_4624,
    4634: parse_4634,
    4647: parse_4647,
    4800: parse_lock,
    4801: parse_lock,
    4625: parse_4625,
    4688: parse_4688,
    4648: parse_4648,
    4616: parse_4616,
    4672: parse_4672,
    4798: parse_4798_4799,
    4799: parse_4798_4799,
    4720: parse_account_target,
    4722: parse_account_target,
    4724: parse_account_target,
    4725: parse_account_target,
    4726: parse_account_target,
    4738: parse_account_target,
    4728: parse_group_member,
    4732: parse_group_member,
}


def parse_payload(event_id, keywords, description=None) -> Dict[str, str]:
    """Parse the EventData payload for a supported Event ID.

    ``description`` is the row's EventDescription column. On an offline-imported
    case it holds the named EventData rendering and is parsed in preference to
    ``keywords`` (which is only the Keywords bitmask there). On a live case it
    holds a template sentence, the named parse declines it, and the positional
    split runs exactly as before.

    Returns {} for unsupported ids or malformed payloads — callers must
    treat an empty result as "attribution unavailable".
    """
    try:
        named = parse_named_payload(description)
    except Exception as e:  # defensive: never let a payload crash the engine
        logger.debug("UBA: named payload parse failed for EID %s: %s", event_id, e)
        named = {}
    if named:
        return named
    parser = PARSERS.get(int(event_id) if event_id is not None else -1)
    if not parser:
        return {}
    try:
        return parser(keywords)
    except Exception as e:  # defensive: never let a payload crash the engine
        logger.debug("UBA: payload parse failed for EID %s: %s", event_id, e)
        return {}
