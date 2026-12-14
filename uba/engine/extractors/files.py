"""
File & directory activity from the NTFS USN journal (with $MFT path
reconstruction), serving five rules at once: created / deleted (hard) /
soft-deleted (Recycle Bin) / renamed / edited.

Approach (single pass over ~200k rows):
1. Stream journal_events ordered by (timestamp, usn), classify each row.
2. Resolve paths through a bulk frn -> reconstructed_path map built from
   mft_usn_correlated (when that DB exists).
3. RENAME halves are paired by (volume, frn); a rename whose new name is a
   $R/$I entry (or lands in $Recycle.Bin) is the Explorer soft delete.
4. Everything else is burst-aggregated (folder bucket + 300s gap) so
   managers see "312 files were created in the Downloads folder within
   4 minutes", not 312 rows.

Attribution: the journal records no user. A burst is attributed only when
its files live inside a known profile's own folder tree (C:\\Users\\<name>\\...)
— otherwise the actor stays EMPTY. Windows-system-area bursts become System.
If the Recycle Bin path carries a SID folder, that SID is resolved.

What Windows writes by itself (2026-11-12): a record whose path is on the list
in Windows' maintained-files list (full edition) - the account's registry hive and
its logs, Explorer's caches, the jump-list store, the Windows folder - is the
rule windows_maintained_file (class system), one card per burst, and never a
user's file event. A profile folder names its account through the profile list
(a Microsoft account's folder is not its name): whose profile, never who drove
it. A file the browser's download record names was written by the browser, so
the event carries the browser's program and the full edition's attribution reads that
program's own input record.
"""

import logging
import re
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional

from uba.engine import aggregation, description
from uba.engine.browser_programs import browser_program
from uba.engine.attribution import Actor
from uba.engine.models import (BehaviorEvent, EvidenceRef, CONF_ARTIFACT_ONLY,
                               CONF_INFERENCE, SEV_SUSPICIOUS, SEV_NOTABLE, SEV_CRITICAL)
from uba.utils.timeparse import normalize_ts

try:
    from uba.engine import maintained_files
except ImportError:         # the slim edition (uba/edition.py): no list of Windows' own files
    maintained_files = None


def _plain_key(path) -> str:
    """'./Users/Analyst/x.txt', 'C:\\Users\\Analyst\\x.txt' -> 'users/analyst/x.txt':
    a path's key below its volume root, lower case."""
    p = str(path or "").replace("\\", "/").strip().lower()
    if p.startswith("./"):
        p = p[2:]
    if len(p) > 1 and p[1] == ":":
        p = p[2:]
    return p.lstrip("/")


_volume_path = maintained_files.normalize if maintained_files is not None else _plain_key

logger = logging.getLogger(__name__)

MAX_PATH_MAP_ENTRIES = 600_000
MASS_OP_THRESHOLD = 100          # burst size that escalates severity
INDIVIDUAL_RENAME_MAX = 20       # per-folder renames shown individually (names visible)
# Extensions that, when a rename lands on them, hint at packaging/encryption.
_ARCHIVE_ENC_EXTS = {"zip", "rar", "7z", "gz", "tar", "cab", "iso",
                     "enc", "locked", "crypt", "crypted", "encrypted"}
# NTFS File Reference Numbers pack a 16-bit sequence number in the high bits;
# the low 48 bits are the $MFT record number the correlated table is keyed on.
_FRN_RECORD_MASK = 0x0000FFFFFFFFFFFF
_SID_IN_PATH_RE = re.compile(r"\$recycle\.bin[\\/](S-1-5-21-[\d-]+)", re.I)
_USER_DIR_RE = re.compile(r"(?:^|[\\/])users[\\/]([^\\/]+)[\\/]", re.I)
# Reconstructed paths use forward slashes, 8.3 short names and no drive
# letter (e.g. './Windows/SystemTemp/...'), so system-area detection is done
# here with slash-agnostic markers rather than attribution.from_path.
_SYSTEM_AREA_RE = re.compile(
    r"[\\/](windows|program files|program files \(x86\)|programdata)[\\/]", re.I)
# Files Windows and applications write and delete on their own while working:
# folder settings, thumbnail caches, lock files, and the temporary copies
# Chromium-based apps (name~RF<hex>.TMP) and Office (~$name) write while
# saving. They are never a person's file activity - one launcher's cache in
# OneDrive\Documents read as "146 files permanently deleted" - so they are
# counted (usn_rows_skipped_bookkeeping) and kept out of every file event.
_BOOKKEEPING_NAMES = {"desktop.ini", "thumbs.db", "ehthumbs.db", "ehthumbs_vista.db",
                      ".ds_store"}
_BOOKKEEPING_RE = re.compile(r"~RF[0-9a-f]+\.tmp$|\.lock$|^~\$", re.I)


def _is_bookkeeping(filename) -> bool:
    name = (filename or "").strip()
    return name.lower() in _BOOKKEEPING_NAMES or bool(_BOOKKEEPING_RE.search(name))


# --- what a mass delete or rename is (round D152-UBA6D, #1) ---------------- #
# Red is for urgent things: a mass delete of a person's own files, a mass
# delete of programs' binaries in the system's folders, or a ransomware-style
# mass rename. Programs' own working files - temporary, cache, log, lock and
# journal files, files in a Temp or cache folder, an application's data
# folder, an update's or servicing's leftovers - are housekeeping, worth a
# look at most. Generic shapes, never a list of products.
#
# A name a program writes for a while and drops: temporary, log, lock,
# journal, compiled-cache files, a numbered or '~' copy, an 'old_' copy.
_WORKING_NAME_RE = re.compile(
    r"(?:\.(?:tmp|temp|log|log\d+|etl|blf|lck|lock|pyc|pyo|tbres|cache|partial|part|crdownload|dmp|jrs"
    r"|old|regtrans-ms)|\.log\.[^./]+|-(?:shm|wal|journal)|\.\d+|~)$|^~|^old_|^tmp[0-9a-z_]{3,}(?:\.[^.]+)?$",
    re.I)
# a folder of working files: Temp (and any '*temp' / '*tmp', CbsTemp,
# SystemTemp), a cache ('*cache*'), a log folder, a hidden '.name' folder,
# Python's compiled cache, a folder an updater is removing ('*.deleting'),
# a backup or servicing download folder
_WORKING_FOLDER_RE = re.compile(
    r"(?:^|/)(?:[^/]*(?:temp|tmp)|[^/]*cache[^/]*|logs?|logfiles|\.[^/]+|__pycache__|[^/]*\.deleting"
    r"|backup|softwaredistribution)(?:/|$)", re.I)
# where programs and Windows keep their own files, never a person's
_PROGRAM_AREA_RE = re.compile(
    r"^(?:windows|program files|program files \(x86\)|programdata|\$recycle\.bin|system volume information)(?:/|$)"
    r"|(?:^|/)appdata(?:/|$)", re.I)
