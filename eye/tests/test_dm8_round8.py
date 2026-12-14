"""
Round DM, round 8 - from the review of dm 938dffc. Locked with DM-LOCK8.sha256; the
contract is DM-TEST-CONTRACT-R8.md. Every test here fails on 938dffc.

  H1  an instance opened on the case before another one commits reads the newer map
      without a false "changed outside the Narrative Map", and commits; no refusal
      stays for the session once a fresh read under the case lock would verify
  M1  a reader holding narrative_map.json open (another instance, an AV scanner,
      OneDrive) does not block the writer: a short bounded retry, then the map is
      published; a reader that holds on past the retry gives a refusal in words, the
      next change goes through without a reload, and nothing is lost
  L1  a read-only or exclusively held lock file is retried within the 15 s bound
  L2  pending map files left by crashes before the seal are cleaned up; one that
      matches a sealed map is kept
  L3  a lock left by a process killed while OPENING the case is reported as such, not
      as "inside a change"
  L4  with no case open, commit returns the same JSON-serialisable result and calls
      listeners the same way
"""

import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

import eye.services.narrative_map_service as nms_mod
from eye.services.narrative_map_service import NarrativeMapService

HERE = Path(__file__).resolve().parent
CHILD = HERE / "dm8_child.py"
SERVICE = Path(nms_mod.__file__).resolve()
TAMPER = re.compile(r"outside the Narrative Map|tamper|changed, removed|does not verify|was changed", re.I)


def _inv(s, nid):
    return s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
                     "object": {"id": nid, "title": nid, "state": "needs"}})


def _logs(d):
    return Path(d) / "EYE_Logs"


def _judge(d, sealed):
    s = NarrativeMapService(d, model_name="g")
    j = json.loads(s.load_graph_json())
    problems = []
    if not j["chain_intact"] or not s.verify_chain():
        problems.append(f"the chain is broken: {j['integrity']['issues'][:2]}")
    bad = [i for i in j["integrity"]["issues"] if TAMPER.search(i)]
    if bad:
        problems.append(f"a false tampering report: {bad[:1]}")
    ids = {n["id"] for n in s.load_graph()["narratives"]}
    lost = [x for x in sealed if x not in ids]
    if lost:
        problems.append(f"sealed narratives missing: {lost}")
    return problems


@pytest.fixture
def case():
    d = tempfile.mkdtemp(prefix="dm8_")
    yield d
    for p in _logs(d).glob("*"):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# H1
