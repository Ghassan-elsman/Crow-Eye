"""
Round DM, round 7 - two writers on one case. Locked with DM-LOCK7.sha256; the
contract is DM-TEST-CONTRACT-R7.md. Every test here fails on dm 8896cce.

  1  two real processes started together (a file barrier), each committing; and two
     threads with two instances in one process: one continuous verifying chain, no
     false tampering, no sealed change missing - or the loser refused in words and
     nothing it acknowledged lost
  2  the pending map writes of two instances never collide
  3  a process killed in the middle of a commit (holding the case's lock) does not
     leave the case locked: the next instance commits, and says in words that it
     found and released what the dead process left
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import eye.services.narrative_map_service as nms_mod
from eye.services.narrative_map_service import NarrativeMapService

HERE = Path(__file__).resolve().parent
CHILD = HERE / "dm7_child.py"
SERVICE = Path(nms_mod.__file__).resolve()
TAMPER = re.compile(r"outside the Narrative Map|tamper|changed, removed|does not verify|was changed", re.I)
TRIALS, COMMITS = 6, 8


def _inv(s, nid):
    return s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
                     "object": {"id": nid, "title": nid, "state": "needs"}})


def _judge(d, outcomes):
    """outcomes: [{"sealed": [...], "refused": [...]}] per writer."""
    problems = []
    for o in outcomes:
        for err in o["refused"]:
            if not str(err).strip():
                problems.append("a writer was refused with no words")
    s = NarrativeMapService(d, model_name="g")
    j = json.loads(s.load_graph_json())
    if not j["chain_intact"] or not s.verify_chain():
        problems.append(f"the chain forked: {j['integrity']['issues'][:2]}")
    bad = [i for i in j["integrity"]["issues"] if TAMPER.search(i)]
    if bad:
        problems.append(f"a false tampering report: {bad[:1]}")
    ids = {n["id"] for n in s.load_graph()["narratives"]}
    lost = [x for o in outcomes for x in o["sealed"] if x not in ids]
    if lost:
        problems.append(f"sealed narratives missing: {lost[:5]}")
    return problems


# --------------------------------------------------------------------------- #
# 1a - two processes
# --------------------------------------------------------------------------- #
def _two_processes(d, n):
    barrier = tempfile.mkdtemp(prefix="dm7_bar_")
    try:
        procs = [subprocess.Popen([sys.executable, str(CHILD), str(SERVICE), d, tag, str(n), barrier, "commit"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for tag in "ab"]
        deadline = time.time() + 60
        while not all(os.path.exists(os.path.join(barrier, f"ready_{t}")) for t in "ab"):
            assert time.time() < deadline, "the children never got ready"
            time.sleep(0.01)
        open(os.path.join(barrier, "go"), "w").close()
        outs = []
        for p in procs:
            out, err = p.communicate(timeout=120)
            line = (out.strip().splitlines() or [""])[-1]
            assert line.startswith("{"), f"a child failed: {err[-500:]}"
            outs.append(json.loads(line))
        return outs
    finally:
        shutil.rmtree(barrier, ignore_errors=True)


def test_two_processes_never_fork_the_chain():
    failures = []
    for trial in range(TRIALS):
        d = tempfile.mkdtemp(prefix="dm7_proc_")
        try:
            assert _inv(NarrativeMapService(d, model_name="g"), "seed")["ok"]
            outs = _two_processes(d, COMMITS)
            problems = _judge(d, outs)
            if problems:
                failures.append(f"trial {trial}: sealed a={len(outs[0]['sealed'])} b={len(outs[1]['sealed'])}: "
                                f"{problems[0]}")
        finally:
            shutil.rmtree(d, ignore_errors=True)
    assert not failures, f"{len(failures)} of {TRIALS} trials broke the chain. First: {failures[0]}"


# --------------------------------------------------------------------------- #
# 1b - two threads, two instances, one process
# --------------------------------------------------------------------------- #
def test_two_instances_in_two_threads_never_fork_the_chain():
    failures = []
    for trial in range(TRIALS):
        d = tempfile.mkdtemp(prefix="dm7_thr_")
        try:
            a, b = NarrativeMapService(d, model_name="g"), NarrativeMapService(d, model_name="g")
            a.load_graph()
            b.load_graph()
            out = {"a": {"sealed": [], "refused": []}, "b": {"sealed": [], "refused": []}}
            gate = threading.Barrier(2)

            def work(svc, tag):
                gate.wait()
                for i in range(40):
                    r = _inv(svc, f"{tag}{i}")
                    if r.get("ok"):
                        out[tag]["sealed"].append(f"{tag}{i}")
                    else:
                        out[tag]["refused"].append(r.get("error") or "")
                        break

            ts = [threading.Thread(target=work, args=(a, "a")), threading.Thread(target=work, args=(b, "b"))]
            [t.start() for t in ts]
            [t.join(120) for t in ts]
            problems = _judge(d, [out["a"], out["b"]])
            if problems:
                failures.append(f"trial {trial}: {problems[0]}")
        finally:
            shutil.rmtree(d, ignore_errors=True)
    assert not failures, f"{len(failures)} of {TRIALS} trials broke the chain. First: {failures[0]}"


# --------------------------------------------------------------------------- #
# 2 - pending map writes never collide
# --------------------------------------------------------------------------- #
def test_pending_map_writes_never_collide(monkeypatch):
    """Instance A stops between its pending map write and the replace that publishes it;
    instance B commits meanwhile (or waits for A, if the case is locked). A then
    finishes. Both changes must be in the map and the chain, neither lost to a shared
    pending file."""
    d = tempfile.mkdtemp(prefix="dm7_pend_")
    try:
        a, b = NarrativeMapService(d, model_name="g"), NarrativeMapService(d, model_name="g")
        a.load_graph()
        b.load_graph()
        real_replace = os.replace
        paused, release = threading.Event(), threading.Event()
        a_thread = {}

        def replace(src, dst, *x, **k):
            if (threading.get_ident() == a_thread.get("id") and str(dst).endswith("narrative_map.json")
                    and not paused.is_set()):
                paused.set()
                release.wait(10)
            return real_replace(src, dst, *x, **k)

        monkeypatch.setattr(os, "replace", replace)
        res = {}

        def run_a():
            a_thread["id"] = threading.get_ident()
            res["a"] = _inv(a, "A")

        ta = threading.Thread(target=run_a)
        ta.start()
        assert paused.wait(10), "A never reached the replace of narrative_map.json (the map is written with os.replace)"
        tb = threading.Thread(target=lambda: res.__setitem__("b", _inv(b, "B")))
        tb.start()
        tb.join(2)            # B commits now, or waits for A's lock
        release.set()
        ta.join(20)
        tb.join(20)
        monkeypatch.setattr(os, "replace", real_replace)
        outs = [{"sealed": [k.upper()] if res[k].get("ok") else [], "refused": [] if res[k].get("ok")
                 else [res[k].get("error") or ""]} for k in ("a", "b")]
        assert res["a"].get("ok"), f"A was refused: {res['a']}"
        problems = _judge(d, outs)
        assert not problems, problems
        fresh = NarrativeMapService(d, model_name="g")
        assert not any(re.search(r"stale|not written|missing", i, re.I)
                       for i in json.loads(fresh.load_graph_json())["integrity"]["issues"]), \
            "a sealed change's map was lost to the other instance's pending write"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 3 - a process killed inside a commit
# --------------------------------------------------------------------------- #
def test_a_process_killed_inside_a_commit_leaves_no_lock_behind():
    d = tempfile.mkdtemp(prefix="dm7_kill_")
    barrier = tempfile.mkdtemp(prefix="dm7_bar_")
    try:
        assert _inv(NarrativeMapService(d, model_name="g"), "seed")["ok"]
        p = subprocess.Popen([sys.executable, str(CHILD), str(SERVICE), d, "k", "1", barrier, "hang"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.time() + 60
        while not os.path.exists(os.path.join(barrier, "ready_k")):
            assert time.time() < deadline and p.poll() is None, "the child never got ready"
            time.sleep(0.01)
        open(os.path.join(barrier, "go"), "w").close()
        while not os.path.exists(os.path.join(barrier, "inside_k")):
            assert time.time() < deadline and p.poll() is None, \
                "the child never got inside a commit (the append or the map replace)"
            time.sleep(0.01)
        p.kill()
        p.communicate(timeout=30)

        t0 = time.time()
        s = NarrativeMapService(d, model_name="g")
        r = _inv(s, "after")
        took = time.time() - t0
        assert took < 15, f"the next commit waited {took:.0f} s on the dead process"
        assert r.get("ok"), f"the case stayed locked after the process holding it died: {r.get('error')}"
        words = json.dumps(r) + json.dumps(json.loads(s.load_graph_json())["integrity"])
        assert re.search(r"lock", words, re.I), \
            "what the dead process left was released without a word for the investigator"
        problems = _judge(d, [{"sealed": ["seed", "after"], "refused": []}])
        assert not problems, problems
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(barrier, ignore_errors=True)