_SYSTEM_AREA_KEY_RE = re.compile(r"^(?:windows|program files|program files \(x86\)|programdata)(?:/|$)", re.I)
# a person's documents, pictures, media and archives, by name
_PERSONAL_EXTS = {"doc", "docx", "docm", "dot", "dotx", "xls", "xlsx", "xlsm", "xlsb", "ppt", "pptx", "pptm",
                  "pdf", "rtf", "odt", "ods", "odp", "txt", "csv", "md", "one", "vsd", "vsdx", "pub", "eml", "msg",
                  "pst", "jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff", "heic", "webp", "raw", "cr2", "nef",
                  "psd", "ai", "svg", "mp4", "mov", "avi", "mkv", "wmv", "mp3", "wav", "flac", "m4a", "aac",
                  "zip", "7z", "rar", "kdbx", "key", "pages", "numbers",
                  # drawings, models and design projects (re-review 3, #2a)
                  "dwg", "dxf", "skp", "rvt", "indd", "sketch", "fig", "blend", "psb", "prproj", "aep"}
# a person's data by its extension: documents, pictures, media and
# archives, and mail stores, password vaults, keys, backups and disk
# images. A folder's name (Backup, Logs, a dot-folder, '*temp') never
# excuses them - destroying backups is a ransomware's standard step (round
# D152-UBA6D review, gaps A and B)
_PERSONAL_DATA_EXTS = _PERSONAL_EXTS | {"ost", "mbox", "nsf", "kdb", "kdbx", "wallet", "pfx", "p12", "ppk",
                                        "bak", "vhd", "vhdx", "wbcat"}
# types programs ship by the thousand (notes, text, tables, icons,
# pictures of their own, settings): a person's in a person's folders, never
# in AppData or a hidden '.name' folder (round D152-UBA6D re-review 2, #1)
_WEAK_PERSONAL_EXTS = {"md", "txt", "csv", "png", "svg", "gif", "bmp", "webp", "json", "xml", "ico"}
_STRONG_PERSONAL_EXTS = _PERSONAL_DATA_EXTS - _WEAK_PERSONAL_EXTS
_APP_FOLDER_RE = re.compile(r"(?:^|/)(?:appdata|\.[^/]+)/", re.I)
# a program's dependencies, a project's packages, environments and version
# history: never a person's files, whatever their type (re-review 2, #2)
_DEPENDENCY_FOLDER_RE = re.compile(
    r"(?:^|/)(?:node_modules|site-packages|\.?venv|__pycache__|\.git|\.next|\.gradle)/", re.I)
# a build's output: its non-strong files are a program's; a person's
# documents kept in a folder so named still count (re-review 2, #2)
_BUILD_FOLDER_RE = re.compile(r"(?:^|/)(?:target|obj|build|dist|bin/(?:debug|release))/", re.I)
# where a person's data never lives: Windows' and programs' own folders
_NOT_PERSONAL_PLACE_RE = re.compile(
    r"^(?:windows|program files|program files \(x86\)|programdata|\$recycle\.bin|system volume information"
    r"|\$extend)(?:/|$)"
    # an application installed for one person: its Program Files (re-review 3,
    # #2c; mass deletes only - the start-up rules judge it on their own)
    r"|(?:^|/)appdata/local/programs/[^/]+/", re.I)
# under AppData or a hidden '.name' folder, a program's temporary or cache
# files (a dot-folder's caches: re-review 3, #2b)
_APPDATA_SCRATCH_RE = re.compile(r"(?:^|/)appdata/local/temp/|(?:^|/)(?:appdata|\.[^/]+)/(?:[^/]+/)*[^/]*cache[^/]*/"
                                 r"|(?:^|/)\.[^/]*cache[^/]*/", re.I)
# a program's own binaries: deleted in bulk from the system's folders, a
# wiper's or a tamperer's work
_BINARY_EXTS = {"exe", "dll", "sys", "drv", "ocx", "efi", "cpl", "scr", "msi"}
# a rename onto one of these is the extension's own story, not a new one
_ENCRYPTED_LOOKING = _ARCHIVE_ENC_EXTS
# the temporary name an atomic write saves under before it renames the file
# to its own: '.name.<tool>-<pid>-<random>.partial', 'name.tmp', 'name.123',
# 'name~' - the leading dot of a hidden temporary copy too
_TEMP_SUFFIX_RE = re.compile(
    r"(?:\.(?:partial|part|tmp|temp|download|crdownload|new)|\.\d+|~|\.[a-z][a-z0-9_]*-[0-9a-z_-]{4,}"
    r"|\.[0-9a-f]{6,})$", re.I)


def _temp_stem(name) -> str:
    """A name with its atomic-write temporary suffixes and leading dot taken
    off ('.f_01.tool-12-ab12cd.partial' -> 'f_01', 'x.pyc.4711' -> 'x.pyc')."""
    stem = str(name or "")
    while True:
        cut = _TEMP_SUFFIX_RE.sub("", stem)
        if cut == stem or not cut:
            break
        stem = cut
    return stem


def _atomic_rename(old, new) -> bool:
    """Whether a rename is one write: the file saved under a temporary name,
    renamed to its own name - the new name is the old one with only its
    temporary suffixes (and a hidden copy's leading dot) taken off."""
    old, new = str(old or ""), str(new or "")
    if not old or not new or old.lower() == new.lower():
        return False
    stem = _temp_stem(old)
    if stem == old:
        return False
    return new.lower() in (stem.lower(), stem.lstrip(".").lower())


def _atomic_chain(chain) -> bool:
    names = [n for n in (chain.names or []) if n]
    return len(names) >= 2 and all(_atomic_rename(a, b) for a, b in zip(names, names[1:]))


def _area_key(path) -> str:
    return _plain_key(path) if path else ""


def _working_file(name, key) -> bool:
    return bool(_WORKING_NAME_RE.search(str(name or "").strip())) or bool(
        key and (_WORKING_FOLDER_RE.search(key) or _DEPENDENCY_FOLDER_RE.search(key)
                 or _BUILD_FOLDER_RE.search(key)))


def _personal_file(name, key) -> bool:
    """A person's own file.

    A personal-data extension (_PERSONAL_DATA_EXTS) is one unless its name
    is a working name, it lies in Windows', programs' or the system's own
    folders, or, under AppData, in AppData\\Local\\Temp or a cache folder
    (round D152-UBA6D review, gaps A and B); a weak type (_WEAK_PERSONAL_EXTS)
    never in AppData, a hidden '.name' folder or a build's output folder
    (re-review 2). Nothing in a dependency folder (node_modules, a
    virtual environment, .git, ...) is. Any other file is one outside the
    folders programs and Windows keep their files in when it is no working
    file and not in a build's output; with no path, never."""
    name = str(name or "").strip()
    if _WORKING_NAME_RE.search(name):
        return False
    if key and _DEPENDENCY_FOLDER_RE.search(key):
        return False
    ext = _ext(name)
    if ext in _PERSONAL_DATA_EXTS:
        if not key:
            return True
        if ext not in _STRONG_PERSONAL_EXTS and (_APP_FOLDER_RE.search(key) or _BUILD_FOLDER_RE.search(key)):
            # what programs ship, in their own or a build's folders
            # (re-review 2, #1 and #2)
            return False
        return not _NOT_PERSONAL_PLACE_RE.search(key) and not _APPDATA_SCRATCH_RE.search(key)
    if not key or _working_file(name, key) or _BUILD_FOLDER_RE.search(key):
        return False
    return not _PROGRAM_AREA_RE.search(key)


