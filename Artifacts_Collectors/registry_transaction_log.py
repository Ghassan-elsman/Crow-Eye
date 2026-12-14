r"""Replay a registry hive's transaction logs, so a dirty hive is not read as final.

A hive that Windows had open is almost never the whole story. Its base block
carries two sequence numbers, at 0x04 and 0x08; when they differ, Windows was
mid-transaction and the outstanding changes are in the `.LOG1` / `.LOG2` files
beside it. Neither library Crow-Eye has will apply them - `python-registry`
ignores the condition, and `dissect.regf` detects it and logs "recovery needed"
and stops - so an offline parse silently reported a stale registry.

On this machine every dirty hive looked, at first, unrecoverable:

    hive          seq1 / seq2            LOG1 first entry   apparent gap
    SYSTEM        1888230 / 1888229      1889322            1092
    SOFTWARE      5102671 / 5102670      5104537            1866
    NTUSER.DAT     365687 /  365686       366244             557

That reads as a thousand lost transactions, and applying the entries anyway
would write pages onto a hive state they were never computed against. The
opposite reading - that the base block simply lags while the body is current -
demands the opposite behaviour. The bytes cannot settle it, so it was settled
against msuhanov's `yarp`, the reference implementation the published format
documentation comes from: yarp recovers all of these hives without complaint.

**The gap is not a gap.** Log entries are contiguous from the *log file's own*
base-block sequence number, not from the hive's, and a log is eligible whenever
its sequence is at or ahead of the hive's secondary - only a log *older* than
the hive is refused. That is the rule implemented below, and it is written down
here so nobody has to re-derive it from a hex editor.

Checked, not assumed. Against yarp on all seven hives of this machine, acquired
from one VSS snapshot: the five dirty ones recover BYTE-IDENTICALLY (SYSTEM 87
entries, SOFTWARE 250, NTUSER.DAT 69, UsrClass.dat 36, DEFAULT 17), and both
implementations decline the two clean ones. Seven agreements, no disagreements,
with the source hives' SHA-256 unchanged either side of the run. The Marvin32
below reproduces the hashes stored in real log entries exactly, which is what
says the entry offsets are right as well as the algorithm.

Nothing here modifies evidence. Recovery reads the originals read-only and
writes a recovered copy elsewhere; the caller owns that copy's lifetime.
"""

import atexit
import hashlib
import logging
import os
import re
import shutil
import struct
import tempfile

logger = logging.getLogger(__name__)

# A primary hive's base block occupies the first 4096 bytes; hive bins follow.
# In a log file the base block is only 512 bytes and log entries follow it.
PRIMARY_BASE_BLOCK_LEN = 4096
LOG_BASE_BLOCK_LEN = 512

HIVE_SIGNATURE = b"regf"
LOG_ENTRY_SIGNATURE = b"HvLE"
OLD_LOG_SIGNATURE = b"DIRT"

# Offsets inside a base block.
_OFF_SEQ1 = 0x04
_OFF_SEQ2 = 0x08
_OFF_HBINS_SIZE = 0x28
_OFF_CHECKSUM = 508
# The tail of the hive's own path (UTF-16LE, last 31 characters), and the
# resource-manager GUID Windows gives a hive when it creates it. A log's base
# block is a copy of its hive's, so both fields say which hive a log belongs to.
_OFF_FILE_NAME = 0x30
_FILE_NAME_LEN = 64
_OFF_RM_ID = 0x70
_GUID_LEN = 16

# A log entry header, and the size of one dirty-page reference.
_LOG_ENTRY_HEADER_LEN = 40
_DIRTY_PAGE_REF_LEN = 8

# Seed Windows uses for the Marvin32 checksums in a log entry.
_MARVIN_SEED = 0x82EF4D887A4E55C5

_U32 = 0xFFFFFFFF


