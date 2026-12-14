"""
Round DM, round 10 - from the review of dm 2d5dd40. Locked with DM-LOCK10.sha256;
the contract is DM-TEST-CONTRACT-R10.md. Every test here fails on 2d5dd40.

  1   a read made without the case lock never reports tampering from a stale log;
      sharing violations (a real share-mode-0 holder, as Python's open() sees them)
      are told from a lock that can never be opened
  2   a hand edit made while a sealed change waits to be published is detected,
      kept aside and reported, and the waiting change is not lost
  3   after a refusal for a chain that does not verify, restoring the log lets the
      SAME instance commit again
  LOWs: the sharing wait really happens and its words are not "read-only"; a read
      without the lock writes nothing; the waiting count follows another instance's
      publish; an older sealed map put back is "stale", not "changed outside"

The holders are this process's own share-mode-0 handles (kernel32.CreateFileW), so
no child process is needed. Windows only.
"""

import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from eye.services.narrative_map_service import NarrativeMapService

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="share modes are Windows'")

TAMPER = re.compile(r"outside the Narrative Map|tamper|changed, removed|does not verify|was changed", re.I)


def _hold(path, secs):
    """Open ``path`` with share mode 0 (a sync tool, a scanner) for ``secs`` seconds."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = k.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    assert h != wintypes.HANDLE(-1).value, f"could not hold {path}"
    t = threading.Timer(secs, lambda: k.CloseHandle(h))
    t.start()
    return t


def _inv(s, nid):
    return s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
                     "object": {"id": nid, "title": nid, "state": "needs"}})


def _logs(d):
    return Path(d) / "EYE_Logs"


@pytest.fixture
def case():
    d = tempfile.mkdtemp(prefix="dm10_")
    yield d
    for p in _logs(d).glob("*"):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 1
# --------------------------------------------------------------------------- #
def test_1_a_read_without_the_lock_never_reports_tampering(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    lock = _logs(case) / "narrative_map.lock"
    t = _hold(lock, 2.5)
    b = NarrativeMapService(case, model_name="g")       # opened while a scanner holds the lock
    t.join()
    assert _inv(a, "s1")["ok"] and _inv(a, "s2")["ok"]
    t = _hold(lock, 2.5)
    j = json.loads(b.load_graph_json())                   # B's first read, the lock held again
    t.join()
    bad = [i for i in j["integrity"]["issues"] if TAMPER.search(i)]
    assert not bad, f"a read without the lock reported tampering from a stale log: {bad}"
    r = _inv(b, "b0")
    assert r["ok"], r.get("error")
    f = NarrativeMapService(case, model_name="g")
    assert f.verify_chain() and {"s0", "s1", "s2", "b0"} <= {n["id"] for n in f.load_graph()["narratives"]}
    assert not any(TAMPER.search(i) for i in f.integrity()["issues"])


def test_1_the_sharing_wait_really_happens(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    t = _hold(_logs(case) / "narrative_map.lock", 3.0)
    t0 = time.time()
    r = _inv(a, "x1")
    took = time.time() - t0
    t.join()
    assert r["ok"], f"a 3 s share-mode-0 holder of the lock refused the change at {took:.1f} s: {r.get('error')}"
    assert took >= 2.5, f"the commit went through in {took:.1f} s while the lock was held"


def test_1_a_long_sharing_holder_is_not_called_read_only(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    t = _hold(_logs(case) / "narrative_map.lock", 17.0)
    try:
        r = _inv(a, "x1")
    finally:
        t.join()
    assert not r["ok"]
    words = (r.get("error") or "") + " " + " ".join(a.integrity()["issues"])
    assert re.search(r"open|another program|in use", words, re.I), words
    assert not re.search(r"read-only|read only|cannot be written", words, re.I), \
        f"a lock held open by another program is called read-only: {words!r}"


# --------------------------------------------------------------------------- #
# 2
# --------------------------------------------------------------------------- #
def test_2_an_edit_while_a_change_waits_is_kept_and_the_change_is_not_lost(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"] and _inv(a, "s1")["ok"]
    mp = _logs(case) / "narrative_map.json"
    with open(mp, "rb"):
        r = _inv(a, "x1")                                 # sealed, waiting to be published
    assert r["ok"], r
    g = json.loads(mp.read_text(encoding="utf-8"))
    g["narratives"][0]["title"] = "EDITED BY HAND"
    edited = json.dumps(g).encode("utf-8")
    mp.write_bytes(edited)
    _inv(a, "x2")
    kept = [p for p in _logs(case).iterdir() if p.is_file() and p.read_bytes() == edited]
    assert kept, "the hand edit was published over without a copy"
    ig = a.integrity()
    assert not ig["ok"] and any(re.search(r"edit|outside|changed", i, re.I) for i in ig["issues"]), \
        f"the hand edit is not reported: {ig}"

    def holds_x1(p):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return False
        return any(n.get("id") == "x1" for n in d.get("narratives", []))
    assert any(holds_x1(p) for p in _logs(case).iterdir() if p.is_file() and p.suffix in (".json", ".tmp")), \
        "the sealed change that was waiting is gone from every map and pending copy"


# --------------------------------------------------------------------------- #
# 3
# --------------------------------------------------------------------------- #
def test_3_a_restored_log_lets_the_same_instance_commit(case):
    a = NarrativeMapService(case, model_name="g")
    for i in range(3):
        assert _inv(a, f"s{i}")["ok"]
    lp = _logs(case) / "narrative_map_audit.jsonl"
    orig = lp.read_bytes()
    lines = orig.split(b"\n")
    assert b'"reason": "r"' in lines[1]
    lines[1] = lines[1].replace(b'"reason": "r"', b'"reason": "X"', 1)
    lp.write_bytes(b"\n".join(lines))                    # same size
    b = NarrativeMapService(case, model_name="g")
    assert not _inv(b, "b0")["ok"]
    lp.write_bytes(orig)                                  # restored from backup
    r = _inv(b, "b1")
    assert r["ok"], f"the log is sound again but the same instance stays refused: {r.get('error')}"
    assert json.loads(b.load_graph_json())["chain_intact"]
    assert NarrativeMapService(case, model_name="g").verify_chain()


# --------------------------------------------------------------------------- #
# LOWs
# --------------------------------------------------------------------------- #
def test_low_a_read_without_the_lock_writes_nothing(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    mp = _logs(case) / "narrative_map.json"
    with open(mp, "rb"):
        assert _inv(a, "s1")["ok"]                        # A's pending copy waits
    lock = _logs(case) / "narrative_map.lock"

    def files():
        return {p.name: p.read_bytes() for p in _logs(case).iterdir() if p.is_file() and p.name != lock.name}
    before = files()
    t = _hold(lock, 4.5)
    try:
        b = NarrativeMapService(case, model_name="g")
        json.loads(b.load_graph_json())
        during = files()
    finally:
        t.join()
    changed = sorted(k for k in set(before) | set(during) if before.get(k) != during.get(k))
    assert not changed, f"a read made without the lock wrote: {changed}"


def test_low_the_waiting_count_follows_another_instances_publish(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    with open(_logs(case) / "narrative_map.json", "rb"):
        assert _inv(a, "x1")["ok"]
    assert any(re.search(r"wait", i, re.I) for i in a.integrity()["issues"])
    b = NarrativeMapService(case, model_name="g")
    assert "x1" in {n["id"] for n in b.load_graph()["narratives"]}
    on_disk = json.loads((_logs(case) / "narrative_map.json").read_text(encoding="utf-8"))
    if any(n.get("id") == "x1" for n in on_disk.get("narratives", [])):
        ig = a.integrity()
        assert not any(re.search(r"wait", i, re.I) for i in ig["issues"]), \
            f"A still says a change is waiting after another instance wrote it: {ig['issues']}"


def test_low_an_older_sealed_map_is_stale_not_changed_outside(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    mp = _logs(case) / "narrative_map.json"
    old = mp.read_bytes()
    assert _inv(a, "s1")["ok"] and _inv(a, "s2")["ok"]
    mp.write_bytes(old)                                   # an older sealed map put back
    r = _inv(a, "x")
    words = (r.get("error") or "") + " " + " ".join(a.integrity()["issues"])
    assert re.search(r"stale", words, re.I), words
    assert not re.search(r"outside the Narrative Map", words, re.I), \
        f"an older sealed map is reported as changed outside: {words!r}"