def _system_binary(name, key) -> bool:
    return bool(key) and _ext(name) in _BINARY_EXTS and bool(_SYSTEM_AREA_KEY_RE.search(key)) \
        and not _working_file(name, key)


def _mass_kinds(files) -> dict:
    """{personal, system_binaries, working, files} of [(name, path)], one
    entry per file."""
    out = {"files": 0, "personal": 0, "system_binaries": 0, "working": 0}
    for name, path in files:
        key = _area_key(path)
        out["files"] += 1
        if _personal_file(name, key):
            out["personal"] += 1
        elif _system_binary(name, key):
            out["system_binaries"] += 1
        elif _working_file(name, key):
            out["working"] += 1
    return out


def _urgent_share(count, total) -> bool:
    return count >= MASS_OP_THRESHOLD or (total and count * 2 >= total)


# a mass operation's person's files are urgent at this many when they are
# at least half of the files that are no working files: junk never dilutes
# them (round D152-UBA6D review, gap C)
MASS_PERSONAL_FLOOR = 25


def _personal_urgent(kinds) -> bool:
    personal = kinds["personal"]
    if personal >= MASS_OP_THRESHOLD:
        return True
    real = kinds["files"] - kinds["working"]
    return personal >= MASS_PERSONAL_FLOOR and personal * 2 >= real


def _burst_files(burst):
    """[(name, path)] of a burst, one per file (its latest record)."""
    seen = {}
    for row in burst.rows:
        key = (row.volume, row.frn) if row.frn is not None else ("row", row.rowid)
        seen[key] = (row.filename, row.path)
    return list(seen.values())


def _mft_record(frn) -> Optional[int]:
    """USN FRN (stored as a string) -> $MFT record number, or None."""
    ref = _mft_ref(frn)
    return ref[0] if ref else None


def _mft_ref(frn):
    """USN FRN -> ($MFT record number, sequence number), or None.

    v2 journals store the reference as a decimal string, v3 as 32 hex digits
    (a FILE_ID_128 whose low half is the NTFS reference)."""
    if frn in (None, "", "0"):
        return None
    s = str(frn).strip()
    try:
        if s.isdigit() and len(s) != 32:
            value = int(s)
        else:
            value = int(s[2:] if s.lower().startswith("0x") else s, 16) & 0xFFFFFFFFFFFFFFFF
    except (TypeError, ValueError):
        return None
    return value & _FRN_RECORD_MASK, (value >> 48) & 0xFFFF


def _corr_cols(conn) -> set:
    """Columns of mft_usn_correlated - older cases lack volume_letter,
    mft_sequence_number and has_mft_record, so each is optional."""
    try:
        return {r[1] for r in conn.execute("PRAGMA table_info(mft_usn_correlated)")}
    except Exception:
        return set()


def _col(cols, name):
    return name if name in cols else "NULL"


def _corr_key_mode(cols) -> str:
    """How precisely a journal reference can be matched to a correlated path.

    The sequence number is what tells one occupant of an MFT record from the
    next, so it is used whenever the table has it, with or without a volume
    column. Keying by record alone gave a reused record's CURRENT file to
    events of its earlier occupants: on one case 88,281 of 160,530 journal
    events (Brave temp files reported as Epic Games files under Program Files).
    Record-only remains for tables that carry no sequence at all."""
    if "mft_sequence_number" in cols:
        return "vol_seq" if "volume_letter" in cols else "seq"
    return "rec"


def _path_key(mode, volume, record, sequence):
    if mode == "vol_seq":
        return (volume, record, sequence)
    if mode == "seq":
        return (record, sequence)
    return record


def _usable_path(path):
    """A reconstructed path, or None when it only names an unknown folder."""
    if not path or str(path).startswith("["):
        return None
    return path

_OP_RULE_KEY = {
    aggregation.OP_CREATE: "file_created",
    aggregation.OP_DELETE: "file_deleted",
    aggregation.OP_MODIFY: "file_edited",
    aggregation.OP_RENAME: "file_renamed",
    aggregation.OP_SOFT_DELETE: "file_soft_deleted",
}

_OP_PHRASES = {
    aggregation.OP_CREATE: ("was created", "were created"),
    aggregation.OP_DELETE: ("was permanently deleted (bypassing the Recycle Bin)",
                            "were permanently deleted (bypassing the Recycle Bin)"),
    aggregation.OP_MODIFY: ("was changed", "were changed"),
    aggregation.OP_RENAME: ("was renamed or moved", "were renamed or moved"),
}


def _build_path_map(ctx) -> Dict[tuple, str]:
    """(volume, record, sequence) -> reconstructed path, bulk-loaded once.

    Keyed by volume and sequence as well as the record: record 5000 on C: is
    not record 5000 on D:, and a journal event for an earlier occupant of a
    record must not take the path of the file that holds it now (7,575 events
    of one case would have). Journal-only rows carry a path too since the
    correlator rebuilds it from the journal, so they are included.
    """
    path_map: Dict[tuple, str] = {}
    conn = ctx.pool.get("mft_usn_correlated")
    if conn is None or not ctx.pool.has_table("mft_usn_correlated", "mft_usn_correlated"):
        return path_map
    try:
        cols = _corr_cols(conn)
        ctx.corr_key_mode = _corr_key_mode(cols)
        # Only the files the journal mentions: the path map exists to name
        # journal events. A whole $MFT is millions of files (3.3 million on one
        # drive) - loading them all hit MAX_PATH_MAP_ENTRIES and silently left
        # most events without a folder. Journal-only rows carry a path too.
        only_events = " AND has_usn_event = 1" if "has_usn_event" in cols else ""
        cursor = conn.execute(
            "SELECT DISTINCT {}, mft_record_number, {}, reconstructed_path "
            "FROM mft_usn_correlated WHERE reconstructed_path IS NOT NULL{}".format(
                _col(cols, "volume_letter"), _col(cols, "mft_sequence_number"), only_events))
        for vol, rec, seq, path in cursor:
            if rec is None:
                continue
            path_map.setdefault(_path_key(ctx.corr_key_mode, vol, rec, seq), path)
            if len(path_map) >= MAX_PATH_MAP_ENTRIES:
                logger.warning("UBA: path map capped at %d entries", MAX_PATH_MAP_ENTRIES)
                break
    except Exception as e:
        logger.warning("UBA: path map build failed (%s)", type(e).__name__)
    logger.info("UBA: path map holds %d paths", len(path_map))
    return path_map


def _actor_for_path(ctx, path: Optional[str]):
    """Attribution from file location only when it is unambiguous."""
    if not path:
        return ("", "", "")
    match = _USER_DIR_RE.search(str(path))
    if match:
        # The folder names the profile through the profile list, so a folder
        # that is not the account name (a Microsoft account's) still binds.
        sid = ctx.resolver.sid_for_profile_owner(match.group(1))
        if sid:
            username = ctx.resolver.known_users.get(sid, match.group(1))
            return Actor("User", username,
                         "the files are inside {}'s own user folder (this names whose "
                         "profile it is, not who drove it)".format(username), sid)
        return ("", "", "")
    if _SYSTEM_AREA_RE.search(str(path)):
        return ("System", "Windows",
                "the files are inside the Windows / installed-programs system area")
    return ("", "", "")