# --------------------------------------------------------------------------- #
def test_h1_an_instance_opened_before_another_commits(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    b = NarrativeMapService(case, model_name="g")    # as ContextManager opens it: not read yet
    assert _inv(a, "x1")["ok"]
    ig = b.integrity()
    assert not any(TAMPER.search(i) for i in ig["issues"]), f"B reports false tampering: {ig['issues']}"
    assert "x1" in {n["id"] for n in b.load_graph()["narratives"]}, "B reads an older map than the case's"
    rb = _inv(b, "y1")
    assert rb["ok"], f"B stays refused: {rb.get('error')}"
    assert _inv(a, "x2")["ok"]
    assert not _judge(case, ["seed", "x1", "y1", "x2"])


def test_h1_no_refusal_outlives_a_read_that_would_verify(case):
    """Whatever B concluded from its first read, its next commit re-reads under the case
    lock; when that read verifies, the commit goes through (no refusal for the session)."""
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    b = NarrativeMapService(case, model_name="g")
    assert _inv(a, "x1")["ok"]
    b.load_graph_json()                               # B's first read, whatever it says
    results = [_inv(b, "y1"), _inv(b, "y2")]
    assert results[0]["ok"] or results[1]["ok"],         f"B stays refused although a fresh read would verify: {[r.get('error') for r in results]}"
    sealed = ["seed", "x1"] + [n for n, r in zip(("y1", "y2"), results) if r["ok"]]
    assert not _judge(case, sealed)
    assert not any(TAMPER.search(i) for i in b.integrity()["issues"]), b.integrity()["issues"]


# --------------------------------------------------------------------------- #
# M1
# --------------------------------------------------------------------------- #
def test_m1_a_short_reader_does_not_block_the_writer(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    reader = open(_logs(case) / "narrative_map.json", "rb")       # another process reading the map
    threading.Timer(0.3, reader.close).start()
    r = _inv(a, "x1")
    time.sleep(0.4)
    assert r["ok"], f"a 0.3 s reader refused the change: {r.get('error')}"
    assert not any(re.search(r"not written|stale|restored", i, re.I) for i in a.integrity()["issues"]), \
        f"the map was not published past a 0.3 s reader: {a.integrity()['issues']}"
    r2 = _inv(a, "x2")
    assert r2["ok"], f"the instance is blocked after a short reader: {r2.get('error')}"
    assert not _judge(case, ["seed", "x1", "x2"])


def test_m1_a_long_reader_gives_words_and_recovers_without_a_reload(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    reader = open(_logs(case) / "narrative_map.json", "rb")
    t0 = time.time()
    try:
        r = _inv(a, "x1")                                           # held past any retry
    finally:
        reader.close()
    assert time.time() - t0 < 20, "the writer waited without bound"
    if not r["ok"]:
        assert (r.get("error") or "").strip(), "refused with no words"
    r2 = _inv(a, "x2")
    assert r2["ok"], f"after the reader let go the instance stays blocked until a reload: {r2.get('error')}"
    sealed = ["seed", "x2"] + (["x1"] if r["ok"] else [])
    assert not _judge(case, sealed)
    fresh = NarrativeMapService(case, model_name="g")
    issues = json.loads(fresh.load_graph_json())["integrity"]["issues"]
    assert not any(re.search(r"not written|stale|restored", i, re.I) for i in issues), issues


# --------------------------------------------------------------------------- #
# L1
# --------------------------------------------------------------------------- #
def test_l1_a_read_only_lock_file_is_retried(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    lock = _logs(case) / "narrative_map.lock"
    assert lock.exists(), "the case lock is narrative_map.lock in EYE_Logs"
    os.chmod(lock, stat.S_IREAD)
    threading.Timer(1.0, lambda: os.chmod(lock, stat.S_IREAD | stat.S_IWRITE)).start()
    t0 = time.time()
    r = _inv(a, "x1")
    took = time.time() - t0
    time.sleep(1.1)
    assert r["ok"], f"a lock file read-only for 1 s refused the change at {took:.1f} s: {r.get('error')}"
    assert took < 15
    assert not _judge(case, ["seed", "x1"])


@pytest.mark.skipif(sys.platform != "win32", reason="an exclusive open is a Windows share mode")
def test_l1_an_exclusively_held_lock_file_is_retried(case):
    import ctypes
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    lock = str(_logs(case) / "narrative_map.lock")
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    h = k32.CreateFileW(lock, 0x80000000 | 0x40000000, 0, None, 3, 0x80, None)   # share mode 0
    assert h and h != ctypes.c_void_p(-1).value, "could not hold the lock file"
    threading.Timer(1.0, lambda: k32.CloseHandle(ctypes.c_void_p(h))).start()
    t0 = time.time()
    r = _inv(a, "x1")
    took = time.time() - t0
    time.sleep(1.1)
    assert r["ok"], f"a lock file held for 1 s by a sync tool refused the change at {took:.1f} s: {r.get('error')}"
    assert took < 15
    assert not _judge(case, ["seed", "x1"])


# --------------------------------------------------------------------------- #
# L2
# --------------------------------------------------------------------------- #
def _child(case, mode, marker=None, wait=True):
    marker = marker or tempfile.mkdtemp(prefix="dm8_m_")
    p = subprocess.Popen([sys.executable, str(CHILD), str(SERVICE), case, mode, marker],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if wait:
        p.communicate(timeout=60)
    return p, marker


def test_l2_orphan_pending_files_are_cleaned_up(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    del a
    before = set(glob.glob(str(_logs(case) / "*.tmp")))
    for _ in range(3):
        p, m = _child(case, "crash_before_append")
        shutil.rmtree(m, ignore_errors=True)
        assert p.returncode == 3, f"the child did not crash at the append (exit {p.returncode})"
    orphans = set(glob.glob(str(_logs(case) / "*.tmp"))) - before
    assert orphans, "the crashes left no pending file (nothing to clean up)"
    # A pending copy that IS a sealed map: never removed.
    keep = _logs(case) / "narrative_map.keepsealed.json.tmp"
    shutil.copyfile(_logs(case) / "narrative_map.json", keep)
    s = NarrativeMapService(case, model_name="g")
    assert _inv(s, "after")["ok"]
    left = set(glob.glob(str(_logs(case) / "*.tmp")))
    assert not (left & orphans), f"orphan pending files were left behind: {sorted(os.path.basename(x) for x in left & orphans)}"
    assert keep.exists(), "a pending copy matching a sealed map was removed"
    assert not _judge(case, ["seed", "after"])


# --------------------------------------------------------------------------- #
# L3
# --------------------------------------------------------------------------- #
def test_l3_a_lock_left_at_startup_is_reported_as_such(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "seed")["ok"]
    del a
    p, marker = _child(case, "startup_hang", wait=False)
    try:
        deadline = time.time() + 60
        while not os.path.exists(os.path.join(marker, "inside")):
            assert time.time() < deadline and p.poll() is None, "the child never reached the startup read"
            time.sleep(0.01)
        p.kill()
        p.communicate(timeout=30)
    finally:
        shutil.rmtree(marker, ignore_errors=True)
    s = NarrativeMapService(case, model_name="g")
    r = _inv(s, "after")
    assert r["ok"], r.get("error")
    words = json.dumps(r) + json.dumps(json.loads(s.load_graph_json())["integrity"])
    assert not re.search(r"inside a change", words, re.I), \
        "a lock left while OPENING the case is reported as left inside a change"
    assert re.search(r"lock", words, re.I) and re.search(r"open|start", words, re.I), \
        "the lock left while opening the case is not reported as such"
    assert not _judge(case, ["seed", "after"])


# --------------------------------------------------------------------------- #
# L4
# --------------------------------------------------------------------------- #
def test_l4_no_case_commit_is_shaped_like_a_case_commit(case):
    seen = {"none": [], "case": []}
    s_none = NarrativeMapService(None, model_name="g")
    s_case = NarrativeMapService(case, model_name="g")
    s_none.add_listener(lambda c, a: seen["none"].append((c, a)))
    s_case.add_listener(lambda c, a: seen["case"].append((c, a)))
    r_none, r_case = _inv(s_none, "n1"), _inv(s_case, "n1")
    assert r_none["ok"] and r_case["ok"]
    json.dumps(r_none)          # raises when a function leaks into the result
    assert not any(k.startswith("_") for k in r_none), f"internal keys leak: {sorted(r_none)}"
    assert sorted(r_none) == sorted(r_case), (sorted(r_none), sorted(r_case))
    assert len(seen["none"]) == len(seen["case"]) == 1, \
        f"listeners: {len(seen['none'])} call(s) with no case, {len(seen['case'])} with a case"
