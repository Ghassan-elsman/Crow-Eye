"""Answers of whole-case questions, kept beside the case until a database
changes. The timeline's opening questions (timeline/case_cache.py) and the
MFT/USN dashboard's (visualizations/mftusn_bridge.py) are kept here.

Why: a dashboard asks the whole case the same questions every time it opens,
for answers that only change when a parse writes a database - the timeline's
bounds and day counts (3.4 s and 2.0 s on a real case), the MFT/USN overview
and strip (10 s and 9 s on 3.9 M correlated rows).

Each answer is stored in a JSON file beside the case (``<case>/<folder>/
<file>``) under its question and arguments, with the size and mtime of every
database in Target_Artifacts (and of its WAL) at the time it was computed. A
stored answer is used only while every one of those still matches; a parse, a
re-parse or an import changes one, and the next opening asks again. A memory
copy saves the file read within one run.

AN EMPTY WAL IS NOT A CHANGE. A database in WAL mode keeps a zero-byte -wal
file whose mtime moves every time a connection opens it, writing nothing:
keyed on that mtime, every stored answer went stale whenever any dashboard
had read the case (prefetch_data.db-wal, 0 bytes, a new time on every read).

NOR IS A SIZE THE WHOLE STORY. Keyed on size alone (0.15.1), a re-parse that
added a row into a page with room left changed nothing the key saw, and the
old answer was served. `db_signature` reads what SQLite itself changes on a
committed write and a read never touches - see there.
"""

import hashlib
import json
import os
import sqlite3
import threading
import time

_MEM = {}
_LOCK = threading.Lock()


def path_for(artifacts_dir, folder, filename):
    base = os.path.abspath(artifacts_dir or ".")
    if os.path.basename(base.rstrip("\\/")).lower() == "target_artifacts":
        base = os.path.dirname(base.rstrip("\\/"))
    return os.path.join(base, folder, filename)


def _uri(path):
    """Read-only and immutable: the signature never takes a lock, never creates
    a -wal or -shm, and never checkpoints - reading the key is not a write."""
    from utils.evidence_db import file_uri    # a network share too (D152-PERF2 F1)
    return file_uri(path) + "?mode=ro&immutable=1"