class _OwnerIndex:
    """Who OWNS a journal event's file: the NTFS owner the MFT parse read
    from the volume's $Secure (mft_standard_info.security_id ->
    ntfs_secure_owners.owner_sid). A fact about the file, never the actor:
    the owner of a file is not who changed it.

    Matched on the record AND its sequence (mft_records.mft_sequence_number),
    so an event about a record's earlier occupant never takes the current
    file's owner. A case parsed before owners were read has no
    ntfs_secure_owners table, and every lookup is simply None."""

    SQL = ("SELECT o.owner_sid, o.owner_name FROM mft_records r "
           "JOIN mft_standard_info s ON s.record_number = r.record_number "
           "AND s.volume_letter = r.volume_letter "
           "JOIN ntfs_secure_owners o ON o.volume_letter = s.volume_letter "
           "AND o.security_id = s.security_id "
           "WHERE r.record_number = ? AND r.volume_letter = ? AND r.mft_sequence_number = ? "
           "ORDER BY s.rowid DESC LIMIT 1")

    def __init__(self, ctx):
        self.conn = None
        self.cache = {}
        try:
            pool = ctx.pool
            if (pool.has_table("mft", "ntfs_secure_owners")
                    and pool.has_table("mft", "mft_standard_info")
                    and pool.has_column("mft", "mft_standard_info", "security_id")
                    and pool.has_column("mft", "mft_records", "mft_sequence_number")):
                self.conn = pool.get("mft")
        except Exception:
            self.conn = None

    def owner(self, volume, frn):
        """(owner SID, stored account name) of the file, or None."""
        if self.conn is None:
            return None
        ref = _mft_ref(frn)
        if not ref:
            return None
        vol = str(volume or "").rstrip(":\\").upper()
        key = (vol, ref[0], ref[1])
        if key not in self.cache:
            try:
                row = self.conn.execute(self.SQL, (ref[0], vol, ref[1])).fetchone()
            except Exception as e:
                logger.warning("UBA: file owner lookup failed (%s)", type(e).__name__)
                self.conn = None
                row = None
            self.cache[key] = (row[0], row[1] or "") if row and row[0] else None
        return self.cache[key]


def _owner_details(ctx, rows) -> dict:
    """{"owner", "owner_sid", "owner_basis"} when every file of these journal
    rows that has a known owner has the same one; {} otherwise."""
    index = getattr(ctx, "_owner_index", None)
    if index is None:
        index = _OwnerIndex(ctx)
        try:
            ctx._owner_index = index
        except Exception:
            pass
    if index.conn is None:
        return {}
    owners = set()
    for row in rows[:200]:
        got = index.owner(row.volume, row.frn) if row and row.frn is not None else None
        if got:
            owners.add(got)
            if len(owners) > 1:
                return {}
    if not owners:
        return {}
    sid, stored = owners.pop()
    name = ""
    try:
        name = ctx.resolver.known_users.get(sid, "") or ""
    except Exception:
        name = ""
    return {"owner": name or stored or sid, "owner_sid": sid,
            "owner_basis": "the file's NTFS owner, from the volume's $Secure "
                           "(who owns the file, not who changed it)"}


def _burst_actor(ctx, burst: aggregation.Burst):
    """A burst gets an actor only if ALL sampled paths agree."""
    actors = set()
    for row in burst.rows[:200]:
        actors.add(_actor_for_path(ctx, row.path or row.filename)[:2])
        if len(actors) > 1:
            return ("", "", "")
    if len(actors) == 1:
        sample = burst.rows[0]
        return _actor_for_path(ctx, sample.path or sample.filename)
    return ("", "", "")