class RecoveryResult(object):
    """What happened to one hive, in a form a database row can be built from.

    Every field is filled whether recovery ran or not. A parse that could not
    recover still has to be able to say why, because "these rows may not be the
    final registry" is the analyst's call to make, not the parser's to hide.
    """

    def __init__(self, hive_path):
        self.hive_path = hive_path
        self.hive_name = os.path.basename(hive_path)
        self.sequence_1 = None
        self.sequence_2 = None
        self.was_dirty = None
        self.logs_found = []
        self.log_format = ""          # "new" (HvLE), "old" (DIRT), or ""
        self.recovered = False
        self.recovered_path = ""
        self.pages_applied = 0
        self.entries_applied = 0
        self.highest_sequence = None
        self.reason = ""
        # Logs found beside (or, in an old flat case, near) the hive that
        # belong to a different hive, as (path, why) pairs. Never replayed.
        self.foreign_logs = []
        # True when the hive sits in a folder of renamed hives from an old
        # flat collection, where logs had to be matched by content.
        self.flat_layout = False
        # The evidence hash, so "the original was never written to" is a fact
        # the case carries rather than something only a test knows.
        self.source_sha256 = ""

    def __repr__(self):
        return ("<RecoveryResult %s dirty=%s recovered=%s pages=%d reason=%r>"
                % (self.hive_name, self.was_dirty, self.recovered,
                   self.pages_applied, self.reason))


def _rotl32(value, count):
    value &= _U32
    return ((value << count) | (value >> (32 - count))) & _U32


def _marvin32_mix(lo, hi):
    hi ^= lo
    lo = _rotl32(lo, 20)
    lo = (lo + hi) & _U32
    hi = _rotl32(hi, 9)
    hi ^= lo
    lo = _rotl32(lo, 27)
    lo = (lo + hi) & _U32
    hi = _rotl32(hi, 19)
    return lo, hi


def marvin32(data, seed=_MARVIN_SEED):
    """Marvin32 hash, the integrity check Windows puts in every log entry.

    A log entry carries two of these: one over its header, one over its body.
    They are what distinguishes a real entry from whatever bytes happen to sit
    after the last one - the log file is not truncated, so the tail is always
    the previous generation's data, and a parser that trusts the signature
    alone will happily apply garbage.
    """
    lo = seed & _U32
    hi = (seed >> 32) & _U32

    length = len(data)
    pos = 0
    while length >= 4:
        lo = (lo + struct.unpack_from("<I", data, pos)[0]) & _U32
        lo, hi = _marvin32_mix(lo, hi)
        pos += 4
        length -= 4

    # The tail is padded with a 0x80 byte, then hashed like any other word.
    tail = 0x80
    if length == 3:
        tail = (0x80 << 24) | (data[pos + 2] << 16) | (data[pos + 1] << 8) | data[pos]
    elif length == 2:
        tail = (0x80 << 16) | (data[pos + 1] << 8) | data[pos]
    elif length == 1:
        tail = (0x80 << 8) | data[pos]

    lo = (lo + tail) & _U32
    lo, hi = _marvin32_mix(lo, hi)
    lo, hi = _marvin32_mix(lo, hi)
    return ((hi << 32) | lo) & 0xFFFFFFFFFFFFFFFF


def base_block_checksum(block):
    """XOR-32 over the first 508 bytes, the checksum a base block stores at 508.

    0 and 0xFFFFFFFF are both reserved, so Windows nudges them by one. Getting
    that wrong produces a hive every tool rejects.
    """
    checksum = 0
    for offset in range(0, 508, 4):
        checksum ^= struct.unpack_from("<I", block, offset)[0]
    if checksum == 0:
        return 1
    if checksum == _U32:
        return 0xFFFFFFFE
    return checksum


def _sha256_of(path):
    """SHA-256 of a file, read in chunks so a large hive is not held twice.

    Taken before anything else happens to the path, which is the only moment
    it is known to be the untouched original.
    """
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        logger.debug("Cannot hash %s: %s", path, exc)
        return ""
    return digest.hexdigest()