def _content_counters(path):
    """A digest of every table's largest rowid in the database FILE (the WAL
    is keyed separately), or None when it cannot be read. An insert moves
    it even when the row fits in a page that already exists."""
    try:
        conn = sqlite3.connect(_uri(path), uri=True)
    except sqlite3.Error:
        return None
    try:
        digest = hashlib.blake2b(digest_size=12)
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for name in tables:
            try:
                top = conn.execute('SELECT max(rowid) FROM "%s"'
                                   % name.replace('"', '""')).fetchone()[0]
            except sqlite3.Error:
                top = "-"                  # WITHOUT ROWID, or a virtual table
            digest.update(("%s=%s;" % (name, top)).encode("utf-8", "replace"))
        return digest.hexdigest()
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _read_header(path):
    """The database file's 100-byte header, or None when it is not SQLite."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(100)
    except OSError:
        return None
    if len(head) < 100 or not head.startswith(b"SQLite format 3\0"):
        return None
    return head


def _counters(head):
    """SQLite's file change counter, page count and schema cookie (header
    offsets 24, 28, 40). In rollback mode every committed write moves the
    change counter; a write that adds a page or changes the schema moves the
    others in either mode."""
    return [int.from_bytes(head[o:o + 4], "big") for o in (24, 28, 40)]


def _header(path):
    """_counters of the database at `path`, or None when it is not SQLite."""
    head = _read_header(path)
    return None if head is None else _counters(head)


def _is_wal_mode(head):
    """Header bytes 18 and 19 (file format write / read version) are 2 for a
    database in WAL mode, and stay 2 after its -wal is checkpointed away."""
    return head[18] == 2 and head[19] == 2


def _wal(path):
    """[size, header] of the database's -wal when it holds frames, else [0].
    Every committed write in WAL mode appends frames (the size grows) or,
    after a checkpoint reset, rewrites the WAL header with new salts and a new
    checkpoint sequence - so a write still sitting in the WAL is a change. An
    empty -wal, which every reader creates and touches, is not."""
    wal = path + "-wal"
    try:
        size = os.stat(wal).st_size
    except OSError:
        return [0]
    if size < 32:
        return [0]
    try:
        with open(wal, "rb") as handle:
            return [size, handle.read(32).hex()]
    except OSError:
        return [size]


def db_signature(path):
    """What one SQLite database's content depends on: a committed write
    changes it, whether it grew the file or fitted in its pages, and whether
    it still sits in the -wal or was checkpointed; a read never does.

    [size, header counters, rowid digest, WAL state], and for a database in
    WAL mode the database file's mtime as well. Size alone missed a
    same-size re-parse.

    In rollback mode every commit moves the header's change counter. In WAL
    mode it does not: a commit appends frames to the -wal (the WAL state
    sees them), and a checkpoint copies them into the database file and
    empties or removes the -wal - after which an UPDATE, a DELETE, or a
    DELETE and re-INSERT of the same id leaves the size, the counters and
    every max(rowid) as they were. The checkpoint writes the database file,
    so its mtime moves; a read never writes the file (a read-only open, a
    read-write open, re-setting WAL mode), so it does not. A checkpoint of
    frames a parse left behind moves it once: one fresh answer after the
    parse, never one per read. Only the header, the -wal's header and one
    max(rowid) per table are read, so the key stays cheap on a GB-sized case.

    The limit: the mtime moves only as finely as the file system's timestamp
    tick (its resolution). A write and its checkpoint that land inside the
    same tick as the key's last reading leave the mtime as it was, so that
    write can be missed: on NTFS two checkpointed writes with no gap between
    them were missed 23 times in 100, and never with a gap of 0.5 ms or more.
    FAT and exFAT keep far coarser times (2 s and 10 ms). A real parse does
    not write and checkpoint one database twice inside a tick and then wait
    to be read, so this is accepted.

    A second limit, from keeping a settled digest (_settled_digest): a write
    that leaves the size, the 100-byte header and the WAL state as they were
    and whose file then gets its old mtime back (a copy or a tool that
    restores times, os.utime) is not seen by the state, so for up to
    MAX_TRUST_SECONDS (30 s) the kept digest answers for it; after that the
    digest is read again for real and the write is seen.

    A file that is not SQLite is keyed on its size and mtime.

    The rowid digest is the one costly part (a connection and a query per
    table, and SQLite gives Python its lock back at each step, so beside a
    busy Python thread each step waits its turn). It is read again unless
    _settled_digest can vouch for the one it read before - see there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    head = _read_header(path)
    if head is None:
        return [st.st_size, st.st_mtime_ns]
    wal = _wal(path)
    sig = [st.st_size, _counters(head), _settled_digest(path, st, head, wal), wal]
    if _is_wal_mode(head):
        sig.append(st.st_mtime_ns)
    return sig


# A digest read twice this far apart, with nothing else of the file moved, is
# kept: the file system's time tick (NTFS ~16 ms at worst, exFAT 10 ms, FAT
# 2 s) is shorter.
SETTLE_SECONDS = 3.0
# A settled digest is trusted this long since it was last read for real, then
# read again: a write that hid from the state (an mtime put back) is seen
# within this bound.
MAX_TRUST_SECONDS = 30.0
_DIGESTS = {}
_DIGESTS_LOCK = threading.Lock()