def usn_file_activity(ctx, rules) -> List[BehaviorEvent]:
    rules_by_key = {r["id"]: r for r in rules}
    conn = ctx.pool.get("usn")
    if conn is None or not ctx.pool.has_table("usn", "journal_events"):
        return _recyclebin_db_events(ctx, rules_by_key)

    path_map = _build_path_map(ctx)
    downloads = _download_index(ctx)
    maintained = defaultdict(list)        # (entry id, profile folder) -> [(row, entry, owner)]
    op_rows = defaultdict(list)
    rename_rows: List[aggregation.UsnRow] = []
    skipped = 0
    bookkeeping = 0
    own_output = 0
    is_own = getattr(ctx, "is_own_output", None)

    try:
        cursor = conn.execute(
            "SELECT rowid, volume_letter, filename, usn, frn, parent_frn, "
            "timestamp, reason FROM journal_events ORDER BY timestamp, usn")
    except Exception as e:
        logger.warning("UBA: USN stream failed (%s)", type(e).__name__)
        return _recyclebin_db_events(ctx, rules_by_key)

    for rowid, volume, filename, usn, frn, parent_frn, ts, reason in cursor:
        op = aggregation.classify_reason(reason)
        if op is None:
            skipped += 1
            continue
        if _is_bookkeeping(filename):
            bookkeeping += 1
            continue
        ts_norm = normalize_ts(ts)
        if not ts_norm:
            skipped += 1
            continue
        # Prefer the file's own reconstructed path; fall back to its folder
        # plus the journal's name (the folder's path alone would be read as a
        # file in ITS parent - one level too high).
        own = _mft_ref(frn)
        parent = _mft_ref(parent_frn)
        mode = getattr(ctx, "corr_key_mode", "vol_seq")
        path = _usable_path(path_map.get(_path_key(mode, volume, *own))) if own else None
        if path is None and parent:
            folder = _usable_path(path_map.get(_path_key(mode, volume, *parent)))
            if folder:
                path = folder.rstrip("/") + "/" + (filename or "")
        # Crow-Eye's own output (the case folder, its temporary folders): a
        # live collection writes them onto the volume it reads, and their
        # records are the parse's work, never the person's (round
        # D152-UBANOISE, #5). Only those paths: nothing is dropped for its time
        if path and callable(is_own) and is_own(path, volume):
            own_output += 1
            continue
        row = aggregation.usn_row_from_db(rowid, volume, filename, usn, frn,
                                          parent_frn, ts_norm, reason, path)
        if row is None:
            skipped += 1
            continue
        hit = maintained_files.match(path) if (path and maintained_files is not None) else None
        if hit:
            entry, owner = hit
            maintained[(entry["id"], owner.lower())].append((row, entry, owner))
            continue
        if op == aggregation.OP_RENAME:
            rename_rows.append(row)
        else:
            op_rows[op].append(row)
    ctx.bump("usn_rows_skipped_noise", skipped)
    ctx.bump("usn_rows_skipped_bookkeeping", bookkeeping)
    ctx.bump("usn_rows_skipped_crow_eye_output", own_output)
    ctx.bump("usn_rows_windows_maintained", sum(len(v) for v in maintained.values()))

    events: List[BehaviorEvent] = []
    aggregator = aggregation.BurstAggregator(case_rules=getattr(ctx, "case_rules", None))

    # --- renames: pair halves, split soft deletes out ------------------- #
    # Recycle-Bin moves (rename into $Recycle.Bin) -> soft delete (get the
    # original name by pairing OLD -> $R).
    pairs = aggregation.pair_renames(rename_rows)
    soft_delete_rule = rules_by_key.get("file_soft_deleted")
    for pair in pairs:
        anchor = pair.anchor
        if anchor is None or not pair.is_recycle_move() or soft_delete_rule is None:
            continue
        original = pair.old.filename if pair.old else None
        evidence_ids = [r.rowid for r in (pair.old, pair.new) if r]
        actor = ("", "", "")
        for row in (pair.new, pair.old):
            if row and row.path:
                sid_match = _SID_IN_PATH_RE.search(row.path)
                if sid_match:
                    actor = ctx.resolver.from_sid(
                        sid_match.group(1), "the Recycle Bin folder owner")
                    break
        if not actor[0] and original:
            actor = _actor_for_path(ctx, pair.old.path or original)
        name_part = ("'{}'".format(original) if original
                     else "a file (previous name not recorded)")
        events.append(BehaviorEvent(
            rule_id=soft_delete_rule["id"],
            behavior_class=soft_delete_rule["behavior_class"],
            activity=soft_delete_rule["activity"],
            ts_start=anchor.ts, ts_end=anchor.ts,
            actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
            actor_sid=getattr(actor, "sid", ""),
            description="{} deleted {} to the Recycle Bin".format(
                actor[1] or "Someone", name_part),
            severity=soft_delete_rule["severity"],
            confidence=CONF_ARTIFACT_ONLY,
            session_context=ctx.session_context(anchor.ts),
            details=dict({"original_name": original},
                         **_owner_details(ctx, [r for r in (pair.new, pair.old) if r])),
            evidence=[EvidenceRef(db="usn", table="journal_events",
                                  rowids=evidence_ids, count=len(evidence_ids))]))

    # Actual renames -> per-file name-history chains ($R rows excluded).
    rename_rule = rules_by_key.get("file_renamed")
    if rename_rule is not None:
        chains, _ = aggregation.build_rename_chains(rename_rows)
        # a file saved under a temporary name and renamed to its own is one
        # write, never part of a mass rename (round D152-UBA6D, #1a): its
        # chains are shown as they were, apart from the renames that count
        atomic = [ch for ch in chains if _atomic_chain(ch)]
        chains = [ch for ch in chains if not _atomic_chain(ch)]
        ctx.bump("usn_renames_atomic_write", len(atomic))
        # group by (volume, folder area, actor) and then by stretch of
        # activity; small stretches -> per-file events (names visible), large
        # ones -> one burst. Without the time split, renames months apart in
        # one folder became one "at once" card spanning thousands of hours.
        groups = defaultdict(list)
        for ch in chains:
            actor = _actor_for_path(ctx, ch.path)
            bucket = description.folder_label(ch.path or (ch.names[-1] if ch.names else None),
                                              getattr(ctx, "case_rules", None), ch.volume)
            groups[(ch.volume, bucket, actor[:2])].append((ch, actor))
        atomic_groups = defaultdict(list)
        for ch in atomic:
            actor = _actor_for_path(ctx, ch.path)
            bucket = description.folder_label(ch.path or (ch.names[-1] if ch.names else None),
                                              getattr(ctx, "case_rules", None), ch.volume)
            atomic_groups[(ch.volume, bucket, actor[:2])].append((ch, actor))
        for writes, source in ((False, groups), (True, atomic_groups)):
            for (volume, bucket, _a), group in source.items():
                for items in _rename_windows(group):
                    if len(items) <= INDIVIDUAL_RENAME_MAX:
                        for ch, actor in items:
                            events.append(_rename_chain_event(ctx, rename_rule, ch, actor, bucket))
                    else:
                        events.append(_rename_burst_event(ctx, rename_rule, items, bucket, atomic=writes))

    # --- create / delete / modify bursts -------------------------------- #
    for op, rows in op_rows.items():
        for burst in aggregator.aggregate(iter(rows), op):
            events.append(_burst_event(ctx, rules_by_key, burst, downloads))

    # --- what Windows writes by itself: one card per burst --------------- #
    upkeep_rule = rules_by_key.get(MAINTAINED_RULE)
    if upkeep_rule is not None:
        for items in maintained.values():
            for burst in _time_bursts(items):
                events.append(_maintained_event(ctx, upkeep_rule, burst))

    events = [e for e in events if e is not None]
    events.extend(_recyclebin_db_events(ctx, rules_by_key))
    return events


def _burst_event(ctx, rules_by_key, burst: aggregation.Burst, downloads=None):
    rule = rules_by_key.get(_OP_RULE_KEY[burst.op])
    if rule is None:
        return None
    # FILES, not journal records. NTFS writes several records per change of
    # one file (FILE_CREATE, then DATA_EXTEND | FILE_CREATE, then ... | CLOSE),
    # and every one of them used to count: "5000 files were created" was about
    # 1,500 files; edits were overstated about 19x.
    records = len(burst.rows)
    n = burst.file_count()
    singular, plural = _OP_PHRASES[burst.op]
    actor = _burst_actor(ctx, burst)
    samples = burst.sample_names()
    writer = (_download_writer(burst, downloads)
              if downloads and burst.op in (aggregation.OP_CREATE, aggregation.OP_MODIFY)
              else None)
    if writer and not actor[0] and writer["sid"]:
        actor = ctx.resolver.from_sid(writer["sid"], "the browser download record")

    if n == 1:
        name = samples[0] if samples else "A file"
        text = "'{}' {} in {}".format(name, singular, burst.folder_bucket)
    else:
        text = "{} files {} in {}".format(n, plural, burst.folder_bucket)
        span = description.span_phrase(burst.ts_start, burst.ts_end)
        if span:
            text += " " + span
    if records != n:
        text += " ({} journal records)".format(records)
    if actor[0] == "User":
        text = "{}: {}".format(actor[1], text)

    severity = rule["severity"]
    kinds = None
    if n >= MASS_OP_THRESHOLD and burst.op in (aggregation.OP_DELETE,
                                               aggregation.OP_RENAME):
        # red only for a person's own files or the system's binaries; a
        # program's working files, an update's or servicing's sweep is worth
        # a look at most (round D152-UBA6D, #1b-d)
        kinds = _mass_kinds(_burst_files(burst))
        if _personal_urgent(kinds):
            severity = SEV_SUSPICIOUS
            text += " — unusually large number of a person's files at once"
        elif _urgent_share(kinds["system_binaries"], kinds["files"]):
            severity = SEV_SUSPICIOUS
            text += " — unusually large number of program files in the system's folders at once"
        else:
            severity = _at_most_notable(severity)
            text += " — many files at once, programs' own working files (temporary, cache, log, data or update files)"
    elif n >= MASS_OP_THRESHOLD * 10 and burst.op == aggregation.OP_MODIFY:
        severity = SEV_NOTABLE

    # Store the burst's exact rowids (bounded by MAX_BURST_ROWS) so the
    # evidence modal shows precisely these records — a rowid BETWEEN range
    # would wrongly include interleaved rows from other folders/bursts.
    details = {"folder": burst.folder_bucket, "operation": burst.op,
               "files": n, "journal_records": records,
               "sample_files": samples,
               "file_types": burst.extension_histogram()}
    if kinds is not None:
        details["mass_operation_files"] = kinds
    # The folder words drop the drive ("a temporary folder" on E:), so the
    # burst keeps it machine-readable: Crow-Eye Sentinel's Drift tells a copy
    # onto a removable drive by it (round UA's re-review)
    details.update(_drive_of(burst.volume))
    details.update(_owner_details(ctx, burst.rows))
    app_name = ""
    if writer:
        app_name = browser_program(writer["browser"])
        details["writer_app"] = app_name
        details["writer_basis"] = ("the {} download record names {} (downloaded {})".format(
            writer["browser"], "this file" if n == 1 else "these files", writer["start"]))
        text += " - downloaded with {}".format(writer["browser"])
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"],
        activity=rule["activity"], ts_start=burst.ts_start, ts_end=burst.ts_end,
        actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
        actor_sid=getattr(actor, "sid", ""), app_name=app_name,
        description=text, severity=severity, confidence=CONF_ARTIFACT_ONLY,
        session_context=ctx.session_context(burst.ts_start),
        aggregate_count=n,
        details=details,
        evidence=[EvidenceRef(db="usn", table="journal_events",
                              rowids=[r.rowid for r in burst.rows], count=records)])