def read_base_block(path):
    """The interesting fields of a hive or log base block, or None.

    Returns a dict rather than a tuple: callers want different fields and a
    positional read of eight values is where transcription errors live.
    """
    try:
        with open(path, "rb") as handle:
            block = handle.read(LOG_BASE_BLOCK_LEN)
    except OSError as exc:
        logger.debug("Cannot read base block of %s: %s", path, exc)
        return None

    if len(block) < LOG_BASE_BLOCK_LEN or block[:4] != HIVE_SIGNATURE:
        return None

    seq1, seq2 = struct.unpack_from("<II", block, _OFF_SEQ1)
    stored = struct.unpack_from("<I", block, _OFF_CHECKSUM)[0]
    file_name = block[_OFF_FILE_NAME:_OFF_FILE_NAME + _FILE_NAME_LEN]
    file_name = file_name.decode("utf-16-le", "replace").split("\x00", 1)[0]
    rm_id = block[_OFF_RM_ID:_OFF_RM_ID + _GUID_LEN]
    return {
        "file_name": file_name,
        "rm_id": rm_id if rm_id.strip(b"\x00") else b"",
        "sequence_1": seq1,
        "sequence_2": seq2,
        "hbins_size": struct.unpack_from("<I", block, _OFF_HBINS_SIZE)[0],
        "checksum_stored": stored,
        "checksum_ok": stored == base_block_checksum(block),
        "is_dirty": seq1 != seq2,
    }


def log_format_of(log_path):
    """"new" for an HvLE log, "old" for a DIRT one, "" for neither.

    The old format is reported rather than parsed. Windows 7 and earlier wrote
    it, and mis-reading it as the new format would apply the wrong bytes to the
    wrong offsets - a silent corruption, which is the failure mode worth
    spending a branch on.
    """
    try:
        with open(log_path, "rb") as handle:
            head = handle.read(PRIMARY_BASE_BLOCK_LEN)
    except OSError:
        return ""
    # A base block is all that is required to classify. Demanding the first log
    # entry as well would report a truncated log as unrecognised, which reads as
    # "no log here" rather than as the damaged log it is.
    if len(head) < LOG_BASE_BLOCK_LEN or head[:4] != HIVE_SIGNATURE:
        return ""
    if head[LOG_BASE_BLOCK_LEN:LOG_BASE_BLOCK_LEN + 4] == LOG_ENTRY_SIGNATURE:
        return "new"
    if OLD_LOG_SIGNATURE in head[:LOG_BASE_BLOCK_LEN]:
        return "old"
    return ""


def _parse_log_entry(buffer, position, expected_sequence):
    """One validated log entry, or None if this is not one.

    `expected_sequence` is what makes the chain a chain. Entries run
    consecutively from the log file's own base-block sequence number, and an
    entry out of that order means the chain has ended and the rest of the file
    is the previous generation - not an error, just the end.
    """
    if position + _LOG_ENTRY_HEADER_LEN > len(buffer):
        return None

    (signature, size, flags, sequence, hbins_size,
     dirty_count) = struct.unpack_from("<4sIIIII", buffer, position)

    if signature != LOG_ENTRY_SIGNATURE:
        return None
    # A log entry is always a whole number of 512-byte sectors.
    if size < LOG_BASE_BLOCK_LEN or size % LOG_BASE_BLOCK_LEN:
        return None
    if position + size > len(buffer):
        return None
    if sequence != expected_sequence:
        return None
    if dirty_count == 0:
        return None

    refs_end = _LOG_ENTRY_HEADER_LEN + dirty_count * _DIRTY_PAGE_REF_LEN
    if refs_end > size:
        return None

    entry = buffer[position:position + size]
    hash1, hash2 = struct.unpack_from("<QQ", entry, 24)
    if marvin32(entry[_LOG_ENTRY_HEADER_LEN:]) != hash1:
        return None
    if marvin32(entry[:32]) != hash2:
        return None

    pages = []
    cursor = refs_end
    for index in range(dirty_count):
        page_offset, page_size = struct.unpack_from(
            "<II", entry, _LOG_ENTRY_HEADER_LEN + index * _DIRTY_PAGE_REF_LEN)
        if cursor + page_size > size:
            return None
        pages.append((PRIMARY_BASE_BLOCK_LEN + page_offset,
                      entry[cursor:cursor + page_size]))
        cursor += page_size

    return {
        "sequence": sequence,
        "size": size,
        "flags": flags,
        "hbins_size": hbins_size,
        "pages": pages,
    }


