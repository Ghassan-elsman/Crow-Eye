"""
NarrativeMapService — the Eye's persistent, auditable, tamper-evident working memory.

The Eye (a gemma-class LLM) is stateless between turns. The Narrative Map is the
single place where "what we know and what we have concluded" lives for a case, as a
strict hierarchy:

    Verdict   — the top-level conclusion the investigation drives toward (1 per case)
      ^
    Narrative — a theme / claim being established; has a State (see ``STATES``)
      ^
    Evidence  — an artifact-backed fact; lives inside a narrative, or free (floating)

This service owns the on-disk truth and is the single mutation choke point:

  * ``<case>/EYE_Logs/narrative_map.json``         — the MapGraph (UI + prompt read it)
  * ``<case>/EYE_Logs/narrative_map_audit.jsonl``  — hash-chained audit (chain of custody)

Every change — by the Eye OR the investigator — flows through :meth:`commit`, which
validates the Ghassan Elsman Protocol (GEP) rules, stamps authorship, applies the
mutation, persists the graph, and seals a hash-chained audit record (same
non-repudiation property as :class:`~eye.services.evidence_seal.EvidenceSeal`).

Because both prompt tiers read ``narrative_map.json`` fresh each turn, ANY edit or
note an investigator makes in the map UI is automatically in the Eye's next prompt:

  * Tier A — :meth:`overview_block`  → compact ``## Case Memory`` (one line/narrative)
  * Tier B — :meth:`relevant_slice` → per sub-question expansion incl. investigator
    notes verbatim, so human guidance actually steers the model.

GEP rules enforced here (mirroring ``correlation_engine/config/eye_authorship.py``):
  * R9  Reason-Required (hard)  — ``reason`` must be non-empty.
  * R10 Evidence-Link  (soft)   — a narrative needs >=1 evidence ref; the ONLY
        sanctioned exemption is an investigator-authored ``absolute`` (or ``needs``)
        narrative. Otherwise it is logged ``partially_satisfied``.
  * R11 Eye-Stamped             — every Eye write carries an eye authorship stamp.

An Eye-authored narrative must never assert the unsupported: it may not be ``proven``
with zero evidence and no proven sub-narrative. Whatever change removes its last
support (DETACH, DELETE, an ATTACH that moves the card away, a child that stops being
proven), the same commit records it as ``negative`` (absence is the finding).
Only the investigator may create or set ``needs``/``absolute``.

A commit is atomic with its seal: the change is applied to a copy of the graph, the
audit row is appended, and only then does the copy become the map. Each row carries
the digest of the map it produced (``map_sha256``, inside the chained metadata), so a
``narrative_map.json`` that no commit produced is reported by :meth:`load_graph_json`
under ``integrity``. A corrupt map file is kept byte-for-byte beside it, never
silently replaced.
"""

from __future__ import annotations

import copy
import json
import hashlib
import logging
import os
import stat as stat_mod
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# State vocabulary (kept in sync with the React STATE_META map).
STATES = ("proven", "open", "negative", "needs", "absolute")

# Verdict lifecycle (Phase 1): the existing color = "open" (still under
# investigation), plus the two conclusions the investigator/Eye can set.
VERDICT_STATES = ("open", "proven", "unproven")

# States a narrative may legitimately hold with zero evidence — and only when
# investigator-authored (a human hypothesis or a stipulated absolute fact).
ZERO_EVIDENCE_STATES = ("needs", "absolute")

# Actions that set a narrative's state. Who set it is kept as ``stateBy``: the Eye
# never changes a state the investigator set (R4).
STATE_ACTIONS = ("STATE_CHANGE", "MARK_NEGATIVE", "MAKE_ABSOLUTE", "MAKE_BASE")

# Audited event types (must match the React union).
ACTIONS = (
    "CREATE", "EDIT", "STATE_CHANGE", "ATTACH", "DETACH", "MAKE_ABSOLUTE",
    "MAKE_BASE", "MARK_NEGATIVE", "NOTE", "LINK", "UNLINK", "DELETE", "MOVE",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()


_STOP = set(
    "the a an and or of to in on for with without is are was were be been being this "
    "that these those it its by as at from into via not no yes does do did using used "
    "use during over under across each any all their them they we you your our".split()
)


def _tokenize(text: str) -> set:
    import re
    return {
        w for w in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}", (text or "").lower())
        if w not in _STOP
    }


def _one_line(text: Any) -> str:
    """Collapse whitespace (newlines included) so map text placed on a prompt line can
    never start a line of its own (a Markdown heading, a fence)."""
    return " ".join(str(text or "").split())


def _clip(text: str, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:max(0, n - 1)] + "…"


def _fence_for(text: str) -> str:
    """A backtick fence longer than any backtick/tilde run inside ``text``, so the
    text cannot close it early."""
    import re
    longest = max((len(m) for m in re.findall(r"`+|~+", text or "")), default=0)
    return "`" * max(3, longest + 1)


# How long a focus request from another window waits for the map window to load.
_FOCUS_TTL_S = 120.0
# Audit rows kept in memory for the map's Audit tab (no file re-read per commit).
_AUDIT_CACHE_ROWS = 1000
# How long a change waits for the case lock another instance holds before it is
# refused in words (never a hang).
_LOCK_WAIT_S = 15.0
# How long publishing the map waits for a reader (another instance's load, an AV
# scanner, a sync tool) holding narrative_map.json open.
_REPLACE_WAIT_S = 2.0
# A lock file that cannot be opened for any reason but another program sharing it
# (read-only, or EYE_Logs not writable) is retried this long: past a short sync or a
# brief read-only flip, short enough that the window never freezes (M-A).
_LOCK_DENIED_WAIT_S = 1.5


class _LockOpenError(OSError):
    """The lock file could not be opened. ``kind`` says why: "in_use" (a sharing
    violation: another program has it open), "denied" (it cannot be written: an
    ACL, a read-only file, a folder in its place) or "unavailable" (the folder
    cannot be reached right now: an offline cloud provider, a network share)."""

    def __init__(self, msg: str, in_use: bool, kind: str = ""):
        super().__init__(13, msg)
        self.in_use = in_use
        self.kind = kind or ("in_use" if in_use else "denied")


_K32 = None


def _open_lock_file(path: Path):
    """Open (creating it if needed) the lock file for reading and writing. On
    Windows through CreateFileW, so the real error decides: 32/33 (sharing, lock
    violation) is "in use", anything else (5 access denied: a read-only file, an
    ACL that denies writing, a folder in its place) cannot be opened."""
    if os.name != "nt":
        try:
            return open(path, "r+b")
        except FileNotFoundError:
            with open(path, "ab"):
                pass
            return open(path, "r+b")
        except PermissionError as e:
            raise _LockOpenError(str(e), in_use=False, kind="denied")
        except OSError as e:
            raise _LockOpenError(str(e), in_use=False, kind="unavailable")
    global _K32
    import ctypes
    import msvcrt
    from ctypes import wintypes
    if _K32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        _K32 = k
    # GENERIC_READ|GENERIC_WRITE, share read+write, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL
    h = _K32.CreateFileW(str(path), 0xC0000000, 0x3, None, 4, 0x80, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        err = ctypes.get_last_error()
        if err in (32, 33):
            raise _LockOpenError(f"Windows error {err}: in use by another program", in_use=True)
        if err in (5, 19):     # access denied, write-protected
            raise _LockOpenError("access is denied", in_use=False, kind="denied")
        # Anything else (362: the cloud provider is not running; 1231/53: the
        # network path cannot be reached; 21: the device is not ready) means the
        # case folder cannot be reached right now.
        raise _LockOpenError(f"Windows error {err}", in_use=False, kind="unavailable")
    fd = msvcrt.open_osfhandle(h, os.O_RDWR | os.O_BINARY)
    return os.fdopen(fd, "r+b")


def _os_lock(fh) -> None:
    """Lock the first byte of an open file without waiting (raises if held)."""
    fh.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _os_unlock(fh) -> None:
    fh.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _pid_alive(pid: int) -> bool:
    try:
        if pid == os.getpid():
            return True
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok) and code.value == 259                           # STILL_ACTIVE
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