def _drive_of(volume_or_path) -> dict:
    """{"drive": "E:"} of a grouped row's volume letter or path, {} when none
    reads (round UA's re-review). The folder words drop the drive ("a
    temporary folder" on a USB stick), so the row keeps it machine-readable:
    Crow-Eye Sentinel's Drift tells a copy onto a removable drive by it."""
    v = str(volume_or_path or "").strip().strip('"').lstrip("\\?.")
    if v[:1].isalpha() and (len(v) == 1 or v[1] == ":"):
        return {"drive": v[0].upper() + ":"}
    return {}


MAINTAINED_RULE = "windows_maintained_file"
MAINTAINED_GAP_SECONDS = 300
DOWNLOAD_SLACK_SECONDS = 600


def _dt(ts):
    try:
        return datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _time_bursts(items):
    """[(row, entry, owner)] split where the records pause 5 minutes or the day
    changes: a burst of hive writes is one card, not one per record."""
    items = sorted(items, key=lambda x: (x[0].ts, x[0].usn))
    out, cur, last = [], [], None
    for item in items:
        t = _dt(item[0].ts)
        if cur and (t is None or last is None or (t - last).total_seconds() > MAINTAINED_GAP_SECONDS
                    or item[0].ts[:10] != cur[-1][0].ts[:10]):
            out.append(cur)
            cur = []
        cur.append(item)
        last = t or last
    if cur:
        out.append(cur)
    return out


def _maintained_event(ctx, rule, items):
    rows = [r for r, _e, _o in items]
    entry, owner = items[0][1], items[0][2]
    sid = ctx.resolver.sid_for_profile_owner(owner) if owner else ""
    name = ctx.resolver.known_users.get(sid, owner) if owner else ""
    names, seen = [], set()
    for r in rows:
        if r.filename and r.filename.lower() not in seen:
            seen.add(r.filename.lower())
            names.append(r.filename)
    files = len({(r.volume, r.frn) for r in rows if r.frn is not None}) or len(names) or 1
    shown = ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")
    verb = entry.get("verb") or "updated"
    whose = "{}'s ".format(name) if name else ""
    n = len(rows)
    text = "Windows {} {}{} ({}), {} journal record{}".format(
        verb, whose, entry["what"], shown, n, "" if n == 1 else "s")
    basis = "Windows maintains this file itself ({})".format(entry["reason"])
    where = " - in {}'s profile".format(name) if name else ""
    actor = Actor("System", "Windows", basis + where, "")
    ts_start, ts_end = rows[0].ts, rows[-1].ts
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"],
        activity=rule["activity"], ts_start=ts_start, ts_end=ts_end,
        actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2], actor_sid="",
        description=text, severity=rule["severity"], confidence=CONF_ARTIFACT_ONLY,
        session_context=ctx.session_context(ts_start), aggregate_count=files,
        details={"maintained": entry["id"], "maintained_basis": basis,
                 "profile_owner": name, "profile_sid": sid, "files": files,
                 "journal_records": n, "sample_files": names[:10]},
        evidence=[EvidenceRef(db="usn", table="journal_events",
                              rowids=[r.rowid for r in rows][:5000], count=n)])


def _download_index(ctx):
    """'users/bob/downloads/setup.zip' -> [download], from both browser engines."""
    index = defaultdict(list)
    conn = ctx.pool.get("browser")
    if conn is None:
        return index
    for table, end_col in (("browser_downloads", "end_time"), ("browser_gecko_downloads", None)):
        if not ctx.pool.has_table("browser", table):
            continue
        try:
            cur = conn.execute("SELECT browser, sid, target_path, start_time, {} FROM {}".format(
                end_col or "NULL", table))
        except Exception as e:
            logger.warning("UBA: download index not read from %s (%s)", table, type(e).__name__)
            continue
        for browser, sid, target, start, end in cur:
            key = _volume_path(target)
            if not key:
                continue
            start = normalize_ts(start)
            index[key].append({"browser": browser or "a browser", "sid": sid or "",
                               "start": start, "first": _dt(start),
                               "last": _dt(normalize_ts(end)) or _dt(start)})
    return index


def _download_writer(burst, downloads):
    """The download every file of the burst is, or None. All must agree: one
    file the browser's record does not name and the burst is not the browser's."""
    found = None
    for row in burst.rows[:500]:
        path = row.path or ""
        if not path:
            return None
        key = _volume_path(path)
        for suffix in (".crdownload", ".part", ".partial", ".download"):
            if key.endswith(suffix):
                key = key[:-len(suffix)]
        t = _dt(row.ts)
        hit = None
        for d in downloads.get(key, ()):
            if t and d["first"] and (d["first"] - t).total_seconds() <= DOWNLOAD_SLACK_SECONDS \
                    and (t - (d["last"] or d["first"])).total_seconds() <= DOWNLOAD_SLACK_SECONDS:
                hit = d
                break
        if hit is None:
            return None
        if found and (found["browser"], found["sid"]) != (hit["browser"], hit["sid"]):
            return None
        found = found or hit
    return found


def _ext(name):
    return name.rsplit(".", 1)[-1].lower() if name and "." in name else ""