def read_log_entries(log_path):
    """Every valid, in-order log entry in a new-format log file.

    The chain starts at the log's own base-block sequence number. That is the
    detail the whole design turned on: measured against the HIVE's sequence
    these entries look a thousand transactions adrift and unusable, and they
    are neither.
    """
    base = read_base_block(log_path)
    if base is None:
        return []
    try:
        with open(log_path, "rb") as handle:
            buffer = handle.read()
    except OSError as exc:
        logger.debug("Cannot read log %s: %s", log_path, exc)
        return []

    entries = []
    position = LOG_BASE_BLOCK_LEN
    expected = base["sequence_1"]
    while position < len(buffer):
        entry = _parse_log_entry(buffer, position, expected)
        if entry is None:
            break
        entries.append(entry)
        position += entry["size"]
        expected = (expected + 1) & _U32
    return entries


def log_ownership(hive_base, log_base, strict=False):
    r"""None when the log belongs to the hive, else the reason it does not.

    A log's base block is a copy of its hive's, so the two carry the same tail
    of the hive's own path (``\??\C:\Users\Hunter\ntuser.dat``) and the
    same resource-manager GUID. Every user has an ``NTUSER.DAT``, and a log
    applied to another user's hive writes that user's pages over this one's -
    a plausible, wrong registry, with no error anywhere.

    The path does not separate two users' ``UsrClass.dat`` (its tail is
    ``\Microsoft\Windows\UsrClass.dat`` for everyone), and profiles created
    from the same template share a GUID - so each field rejects what the other
    cannot. ``strict`` (for a log that is NOT beside the hive under its exact
    name) additionally requires both fields to be present and equal.
    """
    h_name = (hive_base.get("file_name") or "").lower()
    l_name = (log_base.get("file_name") or "").lower()
    h_rm = hive_base.get("rm_id") or b""
    l_rm = log_base.get("rm_id") or b""
    if h_name and l_name and h_name != l_name:
        return "log was written for %s" % log_base.get("file_name")
    if h_rm and l_rm and h_rm != l_rm:
        return "log belongs to a different hive (resource manager id differs)"
    if strict and not (h_name and l_name and h_rm and l_rm):
        return "log cannot be matched to this hive"
    return None


# ``NTUSER_1.DAT`` / ``NTUSER.DAT_1.LOG1``: the renames of an old flat collection.
_RENAMED_HIVE = re.compile(r"^(?P<stem>.+?)_\d+(?P<ext>\.[^.]*)?$", re.I)
_RENAMED_LOG = re.compile(r"^(?P<hive>.+?)(?:_\d+)?\.log[12]$", re.I)


def _hive_family(name):
    """``ntuser.dat`` for NTUSER.DAT, NTUSER_1.DAT and NTUSER.DAT_1.LOG1."""
    low = name.lower()
    m = _RENAMED_LOG.match(low)
    if m:
        low = m.group("hive")
    m = _RENAMED_HIVE.match(low)
    if m:
        low = m.group("stem") + (m.group("ext") or "")
    return low


def flat_sibling_logs(hive_path):
    """Logs near a hive collected by an old flat collector, or [].

    Old cases hold every user's hive in one folder, renamed ``NTUSER_1.DAT``
    while the logs were renamed ``NTUSER.DAT_1.LOG1`` - so no hive's logs
    carry its name. Every log of the same family in the folder is returned,
    and recover_hive keeps only the ones whose content says they belong
    (``log_ownership(strict=True)``). Empty when the folder shows no renames:
    a per-user folder has its logs under their exact names.
    """
    directory = os.path.dirname(hive_path) or "."
    family = _hive_family(os.path.basename(hive_path))
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    renamed = any(_RENAMED_HIVE.match(n) and _hive_family(n) == family
                  and not n.lower().endswith((".log1", ".log2")) for n in names)
    if not renamed and not _RENAMED_HIVE.match(os.path.basename(hive_path)):
        return []
    return sorted(os.path.join(directory, n) for n in names
                  if n.lower().endswith((".log1", ".log2")) and _hive_family(n) == family)