def _settled_digest(path, st, head, wal):
    """_content_counters(path), read again unless it has settled.

    The file's own state - size, mtime, the whole 100-byte header and the WAL
    state - is read on every call. The digest of a file whose state is what
    it was is kept once two full readings at least SETTLE_SECONDS apart (by
    the monotonic clock) found the same digest and the same state: a write
    the state cannot see is one that lands in the same time tick as the
    write before it (the docstring of db_signature), and that tick ended
    before the second reading, so any later write moves the mtime. Until
    then every call reads the digest, as it always did; any change of the
    state starts over. A settled digest is read for real again once
    MAX_TRUST_SECONDS have passed since its last real reading; one that still
    agrees stays settled. No wall clock is compared with a file time."""
    key = os.path.normcase(os.path.abspath(path))
    state = (st.st_size, st.st_mtime_ns, bytes(head), tuple(wal))
    now = time.monotonic()
    with _DIGESTS_LOCK:
        kept = _DIGESTS.get(key)
    if (kept is not None and kept["state"] == state and kept["settled"]
            and now - kept["checked"] < MAX_TRUST_SECONDS):
        return kept["digest"]
    digest = _content_counters(path)
    with _DIGESTS_LOCK:
        kept = _DIGESTS.get(key)
        if (kept is not None and kept["state"] == state and kept["digest"] == digest
                and digest is not None):
            if kept["settled"] or now - kept["first"] >= SETTLE_SECONDS:
                kept["settled"] = True
                kept["checked"] = now
        else:
            _DIGESTS[key] = {"state": state, "digest": digest, "first": now,
                             "checked": now, "settled": False}
    return digest


def signature(artifacts_dir):
    """{file: db_signature} for every database the case holds, and for every
    file of its Imported_Evidence."""
    out = {}
    try:
        names = os.listdir(artifacts_dir)
    except OSError:
        return out
    for name in sorted(names):
        low = name.lower()
        if not (low.endswith(".db") or low.endswith(".sqlite")):
            continue
        sig = db_signature(os.path.join(artifacts_dir, name))
        if sig is not None:
            out[name] = sig
    # Imported evidence widens the bounds too (getImportedData).
    imported = os.path.join(artifacts_dir, "Imported_Evidence")
    if os.path.isdir(imported):
        for root, _dirs, files in os.walk(imported):
            for name in files:
                if name.lower().endswith(("-wal", "-shm", "-journal")):
                    continue
                sig = db_signature(os.path.join(root, name))
                if sig is not None:
                    out[os.path.relpath(os.path.join(root, name),
                                        artifacts_dir).replace("\\", "/")] = sig
    return out


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            body = json.load(handle)
        return body if isinstance(body, dict) else {}
    except (OSError, ValueError):
        return {}


def get(artifacts_dir, key, folder, filename, sig=None):
    """The stored answer for `key`, or None when absent or stale. `sig` is
    the case's signature when the caller has just taken it (for its own put),
    so the case is signed once per question, not twice."""
    path = path_for(artifacts_dir, folder, filename)
    if sig is None:
        sig = signature(artifacts_dir)
    with _LOCK:
        body = _MEM.get(path)
        if body is None:
            body = _MEM[path] = _load(path)
    entry = body.get(key)
    # an entry of another shape (a hand-edited or foreign file) is absent:
    # asked again and stored over, never an error that keeps it (review F4)
    if not isinstance(entry, dict) or entry.get("sig") != sig:
        return None
    return entry.get("answer")


def put(artifacts_dir, key, answer, folder, filename, sig=None):
    """Store `answer` for `key`. `sig` is the signature taken BEFORE the
    answer was computed, so a database written meanwhile makes it stale.
    Entries whose signature no longer matches the case are dropped on the
    way, so the file holds the current answers and not every past one."""
    path = path_for(artifacts_dir, folder, filename)
    now = sig if sig is not None else signature(artifacts_dir)
    with _LOCK:
        body = dict(_MEM.get(path) or _load(path))
        body = {k: v for k, v in body.items()
                if isinstance(v, dict) and v.get("sig") == now}
        body[key] = {"sig": now, "answer": answer}
        _MEM[path] = body
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(body, handle)
            os.replace(tmp, path)
        except OSError:
            pass  # the memory copy still serves this run