def _rename_chain_event(ctx, rule, chain, actor, bucket):
    """One event for a single file's rename history (names visible)."""
    names = chain.names
    old, new = names[0], names[-1]
    times = len(names) - 1
    if times <= 1:
        text = "'{}' was renamed to '{}'".format(old, new)
    else:
        text = "'{}' was renamed to '{}' (renamed {} times)".format(old, new, times)
    if actor[0] == "User":
        text = "{}: {}".format(actor[1], text)

    severity = rule["severity"]
    # a file saved under a temporary name and renamed to its own is one
    # write: 'a.zip.partial' -> 'a.zip' was never renamed into an archive
    # (round D152-UBA6D, #1a)
    if _ext(new) in _ARCHIVE_ENC_EXTS and _ext(new) != _ext(old) and not _atomic_chain(chain):
        severity = SEV_SUSPICIOUS
        text += " — renamed into an archive/encrypted-looking extension"

    rowids = [r.rowid for r in chain.rows]
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"],
        activity=rule["activity"], ts_start=chain.ts_start, ts_end=chain.ts_end,
        actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
        actor_sid=getattr(actor, "sid", ""),
        description=text, severity=severity, confidence=CONF_ARTIFACT_ONLY,
        session_context=ctx.session_context(chain.ts_start),
        aggregate_count=times,
        details=dict({"folder": bucket, "operation": "renamed", "rename_chain": names, **_drive_of(chain.volume)},
                     **_owner_details(ctx, chain.rows)),
        evidence=[EvidenceRef(db="usn", table="journal_events",
                              rowids=rowids, count=len(rowids))])


def _rename_windows(items):
    """[(chain, actor)] of one folder and account, split where the renames
    pause longer than the burst gap - the same stretch-of-activity rule as
    the other bursts (a change of date alone never splits, so a run across
    midnight is one card) - so each burst card is one stretch and its
    "within ..." is its own span. A chain with no time stands alone."""
    items = sorted(items, key=lambda x: str(x[0].ts_start or ""))
    out, cur, last = [], [], None
    for item in items:
        ch = item[0]
        start = _dt(ch.ts_start)
        end = _dt(ch.ts_end) or start
        if cur and (start is None or last is None
                    or (start - last).total_seconds() > aggregation.GAP_SECONDS):
            out.append(cur)
            cur, last = [], None
        cur.append(item)
        if end is not None and (last is None or end > last):
            last = end
    if cur:
        out.append(cur)
    return out


def _at_most_notable(severity):
    return SEV_NOTABLE if severity in (SEV_SUSPICIOUS, SEV_CRITICAL) else severity


# the suffix a backup or a partial copy adds ('x.cs.bak', 'x.py.orig',
# 'x.tar.gz.part'): never a ransom extension (re-review 3, #1)
# _TEMP_SUFFIX_RE's named suffixes only: its random-token forms ('.a1b2c3d4',
# '.id-1a2b3c') are what ransomware's own extensions look like
_BACKUP_SUFFIXES = {"bak", "orig", "backup", "sav", "prev"}
_NAMED_TEMP_SUFFIX_RE = re.compile(r"\.(?:partial|part|tmp|temp|download|crdownload|new|\d+)$|~$", re.I)


def _backup_suffix(suffix) -> bool:
    probe = "x." + suffix
    return suffix in _BACKUP_SUFFIXES or bool(_WORKING_NAME_RE.search(probe)) \
        or bool(_NAMED_TEMP_SUFFIX_RE.search(probe))


def _ransom_kinds(chains) -> dict:
    """{files, new_extension, added_extension, personal, working} of rename
    chains: a file given an extension it did not have, one added on top of
    its own ('a.docx' -> 'a.docx.x'), a person's own file, a working file."""
    out = {"files": 0, "new_extension": 0, "added_extension": 0, "personal": 0, "working": 0, "ransom": 0,
           "same_added_extension": 0}
    added = defaultdict(int)
    for ch in chains:
        names = [n for n in (ch.names or []) if n]
        if not names:
            continue
        old, new = names[0], names[-1]
        key = _area_key(ch.path)
        out["files"] += 1
        if _ext(new) != _ext(old):
            out["new_extension"] += 1
            if new.lower().startswith(old.lower() + "."):
                out["added_extension"] += 1
        if _personal_file(old, key) or (not key and _ext(new) in _ENCRYPTED_LOOKING):
            out["personal"] += 1
            if _ext(new) != _ext(old):
                out["ransom"] += 1
                suffix = new[len(old) + 1:].lower() if new.lower().startswith(old.lower() + ".") else ""
                if suffix and not _backup_suffix(suffix):
                    added[suffix] += 1
        elif _working_file(old, key) or _working_file(new, key):
            out["working"] += 1
    out["same_added_extension"] = max(added.values()) if added else 0
    return out


def _rename_burst_event(ctx, rule, items, bucket, atomic=False):
    """One event summarizing many renames in a folder (sample chains kept).
    `atomic`: files saved under a temporary name and renamed to their own
    (one write each; never a mass rename, round D152-UBA6D #1a)."""
    chains = [ch for ch, _a in items]
    n = len(chains)
    # actor only if all agree
    actors = {a[:2] for _ch, a in items}
    actor = items[0][1] if len(actors) == 1 else ("", "", "")
    ts_start = min(c.ts_start for c in chains)
    ts_end = max(c.ts_end for c in chains)
    text = ("{} files were saved in {} (each written under a temporary name, then renamed to its own)".format(
        n, bucket) if atomic else "{} files were renamed in {}".format(n, bucket))
    span = description.span_phrase(ts_start, ts_end)
    if span:
        text += " " + span
    if actor[0] == "User":
        text = "{}: {}".format(actor[1], text)
    severity = rule["severity"]
    kinds = _ransom_kinds(chains) if not atomic else None
    if kinds and kinds["same_added_extension"] >= MASS_PERSONAL_FLOOR:
        # one extension added to many of a person's files ('x.docx' ->
        # 'x.docx.locked'), whatever else the burst renamed (re-review 2, #3)
        severity = SEV_SUSPICIOUS
        text += " — {} of a person's files given the same added extension".format(kinds["same_added_extension"])
    elif n >= MASS_OP_THRESHOLD and kinds:
        # ransomware-style - many of a person's files given a new or an
        # added extension - stays red; a program renaming its working files
        # is worth a look at most (round D152-UBA6D, #1d)
        # a person's files given a new extension, junk never diluting them
        if _personal_urgent({"personal": kinds["ransom"], "files": kinds["files"], "working": kinds["working"]}):
            severity = SEV_SUSPICIOUS
            text += " — many of a person's files given a new extension at once"
        elif _urgent_share(kinds["personal"], kinds["files"]):
            # a person renaming their own files, their extensions kept
            severity = SEV_NOTABLE
            text += " — many files at once, their extensions kept"
        else:
            severity = SEV_NOTABLE
            text += " — many files at once, programs' own working files"
    rowids = [r.rowid for c in chains for r in c.rows]
    return BehaviorEvent(
        rule_id=rule["id"], behavior_class=rule["behavior_class"],
        activity=rule["activity"], ts_start=ts_start, ts_end=ts_end,
        actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
        actor_sid=getattr(actor, "sid", ""),
        description=text, severity=severity, confidence=CONF_ARTIFACT_ONLY,
        session_context=ctx.session_context(ts_start), aggregate_count=n,
        details=dict({"folder": bucket, "operation": "renamed",
                      "sample_chains": [c.names for c in chains[:8]], **_drive_of(chains[0].volume)},
                     **({"mass_operation_files": kinds} if kinds and (n >= MASS_OP_THRESHOLD
                                                                     or severity == SEV_SUSPICIOUS) else {}),
                     **({"atomic_writes": True} if atomic else {})),
        evidence=[EvidenceRef(db="usn", table="journal_events",
                              rowids=rowids[:5000], count=len(rowids))])