def find_logs_for(hive_path):
    """The .LOG1 / .LOG2 sitting beside a hive, whatever their case.

    Collected evidence keeps whatever case the source filesystem had, and a
    case-sensitive guess here would find nothing on a mounted image while
    working fine on Windows.
    """
    directory = os.path.dirname(hive_path) or "."
    stem = os.path.basename(hive_path)
    wanted = {(stem + ext).lower(): None for ext in (".LOG1", ".LOG2")}
    try:
        for name in os.listdir(directory):
            if name.lower() in wanted:
                wanted[name.lower()] = os.path.join(directory, name)
    except OSError as exc:
        logger.debug("Cannot list %s: %s", directory, exc)
        return []
    return [path for _, path in sorted(wanted.items()) if path]


def recover_hive(hive_path, output_path, log_paths=None):
    """Apply a hive's transaction logs into a recovered copy at `output_path`.

    The original is opened read-only and never written to; `output_path` gets
    the recovered hive, and only when recovery actually happened. A clean hive,
    a missing log, an old-format log and a log older than the hive all return a
    result with `recovered` False and a `reason` - the caller parses the
    original in every one of those cases rather than losing the evidence.
    """
    result = RecoveryResult(hive_path)

    base = read_base_block(hive_path)
    if base is None:
        result.reason = "not a registry hive"
        return result

    result.sequence_1 = base["sequence_1"]
    result.sequence_2 = base["sequence_2"]
    result.was_dirty = base["is_dirty"]
    result.source_sha256 = _sha256_of(hive_path)

    if not base["is_dirty"]:
        result.reason = "hive was closed cleanly; nothing to replay"
        return result

    # Which logs this hive may use. Beside it under its exact name is the
    # normal case and is trusted unless its content says otherwise; anything
    # gathered from a flat folder must PROVE it belongs.
    explicit = log_paths is not None
    beside = list(log_paths) if explicit else find_logs_for(hive_path)
    siblings = [] if explicit else [p for p in flat_sibling_logs(hive_path) if p not in beside]
    result.flat_layout = bool(siblings) or (not explicit and bool(
        _RENAMED_HIVE.match(os.path.basename(hive_path))))
    log_paths = []
    for path, strict in [(p, False) for p in beside] + [(p, True) for p in siblings]:
        log_base = read_base_block(path)
        why = log_ownership(base, log_base, strict=strict) if log_base else None
        if why:
            result.foreign_logs.append((path, why))
            if not strict:
                (logger.info if result.flat_layout else logger.warning)(
                    "Not replaying %s into %s: %s", path, hive_path, why)
            continue
        log_paths.append(path)
    result.logs_found = list(log_paths)
    if not log_paths:
        if result.foreign_logs and not siblings:
            result.reason = ("hive is dirty, and the transaction log beside it belongs to "
                             "another hive")
        else:
            result.reason = "hive is dirty but no transaction log was collected"
        return result

    # Gather the candidate logs, rejecting the ones that cannot apply.
    candidates = []
    for path in log_paths:
        fmt = log_format_of(path)
        if fmt == "old":
            result.log_format = result.log_format or "old"
            result.reason = ("transaction log is the pre-Windows 8 DIRT format, "
                             "which is not replayed")
            continue
        if fmt != "new":
            continue
        result.log_format = "new"
        log_base = read_base_block(path)
        if log_base is None:
            continue
        # Only a log OLDER than the hive is unusable. A log far AHEAD of the
        # hive's base block is the normal state of a running system.
        if log_base["sequence_1"] < base["sequence_2"]:
            continue
        entries = read_log_entries(path)
        if entries:
            candidates.append((log_base["sequence_1"], path, entries))

    if not candidates:
        if not result.reason:
            result.reason = "no transaction log applies to this hive"
        return result

    # Oldest first, and the second log must carry on from where the first
    # stopped. Windows alternates between the two, so a pair that does not join
    # up means one of them belongs to an older generation.
    candidates.sort(key=lambda item: item[0])
    applied = []
    last_sequence = None
    for start_sequence, path, entries in candidates[:2]:
        if last_sequence is not None and start_sequence <= last_sequence:
            continue
        applied.append((path, entries))
        last_sequence = entries[-1]["sequence"]

    if not applied:
        result.reason = "no transaction log applies to this hive"
        return result

    try:
        with open(hive_path, "rb") as source:
            image = bytearray(source.read())
    except OSError as exc:
        result.reason = "cannot read hive: %s" % exc
        return result

    pages = 0
    entry_count = 0
    hbins_size = base["hbins_size"]
    for _path, entries in applied:
        for entry in entries:
            entry_count += 1
            hbins_size = entry["hbins_size"]
            for offset, data in entry["pages"]:
                end = offset + len(data)
                if end > len(image):
                    # The log grew the hive; extend rather than silently
                    # dropping the tail of a page.
                    image.extend(b"\x00" * (end - len(image)))
                image[offset:end] = data
                pages += 1

    # The recovered hive is clean, as of the last sequence applied, and its
    # base block has to say so or every reader will still call it dirty.
    struct.pack_into("<II", image, _OFF_SEQ1, last_sequence, last_sequence)
    struct.pack_into("<I", image, _OFF_HBINS_SIZE, hbins_size)
    struct.pack_into("<I", image, _OFF_CHECKSUM,
                     base_block_checksum(bytes(image[:LOG_BASE_BLOCK_LEN])))

    try:
        with open(output_path, "wb") as destination:
            destination.write(image)
    except OSError as exc:
        result.reason = "cannot write recovered hive: %s" % exc
        return result

    result.recovered = True
    result.recovered_path = output_path
    result.pages_applied = pages
    result.entries_applied = entry_count
    result.highest_sequence = last_sequence
    result.reason = "replayed %d entries from %d log file(s)" % (
        entry_count, len(applied))
    return result


