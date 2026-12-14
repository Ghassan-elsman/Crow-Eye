"""
Actor attribution — the "who did this" ladder.

Order (first satisfied step wins; if nothing resolves the actor stays
EMPTY — the UI renders an explicit "Unattributed" chip; we never guess):

1. Artifact-borne SID  -> UserProfiles / amcache user map lookup.
   Well-known SIDs (S-1-5-18/19/20, DWM, UMFD...) -> System/Application.
2. Log-borne account name (already-parsed payload fields).
3. Per-user-hive artifacts (UserAssist, Shellbags, RecentDocs, LNK...) are
   inherently user-scoped -> the hive's owner (the row's user_name, or the
   profile folder the file lives in), else the profile owner when the machine
   has only one profile.
4. Path classification (System32 etc. -> System).
5. EMPTY.

Every answer is an ``Actor``: the familiar (actor_type, actor_name,
actor_basis) triple, plus the SID behind it in ``.sid``. The SID is the
person key - a name is not (``Alice``, ``alice``, ``PC\\alice`` and a
Microsoft-account e-mail are one person). It is filled only when the evidence
binds the name to exactly one profile; an ambiguous name keeps an empty SID.
"""

import logging
import ntpath
import re
from typing import Dict, Optional, Set

from uba.utils import sid_utils

logger = logging.getLogger(__name__)

# OS-owned executables/files are read by their path from the volume root (the
# one predicate, the full edition's predicate): the whole Windows folder is the system's
# (listing only System32, SysWOW64, WinSxS and servicing missed SystemApps,
# ImmersiveControlPanel and SoftwareDistribution, round UA), and Defender
# keeps its platform under ProgramData (the Windows list's 'paths').
# C:\Windows\Temp is not the system's (anyone writes there), and
# C:\Windows\explorer.exe is the person's own shell.
_NOT_SYSTEM_PREFIXES = ("/windows/temp/", "/windows/explorer.exe")

# Event-log account names with one well-known SID. Only these three: DWM-n,
# UMFD-n and machine accounts have per-session or per-machine SIDs that a name
# alone does not give.
_SYSTEM_NAME_SIDS = {
    "SYSTEM": "S-1-5-18",
    "LOCAL SERVICE": "S-1-5-19",
    "NETWORK SERVICE": "S-1-5-20",
}

# ...\Users\<profile folder>\... in the path of a file a user's shell wrote
# (a .lnk under Recent, a jump list under AutomaticDestinations).
_PROFILE_DIR_RE = re.compile(r"[\\/]users[\\/]([^\\/]+)[\\/]", re.IGNORECASE)

# Security events whose payload binds an account SID to the name it signed in
# under - including MicrosoftAccount e-mail names - in the same record:
# (event id, SID field index, name field index, domain field index).
# the UserAccounts rows SAM itself wrote (revision 33, M1)
_SAM_SOURCES = frozenset(("SAM", "SAM+PROFILELIST"))

_ALIAS_LAYOUTS = (
    (4624, 4, 5, 6),     # TargetUserSid, TargetUserName, TargetDomainName
    (4634, 0, 1, 2),
    (4647, 0, 1, 2),
    (4672, 0, 1, 2),     # SubjectUserSid, SubjectUserName, SubjectDomainName
)


# The owner labels the registry parsers give the HKEY_USERS hives that belong to
# no person (Artifacts_Collectors/user_identity.py SYSTEM_ACCOUNT_LABELS):
# label -> (SID, where the row was read from). .DEFAULT is the profile in force
# before anyone signs in; it is no account's SID.
_SYSTEM_HIVE_OWNERS = {
    "(LocalSystem)": ("S-1-5-18", "the LocalSystem account's registry hive"),
    "(LocalService)": ("S-1-5-19", "the LocalService account's registry hive"),
    "(NetworkService)": ("S-1-5-20", "the NetworkService account's registry hive"),
    "(.DEFAULT profile)": ("", "the .DEFAULT profile's registry hive (in force before anyone signs in)"),
}


def _system_account_sid(owner):
    """The well-known SID of a row owner written as NT AUTHORITY\\SYSTEM,
    NT AUTHORITY\\LOCAL SERVICE or NT AUTHORITY\\NETWORK SERVICE, else "".
    Only with the NT AUTHORITY domain: a bare 'SYSTEM' could be a profile
    folder's name."""
    text = str(owner or "").strip()
    domain, sep, name = text.partition("\\")
    if not sep or domain.strip().upper() != "NT AUTHORITY":
        return ""
    return _SYSTEM_NAME_SIDS.get(name.strip().upper(), "")