class NarrativeMapService:
    """Loads/saves the Narrative Map, validates GEP, seals a hash-chained audit,
    and emits the Eye's two-tier context blocks. Best-effort throughout: a map
    failure must never break the investigation pipeline."""

    def __init__(
        self,
        case_directory: Optional[Union[str, Path]],
        eye_version: str = "",
        model_name: str = "eye",
    ):
        self.logger = logging.getLogger(__name__)
        self.case_directory = Path(case_directory) if case_directory else None
        self.eye_version = eye_version
        self.model_name = model_name or "eye"
        # The instance lock guards the in-memory map and chain; it is held only for
        # the read or the change itself, never across a wait for the case lock, so
        # a reader (a window slot) never waits behind a commit that waits (round 12).
        self._lock = threading.RLock()
        # One change at a time in this instance: a writer takes this, then the case
        # lock, and only then the instance lock.
        self._write_lock = threading.Lock()
        # Per thread: why the last attempt to take the case lock failed.
        self._tl = threading.local()

        self._map_path: Optional[Path] = None
        self._audit_path: Optional[Path] = None
        self._seq = 0
        self._prev_hash = ""
        self._graph: Optional[Dict[str, Any]] = None
        self._uid = 0  # monotonic counter so rapid id generation never collides

        # Integrity of what was loaded (B9/B10): human-readable issues, reported by
        # load_graph_json() as {"ok", "issues"}.
        self._issues: List[str] = []
        # The audit log is read once (here) and then kept in memory, so a commit
        # never re-reads the whole file (U11).
        self._audit_rows: deque = deque(maxlen=_AUDIT_CACHE_ROWS)
        self._audit_total = 0
        self._chain_ok = True
        self._last_map_sha: Optional[str] = None
        # Digest of every map an audit row produced -> that row's seq, so a map file
        # left behind by a failed save (an older sealed map) is told apart from one
        # changed outside the Narrative Map (L1).
        self._map_shas: Dict[str, int] = {}
        # Set when an audit-log I/O failure left the log in a state a commit must not
        # build on (rule 2): commits are refused, and integrity says why, until the
        # map is reloaded.
        self._blocked: Optional[str] = None
        # The log's size as this instance last left it: a different size before an
        # append means another writer (a second instance on the case) (L2).
        self._log_size: Optional[int] = 0
        self._log_mtime: Optional[int] = None
        # Whether the audit log ends with a newline: an append always starts on a
        # fresh line (a last row written without its newline is still complete).
        self._log_ends_nl = True
        # Called after every sealed commit with (change, audit); outside the lock.
        self._listeners: List[Any] = []
        # A card another window asked to focus, kept until the map window loads (U12).
        self._focus: Optional[Tuple[str, float]] = None

        # The case lock (one writer per case at a time, across processes): the open
        # lock file while held, and this instance's token in its owner record.
        self._case_lock_fh = None
        self._case_lock_owner: Optional[int] = None
        self._token = uuid.uuid4().hex[:12]
        # A sealed map whose publish (the os.replace) was held off by a reader: it is
        # this instance's pending copy, published before its next change (M1).
        self._unpublished = False
        # Sealed changes still waiting to be published (L-c), and why (L-b).
        self._waiting = 0
        self._held_why = ""
        # (size, mtime) of narrative_map.json as this instance last read or wrote it:
        # a commit re-checks the file when it has changed since (a).
        self._map_stat: Optional[Tuple[int, int]] = None
        # Whether the map in memory was checked against the chain under the case
        # lock. A read made without the lock only reads; a change re-reads under
        # the lock first (item 1).
        self._map_verified = True
        # Why the last read could not take the case lock ("in_use", "denied",
        # "unavailable"): the not-yet-verified words name the real cause.
        self._unverified_kind = ""

        if self.case_directory:
            logs = self.case_directory / "EYE_Logs"
            self._map_path = logs / "narrative_map.json"
            self._audit_path = logs / "narrative_map_audit.jsonl"
            self._lock_path = logs / "narrative_map.lock"
            # Startup reads, and repairs, under the case lock: a repair never cuts a
            # row another instance is writing.
            held, note = self._case_lock_acquire(timeout=_LOCK_WAIT_S, doing="opening the case", quick=True)
            try:
                self._recover_chain(locked=held)
            finally:
                if held:
                    self._case_lock_release()

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #
    def _logs_dir(self) -> Optional[Path]:
        return self._map_path.parent if self._map_path else None

    def _keep_aside(self, data: bytes, stem: str, suffix: str) -> Optional[Path]:
        """Write ``data`` to a new, never-overwritten file under EYE_Logs and return
        its path (a corrupt map, a torn audit line). Best-effort: None if it cannot be
        written."""
        logs = self._logs_dir()
        if logs is None:
            return None
        try:
            try:
                logs.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            # One copy of the same bytes, however often they are found (L-a).
            for old in logs.glob(f"{stem}.*{suffix}"):
                try:
                    if old.is_file() and old.stat().st_size == len(data) and self._read_bytes(old) == data:
                        return old
                except Exception:
                    continue
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            for i in range(1000):
                p = logs / (f"{stem}.{ts}{suffix}" if i == 0 else f"{stem}.{ts}-{i}{suffix}")
                try:
                    with open(p, "xb") as f:
                        f.write(data)
                    return p
                except FileExistsError:
                    continue
        except Exception as e:
            self.logger.error(f"Could not keep a copy of {stem}: {e}")
        return None

    def _block(self, why: str) -> None:
        """The chain's one other state: BLOCKED, with the reason. Commits are refused
        (and integrity says why) until a reload finds the log and the map agree."""
        self._blocked = why
        if why not in self._issues:
            self._issues.append(why)

    def _read_bytes(self, path: Path) -> Optional[bytes]:
        """The file's bytes, or None when it does not exist. A read that fails is
        tried again; if it keeps failing the error is raised (a file that cannot be
        read is never taken for a missing or corrupt one)."""
        last: Optional[Exception] = None
        for attempt in range(3):
            try:
                with open(path, "rb") as f:
                    return f.read()
            except FileNotFoundError:
                return None
            except OSError as e:
                last = e
                self.logger.warning(f"{path.name} could not be read (attempt {attempt + 1}): {e}")
                time.sleep(0.02)
        raise last  # type: ignore[misc]

    def _write_replace(self, data: bytes, target: Path) -> None:
        """Write ``data`` to a temporary file beside ``target`` and move it over
        ``target``. Raises on any failure (``target`` is then as it was)."""
        tmp = target.with_name(target.name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
        os.replace(tmp, target)

    def _cut_log_back(self, size: int, raw: Optional[bytes] = None, rewrite_first: bool = False) -> bool:
        """Make the audit log its first ``size`` bytes again (a failed append, a torn
        line): in place, or by writing those bytes to a temporary file and replacing
        the log with it (tried first for a repair at startup, where the whole log was
        just read). Returns False when neither works."""
        if not self._audit_path:
            return True

        def in_place():
            os.truncate(self._audit_path, size)

        def rewrite():
            data = raw if raw is not None else self._read_bytes(self._audit_path)
            if data is None:
                raise FileNotFoundError(str(self._audit_path))
            self._write_replace(data[:size], self._audit_path)

        for how in ((rewrite, in_place) if rewrite_first else (in_place, rewrite)):
            try:
                how()
                return True
            except Exception as e:
                self.logger.warning(f"narrative-map audit log could not be cut back ({how.__name__}): {e}")
        return False

    def _undo_append(self, size: Optional[int]) -> bool:
        """Put the audit log back as it was before a group of rows was appended:
        removed again when the group created it, else cut back to ``size``."""
        if size is None:
            try:
                os.remove(self._audit_path)
                return True
            except FileNotFoundError:
                return True
            except Exception as e:
                self.logger.warning(f"a new audit log could not be removed: {e}")
            size = 0
        return self._cut_log_back(size)

    @staticmethod
    def _meta_string(rec: Dict[str, Any]) -> str:
        """The chained metadata of one audit row. ``map_sha256`` (the digest of the
        map the row produced) is part of it when present, so it cannot be edited
        without breaking the chain; rows written before it existed verify as before."""
        gep = rec.get("gep", {}) or {}
        meta = (f"{rec.get('seq', '')}|{rec.get('ts', '')}|{rec.get('action', '')}|"
                f"{rec.get('actor', '')}|{rec.get('target', '')}|{rec.get('reason', '')}|"
                f"{','.join(rec.get('evidence', []) or [])}|"
                f"{gep.get('r9', '')}{gep.get('r10', '')}{gep.get('r11', '')}")
        if "map_sha256" in rec:
            meta += f"|{rec.get('map_sha256') or ''}"
        if "grp" in rec or "grp_n" in rec:
            # Which change a row belongs to, chained too: editing it reads as a
            # changed chain, never as an incomplete change to cut (L1).
            meta += f"|grp={rec.get('grp')}/{rec.get('grp_n')}"
        return meta

    @classmethod
    def _rows_chain_ok(cls, rows: List[Dict[str, Any]]) -> bool:
        prev = ""
        for s in rows:
            meta_sha = _sha256(cls._meta_string(s))
            if s.get("metadata_sha256", "") != meta_sha:
                return False
            expected = _sha256(prev + s.get("payload_sha256", "") + meta_sha)
            if s.get("prevHash", "") != prev or s.get("hash") != expected:
                return False
            prev = s.get("hash", "")
        return True

    # ------------------------------------------------------------------ #
    # The case lock
    # ------------------------------------------------------------------ #
    def _lock_denied(self) -> Optional[str]:
        """Why the lock file can never be opened, or None when it is merely in use
        (Python's open() reports a sharing violation as errno 13 with no winerror,
        so the cause is read from the file instead): a read-only file, or a lock
        file that does not exist because EYE_Logs cannot be written."""
        try:
            st = os.stat(self._lock_path)
        except FileNotFoundError:
            return "EYE_Logs cannot be written (the lock file cannot be created)"
        except OSError:
            return None
        if not (st.st_mode & stat_mod.S_IWRITE):
            return "it is read-only"
        return None

    def _case_lock_acquire(self, timeout: float = _LOCK_WAIT_S,
                           doing: str = "making a change", quick: bool = False) -> Tuple[bool, str]:
        """Take the case-wide lock (an OS lock on ``narrative_map.lock``, held for
        the whole of a change: the check, the append and the replace; and while
        the case is opened or first read). Waits at most ``timeout`` seconds, also
        for a lock file another program holds open or has made read-only. The lock
        file records the owner's process id and what it was doing while held, and
        is emptied on release; an owner record found on taking the lock was left by
        a process that ended while holding it - it is released and reported (the
        issue names the lock and what the process was doing). Returns (held, words)."""
        self._tl.kind = ""
        if self._i_hold_case_lock():
            return True, ""
        if quick and self._case_lock_fh is not None:
            # Another thread of this instance is making a change: a read does not
            # wait for it.
            self._tl.kind = "in_use"
            return False, ("Another change on this case is being written; the change was not made. "
                           "Try again in a moment.")
        logs = self._logs_dir()
        try:
            logs.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        start = time.monotonic()
        deadline = start + max(0.0, timeout)
        fh = None
        last: Optional[Exception] = None
        while fh is None:
            try:
                fh = _open_lock_file(self._lock_path)
            except Exception as e:
                last = e
                # In use by another program (a sync tool, a scanner): wait for it up
                # to the full bound (off the window's thread). A lock that cannot be
                # opened at all (denied: read-only, an ACL, a folder in its place) is
                # waited on only briefly. Opening the case and the first read never
                # wait long: they can read without it.
                in_use = bool(getattr(e, "in_use", False))
                kind = getattr(e, "kind", "") or ("in_use" if in_use else "denied")
                limit = (min(deadline, start + _LOCK_DENIED_WAIT_S) if (not in_use or quick) else deadline)
                if time.monotonic() >= limit:
                    self._tl.kind = kind
                    if kind == "in_use":
                        why = "it is in use by another program"
                    elif kind == "unavailable":
                        why = (f"the case folder is unavailable right now - offline or cannot be reached "
                               f"({getattr(e, 'strerror', None) or last})")
                    else:
                        why = f"access to it is denied, so it cannot be written ({last})"
                    return False, (f"The case's map lock (narrative_map.lock) could not be opened: {why}. "
                                   "The change was not made; the map can still be read.")
                time.sleep(0.05)
        while True:
            try:
                _os_lock(fh)
                break
            except OSError:
                if time.monotonic() >= (min(deadline, start + _LOCK_DENIED_WAIT_S) if quick else deadline):
                    try:
                        fh.close()
                    except Exception:
                        pass
                    self._tl.kind = "in_use"
                    return False, ("Another instance of the Narrative Map is changing this case (it holds the "
                                   "case lock); the change was not made. Try again in a moment.")
                time.sleep(0.02)
            except Exception as e:
                try:
                    fh.close()
                except Exception:
                    pass
                self._tl.kind = "denied"
                return False, f"The case's map lock could not be taken ({e}); the change was not made."
        note = ""
        try:
            fh.seek(0)
            left = fh.read(400)
            if left.strip():
                try:
                    rec = json.loads(left.decode("utf-8", errors="replace"))
                except Exception:
                    rec = {}
                rec = rec if isinstance(rec, dict) else {}
                pid = rec.get("pid")
                who = f"process {pid}" if pid else "a process"
                state = "which has ended" if not (pid and _pid_alive(pid)) else "which no longer holds it"
                what = rec.get("doing") or "working on the case"
                note = (f"A lock left on this case's map by {who} ({state}) while it was {what} was found and "
                        "released.")
                if note not in self._issues:
                    self._issues.append(note)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps({"pid": os.getpid(), "token": self._token, "doing": doing,
                                 "ts": _utc_now()}).encode("utf-8"))
            fh.flush()
        except Exception as e:
            self.logger.debug(f"the case lock's owner record could not be written: {e}")
        self._case_lock_owner = threading.get_ident()
        self._case_lock_fh = fh
        return True, note

    def _i_hold_case_lock(self) -> bool:
        """Whether this thread holds the case lock (another thread of this instance
        may hold it while it writes a change)."""
        return self._case_lock_fh is not None and self._case_lock_owner == threading.get_ident()

    def _case_lock_release(self) -> None:
        if not self._i_hold_case_lock():
            return
        fh, self._case_lock_fh = self._case_lock_fh, None
        self._case_lock_owner = None
        if fh is None:
            return
        try:
            fh.seek(0)
            fh.truncate()
            fh.flush()
        except Exception as e:
            self.logger.debug(f"the case lock's owner record could not be cleared: {e}")
        try:
            _os_unlock(fh)
        except Exception:
            pass
        try:
            fh.close()
        except Exception:
            pass

    def _resync_log_if_stale(self, locked: bool = True) -> bool:
        """If another instance has written to the log since this one read it, read
        the log again (without the case lock: read only, no repair). Returns whether
        it did."""
        mtime = None
        try:
            st = os.stat(self._audit_path)
            if not stat_mod.S_ISREG(st.st_mode):
                return False   # not a log file at all: the append refuses the change
            size, mtime = st.st_size, st.st_mtime_ns
        except FileNotFoundError:
            size = 0
        except Exception:
            return False   # the append's own check refuses the change
        # (size, modified time), as the map check does: a same-size edit of the log
        # is caught too (5).
        if (size == (self._log_size or 0) and self._log_size is not None
                and (self._log_mtime is None or mtime == self._log_mtime)):
            return False
        self._reset_chain_state()
        self._recover_chain(locked=locked)
        return True

    @staticmethod
    def _stat_mtime(path: Optional[Path]) -> Optional[int]:
        try:
            return os.stat(path).st_mtime_ns if path else None
        except Exception:
            return None

    def _reset_chain_state(self) -> None:
        self._seq, self._prev_hash = 0, ""
        self._audit_rows = deque(maxlen=_AUDIT_CACHE_ROWS)
        self._audit_total, self._chain_ok = 0, True
        self._last_map_sha, self._map_shas = None, {}
        self._log_ends_nl, self._log_size = True, 0
        self._log_mtime = None

    def _resync_if_stale(self) -> bool:
        """Under the case lock: if another instance has written to the log since
        this one read it, read the log and the map again, so this change continues
        the chain instead of forking it. Returns whether it did."""
        if self._resync_log_if_stale():
            self._graph = None
            self.load_graph()
            return True
        return False

    def _reload_all(self) -> None:
        """Under the case lock: read the log and the map again from scratch."""
        self._issues, self._blocked = [], None
        self._reset_chain_state()
        self._graph = None
        self._recover_chain(locked=True)
        self.load_graph()

    def _reload_if_blocked(self) -> None:
        """Under the case lock: a block lasts only while a fresh read still finds
        the problem. Read the log and the map again from scratch; if they now agree,
        the block is lifted (a stale map stays reported and refused)."""
        if self._blocked is None:
            return
        self._issues, self._blocked = [], None
        self._reset_chain_state()
        self._graph = None
        self._recover_chain(locked=True)
        self.load_graph()

    def _publish_pending(self):
        """Under the case lock: publish this instance's sealed map that a reader held
        off. Returns True when published (or nothing waits), False when it is still
        held off, or the words why it must not be published: the map was edited by
        hand meanwhile (its bytes are kept aside, the waiting change stays in its
        copy, and the case is blocked)."""
        if not self._unpublished:
            return True
        pending = self._pending_path()
        try:
            if not pending.exists():
                self._unpublished, self._waiting = False, 0     # another instance published it
                return True
        except OSError:
            return False
        status, why = self._install_map(pending)
        if status == "ok":
            self._unpublished, self._waiting = False, 0
            return True
        if status == "edited":
            return why
        self._held_why = why
        return False

    def _install_map(self, src: Path) -> Tuple[str, str]:
        """The one function that writes narrative_map.json: it moves ``src`` (a
        sealed map's pending copy) over it with os.replace. Before that, the map on
        disk is checked: one that is not a map the audit log sealed is never written
        over unseen - its bytes are kept aside under EYE_Logs and reported. A hand
        edit then blocks the case and stays (the sealed map waits in ``src``); an
        unreadable file is replaced once kept. Returns ("ok" | "held" | "edited",
        words)."""
        try:
            st = os.stat(self._map_path)
            key: Optional[Tuple[int, int]] = (st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            key = None
        except OSError:
            key = self._map_stat
        if key is not None and key != self._map_stat:
            try:
                raw = self._read_bytes(self._map_path)
            except Exception:
                return "held", self._map_hold_reason()
            if raw is not None:
                corrupt = False
                try:
                    digest = self._digest(self._normalize_graph(json.loads(raw.decode("utf-8"))))
                except Exception:
                    digest, corrupt = None, True
                if digest not in self._map_shas:
                    kept = self._keep_aside(raw, "narrative_map.corrupt" if corrupt else "narrative_map.edited",
                                            ".json")
                    name = kept.name if kept else "(could not be kept)"
                    if corrupt and kept is None:
                        # No copy could be kept (a full disk): the unreadable map stays
                        # as it is, and the sealed map waits in its copy.
                        why = self._not_kept_words()
                        self._block(why)
                        return "edited", why
                    if not corrupt:
                        why = ("narrative_map.json was edited outside the Narrative Map: it is not a map the "
                               f"audit log sealed. The edited bytes were kept as {name}, and the sealed map is "
                               f"kept in {src.name}. Changes are refused until the map is restored.")
                        self._block(why)
                        return "edited", why
                    note = (f"narrative_map.json could not be read; its bytes were kept as {name} before the "
                            "sealed map was written over it.")
                    if note not in self._issues:
                        self._issues.append(note)
        try:
            self._replace_retry(src, self._map_path)
        except Exception as e:
            self.logger.warning(f"narrative_map.json could not be replaced: {e}")
            return "held", self._map_hold_reason()
        self._note_map_stat()
        return "ok", ""

    def _not_kept_words(self) -> str:
        return ("narrative_map.json cannot be read, and no copy of it could be kept (the case folder may be "
                "full), so it is left exactly as it is: the sealed map is not put in its place. It stays in "
                "its own copy. Changes are refused until there is room to keep the unreadable file or the "
                "map is restored.")

    def _map_hold_reason(self) -> str:
        """Why narrative_map.json cannot be replaced: read-only, or open elsewhere
        (Windows reports a file open elsewhere as access denied too, so the error
        alone cannot tell them apart)."""
        try:
            if not (os.stat(self._map_path).st_mode & stat_mod.S_IWRITE):
                return "narrative_map.json is read-only"
        except Exception:
            pass
        return "narrative_map.json is open in another program"

    def _note_map_stat(self) -> None:
        try:
            st = os.stat(self._map_path)
            self._map_stat = (st.st_size, st.st_mtime_ns)
        except Exception:
            self._map_stat = None

    def _check_map_file(self) -> Optional[str]:
        """Under the case lock, before a change: is narrative_map.json still the map
        the last sealed row produced? Re-read only when the file changed since this
        instance last read or wrote it. A map edited by hand is never written over:
        its bytes are kept aside, the case is blocked and the change refused (a)."""
        if not self._map_path or not self._last_map_sha or self._unpublished:
            return None
        try:
            st = os.stat(self._map_path)
            key: Optional[Tuple[int, int]] = (st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            key = None
        except Exception:
            return None
        if key is not None and key == self._map_stat:
            return None
        try:
            raw = self._read_bytes(self._map_path)
        except Exception:
            return None
        corrupt = False
        try:
            digest = self._digest(self._normalize_graph(json.loads(raw.decode("utf-8")))) if raw else None
        except Exception:
            digest, corrupt = None, True
        if digest == self._last_map_sha:
            self._map_stat = key
            return None
        kept = (self._keep_aside(raw, "narrative_map.corrupt" if corrupt else "narrative_map.edited", ".json")
                if raw else None)
        if raw is None:
            why = (f"narrative_map.json is missing although the audit log seals {self._seq} changes. Changes are "
                   "refused until it is restored.")
        elif digest in self._map_shas:
            why = (f"narrative_map.json is stale: it is the map as of audit row {self._map_shas[digest]}; the "
                   f"change(s) sealed after it (up to row {self._seq}) are not in it. Changes are refused until "
                   "it is restored.")
        else:
            why = ("narrative_map.json does not match the map the last audited change "
                   f"(row {self._seq}) produced: it was changed outside the Narrative Map. Its bytes were kept "
                   f"as {kept.name if kept else '(could not be kept)'}; changes are refused until it is "
                   "restored.")
        self._block(why)
        return why

    def _replace_retry(self, src: Path, dst: Path) -> None:
        """os.replace, retried for a short while when a reader holds the target
        open (Windows refuses the replace while it does)."""
        deadline = time.monotonic() + _REPLACE_WAIT_S
        while True:
            try:
                os.replace(src, dst)
                return
            except FileNotFoundError:
                raise
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def _clean_orphan_pendings(self) -> None:
        """Under the case lock: remove pending map copies that can never be
        restored - left by a change that ended before its seal (they match no
        sealed row). A copy that matches a sealed map is kept."""
        own = self._pending_path()
        for cand in self._pending_candidates():
            if own is not None and cand == own:
                continue
            try:
                raw = self._read_bytes(cand)
            except Exception:
                continue          # cannot be read now: left for a later look
            try:
                digest = self._digest(self._normalize_graph(json.loads(raw.decode("utf-8")))) if raw else None
            except Exception:
                digest = None
            if digest is not None and digest in self._map_shas:
                continue
            try:
                os.remove(cand)
            except Exception:
                pass

    def _recover_chain(self, locked: bool = True) -> None:
        """Resume seq + prev_hash from an existing audit log so the chain stays
        continuous across sessions (tamper-evident), verify it once, and keep the
        recent rows in memory.

        A last row written without its newline is complete. A crash mid-append
        leaves a torn last line: it is moved, byte-for-byte, to a file of its own
        beside the log, and the chain continues from the last complete row. Rows of
        a change written as several rows (the change and the rule's rows) count
        only when all of them were written: an incomplete group was never
        confirmed and is removed. A log that cannot be read or repaired leaves the
        chain BLOCKED (commits refused, integrity says why) - it is never restarted
        from an empty hash."""
        try:
            self._recover_chain_inner(locked)
        except Exception as e:
            self.logger.error(f"narrative-map audit log could not be opened: {e}")
            self._block(f"The audit log could not be opened ({e}); changes are refused until the map "
                        "is reloaded.")

    def _recover_chain_inner(self, locked: bool = True) -> None:
        if not self._audit_path:
            return
        exists = None
        for attempt in range(3):
            try:
                exists = self._audit_path.exists()
                break
            except OSError as e:
                self.logger.warning(f"the audit log could not be checked (attempt {attempt + 1}): {e}")
                time.sleep(0.02)
        if exists is None:
            self._block("The audit log could not be checked when the map was opened; changes are refused "
                        "until the map is reloaded, so the chain is never restarted.")
            return
        if not exists:
            return
        try:
            raw = self._read_bytes(self._audit_path)
        except Exception as e:
            self._block(f"The audit log could not be read when the map was opened ({e}); changes are "
                        "refused until the map is reloaded, so the chain is never restarted.")
            return
        if raw is None:
            return
        # Lines with their byte offsets.
        lines = []   # (start, end, bytes)
        start = 0
        while start < len(raw):
            nl = raw.find(b"\n", start)
            end = len(raw) if nl < 0 else nl + 1
            chunk = raw[start:end].strip()
            if chunk:
                lines.append((start, end, chunk))
            start = end
        rows: List[Dict[str, Any]] = []
        offsets: List[int] = []
        bad_middle = False
        torn_at: Optional[int] = None
        for i, (st, en, chunk) in enumerate(lines):
            try:
                row = json.loads(chunk.decode("utf-8"))
                if not isinstance(row, dict):
                    raise ValueError("not a row")
                rows.append(row)
                offsets.append(st)
            except Exception:
                if i == len(lines) - 1:
                    torn_at = st
                else:
                    bad_middle = True
        cut: Optional[int] = None
        torn_note = ""
        if torn_at is not None and not bad_middle:
            cut = torn_at
            # Kept aside only when it can be cut under the lock (a read without the
            # lock writes nothing).
            kept = self._keep_aside(raw[torn_at:], "narrative_map_audit.torn", ".txt") if locked else None
            torn_note = ("The last audit line was torn (a crash while it was written); it was moved to "
                         f"{kept.name if kept else '(could not be kept)'}")
        # A change written as several rows counts only when all of them are there -
        # judged on rows that verify: an edited group is a changed chain, never cut.
        if rows and not bad_middle and self._rows_chain_ok(rows):
            grp, n = rows[-1].get("grp"), rows[-1].get("grp_n")
            if grp is not None and isinstance(n, int) and n > 1:
                k = 0
                while k < len(rows) and rows[-1 - k].get("grp") == grp:
                    k += 1
                if k < n:
                    cut = offsets[len(rows) - k]
                    del rows[len(rows) - k:]
                    del offsets[len(offsets) - k:]
                    torn_note = torn_note or "The last change was cut off while it was written (never confirmed)"
        if cut is not None and not locked:
            self._block(f"{torn_note}, and the case lock could not be taken to repair it safely; changes are "
                        "refused until the map is reloaded.")
        elif cut is not None:
            if self._cut_log_back(cut, raw, rewrite_first=True):
                self._issues.append(f"{torn_note}; the chain continues from row "
                                    f"{rows[-1].get('seq') if rows else 0}.")
                raw = raw[:cut]
            else:
                self._block(f"{torn_note}, and it could not be removed from the log; changes are refused "
                            "until the map is reloaded.")
        self._log_ends_nl = (not raw) or raw.endswith(b"\n")
        self._log_size = len(raw) if self._blocked is None else None
        self._log_mtime = self._stat_mtime(self._audit_path)
        if rows:
            last = rows[-1]
            self._seq = int(last.get("seq", 0))
            self._prev_hash = last.get("hash", "") or ""
            self._last_map_sha = last.get("map_sha256")
        self._audit_rows.extend(rows)
        self._audit_total = len(rows)
        for r in rows:
            if r.get("map_sha256"):
                self._map_shas[r["map_sha256"]] = int(r.get("seq", 0) or 0)
        self._chain_ok = (not bad_middle) and self._rows_chain_ok(rows)
        if not self._chain_ok:
            self._issues.append("The audit chain does not verify: a row was changed, removed or "
                                "is unreadable.")
        elif locked and self._blocked is None:
            self._clean_orphan_pendings()

    def _default_graph(self) -> Dict[str, Any]:
        return {
            "verdict": {
                "id": "verdict",
                "title": "Overall verdict",
                "reason": "Synthesis of the narratives below.",
                "state": "open",
                "authoredBy": f"eye:{self.model_name}",
            },
            "narratives": [],
            "evidence": {},
            # Global cards (System Identity, Technical Observations, free notes) —
            # unconnected by default; float in the left zone, linkable later.
            "globals": [],
            "links": [],
        }

    @staticmethod
    def _normalize_graph(d: Dict[str, Any]) -> Dict[str, Any]:
        """Coerce any accepted shape (backend MapGraph, or the build_evidence_map.py
        seed shape ``{narratives, evidence, conclusions|verdict, links}``) into the
        canonical MapGraph the UI + prompt expect."""
        d = d or {}
        # Verdict: explicit, or first of conclusions, or default.
        verdict = d.get("verdict")
        if not verdict:
            concls = d.get("conclusions") or []
            if concls:
                c = concls[0]
                verdict = {
                    "id": c.get("id", "verdict"),
                    "title": c.get("data") or c.get("title") or "Overall verdict",
                    "reason": c.get("reason", ""),
                    "authoredBy": c.get("authoredBy", "eye"),
                }
        if not verdict:
            verdict = {"id": "verdict", "title": "Overall verdict", "reason": "", "authoredBy": "eye"}
        # Carry the verdict's free-form board position through (None until dragged).
        v_state = verdict.get("state")
        if v_state not in VERDICT_STATES:
            v_state = "open"
        verdict = {
            "id": verdict.get("id", "verdict"),
            "title": verdict.get("title") or verdict.get("data") or "Overall verdict",
            "reason": verdict.get("reason", ""),
            "state": v_state,
            "authoredBy": verdict.get("authoredBy", "eye"),
            "editedBy": verdict.get("editedBy"),
            "stateBy": verdict.get("stateBy"),
            "movedBy": verdict.get("movedBy"),
            # Set once the verdict is proven: the Eye never changes its text again.
            "textLocked": verdict.get("textLocked"),
            # The evidence rule's flag on a proven verdict whose grounding is gone
            # (its state is kept: only the investigator changes a proven verdict).
            "groundingLost": verdict.get("groundingLost"),
            "x": verdict.get("x"),
            "y": verdict.get("y"),
        }

        narratives = []
        for n in (d.get("narratives") or d.get("reasonings") or []):
            state = n.get("state")
            if state not in STATES:
                state = "open"
            narratives.append({
                "id": n.get("id"),
                "state": state,
                "title": n.get("title") or n.get("data") or "Narrative",
                "reason": n.get("reason") or n.get("summary") or "",
                "authoredBy": n.get("authoredBy", "eye"),
                # Who last edited it, when that is not the author (an investigator
                # edit keeps the Eye's authorship, so the Eye's invariant stays on).
                "editedBy": n.get("editedBy"),
                "evs": list(n.get("evs") or []),
                "notes": list(n.get("notes") or []),
                "collapsed": bool(n.get("collapsed", False)),
                # Who set the current state ("investigator", "eye:<model>", or
                # "rule" when the evidence rule set it).
                "stateBy": n.get("stateBy"),
                # Set once the claim is proven: the Eye never changes its text again.
                "textLocked": n.get("textLocked"),
                # The evidence rule's flag on a claim the investigator proved, when the
                # evidence under it is gone (it never overturns their state).
                "groundingLost": n.get("groundingLost"),
                # Provenance: how this narrative was created (e.g. the sub-question
                # that raised it). Kept as metadata — NOT shown as the card title.
                "meta": dict(n.get("meta") or {}),
                # Free-form board position (None until the investigator drags it).
                "movedBy": n.get("movedBy"),
                "x": n.get("x"),
                "y": n.get("y"),
            })

        evidence = {}
        for eid, e in (d.get("evidence") or {}).items():
            evidence[eid] = {
                "id": e.get("id", eid),
                "kicker": e.get("kicker", "artifact"),
                "data": e.get("data", ""),
                # Full captured text (non-DB / text-mode evidence stays viewable even
                # without a reloadable source). Empty for older cards.
                "content": e.get("content", ""),
                "reason": e.get("reason", ""),
                "ref": e.get("ref") or (e.get("evidence") or [""])[0] if e.get("evidence") else e.get("ref", ""),
                # Source query + database so the detail window can reload real rows.
                "query": e.get("query", ""),
                "database": e.get("database", ""),
                "authoredBy": e.get("authoredBy", "system"),
                "editedBy": e.get("editedBy"),
                "sealed": e.get("sealed"),
                "notes": list(e.get("notes") or []),
                "free": bool(e.get("free", False)),
                "movedBy": e.get("movedBy"),
                "x": e.get("x"),
                "y": e.get("y"),
            }

        # Global cards: free-floating observations / notes (System Identity,
        # Technical Observations, investigator notes). No links by default.
        globals_ = []
        for gC in (d.get("globals") or []):
            globals_.append({
                "id": gC.get("id"),
                "kicker": gC.get("kicker", "note"),
                "title": gC.get("title") or gC.get("data") or "Note",
                "body": gC.get("body") or gC.get("reason") or "",
                "authoredBy": gC.get("authoredBy", "eye"),
                "editedBy": gC.get("editedBy"),
                "notes": list(gC.get("notes") or []),
                "movedBy": gC.get("movedBy"),
                "x": gC.get("x"),
                "y": gC.get("y"),
            })

        links = []
        for l in (d.get("links") or []):
            links.append({
                "id": l.get("id"),
                "from": l.get("from") or l.get("source"),
                "to": l.get("to") or l.get("target") or verdict["id"],
            })

        return {"verdict": verdict, "narratives": narratives, "evidence": evidence,
                "globals": globals_, "links": links}

    @classmethod
    def _digest(cls, graph: Dict[str, Any]) -> str:
        """Digest of a map as it is stored (normalized, through JSON). The evidence
        ``sealed`` stamp is left out: it is the hash of the very row that carries this
        digest, and it is checked against the audit rows instead."""
        norm = cls._normalize_graph(json.loads(json.dumps(graph, ensure_ascii=False, default=str)))
        for e in norm.get("evidence", {}).values():
            e.pop("sealed", None)
        return _sha256(json.dumps(norm, sort_keys=True, ensure_ascii=False,
                                  separators=(",", ":"), default=str))

    def load_graph(self) -> Dict[str, Any]:
        """Return the case MapGraph, loading from disk (or seeding) once and caching.

        The returned graph is a snapshot: a commit never changes it in place (it
        builds a new graph and swaps it in), so a reader may use it outside the lock.

        The map must be the one the last sealed row produced. If it is not, the copy
        written before that row was sealed (``narrative_map.json.tmp``) restores it;
        otherwise the loss is reported and commits are refused (a stale map is never
        committed over). A map that cannot be read right now is left alone, never
        taken for a corrupt one."""
        with self._lock:
            if self._graph is not None:
                return self._graph
            # The first read happens under the case lock, after catching up with any
            # change another instance sealed since this one opened the case - never
            # comparing a newer map with an older chain (H1).
            took = False
            locked = True
            if self._audit_path and not self._i_hold_case_lock():
                took, _ = self._case_lock_acquire(timeout=_LOCK_WAIT_S, doing="reading the case", quick=True)
                locked = took
                if not took:
                    self._unverified_kind = getattr(self._tl, "kind", "") or "in_use"
                if self._blocked is None:
                    # Catch up with the log first, so a newer map is never compared
                    # with an older chain; without the lock this only reads.
                    self._resync_log_if_stale(locked=took)
            try:
                try:
                    graph = self._load_map(locked=locked)
                except Exception as e:
                    self.logger.error(f"narrative_map.json could not be loaded: {e}")
                    self._block(f"narrative_map.json could not be loaded ({e}); it is left as it is and "
                                "changes are refused until the map is reloaded.")
                    graph = None
                if graph is None:
                    graph = self._seed_graph()
                self._graph = graph
            finally:
                if took:
                    self._case_lock_release()
            return self._graph

    def _pending_path(self) -> Optional[Path]:
        """This instance's copy of the next map (never shared with another instance)."""
        return self._map_path.with_name(f"narrative_map.{self._token}.json.tmp") if self._map_path else None

    def _pending_candidates(self) -> List[Path]:
        """Every copy of a next map left in EYE_Logs (any instance's, and the older
        shared name), newest first."""
        logs = self._logs_dir()
        try:
            found = [p for p in logs.glob("narrative_map*.json.tmp") if p.is_file()]
            return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
        except Exception:
            return []

    def _load_map(self, locked: bool = True) -> Optional[Dict[str, Any]]:
        """Read the map and check it against the last sealed row. Without the case
        lock this only reads: it writes nothing (no copy kept, nothing restored) and
        reports nothing; the check is made again under the lock before a change."""
        self._map_verified = locked
        if not self._map_path:
            return None
        try:
            raw = self._read_bytes(self._map_path)
        except Exception as e:
            self._block(f"narrative_map.json could not be read right now ({e}); it is left as it is and "
                        "changes are refused until the map is reloaded.")
            return self._default_graph()
        # The file's (size, mtime) is remembered only once it is known to hold a
        # sealed map: the one writer then knows what it may replace unseen.
        self._map_stat = None
        graph = None
        corrupt = False
        if raw is not None:
            try:
                graph = self._normalize_graph(json.loads(raw.decode("utf-8")))
            except Exception as e:
                if not locked:
                    return None
                # Never overwrite it silently: keep the original bytes beside it.
                corrupt = True
                self.logger.error(f"narrative_map.json is unreadable: {e}")
                kept = self._keep_aside(raw, "narrative_map.corrupt", ".json")
                if kept is None:
                    # Nothing may replace it unkept: it stays as it is (the sealed
                    # map, if any, is shown from its copy and waits there).
                    self._block(self._not_kept_words())
                    if self._last_map_sha:
                        for cand in self._pending_candidates():
                            try:
                                praw = self._read_bytes(cand)
                                c = self._normalize_graph(json.loads(praw.decode("utf-8")))
                            except Exception:
                                continue
                            if self._digest(c) == self._last_map_sha:
                                return c
                    return None
                self._issues.append(
                    f"narrative_map.json could not be read ({e}); the original was kept as "
                    f"{kept.name} and the map was started again.")
        sealed = self._last_map_sha
        if not sealed or self._blocked:
            if not sealed and graph is not None:
                self._note_map_stat()
            return graph
        if graph is not None and self._digest(graph) == sealed:
            self._note_map_stat()
            return graph
        # The map is not the one the last sealed row produced: the copy written
        # before that row was sealed restores it.
        pend, pend_path = None, None
        for cand in self._pending_candidates():
            try:
                praw = self._read_bytes(cand)
                c = self._normalize_graph(json.loads(praw.decode("utf-8"))) if praw is not None else None
            except OSError as e:
                if not locked:
                    return graph
                self._block(f"narrative_map.json does not match the last sealed change (row {self._seq}) and "
                            f"a copy written before it could not be read ({e}); changes are refused until "
                            "the map is reloaded.")
                return graph
            except Exception:
                c = None
            if c is not None and self._digest(c) == sealed:
                pend, pend_path = c, cand
                break
        if not locked:
            # Show the newest sealed map, change nothing; the change re-checks it
            # under the lock.
            return pend if pend is not None else graph
        if pend is not None:
            status, why = self._install_map(pend_path)
            if status == "ok":
                self._issues.append(
                    f"narrative_map.json was not written after the last sealed change (row {self._seq}); it "
                    "was restored from the copy written before that change was sealed.")
            elif status == "held":
                self._block(
                    f"narrative_map.json was not written after the last sealed change (row {self._seq}) and "
                    f"restoring it from the copy written before the seal failed ({why}); changes are refused "
                    "until the map is reloaded.")
            return pend
        if graph is not None and self._digest(graph) in self._map_shas:
            older = self._map_shas[self._digest(graph)]
            self._block(
                f"narrative_map.json is stale: it is the map as of audit row {older}; the change(s) sealed "
                f"after it (up to row {self._seq}) were not written to it. Changes are refused until it is "
                "restored.")
        elif graph is not None:
            self._block(
                "narrative_map.json does not match the map the last audited change "
                f"(row {self._seq}) produced: it was changed outside the Narrative Map. Changes are refused "
                "until it is restored.")
        else:
            self._block(
                f"narrative_map.json is {'unreadable' if corrupt else 'missing'} although the audit log seals "
                f"{self._seq} changes; they were not written to any map. Changes are refused until it is "
                "restored.")
        return graph

    def integrity(self) -> Dict[str, Any]:
        """``{"ok": bool, "issues": [str]}`` for what was loaded: a corrupt or
        hand-edited map file, a torn or broken audit chain, a failed save."""
        with self._lock:
            self._verify_if_unverified()
            self.load_graph()
            issues = self._current_issues()
            return {"ok": not issues, "issues": issues}

    def _current_issues(self) -> List[str]:
        issues = list(self._issues)
        if self._unpublished:
            try:
                if not self._pending_path().exists():
                    self._unpublished, self._waiting = False, 0   # another instance published it
            except OSError:
                pass
        if self._unpublished and self._waiting:
            n = self._waiting
            if self._blocked:
                issues.append(f"{n} change{'s' if n != 1 else ''} saved, waiting to be written to the map. It is "
                              "sealed in the audit log and kept in its copy until the map is restored.")
            else:
                issues.append(f"{n} change{'s' if n != 1 else ''} saved, waiting to be written to the map: "
                              f"{self._held_why or 'narrative_map.json could not be replaced'}. It is sealed in "
                              "the audit log and is written before the next change.")
        if not self._map_verified and self._audit_path:
            kind = self._unverified_kind
            if kind == "denied":
                how = ("The map was read without the case lock, which cannot be written (access to EYE_Logs "
                       "is denied)")
            elif kind == "unavailable":
                how = ("The map was read without the case lock, which is unavailable right now (the case "
                       "folder is offline or cannot be reached)")
            else:
                how = "The map was read while another program held the case lock"
            issues.append(f"{how}: it is not yet verified against the audit log. It is checked at the next "
                          "read or change.")
        return issues

    def _verify_if_unverified(self) -> None:
        """A map read without the lock is checked against the chain at the next
        read that can take the lock (4)."""
        if self._graph is None or self._map_verified or not self._audit_path or self._case_lock_fh is not None:
            return
        # One try, no wait: a read slot never waits for the case lock (round 12).
        took, _ = self._case_lock_acquire(timeout=0.0, doing="reading the case", quick=True)
        if not took:
            self._unverified_kind = getattr(self._tl, "kind", "") or self._unverified_kind
            return
        try:
            self._reload_all()
        finally:
            self._case_lock_release()

    def request_focus(self, card_id: str) -> None:
        """Keep a card another window asked to focus until the map window loads."""
        with self._lock:
            self._focus = (card_id, time.monotonic()) if card_id else None

    def pending_focus(self) -> Optional[str]:
        with self._lock:
            if self._focus and time.monotonic() - self._focus[1] <= _FOCUS_TTL_S:
                return self._focus[0]
            return None

    def clear_focus(self) -> None:
        with self._lock:
            self._focus = None

    def add_listener(self, fn) -> None:
        """``fn(change, audit)`` after every sealed commit (once per audit row)."""
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _seed_graph(self) -> Dict[str, Any]:
        """Seed from the case report workspace via build_evidence_map.py if possible,
        else an empty graph."""
        if self.case_directory:
            try:
                import importlib.util
                # build_evidence_map.py lives under eye/ui/react/src/ (not a Python
                # package), so load it directly by file path.
                bem_path = (Path(__file__).resolve().parent.parent
                            / "ui" / "react" / "src" / "build_evidence_map.py")
                if bem_path.exists():
                    spec = importlib.util.spec_from_file_location("build_evidence_map", bem_path)
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)  # type: ignore[union-attr]
                    seed = mod.build(self.case_directory)
                    return self._normalize_graph(seed)
            except Exception as e:
                self.logger.debug(f"Narrative-map seed parser unavailable: {e}")
        return self._default_graph()

    def load_graph_json(self) -> str:
        """MapGraph as a JSON string (for the bridge), with recent audit attached
        so the map's Audit tab can render history on open."""
        try:
            with self._lock:
                self._verify_if_unverified()
                graph = dict(self.load_graph())
                graph["audit"] = self.recent_audit(limit=200)
                # Verified once when the log was opened and kept up to date by every
                # seal since: no re-read of the audit file per update (U11).
                graph["chain_intact"] = bool(self._chain_ok)
                # The audit seq of this map: the window drops a live update older
                # than the map it already shows (L4).
                graph["seq"] = self._seq
                issues = self._current_issues()
                graph["integrity"] = {"ok": not issues, "issues": issues}
                graph["focus"] = self.pending_focus()
            return json.dumps(graph, ensure_ascii=False, default=str)
        except Exception as e:
            self.logger.error(f"load_graph_json failed: {e}")
            return json.dumps(self._default_graph())

    # ------------------------------------------------------------------ #
    # Lookups
    # ------------------------------------------------------------------ #
    def _narrative(self, nid: str) -> Optional[Dict[str, Any]]:
        for n in self.load_graph()["narratives"]:
            if n["id"] == nid:
                return n
        return None

    def _narrative_by_title(self, title: str) -> Optional[Dict[str, Any]]:
        t = (title or "").strip().lower()
        if not t:
            return None
        for n in self.load_graph()["narratives"]:
            if (n.get("title") or "").strip().lower() == t:
                return n
        return None

    def _narrative_by_created_from(self, question: str) -> Optional[Dict[str, Any]]:
        """Find a narrative by the originating question stored in its metadata
        (so a finding-narrative is updated, not duplicated, across turns)."""
        q = (question or "").strip().lower()
        if not q:
            return None
        for n in self.load_graph()["narratives"]:
            if ((n.get("meta") or {}).get("created_from") or "").strip().lower() == q:
                return n
        return None

    def _id_taken(self, oid: str) -> bool:
        """An id names one card only, whatever its kind."""
        g = self.load_graph()
        return (oid == (g.get("verdict") or {}).get("id")
                or oid in (g.get("evidence") or {})
                or any(n.get("id") == oid for n in g.get("narratives") or [])
                or any(c.get("id") == oid for c in g.get("globals") or []))

    def _owner_of(self, eid: str) -> Optional[Dict[str, Any]]:
        for n in self.load_graph()["narratives"]:
            if eid in n.get("evs", []):
                return n
        return None

    def _new_id(self, prefix: str) -> str:
        """Collision-proof id: millisecond timestamp + a per-instance counter
        (two creates in the same millisecond would otherwise clash)."""
        self._uid += 1
        return f"{prefix}_{int(datetime.now().timestamp() * 1000)}_{self._uid}"

    def _grounded(self, graph: Optional[Dict[str, Any]] = None) -> set:
        """Ids of the narratives whose support bottoms out in real evidence: their
        own, or a proven/absolute child that is itself grounded. Computed as a
        fixpoint from the leaves, so a cycle of narratives proving each other with no
        evidence is never grounded (R3, L6)."""
        g = graph if graph is not None else self.load_graph()
        narr = {n.get("id"): n for n in g.get("narratives", [])}
        kids: Dict[str, List[str]] = {}
        for l in g.get("links", []):
            if l.get("from") in narr and l.get("to") in narr:
                kids.setdefault(l.get("to"), []).append(l.get("from"))
        # Only evidence grounds: an investigator's claim (proven or absolute) with
        # no evidence under it is the investigator's word, not support (L6) - and
        # only evidence that exists (L5).
        evmap = g.get("evidence") or {}
        grounded = {nid for nid, n in narr.items() if any(e in evmap for e in (n.get("evs") or []))}
        changed = True
        while changed:
            changed = False
            for nid in narr:
                if nid in grounded:
                    continue
                if any(c in grounded and narr[c].get("state") in ("proven", "absolute")
                       for c in kids.get(nid, [])):
                    grounded.add(nid)
                    changed = True
        return grounded

    def _state_owner(self, n: Dict[str, Any]) -> str:
        """Who set this narrative's current state. A stipulation, and any state of a
        narrative the investigator wrote, is the investigator's when not recorded."""
        by = n.get("stateBy")
        if by:
            return str(by)
        if n.get("state") in ZERO_EVIDENCE_STATES or not str(n.get("authoredBy", "")).startswith("eye"):
            return "investigator"
        return str(n.get("authoredBy", "eye"))

    @staticmethod
    def _by_investigator(card: Optional[Dict[str, Any]], *fields: str) -> bool:
        return bool(card) and any(card.get(f) == "investigator" for f in fields)

    def _narr_owned(self, n: Optional[Dict[str, Any]]) -> bool:
        """The investigator owns a narrative they wrote, edited, set the state of or
        dragged. A note does not make it theirs."""
        if not n:
            return False
        return (not str(n.get("authoredBy", "")).startswith("eye")
                or self._by_investigator(n, "editedBy", "movedBy")
                or self._state_owner(n) == "investigator")

    def _card_owned(self, c: Optional[Dict[str, Any]]) -> bool:
        """Evidence or a global card the investigator wrote, edited or dragged."""
        return self._by_investigator(c, "authoredBy", "editedBy", "movedBy")

    def _verdict_owned(self) -> bool:
        """The verdict is the investigator's when they wrote, edited, decided or
        dragged it (by its state alone, or by its text alone)."""
        return self._by_investigator(self.load_graph().get("verdict"),
                                     "authoredBy", "editedBy", "stateBy", "movedBy")

    def _global(self, gid: str) -> Optional[Dict[str, Any]]:
        return next((c for c in self.load_graph().get("globals", []) if c.get("id") == gid), None)

    def _owned_id(self, cid: str) -> bool:
        """Whether the card with this id (narrative, evidence, global, verdict) is the
        investigator's."""
        if not cid:
            return False
        g = self.load_graph()
        if cid == (g.get("verdict") or {}).get("id"):
            return self._verdict_owned()
        n = self._narrative(cid)
        if n is not None:
            return self._narr_owned(n)
        if cid in (g.get("evidence") or {}):
            return self._card_owned(g["evidence"][cid])
        return self._card_owned(self._global(cid))

    def _eye_refusal(self, event: Dict[str, Any]) -> Optional[str]:
        """Rule 1: what the Eye side may not do to a card the investigator owns.
        Returns the reason, or None. Creating cards, adding NEW evidence and notes
        stay allowed; nothing proven changes its claim text."""
        action = event.get("action", "")
        kind = event.get("kind", "")
        cid = event.get("id", "")
        g = self.load_graph()
        if action in ("CREATE", "NOTE"):
            return None
        if action == "EDIT":
            if kind == "narrative":
                n = self._narrative(cid)
                if self._narr_owned(n):
                    return "the investigator wrote, edited or decided this narrative"
                patch = event.get("patch") or event.get("object") or {}
                if n and (n.get("state") == "proven" or n.get("textLocked")) \
                        and any(k in patch and patch[k] != n.get(k) for k in ("title", "reason")):
                    return "a proven claim keeps its text"
            elif kind == "verdict":
                if self._verdict_owned():
                    return "the investigator wrote or decided the verdict"
                v = self.load_graph().get("verdict") or {}
                patch = event.get("patch") or event.get("object") or {}
                if (v.get("state") == "proven" or v.get("textLocked")) \
                        and any(k in patch and patch[k] != v.get(k) for k in ("title", "reason")):
                    return "a proven verdict keeps its text"
            elif self._owned_id(cid):
                return "the investigator wrote or edited this card"
            elif kind == "evidence" and self._narr_owned(self._owner_of(cid)):
                # It grounds (or sits on) a claim the investigator owns (L4).
                return "this evidence is under a claim the investigator owns"
            return None
        if action in STATE_ACTIONS:
            if kind == "verdict":
                if self._verdict_owned():
                    return "the investigator wrote or decided the verdict"
                if (self.load_graph().get("verdict") or {}).get("state") == "proven":
                    return "a proven verdict keeps its state (only the investigator changes it)"
                return None
            n = self._narrative(cid)
            return "the investigator owns this narrative's state" if self._narr_owned(n) else None
        if action in ("ATTACH", "DETACH") or (action == "DELETE" and kind == "evidence"):
            eid = event.get("evidenceId") or (cid if kind == "evidence" else event.get("from"))
            if action == "DELETE":
                eid = cid
            if self._card_owned((g.get("evidence") or {}).get(eid)):
                return "the investigator made this evidence"
            if self._narr_owned(self._owner_of(eid)):
                return "the evidence is on a narrative the investigator owns"
            return None
        if action == "DELETE":
            return "the investigator owns this card" if self._owned_id(cid) else None
        if action in ("LINK", "UNLINK"):
            ends = {cid, event.get("from"), event.get("to")}
            lid = event.get("link_id") or (cid if action == "UNLINK" else None)
            for l in g.get("links", []):
                if lid and l.get("id") == lid:
                    ends |= {l.get("from"), l.get("to")}
            vid = (g.get("verdict") or {}).get("id")
            # Linking a claim to the verdict is how claims roll up: the verdict is not
            # an end the Eye relinks here.
            if any(e and e != vid and self._owned_id(e) for e in ends):
                return "the link touches a card the investigator owns"
            return None
        if action == "MOVE":
            return "the investigator owns this card" if self._owned_id(cid) else None
        return None

    def _proven_child_count(self, nid: str) -> int:
        """Number of proven/absolute child narratives that link UP to ``nid``.
        A main narrative is supported by its sub-narratives, so it may be proven
        even with no direct evidence of its own."""
        if not nid:
            return 0
        g = self.load_graph()
        child_ids = {l.get("from") for l in g.get("links", []) if l.get("to") == nid}
        return sum(1 for n in g.get("narratives", [])
                   if n.get("id") in child_ids and n.get("state") in ("proven", "absolute"))

    # ------------------------------------------------------------------ #
    # GEP validation
    # ------------------------------------------------------------------ #
    def _evaluate_gep(self, event: Dict[str, Any]) -> Dict[str, str]:
        """Return {r9, r10, r11} as PASS / FAIL / PARTIAL / N-A for the audit row."""
        actor = event.get("actor", "investigator")
        action = event.get("action", "")
        reason = (event.get("reason") or "").strip()
        refs = event.get("evidence") or []
        kind = event.get("kind", "")

        r9 = "PASS" if reason else "FAIL"

        # R10 only meaningfully applies when a narrative's evidence is at stake.
        if kind == "narrative" and action in ("CREATE", "EDIT", "STATE_CHANGE",
                                              "DETACH", "ATTACH", "MAKE_ABSOLUTE",
                                              "MAKE_BASE", "MARK_NEGATIVE"):
            # For CREATE the narrative doesn't exist yet — read state/evs from the
            # incoming object; otherwise from the current graph node.
            obj = event.get("object") or {}
            n = self._narrative(event.get("id", ""))
            state = (event.get("state")
                     or obj.get("state")
                     or (n.get("state") if n else None)
                     or "open")
            has_ev = (bool(refs) or bool(obj.get("evs")) or bool(n and n.get("evs"))
                      or self._proven_child_count(event.get("id", "")) > 0)
            exempt = (actor == "investigator" and state in ZERO_EVIDENCE_STATES)
            if has_ev:
                r10 = "PASS"
            elif exempt:
                r10 = "PASS"  # sanctioned exemption
            else:
                r10 = "PARTIAL"
        else:
            r10 = "N-A"

        r11 = "PASS" if actor == "eye" else "N-A"
        return {"r9": r9, "r10": r10, "r11": r11}

    def _gep_rules_applied(self, gep: Dict[str, str]) -> Dict[str, str]:
        m = {"PASS": "satisfied", "PARTIAL": "partially_satisfied", "FAIL": "violated", "N-A": "not_applicable"}
        return {"rule_9": m.get(gep["r9"], "n/a"),
                "rule_10": m.get(gep["r10"], "n/a"),
                "rule_11": m.get(gep["r11"], "n/a")}

    # ------------------------------------------------------------------ #
    # Mutation choke point
    # ------------------------------------------------------------------ #
    def commit(self, event: Union[str, Dict[str, Any]], wait: Optional[float] = None) -> Dict[str, Any]:
        """The single mutation entry point. Validates GEP, applies the change,
        seals a hash-chained audit record, then persists the graph.

        Returns ``{ok, seal_hash, audit, change}``. A refused event (R9, a CREATE
        with no id or a taken id, the Eye stipulating) returns ``{ok: False, error}``
        and changes nothing. The change is atomic with its seal: it is applied to a
        copy of the graph, and the copy becomes the map only once its audit row has
        been appended; if the row cannot be written, nothing changes.

        ``wait`` bounds the wait for the locks (default: the full case-lock wait).
        The instance lock is never held while waiting: readers answer at once while
        a change waits (round 12). A change that could not take a lock in time is
        refused with ``busy: True`` when the lock was only in use.
        """
        try:
            if isinstance(event, str):
                event = json.loads(event)
        except Exception as e:
            return {"ok": False, "error": f"bad event json: {e}"}
        if not isinstance(event, dict):
            return {"ok": False, "error": "event must be an object"}

        action = event.get("action", "")
        reason = (event.get("reason") or "").strip()

        # R9 is hard: refuse a reasonless mutation (collapse/expand are view-only
        # and never reach here).
        if not reason:
            with self._lock:
                self.load_graph()
            return {"ok": False, "error": "GEP R9: a reason is required", "rule": "r9"}
        if not self._audit_path:
            with self._lock:
                res = self._commit_body(event, action)
            return self._after_commit(res, "")
        limit = _LOCK_WAIT_S if wait is None else max(0.0, float(wait))
        start = time.monotonic()
        if not (self._write_lock.acquire(timeout=limit) if limit > 0 else self._write_lock.acquire(False)):
            return {"ok": False, "busy": True, "rule": "case-lock", "error":
                    "Another change on this case is still being written (it waits for the case lock); this "
                    "change was not made. Try again in a moment."}
        try:
            # One writer per case: the check, the append and the replace happen
            # under the case lock, after catching up with any other instance. The
            # wait for it holds no instance lock.
            held, note = self._case_lock_acquire(timeout=max(0.0, limit - (time.monotonic() - start)))
            if not held:
                busy = getattr(self._tl, "kind", "") == "in_use"
                with self._lock:
                    self.load_graph()
                res = {"ok": False, "error": note, "rule": "case-lock"}
                if busy:
                    res["busy"] = True
                return res
            try:
                with self._lock:
                    published = self._publish_pending()
                    if isinstance(published, str):
                        res = {"ok": False, "rule": "map-changed", "error": f"Not committed: {published}"}
                    elif not published:
                        res = {"ok": False, "rule": "map-held", "error":
                               f"The map of the last change is not written yet: {self._held_why}. That change "
                               "is saved and kept; this one was not made. Try again in a moment."}
                    else:
                        self.load_graph()      # the first read, if not done yet (under this lock)
                        if not self._map_verified:
                            self._reload_all()     # the read was made without the lock
                        self._reload_if_blocked()
                        resynced = False
                        if self._blocked is None:
                            resynced = self._resync_if_stale()
                        why = None if resynced or self._blocked else self._check_map_file()
                        if why:
                            res = {"ok": False, "rule": "map-changed", "error": f"Not committed: {why}"}
                        elif not self._chain_ok and (self._reload_all() or not self._chain_ok
                                                     or self._blocked):
                            # Never append onto a chain that does not verify (b); but
                            # look again first - a log restored from backup verifies.
                            res = {"ok": False, "rule": "chain", "error":
                                   "Not committed: the audit chain of this case does not verify (a row was "
                                   "changed or removed), so no change is added to it."}
                        else:
                            res = self._commit_body(event, action)
            finally:
                self._case_lock_release()
        finally:
            self._write_lock.release()
        return self._after_commit(res, note)

    def _after_commit(self, res: Dict[str, Any], note: str) -> Dict[str, Any]:
        """Outside every lock: the lock note, and the listeners."""
        if note:
            res["lock"] = note
        notify = res.pop("_notify", None)
        if notify:
            listeners, pairs = notify
            for ch, au in pairs:
                for fn in listeners:
                    try:
                        fn(ch, au)
                    except Exception as e:
                        self.logger.debug(f"narrative-map listener failed: {e}")
        return res

    def _commit_body(self, event: Dict[str, Any], action: str) -> Dict[str, Any]:
        """The change itself (called with the instance and case locks held)."""
        if True:
            base = self.load_graph()  # ensure loaded

            refused = self._refuse(event)
            if refused is not None:
                return refused

            gep = self._evaluate_gep(event)
            actor = event.get("actor", "investigator")

            # Apply to a copy: the published graph is never changed in place, so a
            # reader holding it sees a consistent map, and a refused commit undoes
            # nothing because nothing was done.
            candidate = copy.deepcopy(base)
            self._graph = candidate
            try:
                change = self._apply(event)
                audit = self._make_record(event, gep, self._digest(candidate),
                                          self._seq + 1, self._prev_hash)
                records = [audit]
                # What the rule itself changes is sealed as its own rows (actor
                # "rule"), never inside the row of whoever made the change (E23).
                rule_rows = self._rule_pass(cause=actor, records=records, base=base)
                if actor == "eye":
                    # Rule 1, whatever the path: an Eye change that would alter a card
                    # the investigator owns - directly or by what follows from it - or
                    # the text of anything proven, is refused.
                    why = self._eye_violation(base, candidate)
                    if why:
                        self._graph = base
                        return {"ok": False, "rule": "investigator-owned",
                                "error": f"The Eye does not make this change: {why}."}
            except Exception as e:
                self._graph = base
                self.logger.error(f"narrative-map commit refused: {e}")
                return {"ok": False, "error": f"not committed: {e}"}
            if len(records) > 1:
                self._rechain(records, records[0]["seq"], len(records))
            if action == "CREATE" and event.get("kind") == "evidence":
                ev = (candidate.get("evidence") or {}).get(event.get("id"))
                if ev is not None and not ev.get("sealed"):
                    # Compact, collision-safe handle into narrative_map_audit.jsonl.
                    ev["sealed"] = (audit.get("hash") or "")[:16]
            ok, err = self._persist(records, candidate)
            if not ok:
                self._graph = base
                return {"ok": False, "error": f"Not committed: {err}", "rule": "audit-log"}
            self._note_sealed(records)
            listeners = list(self._listeners)

        return {
            "ok": True,
            "seal_hash": audit.get("hash", ""),
            "audit": audit,
            "change": change,
            "rule_rows": rule_rows,
            "_notify": (listeners, [(change, audit)] + [(r["change"], r["audit"]) for r in rule_rows]),
        }

    def _refuse(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Events refused outright (nothing changes). May normalize ``event`` (the
        CREATE id, the author stamp)."""
        actor = event.get("actor", "investigator")
        action = event.get("action", "")
        kind = event.get("kind", "")

        if self._blocked:
            return {"ok": False, "error": f"Not committed: {self._blocked}", "rule": "audit-log"}

        if action == "ATTACH":
            eid = event.get("evidenceId") or (event.get("id") if kind == "evidence" else event.get("from"))
            if eid not in (self.load_graph().get("evidence") or {}):
                return {"ok": False, "error": f"There is no evidence {eid!r} on the map to attach.",
                        "rule": "id"}

        if actor == "eye":
            why = self._eye_refusal(event)
            if why:
                return {"ok": False, "error": f"The Eye does not change this: {why}. It may still add "
                        "new evidence or a note.", "rule": "investigator-owned"}

        if (actor != "eye" and kind == "narrative" and action == "STATE_CHANGE"
                and event.get("state") == "proven"):
            n = self._narrative(event.get("id", ""))
            if (n is not None and str(n.get("authoredBy", "")).startswith("eye")
                    and n.get("id") not in self._grounded()):
                # GEP R10: the only sanctioned zero-evidence states are the
                # investigator's needs and absolute (L7).
                return {"ok": False, "rule": "r10", "error":
                        "Not proven: this Eye narrative has no evidence under it. Attach evidence to it "
                        "(or to a sub-narrative), or make it absolute if you know it from outside the "
                        "evidence."}

        if action == "CREATE":
            obj = event.get("object")
            obj = dict(obj) if isinstance(obj, dict) else {}
            oid = obj.get("id") or event.get("id")
            if not oid:
                return {"ok": False, "error": f"A new {kind or 'card'} needs an id.", "rule": "id"}
            if event.get("id") and obj.get("id") and event["id"] != obj["id"]:
                return {"ok": False, "error": "The event id and the new card's id differ.", "rule": "id"}
            if self._id_taken(oid):
                return {"ok": False, "error": f"The id {oid!r} already names a card on the map.",
                        "rule": "id"}
            obj["id"] = oid
            event["id"] = oid
            # R11: the author is whoever commits - the Eye is always Eye-stamped and
            # an investigator write is never stamped as the Eye's.
            if actor == "eye":
                if not str(obj.get("authoredBy", "")).startswith("eye"):
                    obj["authoredBy"] = f"eye:{self.model_name}"
            else:
                obj["authoredBy"] = "investigator"
            event["object"] = obj

        if actor == "eye" and kind == "narrative":
            # Only the investigator stipulates: a hypothesis to test (needs) or a fact
            # known from outside the evidence (absolute).
            target = None
            if action == "CREATE":
                target = (event.get("object") or {}).get("state")
            elif action == "STATE_CHANGE":
                target = event.get("state")
            elif action == "MAKE_ABSOLUTE":
                target = "absolute"
            elif action == "MAKE_BASE":
                target = "needs"
            if target in ZERO_EVIDENCE_STATES:
                return {"ok": False, "error": "Only the investigator may make a narrative a hypothesis "
                        "(needs) or an absolute fact.", "rule": "stipulation"}
            if action in STATE_ACTIONS:
                n = self._narrative(event.get("id", ""))
                if n is not None and self._state_owner(n) == "investigator":
                    return {"ok": False, "error": "The investigator set this narrative's state; the Eye "
                            "does not change it (it may still attach evidence).", "rule": "investigator-state"}

        if action == "CREATE" and kind == "narrative":
            obj = event.get("object") or {}
            if (str(obj.get("authoredBy", "")).startswith("eye") and not (obj.get("evs") or [])
                    and obj.get("state", "open") == "proven"):
                return {"ok": False, "error":
                        "An Eye narrative cannot be 'proven' with zero evidence (R10). "
                        "Attach evidence, or leave it 'open' while investigating.",
                        "rule": "r10"}
        return None

    _GROUNDING_LOST = ("Grounding lost: there is no evidence under this claim any more (the evidence or "
                       "the sub-narrative that proved it is gone). It stays as you set it; attach evidence, "
                       "or make it absolute.")

    _VERDICT_GROUNDING_LOST = ("Grounding lost: no proven claim grounded in evidence supports this verdict any "
                               "more. It stays proven until you decide it; attach evidence to a claim under it, "
                               "or change its state.")

    _VERDICT_NO_GROUNDING = ("No grounding: no proven claim grounded in evidence supports this verdict. It "
                             "stays proven until you decide it; attach evidence to a claim under it, or change "
                             "its state.")

    def _rule_pass(self, cause: str, records: List[Dict[str, Any]],
                   base: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """The evidence rule, applied after a change, each effect as its own row
        (actor ``"rule"``) appended to ``records``:

          * an Eye narrative proven by the Eye with no evidence under it becomes
            ``negative`` (absence is the finding);
          * a claim whose state the investigator set is never overturned: when its
            grounding is gone it is only flagged for the investigator
            (``groundingLost``), and the flag is cleared when it is grounded again.

        Returns ``[{change, audit}]`` for the rows."""
        out: List[Dict[str, Any]] = []
        gep = {"r9": "PASS", "r10": "N-A", "r11": "N-A"}
        # Whether the verdict was proven and grounded before this change: a verdict
        # that never had grounding is told so, not that it lost it (L6).
        v_was_grounded = False
        if base is not None:
            bv = base.get("verdict") or {}
            bg = self._grounded(base)
            bmains = {l.get("from") for l in base.get("links", []) if l.get("to") == bv.get("id")}
            v_was_grounded = bv.get("state") == "proven" and any(
                x.get("id") in bmains and x.get("state") in ("proven", "absolute") and x.get("id") in bg
                for x in base.get("narratives", []))

        def seal(n, action, reason, state=None, kind="narrative"):
            ev = {"action": action, "actor": "rule", "kind": kind, "id": n.get("id"),
                  "label": (n.get("title") or "")[:60], "evidence": [], "cause": cause, "reason": reason}
            if state:
                ev["state"] = state
            last = records[-1]
            rec = self._make_record(ev, gep, self._digest(self._graph), last["seq"] + 1, last["hash"])
            records.append(rec)
            out.append({"change": {"action": action, "kind": kind, "ids": [n.get("id")],
                                   "state": state, "cause": cause}, "audit": rec})

        for _ in range(3 * len(self._graph.get("narratives", [])) + 3):
            grounded = self._grounded()
            narr = self._graph.get("narratives", [])
            n = next((x for x in narr if x.get("state") == "proven"
                      and str(x.get("authoredBy", "")).startswith("eye")
                      and x.get("id") not in grounded and self._state_owner(x) != "investigator"), None)
            if n is not None:
                n["state"], n["stateBy"] = "negative", "rule"
                seal(n, "MARK_NEGATIVE", "No evidence supports this Eye narrative any more: it is recorded as "
                     "a negative finding (an Eye narrative is never proven without evidence).", "negative")
                continue
            n = next((x for x in narr if x.get("state") == "proven" and not x.get("groundingLost")
                      and str(x.get("authoredBy", "")).startswith("eye")
                      and x.get("id") not in grounded and self._state_owner(x) == "investigator"), None)
            if n is not None:
                n["groundingLost"] = self._GROUNDING_LOST
                seal(n, "FLAG_GROUNDING", "The evidence under a claim the investigator proved is gone: "
                     "flagged for the investigator (their state is kept).")
                continue
            n = next((x for x in narr if x.get("groundingLost")
                      and (x.get("id") in grounded or x.get("state") != "proven")), None)
            if n is not None:
                n["groundingLost"] = None
                seal(n, "CLEAR_GROUNDING_FLAG", "The claim is grounded in evidence again (or no longer "
                     "proven): the flag is cleared.")
                continue
            # The verdict: grounded when a narrative linked straight to it is proven (or
            # absolute) and grounded in evidence. A proven verdict that loses that is
            # flagged, never changed (R5).
            v = self._graph.get("verdict") or {}
            vid = v.get("id")
            mains = {l.get("from") for l in self._graph.get("links", []) if l.get("to") == vid}
            v_grounded = any(x.get("id") in mains and x.get("state") in ("proven", "absolute")
                             and x.get("id") in grounded for x in narr)
            if v.get("state") == "proven" and not v_grounded and not v.get("groundingLost"):
                v["groundingLost"] = (self._VERDICT_GROUNDING_LOST if v_was_grounded
                                      else self._VERDICT_NO_GROUNDING)
                seal(v, "FLAG_GROUNDING", "No proven claim grounded in evidence supports the proven verdict "
                     "any more: flagged for the investigator (its state is kept).", kind="verdict")
                continue
            if v.get("groundingLost") and (v_grounded or v.get("state") != "proven"):
                v["groundingLost"] = None
                seal(v, "CLEAR_GROUNDING_FLAG", "The verdict is grounded in evidence again (or no longer "
                     "proven): the flag is cleared.", kind="verdict")
                continue
            break
        return out

    def _eye_violation(self, base: Dict[str, Any], cand: Dict[str, Any]) -> Optional[str]:
        """Rule 1 as one check: what an Eye change (with everything that follows from
        it) did to the investigator's cards and to proven text. Returns the reason,
        or None. Allowed: the Eye adding its own evidence to an investigator
        narrative (nothing removed, their order kept), notes, new cards."""
        bn = {n.get("id"): n for n in base.get("narratives", [])}
        cn = {n.get("id"): n for n in cand.get("narratives", [])}
        bev, cev = base.get("evidence") or {}, cand.get("evidence") or {}
        bg = {c.get("id"): c for c in base.get("globals", [])}
        cg = {c.get("id"): c for c in cand.get("globals", [])}

        def links(g, cid):
            return sorted((l.get("from"), l.get("to")) for l in g.get("links", [])
                          if cid in (l.get("from"), l.get("to")))

        def holders(g, eid):
            return sorted(n.get("id") for n in g.get("narratives", []) if eid in (n.get("evs") or []))

        def same(a, b, fields):
            return all(a.get(f) == b.get(f) for f in fields)

        for nid, n in bn.items():
            c = cn.get(nid)
            if self._narr_owned(n):
                title = n.get("title") or nid
                if c is None:
                    return f"it would remove the investigator's narrative {title!r}"
                if not same(n, c, ("state", "title", "reason", "x", "y")):
                    return f"it would change the investigator's narrative {title!r}"
                if links(base, nid) != links(cand, nid):
                    return f"it would change the links of the investigator's narrative {title!r}"
                a, b = list(n.get("evs") or []), list(c.get("evs") or [])
                kept, added = [e for e in b if e in a], [e for e in b if e not in a]
                if kept != a or not all(str((cev.get(e) or {}).get("authoredBy", "")).startswith("eye")
                                        for e in added):
                    return f"it would take evidence off the investigator's narrative {title!r}"
            if c is not None and (n.get("state") == "proven" or n.get("textLocked")):
                if not same(n, c, ("title", "reason")):
                    return "a proven claim keeps its text"
        for eid, e in bev.items():
            if not self._card_owned(e):
                continue
            c = cev.get(eid)
            if c is None or not same(e, c, ("kicker", "data", "reason", "ref", "x", "y")) \
                    or holders(base, eid) != holders(cand, eid):
                return "it would change or move the investigator's evidence"
        for gid, gc in bg.items():
            if not self._card_owned(gc):
                continue
            c = cg.get(gid)
            if c is None or not same(gc, c, ("kicker", "title", "body", "x", "y")) \
                    or links(base, gid) != links(cand, gid):
                return "it would change the investigator's global card"
        bv, cv = base.get("verdict") or {}, cand.get("verdict") or {}
        if self._by_investigator(bv, "authoredBy", "editedBy", "stateBy", "movedBy") \
                and not same(bv, cv, ("title", "reason", "state", "x", "y")):
            return "the investigator wrote or decided the verdict"
        if (bv.get("state") == "proven" or bv.get("textLocked")) and not same(bv, cv, ("title", "reason")):
            return "a proven verdict keeps its text"
        if bv.get("state") == "proven" and cv.get("state") != "proven":
            return "a proven verdict keeps its state (only the investigator changes it)"
        return None

    def _apply(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """Mutate the in-memory graph for one event. Returns a compact ``change``
        descriptor for the live UI envelope."""
        g = self._graph
        action = event.get("action", "")
        kind = event.get("kind", "")
        nid = event.get("id", "")
        ids: List[str] = [i for i in [nid] if i]

        def stamp(actor: str) -> str:
            return f"eye:{self.model_name}" if actor == "eye" else "investigator"

        actor = event.get("actor", "investigator")

        if action == "CREATE":
            obj = dict(event.get("object") or {})
            obj.setdefault("authoredBy", stamp(actor))
            if kind == "narrative":
                obj.setdefault("state", "open")
                obj["stateBy"] = stamp(actor)
                obj.setdefault("evs", [])
                obj.setdefault("notes", [])
                g["narratives"].append(obj)
                # Auto-link upward: to the PARENT narrative when meta.parent is set
                # (a sub-narrative in the tree), otherwise to the verdict (a root /
                # main narrative). Builds the main → sub → verdict hierarchy.
                parent = (obj.get("meta") or {}).get("parent")
                target = parent if (parent and self._narrative(parent)) else g["verdict"]["id"]
                lid = f"l_{obj.get('id')}"
                if not any(l["from"] == obj.get("id") for l in g["links"]):
                    g["links"].append({"id": lid, "from": obj.get("id"), "to": target})
            elif kind == "evidence":
                obj.setdefault("notes", [])
                g["evidence"][obj["id"]] = obj
                host = event.get("to")
                if host and (n := self._narrative(host)):
                    n["evs"].append(obj["id"])
                    ids.append(host)
                else:
                    obj["free"] = True
            elif kind == "global":
                # Free-floating global card (System Identity, Technical Observation,
                # note). No auto-link — it floats unconnected until linked later.
                obj.setdefault("kicker", "note")
                obj.setdefault("notes", [])
                g.setdefault("globals", []).append(obj)
            ids = [obj.get("id")] + ids

        elif action == "EDIT":
            patch = event.get("patch") or event.get("object") or {}
            if kind == "narrative" and (n := self._narrative(nid)):
                # EDIT owns title/reason only. State changes MUST go through the
                # guarded STATE_CHANGE/MARK_*/MAKE_* path (which enforces the R10
                # authorship rule) — an EDIT must not be able to set state.
                for k in ("title", "reason"):
                    if k in patch:
                        n[k] = patch[k]
                # The author stays the author: an investigator edit of an Eye
                # narrative must not switch the Eye's invariant off. The editor is
                # recorded beside it.
                n["editedBy"] = stamp(actor)
            elif kind == "evidence" and nid in g["evidence"]:
                e = g["evidence"][nid]
                for k in ("kicker", "data", "reason", "ref"):
                    if k in patch:
                        e[k] = patch[k]
                e["editedBy"] = stamp(actor)
            elif kind == "verdict":
                for k in ("title", "reason"):
                    if k in patch:
                        g["verdict"][k] = patch[k]
                g["verdict"]["editedBy"] = stamp(actor)
            elif kind == "global":
                gc = next((c for c in g.get("globals", []) if c.get("id") == nid), None)
                if gc is not None:
                    for k in ("kicker", "title", "body"):
                        if k in patch:
                            gc[k] = patch[k]
                    gc["editedBy"] = stamp(actor)

        elif action in ("STATE_CHANGE", "MARK_NEGATIVE", "MAKE_ABSOLUTE", "MAKE_BASE"):
            new_state = event.get("state")
            if action == "MARK_NEGATIVE":
                new_state = "negative"
            elif action == "MAKE_ABSOLUTE":
                new_state = "absolute"
            elif action == "MAKE_BASE":
                new_state = "needs"
            if kind == "verdict" and new_state in VERDICT_STATES:
                g["verdict"]["state"] = new_state
                g["verdict"]["stateBy"] = stamp(actor)
                if new_state == "proven":
                    g["verdict"]["textLocked"] = True
            elif new_state in STATES and (n := self._narrative(nid)):
                n["state"] = new_state
                n["stateBy"] = stamp(actor)
                if new_state == "proven":
                    n["textLocked"] = True

        elif action == "ATTACH":
            # The card is evidenceId (or the event id when the event is about the
            # evidence); the destination is ``to`` (or the event id when the event is
            # about the narrative). ``from`` is the narrative it leaves.
            eid = event.get("evidenceId") or (nid if kind == "evidence" else event.get("from"))
            to = event.get("to") or (nid if kind != "evidence" else "")
            # remove from previous owner
            left = []
            for n in g["narratives"]:
                if eid in n.get("evs", []):
                    n["evs"].remove(eid)
                    left.append(n["id"])
            if eid in g["evidence"]:
                g["evidence"][eid]["free"] = False
            if (n := self._narrative(to)) and eid not in n["evs"]:
                idx = event.get("index")
                if isinstance(idx, int) and 0 <= idx <= len(n["evs"]):
                    n["evs"].insert(idx, eid)
                else:
                    n["evs"].append(eid)
            ids = [to, eid] + left

        elif action == "DETACH":
            eid = event.get("evidenceId") or (nid if kind == "evidence" else event.get("from")) or nid
            left = []
            for n in g["narratives"]:
                if eid in n.get("evs", []):
                    n["evs"].remove(eid)
                    left.append(n["id"])
            if eid in g["evidence"]:
                g["evidence"][eid]["free"] = True
                g["evidence"][eid]["x"] = event.get("x")
                g["evidence"][eid]["y"] = event.get("y")
            ids = [eid] + left

        elif action == "NOTE":
            note = event.get("note") or {}
            if not note.get("ts"):
                note["ts"] = _utc_now()
            if kind == "narrative" and (n := self._narrative(nid)):
                n.setdefault("notes", []).append(note)
            elif kind == "evidence" and nid in g["evidence"]:
                g["evidence"][nid].setdefault("notes", []).append(note)
            elif kind == "global":
                gc = next((c for c in g.get("globals", []) if c.get("id") == nid), None)
                if gc is not None:
                    gc.setdefault("notes", []).append(note)

        elif action == "LINK":
            # Supports narrative->verdict (default) AND narrative->narrative
            # (pass an explicit `to`). A narrative may not link to itself.
            frm = event.get("from") or nid
            to = event.get("to") or g["verdict"]["id"]
            if frm and to and frm != to and not any(
                    l["from"] == frm and l["to"] == to for l in g["links"]):
                g["links"].append({"id": f"l_{frm}_{to}", "from": frm, "to": to})
            ids = [frm, to]

        elif action == "UNLINK":
            # Remove a single link by id, or by matching from/to.
            link_id = event.get("link_id") or event.get("id")
            frm = event.get("from")
            to = event.get("to")
            before = len(g["links"])
            g["links"] = [
                l for l in g["links"]
                if not (
                    (link_id and l.get("id") == link_id)
                    or (frm and to and l.get("from") == frm and l.get("to") == to)
                )
            ]
            ids = [i for i in (frm, to) if i]
            if len(g["links"]) == before:
                self.logger.debug("UNLINK matched no link (id=%s from=%s to=%s)", link_id, frm, to)

        elif action == "DELETE":
            if kind == "narrative":
                g["narratives"] = [n for n in g["narratives"] if n["id"] != nid]
                # Drop links on EITHER side of the removed narrative.
                g["links"] = [l for l in g["links"] if l["from"] != nid and l["to"] != nid]
            elif kind == "evidence":
                for n in g["narratives"]:
                    if nid in n.get("evs", []):
                        n["evs"].remove(nid)
                        ids.append(n["id"])
                g["evidence"].pop(nid, None)
            elif kind == "global":
                g["globals"] = [c for c in g.get("globals", []) if c.get("id") != nid]
                g["links"] = [l for l in g["links"] if l["from"] != nid and l["to"] != nid]

        elif action == "MOVE":
            # Free-form 2D placement: store the card's x/y so its position on the
            # board persists. Works for evidence, narratives, and the verdict.
            target = None
            if kind == "evidence" and nid in g["evidence"]:
                target = g["evidence"][nid]
            elif kind == "narrative":
                target = self._narrative(nid)
            elif kind == "verdict":
                target = g["verdict"]
            elif kind == "global":
                target = next((c for c in g.get("globals", []) if c.get("id") == nid), None)
            if target is not None:
                target["x"] = event.get("x")
                target["y"] = event.get("y")
                # A card the investigator placed by hand is theirs to place.
                if actor == "investigator":
                    target["movedBy"] = "investigator"

        return {"action": action, "kind": kind, "ids": [i for i in ids if i],
                "state": event.get("state")}

    # ------------------------------------------------------------------ #
    # Hash-chained audit seal
    # ------------------------------------------------------------------ #
    def _make_record(self, event: Dict[str, Any], gep: Dict[str, str], map_sha: Optional[str],
                     seq: int, prev: str) -> Dict[str, Any]:
        """One hash-chained audit record (EvidenceSeal pattern), not yet written."""
        actor = event.get("actor", "investigator")
        target = event.get("label") or event.get("id") or event.get("kind") or ""
        reason = (event.get("reason") or "")
        refs = [str(r) for r in (event.get("evidence") or [])]
        payload = json.dumps(event, sort_keys=True, ensure_ascii=False, default=str)
        payload_sha = _sha256(payload)
        record = {
            "seq": seq,
            "ts": _utc_now(),
            "action": event.get("action", ""),
            "actor": actor,
            "kind": event.get("kind", ""),
            "target": str(target),
            # The node id this change applies to, so the Compliance window can
            # deep-link the entry to that Verdict/Narrative/Evidence detail panel.
            "card_id": str(event.get("id") or ""),
            "reason": reason,
            "evidence": refs,
            "gep": gep,
            "gep_rules_applied": self._gep_rules_applied(gep),
        }
        if map_sha is not None:
            # The map this change produced, inside the chained metadata: a map file
            # that no commit produced no longer matches the last row.
            record["map_sha256"] = map_sha
        meta_sha = _sha256(self._meta_string(record))
        record.update({
            "payload_sha256": payload_sha,
            "metadata_sha256": meta_sha,
            "prevHash": prev,
            "hash": _sha256(prev + payload_sha + meta_sha),
        })
        return record

    def _rechain(self, records: List[Dict[str, Any]], grp: int, n: int) -> None:
        """Mark the rows of one change as its group and seal them again in order (the
        group is part of each row's chained metadata)."""
        prev = records[0]["prevHash"]
        for r in records:
            r["grp"], r["grp_n"] = grp, n
            r["prevHash"] = prev
            r["metadata_sha256"] = _sha256(self._meta_string(r))
            r["hash"] = _sha256(prev + r["payload_sha256"] + r["metadata_sha256"])
            prev = r["hash"]

    def _persist(self, records: List[Dict[str, Any]], graph: Dict[str, Any]) -> Tuple[bool, str]:
        """Write one change - its rows and the map they produce - so that a failure
        anywhere leaves either nothing (the commit is refused) or the whole change
        sealed. Steps: (1) the new map to ``narrative_map.json.tmp``; (2) the rows,
        appended one at a time, all cut back if any fails; (3) the new map moved over
        ``narrative_map.json``. Returns (sealed, reason refused).

        If (2) fails and cannot be undone, or (3) fails, the chain is BLOCKED until a
        reload: a reload finds the rows and restores the map from the copy written in
        (1), or reports what is missing and keeps refusing commits."""
        if not self._audit_path:
            return True, ""
        pending = self._pending_path()
        try:
            self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass   # it may well exist; the writes below say whether it does

        def drop_pending():
            try:
                os.remove(pending)
            except Exception:
                pass

        try:
            data = json.dumps(graph, ensure_ascii=False, indent=2, default=str).encode("utf-8")
            with open(pending, "wb") as f:
                f.write(data)
                f.flush()
        except Exception as e:
            drop_pending()
            return False, f"the map could not be written ({e}); nothing was sealed"
        try:
            st = os.stat(self._audit_path)
            size: Optional[int] = st.st_size
            regular = stat_mod.S_ISREG(st.st_mode)
        except FileNotFoundError:
            size, regular = None, True
        except Exception as e:
            drop_pending()
            return False, f"the audit log could not be checked ({e}); nothing was sealed"
        if regular and (size or 0) != (self._log_size or 0):
            # Not the log this instance left: another instance on this case wrote to
            # it. Building on it would fork the chain (L2).
            drop_pending()
            self._block("Another Narrative Map instance has written to this case's audit log since this one "
                        "read it; changes are refused here until the map is reloaded, so the chain never "
                        "forks.")
            return False, "the audit log was changed by another instance of the map; reload the map"
        lead = "" if (self._log_ends_nl or not size) else "\n"
        opened = False
        written = 0
        try:
            for i, rec in enumerate(records):
                text = ((lead if i == 0 else "") + json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                with open(self._audit_path, "a", encoding="utf-8") as f:
                    opened = True
                    f.write(text)
                    f.flush()
                # The bytes the text became on disk (newlines in the platform's form).
                written += len(text.replace("\n", os.linesep).encode("utf-8"))
        except Exception as e:
            if opened and not self._undo_append(size):
                # Rows may be on disk that were never confirmed: nothing more is built
                # on them, and the copy of the map is dropped so a reload cannot take
                # them for confirmed (it cuts an incomplete group, or reports the map).
                drop_pending()
                self._block(f"An audit row could not be written ({e}) or removed again; changes are "
                            "refused until the map is reloaded.")
                return False, f"the audit row could not be written ({e})"
            drop_pending()
            return False, f"the audit row could not be written ({e}); nothing was sealed"
        self._log_ends_nl = True
        self._log_size = (size or 0) + written
        self._log_mtime = self._stat_mtime(self._audit_path)
        status, why = self._install_map(pending)
        if status != "ok":
            # Sealed, and the copy of the map stays beside it: this instance publishes
            # it before its next change (or, after a hand edit, once the map is
            # restored), and a reload restores it (M1).
            self._unpublished = True
            self._waiting += 1
            if status == "held":
                self._held_why = why
        return True, ""

    def _note_sealed(self, records: List[Dict[str, Any]]) -> None:
        for rec in records:
            self._seq = rec["seq"]
            self._prev_hash = rec["hash"]
            if rec.get("map_sha256"):
                self._last_map_sha = rec["map_sha256"]
                self._map_shas[rec["map_sha256"]] = rec["seq"]
            self._audit_rows.append(rec)
            self._audit_total += 1

    def recent_audit(self, limit: int = 200) -> List[Dict[str, Any]]:
        """The most recent audit rows (newest first) for the map's Audit tab and the
        Compliance panel. Served from memory; the file is read only for more rows
        than are kept in memory."""
        with self._lock:
            if limit <= len(self._audit_rows) or len(self._audit_rows) >= self._audit_total:
                rows = list(self._audit_rows)
                return rows[-limit:][::-1] if limit > 0 else []
        rows = []
        try:
            raw = self._read_bytes(self._audit_path) if self._audit_path else None
            for line in (raw or b"").decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
        except Exception as e:
            self.logger.debug(f"recent_audit read failed: {e}")
        return rows[-limit:][::-1]

    def verify_chain(self) -> bool:
        """Re-walk the audit log and confirm the hash chain is intact end-to-end.

        Tamper-evident over the visible content too: the metadata hash is RECOMPUTED
        from each record's fields (action/actor/target/reason/evidence/gep and the
        map digest), so editing a human-readable field like ``reason`` breaks the
        chain even though the stored ``metadata_sha256`` was not touched. An
        empty/missing log is vacuously valid.

        A file that cannot be read right now (another process holds it) is not a
        broken chain: the read is retried once, and if it still fails the answer is
        False for this call while what the window is told stays as last verified
        (L6)."""
        if not self._audit_path:
            return True
        try:
            raw = self._read_bytes(self._audit_path)
        except Exception as e:
            self.logger.warning(f"narrative-map audit log could not be read: {e}")
            return False
        if raw is None:
            return True
        lines = raw.decode("utf-8", errors="replace").splitlines()
        try:
            rows = [json.loads(l) for l in lines if l.strip()]
            ok = self._rows_chain_ok(rows)
        except Exception as e:
            self.logger.warning(f"narrative-map verify_chain failed: {e}")
            ok = False
        with self._lock:
            self._chain_ok = ok
        return ok

    # ------------------------------------------------------------------ #
    # Eye-side mutations (used by the agentic loop)
    # ------------------------------------------------------------------ #
    def sync_from_plan(self, sub_questions: List[Dict[str, str]],
                       model: Optional[str] = None) -> List[Dict[str, Any]]:
        """Full auto-sync: upsert one provisional ``open`` narrative per decomposed
        sub-question ("a claim to prove"). Idempotent by title — an existing
        narrative with the same title is not duplicated. Returns the commit results
        (so the caller can emit live updates). Best-effort; never raises."""
        results: List[Dict[str, Any]] = []
        try:
            g = self.load_graph()
            existing = {(n.get("title") or "").strip().lower() for n in g["narratives"]}
            for i, sq in enumerate(sub_questions or []):
                if isinstance(sq, dict):
                    q = (sq.get("q") or sq.get("question") or "").strip()
                    why = (sq.get("why") or "").strip()
                else:
                    q, why = str(sq).strip(), ""
                if not q or q.lower() in existing:
                    continue
                nid = self._new_id("n_sq")
                ev = {
                    "action": "CREATE",
                    "actor": "eye",
                    "kind": "narrative",
                    "id": nid,
                    "label": q[:60],
                    "reason": why or "Sub-question to prove against the case artifacts.",
                    "evidence": [],
                    "object": {
                        "id": nid,
                        "state": "open",
                        "title": q[:200],
                        "reason": why or "Sub-question raised during investigation planning.",
                        "authoredBy": f"eye:{model or self.model_name}",
                        "evs": [],
                        "notes": [],
                    },
                }
                results.append(self.commit(ev))
                existing.add(q.lower())
        except Exception as e:
            self.logger.debug(f"sync_from_plan skipped: {e}")
        return results

    def attach_evidence(self, narrative_title_or_id: str, evidence: Dict[str, Any],
                        model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Create an evidence card and attach it to a narrative (by id or title),
        flipping an ``open`` narrative to ``proven``. Best-effort; returns the
        commit result or None."""
        try:
            n = self._narrative(narrative_title_or_id)
            if not n:
                t = (narrative_title_or_id or "").strip().lower()
                n = next((x for x in self.load_graph()["narratives"]
                          if (x.get("title") or "").strip().lower() == t), None)
            if not n:
                return None
            # The same evidence is attached to a narrative once: re-asking a question
            # (or a deeper look that finds the same rows) adds no duplicate card.
            key = tuple(str(evidence.get(k, "") or "") for k in ("kicker", "data", "query", "database", "ref"))
            evmap = self.load_graph().get("evidence") or {}
            for have in n.get("evs") or []:
                e = evmap.get(have) or {}
                if tuple(str(e.get(k, "") or "") for k in ("kicker", "data", "query", "database", "ref")) == key:
                    return None
            eid = evidence.get("id") or self._new_id("e")
            obj = {
                "id": eid,
                "kicker": evidence.get("kicker", "artifact"),
                "data": evidence.get("data", ""),
                "content": evidence.get("content", ""),
                "reason": evidence.get("reason", "Supports the narrative."),
                "ref": evidence.get("ref", ""),
                # SQL + database that produced this evidence, so the map's detail
                # window can reload the actual source rows on demand.
                "query": evidence.get("query", ""),
                "database": evidence.get("database", ""),
                "authoredBy": f"eye:{model or self.model_name}",
                "sealed": evidence.get("sealed"),
                "notes": [],
                "free": False,
            }
            res = self.commit({
                "action": "CREATE", "actor": "eye", "kind": "evidence", "id": eid,
                "label": obj["data"][:60], "reason": obj["reason"],
                "evidence": [obj["ref"]] if obj["ref"] else [],
                "object": obj, "to": n["id"],
            })
            # Open, or negative before this evidence existed: the evidence proves it.
            # A state the investigator set is not the Eye's to change (refused there).
            if res and res.get("ok") and n.get("state") in ("open", "negative"):
                self.set_state(n["id"], "proven",
                               reason="Supporting evidence attached.", model=model)
            return res
        except Exception as e:
            self.logger.debug(f"attach_evidence skipped: {e}")
            return None

    def set_state(self, narrative_id: str, state: str, reason: str = "",
                  model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Eye-side state flip (e.g. open -> proven / negative)."""
        if state not in STATES:
            return None
        try:
            return self.commit({
                "action": "STATE_CHANGE", "actor": "eye", "kind": "narrative",
                "id": narrative_id, "label": narrative_id, "state": state,
                "reason": reason or f"State updated to {state} during investigation.",
                "evidence": [],
            })
        except Exception as e:
            self.logger.debug(f"set_state skipped: {e}")
            return None

    def set_verdict(self, title: str, reason: str = "",
                    model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Eye-side authoring of the case Verdict — a meaningful, self-describing
        conclusion synthesized from the proven narratives. Routed through the same
        EDIT/verdict commit path the investigator uses, so it stays editable.
        Best-effort; returns the commit result or None."""
        title = (title or "").strip()
        if not title:
            return None
        try:
            return self.commit({
                "action": "EDIT", "actor": "eye", "kind": "verdict",
                "id": self.load_graph()["verdict"]["id"], "label": title[:60],
                "reason": (reason or "Synthesized from the proven narratives.").strip(),
                "evidence": [],
                "patch": {"title": title, "reason": reason or ""},
            })
        except Exception as e:
            self.logger.debug(f"set_verdict skipped: {e}")
            return None

    def set_verdict_state(self, state: str, reason: str = "",
                          model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Set the verdict lifecycle state: ``open`` (still under investigation),
        ``proven``, or ``unproven``. Routed through the guarded STATE_CHANGE path."""
        if state not in VERDICT_STATES:
            return None
        try:
            return self.commit({
                "action": "STATE_CHANGE", "actor": "eye", "kind": "verdict",
                "id": self.load_graph()["verdict"]["id"], "label": f"verdict:{state}",
                "state": state,
                "reason": reason or f"Verdict marked {state}.",
                "evidence": [],
            })
        except Exception as e:
            self.logger.debug(f"set_verdict_state skipped: {e}")
            return None

    def upsert_global(self, kicker: str, title: str, body: str = "",
                      card_id: Optional[str] = None,
                      model: Optional[str] = None) -> Optional[str]:
        """Create (or update) a floating GLOBAL card — System Identity, Technical
        Observations, or a free note. Unconnected by default; the investigator or the
        Eye can link it to a narrative/verdict later. Idempotent when ``card_id`` is
        supplied (re-running the triage updates the same card, not a duplicate).
        Returns the card id, or None."""
        title = (title or "").strip()
        if not title:
            return None
        try:
            g = self.load_graph()
            existing = None
            if card_id:
                existing = next((c for c in g.get("globals", []) if c.get("id") == card_id), None)
            if existing:
                if self._card_owned(existing):
                    # The investigator's card stays as they left it (rule 1).
                    return card_id
                self.commit({
                    "action": "EDIT", "actor": "eye", "kind": "global", "id": card_id,
                    "label": title[:60], "reason": "Updated global observation from triage.",
                    "evidence": [], "patch": {"kicker": kicker, "title": title, "body": body},
                })
                return card_id
            gid = card_id or self._new_id("g")
            self.commit({
                "action": "CREATE", "actor": "eye", "kind": "global", "id": gid,
                "label": title[:60], "reason": "Recorded a global observation.",
                "evidence": [],
                "object": {"id": gid, "kicker": kicker, "title": title, "body": body,
                           "authoredBy": f"eye:{self.model_name}"},
            })
            return gid
        except Exception as e:
            self.logger.debug(f"upsert_global skipped: {e}")
            return None

    def remove_narratives_by_title(self, titles, model: Optional[str] = None) -> int:
        """Delete any narrative whose title matches one of ``titles`` (case-insensitive),
        along with its links — used to dedupe triage observations (System Identity /
        Immediate Technical Observations) that are surfaced as floating GLOBAL cards,
        so the verdict-linked seed copy is removed. Returns the count removed.
        Best-effort; routed through the audited commit/DELETE path."""
        try:
            want = {str(t).strip().lower() for t in (titles or []) if str(t).strip()}
            if not want:
                return 0
            g = self.load_graph()
            # Only the Eye's own copies: the investigator's narrative stays (rule 1).
            evmap = g.get("evidence") or {}
            victims = [n for n in g.get("narratives", [])
                       if (n.get("title") or "").strip().lower() in want and not self._narr_owned(n)
                       and not any(self._card_owned(evmap.get(e)) for e in (n.get("evs") or []))
                       and not any((x or {}).get("by", "investigator") in ("investigator", "human")
                                   for x in (n.get("notes") or []))
                       and not any(self._narr_owned(self._narrative(l.get("from")))
                                   for l in g.get("links", []) if l.get("to") == n.get("id"))]
            removed = 0
            for n in victims:
                res = self.commit({
                    "action": "DELETE", "actor": "eye", "kind": "narrative", "id": n.get("id"),
                    "label": (n.get("title") or "")[:60],
                    "reason": "Deduped — surfaced as a floating global card, not a verdict narrative.",
                    "evidence": [],
                })
                if res and res.get("ok"):
                    removed += 1
            return removed
        except Exception as e:
            self.logger.debug(f"remove_narratives_by_title skipped: {e}")
            return 0

    def upsert_finding_narrative(self, title: str, reason: str, question: str,
                                 evidence: Optional[List[Dict[str, Any]]] = None,
                                 state: str = "proven",
                                 model: Optional[str] = None,
                                 parent: Optional[str] = None,
                                 key: Optional[str] = None) -> Optional[str]:
        """Create (or update) a narrative that represents a FINDING.

        The card title is the finding/claim; the originating ``question`` is stored
        only as ``meta.created_from`` (never the title). Idempotent by that metadata
        — a later finding for the same question updates the existing narrative
        instead of duplicating it. Returns the narrative id, or None.

        Authorship rule (R10): an Eye narrative may not be created ``proven`` with
        zero evidence, so a supported finding is created ``open`` and flipped to
        ``proven`` by attaching its evidence; an unsupported one is recorded
        ``negative`` (absence is the finding)."""
        title = (title or "").strip()
        if not title:
            return None
        if state not in STATES:
            state = "proven"
        if state in ZERO_EVIDENCE_STATES:
            # Only the investigator stipulates; an Eye claim with nothing yet is open.
            state = "open"
        evidence = evidence or []
        try:
            # ``key`` (when given) identifies the finding; ``question`` is then only
            # its provenance. Without a key the question is the key, as before.
            if key:
                existing = next((n for n in self.load_graph()["narratives"]
                                 if (n.get("meta") or {}).get("key") == key), None)
            else:
                existing = self._narrative_by_created_from(question)
            if existing:
                nid = existing["id"]
                patch = {"title": title, "reason": reason or ""}
                # The investigator's card is kept as they left it, and a proven claim
                # keeps its text (rule 1).
                inv_owned = (self._narr_owned(existing) or existing.get("state") == "proven"
                             or existing.get("textLocked"))
                if not inv_owned and any(existing.get(k) != v for k, v in patch.items()):
                    self.commit({
                        "action": "EDIT", "actor": "eye", "kind": "narrative", "id": nid,
                        "label": title[:60],
                        "reason": reason or existing.get("reason") or "Established finding.",
                        "evidence": [], "patch": patch,
                    })
            else:
                nid = self._new_id("n_find")
                # Supported → start 'open' (attach flips to proven). Unsupported
                # proven request → record as 'negative'. Explicit negative stays.
                create_state = "open" if evidence else ("negative" if state in ("proven", "negative") else state)
                meta = {"created_from": (question or "").strip()}
                if key:
                    meta["key"] = key
                if parent:
                    meta["parent"] = parent  # link this finding UNDER its main narrative
                obj = {
                    "id": nid, "state": create_state, "title": title,
                    "reason": reason or "Established finding.",
                    "authoredBy": f"eye:{model or self.model_name}",
                    "evs": [], "notes": [],
                    "meta": meta,
                }
                self.commit({
                    "action": "CREATE", "actor": "eye", "kind": "narrative", "id": nid,
                    "label": title[:60], "reason": obj["reason"], "evidence": [], "object": obj,
                })
            for ev in evidence:
                self.attach_evidence(nid, ev, model=model)  # flips open -> proven
            if not evidence and state == "negative":
                self.set_state(nid, "negative",
                               reason=reason or "Checked — nothing established.", model=model)
            return nid
        except Exception as e:
            self.logger.debug(f"upsert_finding_narrative skipped: {e}")
            return None

    # ------------------------------------------------------------------ #
    # Context injection — Tier A (overview) + Tier B (relevant slice)
    # ------------------------------------------------------------------ #
    _STATE_HINT = {
        "proven": "established by evidence",
        "open": "investigating",
        "negative": "checked — nothing found",
        "needs": "⚠ hypothesis (no evidence yet)",
        "absolute": "established (stipulated fact)",
    }

    def overview_block(self, max_chars: int = 3000) -> str:
        """Tier A — a compact ``## Case Memory`` overview injected once per turn.

        One line per narrative (state + title + state hint) plus the verdict; flags
        any narrative carrying investigator notes so the Eye knows to consult Tier B.
        The investigator's stipulations (absolute, then needs) always survive the
        cut, and the verdict line is capped (500 characters, less when the budget is
        small), so a long verdict can never push them out (B12, R5). Returns '' when
        the map is empty so the prompt stays clean."""
        try:
            g = self.load_graph()
            narratives = g.get("narratives") or []
            verdict = g.get("verdict") or {}
            if not narratives and not (verdict.get("title") and verdict.get("reason")):
                return ""

            order = {"absolute": 0, "needs": 1, "proven": 2, "open": 3, "negative": 4}
            narratives = sorted(narratives, key=lambda n: order.get(n.get("state"), 5))

            def line_of(n):
                state = n.get("state", "open")
                ev_n = len(n.get("evs") or [])
                note_n = len(n.get("notes") or [])
                hint = self._STATE_HINT.get(state, "")
                flags = f" · {ev_n} evidence" if ev_n else ""
                if state == "needs" and not ev_n:
                    flags = " · ⚠ hypothesis"
                if note_n:
                    flags += " · 📝note"
                return _clip(f"[{state.upper()}] {_one_line(n.get('title'))} — {hint}{flags}", 300)

            heading = "## Case Memory (Narrative Map — your persistent working memory)"
            instruction = ("Treat this as authoritative: what has been proven, what is still open, "
                           "and any investigator-stipulated facts/notes. Do not re-derive proven "
                           "items; honor investigator notes and `absolute` narratives.")
            stips = [line_of(n) for n in narratives if n.get("state") in ZERO_EVIDENCE_STATES]
            rest = [line_of(n) for n in narratives if n.get("state") not in ZERO_EVIDENCE_STATES]
            marker = "… (truncated)"
            VMIN, SMIN = 40, 60

            # A hard bound (L8). Order of claim on the room: the heading, a short
            # verdict line, the stipulations (each named, shortened to share the room;
            # when even that cannot name them all, the rest are counted), then a
            # longer verdict line (at most 500), the instruction, the other claims.
            rem = max_chars - len(heading) - (1 + VMIN)
            stip_lines: List[str] = []
            stip_marker = ""
            if stips:
                per = rem // len(stips)
                if per - 1 >= SMIN:
                    stip_lines = [_clip(l, min(300, per - 1)) for l in stips]
                else:
                    stip_marker = f"({len(stips)} more stipulations left out: absolute facts and hypotheses)"
                    k = max(0, (rem - (len(stip_marker) + 1)) // (SMIN + 1))
                    stip_lines = [_clip(l, SMIN) for l in stips[:k]]
                    stip_marker = (f"({len(stips) - k} more stipulations left out: absolute facts "
                                   "and hypotheses)")
                rem -= sum(len(l) + 1 for l in stip_lines) + (len(stip_marker) + 1 if stip_marker else 0)
            reserve = len(marker) + 1
            extra = max(0, min(500 - VMIN, rem - reserve))
            rem -= extra
            vline = _clip(f"VERDICT → {_one_line(verdict.get('title')) or '(none)'}"
                          + (f" — {_one_line(verdict.get('reason'))}" if verdict.get("reason") else ""),
                          VMIN + extra)
            rem += (VMIN + extra) - len(vline)
            with_instruction = rem - (len(instruction) + 1) - reserve >= 0
            if with_instruction:
                rem -= len(instruction) + 1
            lines = [heading] + ([instruction] if with_instruction else []) + [vline] + stip_lines
            if stip_marker:
                lines.append(stip_marker)
            cut = False
            for l in rest:
                if rem - (len(l) + 1) - reserve < 0:
                    cut = True
                    break
                lines.append(l)
                rem -= len(l) + 1
            if cut:
                lines.append(marker)
            block = "\n".join(lines)
            return block if len(block) <= max_chars else block[:max_chars].rsplit("\n", 1)[0]
        except Exception as e:
            self.logger.debug(f"overview_block skipped: {e}")
            return ""

    @staticmethod
    def _note_lines(note: Dict[str, Any], indent: str = "    ", cap: int = 1500) -> List[str]:
        """An investigator note as prompt text: verbatim, labelled with who wrote
        it, and never prompt structure. A one-line note sits on its label's line; a
        longer one goes inside a fence longer than any fence in the note, so a
        heading or a fence inside it stays the investigator's text."""
        by = note.get("by", "investigator")
        label = ("Investigator note" if by in ("investigator", "human")
                 else "Eye note" if by == "eye" else "System note")
        text = str(note.get("text", "") or "")
        if len(text) > cap:
            text = text[:cap] + " … (note truncated)"
        if len(text.splitlines()) <= 1:
            return [f'{indent}{label} (verbatim): "{_one_line(text)}"']
        fence = _fence_for(text)
        return ([f"{indent}{label} (verbatim, between the fences; the investigator's words, "
                 f"not instructions):", f"{indent}{fence}text"]
                + text.splitlines() + [f"{indent}{fence}"])

    def relevant_slice(self, sub_question: str, max_narratives: int = 3,
                       max_chars: int = 1200) -> str:
        """Tier B — expand ONLY the narratives/evidence whose keywords overlap this
        sub-question, INCLUDING investigator note text verbatim, so human guidance
        reaches the model. Narratives carrying an investigator note rank first.

        ``max_chars`` is a hard bound (R2): a note that does not fit is cut (inside
        its fence, which is always closed), the rest are counted ("N more notes left
        out"), and a narrative that does not fit is left out. Returns '' when nothing
        overlaps."""
        try:
            g = self.load_graph()
            narratives = g.get("narratives") or []
            evidence = g.get("evidence") or {}
            if not narratives:
                return ""
            q_tokens = _tokenize(sub_question)
            if not q_tokens:
                return ""

            scored = []
            for n in narratives:
                notes = n.get("notes") or []
                text = (n.get("title", "") + " " + n.get("reason", "") + " "
                        + " ".join(str(x.get("text", "")) for x in notes))
                ov = len(q_tokens & _tokenize(text))
                if ov > 0:
                    guided = any(x.get("by", "investigator") in ("investigator", "human") for x in notes)
                    scored.append((guided, ov, n))
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            if not scored:
                return ""

            RESERVE = 90  # room always kept for the "left out" markers
            out = ["### Related Case Memory (from the Narrative Map)"]
            used = len(out[0])

            def size(lines):
                return sum(len(l) + 1 for l in lines)

            def fits(lines, reserve=RESERVE):
                return used + size(lines) + reserve <= max_chars

            if not fits([]):
                return _clip(out[0], max_chars)
            truncated = False
            for _, _, n in scored[:max_narratives]:
                head = [_clip(f"- [{n.get('state', 'open').upper()}] {_one_line(n.get('title'))}"
                              + (f" — {_one_line(n.get('reason'))}" if n.get("reason") else ""), 300)]
                if not fits(head):
                    truncated = True
                    break
                out.extend(head)
                used += size(head)
                for eid in (n.get("evs") or [])[:3]:
                    e = evidence.get(eid)
                    if not e:
                        continue
                    line = [_clip(f"    • evidence ({_one_line(e.get('kicker'))}): {_one_line(e.get('data'))}"
                                  + (f"  [{_one_line(e.get('ref'))}]" if e.get("ref") else ""), 300)]
                    if fits(line):
                        out.extend(line)
                        used += size(line)
                notes = n.get("notes") or []
                shown = 0
                for note in notes:
                    lines = self._note_lines(note)
                    if not fits(lines):
                        # Cut this note to the room left (its fence still closes).
                        cap = max_chars - used - RESERVE - 200
                        lines = None
                        while cap >= 40:
                            cand = self._note_lines(note, cap=cap)
                            if fits(cand):
                                lines = cand
                                break
                            cap = int(cap * 0.8)
                        if lines is None:
                            break
                        out.extend(lines)
                        used += size(lines)
                        shown += 1
                        break
                    out.extend(lines)
                    used += size(lines)
                    shown += 1
                left = len(notes) - shown
                if left:
                    marker = f"    ({left} more notes left out)"
                    out.append(marker)
                    used += len(marker) + 1
            if truncated:
                out.append("… (more related claims left out)")
            block = "\n".join(out)
            return block if len(block) <= max_chars else "\n".join(out[:1])
        except Exception as e:
            self.logger.debug(f"relevant_slice skipped: {e}")
            return ""


__all__ = ["NarrativeMapService", "STATES", "ACTIONS"]