# ---------------------------------------------------------------------------
# One replay per hive, shared by every parser that reads one.
#
# offline_RegClaw was the only reader that replayed. AmCache, ShimCache, SRUM,
# security_hive and user_identity each opened the raw file, which meant five
# parsers reading a hive state Windows had not finished writing. The recovery
# was already here; nothing made it reachable in one line.
# ---------------------------------------------------------------------------

_replay_cache = {}
_replay_dir = None
_replay_results = []
_replay_by_source = {}
_source_by_recovered = {}


def _replay_workspace():
    """The directory recovered copies live in, created once and cleaned at exit."""
    global _replay_dir
    if _replay_dir is None:
        _replay_dir = tempfile.mkdtemp(prefix="crow_eye_replay_")
        atexit.register(_remove_tree, _replay_dir)
    return _replay_dir


def _remove_tree(path):
    """The folder of recovered copies removed, after releasing any hive read from
    it: crow_regf maps the file, and Windows will not delete a mapped file."""
    try:
        from Artifacts_Collectors.crow_regf import remove_tree
        remove_tree(path)
    except ImportError:                                   # pragma: no cover
        shutil.rmtree(path, ignore_errors=True)


def hive_for_reading(path):
    """The recovered copy of `path` if its logs applied, otherwise `path`.

    Call this on a hive path before opening it. A clean hive, a hive with no
    logs collected beside it, an old DIRT log and a log older than the hive all
    return the original path - the caller parses what it has rather than losing
    the evidence, and `recovery_results()` says which of those it was.

    Memoised on the source path, so a hive several parsers read is replayed
    once. Never raises: if anything goes wrong the original path comes back,
    because a parser that cannot replay still has to parse.
    """
    if not path:
        return path
    key = os.path.abspath(path)
    if key in _replay_cache:
        return _replay_cache[key]

    result = path
    recovery = None
    try:
        if os.path.exists(path):
            out = os.path.join(_replay_workspace(),
                               "%d_%s" % (len(_replay_results), os.path.basename(path)))
            recovery = recover_hive(path, out)
            _replay_results.append(recovery)
            _replay_by_source[key] = recovery
            if recovery.recovered:
                result = recovery.recovered_path
                _source_by_recovered[os.path.abspath(result)] = path
    except Exception as exc:
        # The replay could not run at all (no temporary folder on a full or
        # read-only disk, a log that cannot be read). The hive is still parsed
        # as collected, and that is recorded like any other outcome - a
        # RecoveryResult saying dirty / not replayed and why - so the case
        # carries it (registry_hive_state) instead of only an error line.
        recovery = _not_replayed(path, "not replayed: the replay could not run (%s: %s)"
                                 % (type(exc).__name__, exc))
        if recovery is not None and key not in _replay_by_source:
            _replay_results.append(recovery)
            _replay_by_source[key] = recovery
        logger.error("Transaction-log replay failed for %s: %s", path, exc)

    if recovery is not None and recovery.was_dirty and not recovery.recovered:
        # Never silent: whatever parses this hive next reads it as collected.
        logger.warning("Registry hive %s is dirty and was NOT replayed (%s); it is "
                       "parsed as collected, which may not be the registry's final "
                       "state: %s", os.path.basename(path), recovery.reason, path)

    _replay_cache[key] = result
    return result