class Actor(tuple):
    """(actor_type, actor_name, actor_basis) with the SID it rests on.

    A tuple so every existing ``a, b, c = actor`` and ``actor[0]`` keeps
    working; the SID rides along as an attribute and is read by the event
    builders with ``getattr(actor, "sid", "")``. Equality and hashing are the
    triple's, so grouping by actor is unchanged.
    """

    def __new__(cls, actor_type="", actor_name="", actor_basis="", sid=""):
        obj = super().__new__(cls, (actor_type or "", actor_name or "",
                                    actor_basis or ""))
        obj.sid = sid or ""
        return obj


EMPTY = Actor()


class ActorResolver:
    """Resolves Actor tuples (type, name, basis, .sid)."""

    def __init__(self, db_pool):
        self.db_pool = db_pool
        self._sid_to_user: Dict[str, str] = {}
        # Profile folder name (lower-case) -> SID, from ProfileList's
        # ProfileImagePath. A profile folder is not always the account name
        # (a Microsoft account's folder is the first five letters of it).
        self._folder_to_sid: Dict[str, Set[str]] = {}
        self._aliases: Optional[Dict[str, Set[str]]] = None
        self._load_user_maps()

    # ------------------------------------------------------------------ #
    def _load_user_maps(self):
        """UserProfiles (registry) + amcache InventoryMiscellaneousUser."""
        conn = self.db_pool.get("registry")
        if conn is not None and self.db_pool.has_table("registry", "UserProfiles"):
            folder_cols = [c for c in ("profile_image_path", "profile_path")
                           if self.db_pool.has_column("registry", "UserProfiles", c)]
            select = ", ".join(["user_sid", "username"] + folder_cols)
            try:
                for row in conn.execute("SELECT {} FROM UserProfiles".format(select)):
                    sid = sid_utils.normalize_sid(row[0])
                    username = row[1]
                    if sid and username and sid_utils.classify_sid(sid) == "human_candidate":
                        self._sid_to_user[sid] = str(username)
                        for folder in row[2:]:
                            name = ntpath.basename(str(folder or "").rstrip("\\/"))
                            if name:
                                self._folder_to_sid.setdefault(name.lower(), set()).add(sid)
            except Exception as e:
                logger.warning("UBA: UserProfiles load failed (%s)", type(e).__name__)

        # AmCache's user inventory. The columns are 'original_name' (the account
        # name) and 'user_id' (the SID) — this query used to ask for
        # 'user_name, user_sid', which do not exist, so it raised on every case
        # and the except below swallowed it: the fallback had never once run.
        # has_column is what keeps a schema guess from failing silently again.
        conn = self.db_pool.get("amcache")
        if (conn is not None
                and self.db_pool.has_column("amcache", "InventoryMiscellaneousUser",
                                            "original_name")
                and self.db_pool.has_column("amcache", "InventoryMiscellaneousUser",
                                            "user_id")):
            try:
                for username, sid in conn.execute(
                        "SELECT original_name, user_id FROM InventoryMiscellaneousUser"):
                    sid = sid_utils.normalize_sid(sid)
                    if (sid and username
                            and sid_utils.classify_sid(sid) == "human_candidate"
                            and sid not in self._sid_to_user
                            and sid_utils.is_human_account_name(username)):
                        self._sid_to_user[sid] = str(username)
            except Exception as e:
                logger.warning("UBA: amcache user map load failed (%s)", type(e).__name__)

        logger.info("UBA: user map has %d human profiles", len(self._sid_to_user))

    def _load_aliases(self) -> Dict[str, Set[str]]:
        """Other names the Security log shows a profile's SID signing in under.

        A Microsoft account signs in as its e-mail address (domain
        'MicrosoftAccount') and a domain account as DOMAIN\\name. The record
        that carries the name also carries the SID, so the evidence itself
        binds the two - nothing is inferred from the spelling. Built lazily:
        only names that do not match a profile directly ever need it.
        """
        aliases: Dict[str, Set[str]] = {}
        conn = self.db_pool.get("logs")
        if conn is None or not self.db_pool.has_table("logs", "SecurityLogs"):
            return aliases
        layouts = {eid: (s, n, d) for eid, s, n, d in _ALIAS_LAYOUTS}
        marks = ",".join("?" for _ in layouts)
        try:
            rows = conn.execute(
                "SELECT DISTINCT EventID, substr(Keywords, 1, 400) FROM SecurityLogs "
                "WHERE EventID IN ({})".format(marks), list(layouts)).fetchall()
        except Exception as e:
            logger.debug("UBA: alias scan failed (%s)", type(e).__name__)
            return aliases
        for eid, keywords in rows:
            parts = [p.strip() for p in str(keywords or "").split(",")]
            s_i, n_i, d_i = layouts.get(eid, (None, None, None))
            if s_i is None or len(parts) <= max(s_i, n_i, d_i):
                continue
            sid = sid_utils.normalize_sid(parts[s_i])
            name, domain = parts[n_i], parts[d_i]
            if sid not in self._sid_to_user or not sid_utils.is_human_account_name(name):
                continue
            aliases.setdefault(name.lower(), set()).add(sid)
            if domain and domain not in ("-",):
                aliases.setdefault("{}\\{}".format(domain, name).lower(), set()).add(sid)
        logger.info("UBA: %d sign-in name alias(es) bound to profile SIDs", len(aliases))
        return aliases

    # ------------------------------------------------------------------ #
    @property
    def known_users(self) -> Dict[str, str]:
        return dict(self._sid_to_user)

    def profile_folders_by_sid(self) -> Dict[str, Set[str]]:
        """{SID: its profile folder names (lower case)}, from ProfileList's
        ProfileImagePath (UserProfiles): a renamed account keeps its first
        folder (round UBA-R4, revision 30, L7)."""
        out: Dict[str, Set[str]] = {}
        for folder, sids in self._folder_to_sid.items():
            for sid in sids:
                out.setdefault(sid, set()).add(folder)
        return out

    def sam_names_by_sid(self) -> Dict[str, Set[str]]:
        """{SID: SAM's account names for it}, from the registry parser's
        UserAccounts (user_sid, username): a renamed account's SAM name,
        which its hive label carries, beside ProfileList's first folder
        (round UBA-R4, revision 31, H2). Only the rows SAM itself wrote
        (source 'SAM' or 'SAM+ProfileList'): the parser also writes a
        'ProfileList' row, its username the folder's name, for every profile
        SAM does not describe, a domain account's among them, and that is no
        SAM name (revision 33, M1). Empty without the table."""
        out: Dict[str, Set[str]] = {}
        conn = self.db_pool.get("registry")
        if conn is None or not self.db_pool.has_table("registry", "UserAccounts") \
                or not self.db_pool.has_column("registry", "UserAccounts", "username"):
            return out
        has_source = self.db_pool.has_column("registry", "UserAccounts", "source")
        query = "SELECT user_sid, username, {} FROM UserAccounts".format("source" if has_source else "'SAM'")
        try:
            for sid, username, source in conn.execute(query):
                sid = sid_utils.normalize_sid(sid)
                name = str(username or "").strip()
                if str(source or "").strip().upper() not in _SAM_SOURCES:
                    continue
                if sid and name and sid_utils.classify_sid(sid) == "human_candidate":
                    out.setdefault(sid.upper(), set()).add(name)
        except Exception as e:
            logger.warning("UBA: UserAccounts load failed (%s)", type(e).__name__)
        return out

    def sign_in_accounts(self):
        """({SID: {(domain, name)}}, machine names): the account names and
        domains the Security log records each human SID signing in under
        (4624's target, 4634/4647/4672's subject), and the machine names its
        records carry (ComputerName, before the first dot), all lower case
        (round UBA-R4, revision 32, M2: a hive label's host is read as the
        machine or a domain by these). Empty without the log."""
        names: Dict[str, Set[tuple]] = {}
        machines: Set[str] = set()
        conn = self.db_pool.get("logs")
        if conn is None or not self.db_pool.has_table("logs", "SecurityLogs"):
            return names, machines
        layouts = {eid: (s, n, d) for eid, s, n, d in _ALIAS_LAYOUTS}
        marks = ",".join("?" for _ in layouts)
        computer_col = "ComputerName" if self.db_pool.has_column("logs", "SecurityLogs", "ComputerName") else "''"
        try:
            rows = conn.execute(
                "SELECT DISTINCT EventID, substr(Keywords, 1, 400), {} FROM SecurityLogs "
                "WHERE EventID IN ({})".format(computer_col, marks), list(layouts)).fetchall()
        except Exception as e:
            logger.debug("UBA: sign-in account scan failed (%s)", type(e).__name__)
            return names, machines
        for eid, keywords, computer in rows:
            host = str(computer or "").strip().lower().split(".", 1)[0]
            if host and host != "-":
                machines.add(host)
            parts = [p.strip() for p in str(keywords or "").split(",")]
            s_i, n_i, d_i = layouts.get(eid, (None, None, None))
            if s_i is None or len(parts) <= max(s_i, n_i, d_i):
                continue
            sid = sid_utils.normalize_sid(parts[s_i])
            name, domain = parts[n_i], parts[d_i]
            if not sid or sid_utils.classify_sid(sid) != "human_candidate" \
                    or not sid_utils.is_human_account_name(name):
                continue
            domain = "" if domain in ("-",) else domain.lower()
            names.setdefault(sid.upper(), set()).add((domain, name.lower()))
        return names, machines

    def username_for_sid(self, sid) -> Optional[str]:
        return self._sid_to_user.get(sid_utils.normalize_sid(sid))

    def sid_for_account(self, name) -> str:
        """The profile SID an account name denotes, or '' when not certain.

        Matches, in order: the profile's own name (case-insensitive), a
        DOMAIN\\name or name@domain whose name part is a profile name, and a
        name the Security log recorded signing in with that SID (e-mail,
        DOMAIN\\name). Any step that finds two profiles stops with ''.
        """
        if not name:
            return ""
        text = str(name).strip()
        if not text:
            return ""
        low = text.lower()

        def _one(sids):
            return next(iter(sids)) if len(sids) == 1 else ""

        direct = {s for s, u in self._sid_to_user.items() if u.lower() == low}
        if direct:
            return _one(direct)
        if "\\" in text:
            tail = low.rsplit("\\", 1)[1]
            by_tail = {s for s, u in self._sid_to_user.items() if u.lower() == tail}
            if by_tail:
                return _one(by_tail)
        if self._aliases is None:
            self._aliases = self._load_aliases()
        return _one(self._aliases.get(low, set()))

    def sid_for_profile_owner(self, owner) -> str:
        """SID of the profile an artifact row says it belongs to.

        ``owner`` is a row's user_name (a name, or a SID when the parser could
        not resolve one) or a profile folder name. '' when no single profile
        answers.
        """
        if not owner:
            return ""
        text = str(owner).strip()
        norm = sid_utils.normalize_sid(text)
        if norm in self._sid_to_user:
            return norm
        sid = self.sid_for_account(text)
        if sid:
            return sid
        folder = self._folder_to_sid.get(text.lower(), set())
        return next(iter(folder)) if len(folder) == 1 else ""

    @staticmethod
    def profile_folder_in(path) -> str:
        """'<name>' from a path containing ...\\Users\\<name>\\..., else ''.

        The LAST such segment: a collected copy lives under the examiner's own
        profile (C:\\Users\\<examiner>\\Downloads\\<case>\\...\\Users\\<owner>\\...),
        and the owner is the one nearest the file.
        """
        found = _PROFILE_DIR_RE.findall(str(path or ""))
        return found[-1] if found else ""

    # ------------------------------------------------------------------ #
    def from_sid(self, sid, source_label: str) -> Actor:
        """Ladder step 1: artifact/log SID."""
        norm = sid_utils.normalize_sid(sid)
        if not norm:
            return Actor()
        cls = sid_utils.classify_sid(norm)
        if cls == "system":
            label = sid_utils.well_known_label(norm) or "Windows service"
            return Actor("System", label,
                         "{} is the well-known SID {}".format(source_label, norm), norm)
        if cls == "human_candidate":
            username = self._sid_to_user.get(norm)
            if username:
                return Actor("User", username,
                             "{} SID {} maps to profile '{}'".format(
                                 source_label, norm, username), norm)
            # Human-shaped SID but no profile on this machine: do not guess.
            return Actor()
        return Actor()

    def from_account_name(self, name, source_label: str) -> Actor:
        """Ladder step 2: an account name a parsed event-log payload carried."""
        if not name:
            return Actor()
        name = str(name).strip()
        if sid_utils.is_system_account_name(name):
            return Actor("System", "Windows",
                         "{} reports system account '{}'".format(source_label, name),
                         _SYSTEM_NAME_SIDS.get(name.upper(), ""))
        sid = self.sid_for_account(name)
        if sid:
            profile = self._sid_to_user[sid]
            if profile == name:
                basis = ("{} account '{}' matches a user profile on this machine "
                         "(SID {})".format(source_label, name, sid))
            else:
                basis = ("{} account '{}' is the user profile '{}' on this machine "
                         "(SID {})".format(source_label, name, profile, sid))
            return Actor("User", profile, basis, sid)
        # A human-looking name with no matching profile — report the name,
        # it came straight from the OS security log (still evidence-borne).
        # No SID: a name that matches no profile, or two, binds to nobody.
        return Actor("User", name, "{} recorded account '{}'".format(source_label, name))

    def from_user_hive(self, artifact_label: str, sid=None, owner=None) -> Actor:
        """Ladder step 3: per-user registry hive / profile artifacts.

        ``sid`` is a SID the row carries; ``owner`` is the row's user_name or
        the profile folder its file lives in. When an owner is named and does
        not resolve, the actor stays empty rather than falling back to the
        only profile - the row has said it belongs to someone else.
        """
        if sid:
            resolved = self.from_sid(sid, artifact_label)
            if resolved[0]:
                return resolved
        system = _SYSTEM_HIVE_OWNERS.get(str(owner or "").strip())
        if system is not None:
            # The registry parsers name the hives under HKEY_USERS that belong
            # to no person with these labels: the computer's own accounts.
            return Actor("System", "Windows",
                         "{} was read from {}".format(artifact_label, system[1]), system[0])
        account_sid = _system_account_sid(owner)
        if account_sid:
            # A row owned by NT AUTHORITY\SYSTEM (LOCAL SERVICE, NETWORK
            # SERVICE): the account name has one well-known SID (round UA,
            # round 11, R11-6: the Compatibility Assistant's rows on SYSTEM's
            # profile carry S-1-5-18).
            return Actor("System", "Windows",
                         "{} belongs to the profile of '{}' (SID {})".format(
                             artifact_label, str(owner).strip(), account_sid), account_sid)
        if owner:
            owner_sid = self.sid_for_profile_owner(owner)
            if owner_sid:
                username = self._sid_to_user[owner_sid]
                return Actor("User", username,
                             "{} belongs to the profile of '{}' (SID {})".format(
                                 artifact_label, username, owner_sid), owner_sid)
            return Actor()
        # Single-profile machines: the hive owner is unambiguous.
        if len(self._sid_to_user) == 1:
            only_sid, username = next(iter(self._sid_to_user.items()))
            return Actor("User", username,
                         "{} belongs to the only user profile on this machine ('{}')".format(
                             artifact_label, username), only_sid)
        return Actor()

    @staticmethod
    def from_path(path) -> Actor:
        """Ladder step 4: OS-owned path -> System."""
        if not path:
            return Actor()
        # By prefix, never by a marker found anywhere in the text (the fresh
        # review, F7): a user's 'C:\Users\a\x\c:\windows\y.exe' is not the
        # system's. On the case's system drive, in a plain form (no '..',
        # stream, short name or trailing dot), under the Windows folder or
        # Defender's, outside the folders any user may write to
        # (the Windows list's 'user_writable').
        # Crow-Eye Sentinel's lists of Windows' own areas; the slim
        # edition (uba/edition.py) ships none and names no System actor
        # by a path
        from uba.edition import private_module
        computer_own = private_module("computer_own")
        if computer_own is None:
            return Actor()
        rules = computer_own.load()
        p = computer_own._plain_system(rules, path)
        if not p or p.startswith(_NOT_SYSTEM_PREFIXES):
            return Actor()
        if any(p.startswith(f) for f in rules.user_writable):
            return Actor()
        if p.startswith("/windows/") or any(p.startswith(f) for f in rules.win_paths):
            return Actor("System", "Windows",
                         "path '{}' is inside the Windows system area".format(path))
        return Actor()