def _recyclebin_db_events(ctx, rules_by_key) -> List[BehaviorEvent]:
    """Primary soft-delete source when recyclebin_analysis.db exists.
    Column names differ across parser versions, so they are detected."""
    rule = rules_by_key.get("file_soft_deleted")
    if rule is None or not ctx.pool.has_table("recyclebin", "recycle_bin_entries"):
        return []
    from uba.utils.db_access import table_columns
    conn = ctx.pool.get("recyclebin")
    cols = {c.lower(): c for c in table_columns(conn, "recycle_bin_entries")}

    def pick(*names):
        for name in names:
            if name in cols:
                return cols[name]
        return None

    name_col = pick("original_filename", "original_path", "original_name",
                    "file_name", "filename")
    time_col = pick("deleted_time", "deletion_time", "deleted_timestamp",
                    "deletion_date")
    sid_col = pick("user_sid", "sid")
    if not name_col:
        return []
    select = ["rowid", name_col]
    select.append(time_col if time_col else "NULL")
    select.append(sid_col if sid_col else "NULL")
    events = []
    try:
        rows = conn.execute("SELECT {} FROM recycle_bin_entries".format(
            ", ".join(select))).fetchall()
    except Exception as e:
        logger.warning("UBA: recycle bin query failed (%s)", type(e).__name__)
        return []
    for rowid, name, deleted_time, sid in rows:
        ts = normalize_ts(deleted_time)
        actor = ctx.resolver.from_sid(sid, "the Recycle Bin entry owner") if sid \
            else _actor_for_path(ctx, name)
        events.append(BehaviorEvent(
            rule_id=rule["id"], behavior_class=rule["behavior_class"],
            activity=rule["activity"], ts_start=ts, ts_end=ts,
            actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
            actor_sid=getattr(actor, "sid", ""),
            description="{} deleted '{}' to the Recycle Bin".format(
                actor[1] or "Someone", name),
            severity=rule["severity"], confidence=CONF_ARTIFACT_ONLY,
            session_context=ctx.session_context(ts) if ts else "",
            details={"original_path": name},
            evidence=[EvidenceRef(db="recyclebin", table="recycle_bin_entries",
                                  rowids=[rowid], count=1)]))
    return events


_COPY_CAVEAT = (
    "This is a heuristic: a file whose contents are older than the moment it "
    "appeared on this disk is typically a copy, but the same pattern can occur "
    "from restores, syncs or extraction from an archive.")


def file_copy_inferred(ctx, rules) -> List[BehaviorEvent]:
    """Inferred file copies into a user's own folders.

    Signature: `si_creation_time > si_modification_time` — the file was
    created on this volume *after* its own contents were last modified, the
    classic copy tell. Restricted to user document areas (Desktop / Documents /
    Downloads / …): the raw signature is dominated by Windows WinSxS servicing
    of system files, which is not user activity and is excluded. Confidence is
    'inference' and the wording never asserts certainty.
    """
    rule = rules[0]
    conn = ctx.pool.get("mft_usn_correlated")
    if conn is None or not ctx.pool.has_table("mft_usn_correlated",
                                              "mft_usn_correlated"):
        return []
    from collections import defaultdict
    buckets = defaultdict(lambda: {"rowids": [], "names": [], "first_ts": None,
                                   "actor": ("", "", "")})
    # One row per FILE: the correlated table repeats a file once per journal
    # event, so the same copied file was counted once per USN record.
    cols = _corr_cols(conn)
    select = ["rowid", "fn_filename", "reconstructed_path", "si_creation_time",
              "si_modification_time", _col(cols, "volume_letter"), "mft_record_number",
              _col(cols, "mft_sequence_number")]
    where = ("si_modification_time IS NOT NULL AND si_modification_time != '' "
             "AND si_creation_time > si_modification_time")
    sql = "SELECT {} FROM mft_usn_correlated WHERE {}".format(", ".join(select), where)
    if "has_mft_record" in cols:
        sql += " AND has_mft_record = 1"
    # The same rows in the same order, found in the time index alone (it
    # holds both times) instead of a walk of the table: 7.2 GB read -> 0.6 GB
    # on a 3.9-million-row case (D152-PERF2, uba/utils/plan_order.py).
    from uba.utils.plan_order import through_index
    cursor = through_index(conn, sql, "mft_usn_correlated", select, where, "idx_corr_timestamps",
                           "t.has_mft_record = 1" if "has_mft_record" in cols else "")
    if cursor is None:
        try:
            cursor = conn.execute(sql)
        except Exception as e:
            logger.warning("UBA: copy-inference query failed (%s)", type(e).__name__)
            return []

    seen_files = set()
    is_own = getattr(ctx, "is_own_output", None)
    for rowid, fname, path, created, modified, vol, rec, seq in cursor:
        if (vol, rec, seq) in seen_files:
            continue
        seen_files.add((vol, rec, seq))
        if not description.is_user_document_area(path):
            continue                       # exclude system/servicing noise
        if callable(is_own) and is_own(path, vol):
            continue                       # Crow-Eye's own output (#5)
        ts = normalize_ts(created)
        if not ts:
            continue
        actor = _actor_for_path(ctx, path)
        key = (description.folder_label(path), ts[:10])
        b = buckets[key]
        b["rowids"].append(rowid)
        if not b.get("drive"):
            # an older correlated table has no volume column: it is the
            # system volume's, the one the MFT/USN analysis reads
            b["drive"] = (_drive_of(vol) or _drive_of(path)
                          or ({"drive": "C:"} if vol is None else {})).get("drive", "")
        if fname and len(b["names"]) < 10:
            b["names"].append(fname)
        if b["first_ts"] is None or ts < b["first_ts"]:
            b["first_ts"] = ts
        if not b["actor"][0] and actor[0]:
            b["actor"] = actor

    events = []
    for (folder, day), b in buckets.items():
        n = len(b["rowids"])
        actor = b["actor"]
        who = "{}: ".format(actor[1]) if actor[0] == "User" else ""
        if n == 1:
            text = "{}A file ('{}') appears to have been copied into {}".format(
                who, b["names"][0] if b["names"] else "a file", folder)
        else:
            text = "{}{} files appear to have been copied into {}".format(
                who, n, folder)
        events.append(BehaviorEvent(
            rule_id=rule["id"], behavior_class=rule["behavior_class"],
            activity=rule["activity"], ts_start=b["first_ts"], ts_end=b["first_ts"],
            actor_type=actor[0], actor_name=actor[1], actor_basis=actor[2],
            actor_sid=getattr(actor, "sid", ""),
            description=text, severity=rule["severity"],
            confidence=CONF_INFERENCE, caveat=_COPY_CAVEAT,
            session_context=ctx.session_context(b["first_ts"]),
            aggregate_count=n,
            details=dict({"folder": folder, "sample_files": b["names"]},
                         **({"drive": b["drive"]} if b.get("drive") else {})),
            evidence=[EvidenceRef(db="mft_usn_correlated",
                                  table="mft_usn_correlated",
                                  rowids=b["rowids"][:50], count=n)]))
    return events