def _not_replayed(path, reason):
    """A RecoveryResult for a hive whose replay could not run: the facts of its
    base block and the logs beside it, recovered False, and why. None when the
    file is not a hive at all."""
    try:
        result = RecoveryResult(path)
        base = read_base_block(path)
        if base is None:
            return None
        result.sequence_1 = base["sequence_1"]
        result.sequence_2 = base["sequence_2"]
        result.was_dirty = base["is_dirty"]
        if not base["is_dirty"]:
            result.reason = "hive was closed cleanly; nothing to replay"
            return result
        try:
            result.logs_found = list(find_logs_for(path))
        except Exception:                  # noqa: BLE001  the facts we have still stand
            result.logs_found = []
        try:
            result.source_sha256 = _sha256_of(path)
        except Exception:                  # noqa: BLE001
            result.source_sha256 = ""
        result.reason = reason
        return result
    except Exception:                      # noqa: BLE001  never raises, as hive_for_reading
        return None


def source_path_for(path):
    """The collected hive a recovered copy was made from, or `path` itself.

    A recovered copy lives in a temp folder named after nothing, so anything
    that reads the owner from the path (``Users\\<name>\\NTUSER.DAT``) has to
    ask for the original first.
    """
    if not path:
        return path
    return _source_by_recovered.get(os.path.abspath(path), path)


def recovery_results():
    """Every RecoveryResult produced through hive_for_reading, in order."""
    return list(_replay_results)


def recovery_result_for(path):
    """The RecoveryResult for a source hive path, or None if it was not tried.

    Looked up by path rather than by taking the last result: hive_for_reading
    is memoised, so a hive a second parser asks for produces no new result and
    "the last one" would belong to a different hive.
    """
    if not path:
        return None
    return _replay_by_source.get(os.path.abspath(path))


def reset_replay_cache():
    """Forget what has been replayed. For tests, and for a second case in one run."""
    global _replay_dir
    _replay_cache.clear()
    _replay_by_source.clear()
    _source_by_recovered.clear()
    del _replay_results[:]
    if _replay_dir:
        _remove_tree(_replay_dir)
        _replay_dir = None


# ---------------------------------------------------------------------------
# Which bytes a transaction actually changed
# ---------------------------------------------------------------------------
# A key records when it was last written. Its values record nothing at all, so
# "this key changed at 14:02" cannot normally be narrowed to which value did it.
#
# The logs can narrow it. Every entry carries the pages it dirtied, and a page
# is the hive's own bytes AFTER the transaction - while the hive on disk still
# holds them from BEFORE it. Diffing the two gives the changed spans, and a vk
# record overlapping one is a value that genuinely changed, with its old data
# on one side and its new data on the other.
#
# The diff is what makes this worth doing rather than a curiosity. A dirty page
# is 4096 bytes and holds dozens of records, so treating the page as the unit
# implicates everything that happens to share it. Measured on one NTUSER.DAT:
# 1,082 dirty pages covering 5,554,176 bytes, of which 75,922 actually differ.
# That is 1.37% - the page-granular reading is 73 times wider than the truth.

def changed_spans(hive_path, log_paths=None, max_entries=None):
    """Byte spans each pending transaction changed, oldest transaction first.

    Yields dicts: sequence, and `spans` as a list of (offset, before, after)
    where offset is absolute in the hive.

    Returns an empty list rather than raising when there is nothing to read:
    a hive with no logs is the normal case for an export, and a parser that
    cannot do this must still parse.
    """
    if not hive_path or not os.path.exists(hive_path):
        return []

    try:
        with open(hive_path, "rb") as handle:
            image = handle.read()
    except Exception as exc:
        logger.debug("changed_spans could not read %s: %s", hive_path, exc)
        return []

    if log_paths is None:
        log_paths = find_logs_for(hive_path)

    entries = []
    for log_path in log_paths or []:
        # A DIRT log is the old format and its offsets mean something else.
        # Refusing it is the point; misreading it would corrupt every span.
        if log_format_of(log_path) != "new":
            continue
        try:
            entries.extend(read_log_entries(log_path))
        except Exception as exc:
            logger.debug("changed_spans skipped %s: %s", log_path, exc)

    entries.sort(key=lambda item: item["sequence"])
    if max_entries:
        entries = entries[-max_entries:]

    out = []
    for entry in entries:
        spans = []
        for offset, after in entry["pages"]:
            if offset + len(after) > len(image):
                # A page past the end of the hive belongs to growth the file
                # has not taken yet. There is no "before" to diff against.
                continue
            before = image[offset:offset + len(after)]
            if before == after:
                continue
            run = None
            for index in range(len(after)):
                if after[index] != before[index]:
                    if run is None:
                        run = index
                elif run is not None:
                    spans.append((offset + run, before[run:index], after[run:index]))
                    run = None
            if run is not None:
                spans.append((offset + run, before[run:], after[run:]))
        if spans:
            # The pages themselves travel with the spans. A value CREATED by a
            # transaction does not exist in the hive yet - its cell is still
            # free there - so it cannot be named from the hive at any price.
            # The only place its name exists is the page that created it.
            out.append({"sequence": entry["sequence"], "spans": spans,
                        "pages": [(offset, data) for offset, data in entry["pages"]
                                  if offset + len(data) <= len(image)]})
    return out


def changed_span_stats(hive_path, log_paths=None):
    """How much of the dirty pages actually differ. The control for the above.

    A diff that quietly matched whole pages would report every record on them
    as changed and look like a much richer result, so the ratio is measured
    rather than assumed.
    """
    spans = changed_spans(hive_path, log_paths)
    changed = sum(len(after) for entry in spans for _, _, after in entry["spans"])

    if log_paths is None:
        log_paths = find_logs_for(hive_path)
    page_bytes = pages = 0
    for log_path in log_paths or []:
        if log_format_of(log_path) != "new":
            continue
        try:
            for entry in read_log_entries(log_path):
                for _, data in entry["pages"]:
                    pages += 1
                    page_bytes += len(data)
        except Exception:
            pass
    return {
        "transactions": len(spans),
        "pages": pages,
        "page_bytes": page_bytes,
        "changed_bytes": changed,
        "narrowing": (float(page_bytes) / changed) if changed else 0.0,
    }
