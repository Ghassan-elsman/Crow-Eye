"""
Round DM, round 9 - from the review of dm d4d781e. Locked with DM-LOCK9.sha256; the
contract is DM-TEST-CONTRACT-R9.md. Every test here fails on d4d781e.

  M-A  a lock that can never be opened (a read-only narrative_map.lock, a case copied
       from read-only media, an EYE_Logs folder that is not writable) never freezes
       the GUI thread: the constructor and the first read return within ~2 s, a
       commit is refused in words within ~2 s, and the next commit after the
       attribute is cleared goes through
  (a)  an instance with its map cached never overwrites a narrative_map.json edited
       by hand: under the lock it re-checks the file against the last sealed map,
       reports, refuses, and keeps the edited file as evidence
  (b)  no commit is appended onto an audit chain that does not verify
  L-a  repeated refused commits on a corrupt map keep one corrupt copy
  L-b  "the map is held" tells "another program has it open" from "the file is
       read-only"
  L-c  while a sealed change waits to be published, integrity() says so in words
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
import time
from pathlib import Path

import pytest

from eye.services.narrative_map_service import NarrativeMapService

FAST = 3.0     # "~2 s": the bound the tests allow


def _inv(s, nid):
    return s.commit({"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
                     "object": {"id": nid, "title": nid, "state": "needs"}})


def _logs(d):
    return Path(d) / "EYE_Logs"


def _ids(s):
    return {n["id"] for n in s.load_graph()["narratives"]}


@pytest.fixture
def case():
    d = tempfile.mkdtemp(prefix="dm9_")
    yield d
    for p in [_logs(d)] + list(_logs(d).glob("*")):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(d, ignore_errors=True)


def _timed(fn):
    t0 = time.time()
    out = fn()
    return out, time.time() - t0


# --------------------------------------------------------------------------- #
# M-A
# --------------------------------------------------------------------------- #
def _never_openable(case, make, undo):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "n1")["ok"]
    make()
    try:
        b, t_new = _timed(lambda: NarrativeMapService(case, model_name="g"))
        assert t_new < FAST, f"opening the case took {t_new:.1f} s (the GUI thread waits)"
        j, t_read = _timed(lambda: json.loads(b.load_graph_json()))
        assert t_read < FAST, f"the first read took {t_read:.1f} s"
        assert "n1" in {n["id"] for n in j["narratives"]}, "the map could not be read without the lock"
        r, t_commit = _timed(lambda: _inv(b, "n2"))
        assert t_commit < FAST, f"the refused commit took {t_commit:.1f} s"
        assert not r["ok"] and (r.get("error") or "").strip(), f"not refused in words: {r}"
    finally:
        undo()
    r = _inv(b, "n3")
    assert r["ok"], f"no recovery once the lock can be opened again: {r.get('error')}"
    assert {"n1", "n3"} <= _ids(NarrativeMapService(case, model_name="g"))


def test_ma_a_read_only_lock_file_never_freezes(case):
    lock = _logs(case) / "narrative_map.lock"
    _never_openable(case, lambda: os.chmod(lock, stat.S_IREAD),
                    lambda: os.chmod(lock, stat.S_IREAD | stat.S_IWRITE))


@pytest.mark.skipif(sys.platform != "win32", reason="the folder's write is denied with icacls")
def test_ma_an_unwritable_logs_folder_never_freezes(case):
    logs = str(_logs(case))
    user = os.environ.get("USERNAME", "")

    def make():
        os.remove(os.path.join(logs, "narrative_map.lock"))
        subprocess.run(["icacls", logs, "/deny", f"{user}:(WD,AD)"], capture_output=True, check=True)

    def undo():
        subprocess.run(["icacls", logs, "/remove:d", user], capture_output=True)

    _never_openable(case, make, undo)


# --------------------------------------------------------------------------- #
# (a) a hand-edited map under an instance that has it cached
# --------------------------------------------------------------------------- #
def test_a_a_cached_instance_never_overwrites_a_hand_edited_map(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"] and _inv(a, "s1")["ok"]
    a.load_graph()
    mp = _logs(case) / "narrative_map.json"
    g = json.loads(mp.read_text(encoding="utf-8"))
    g["narratives"][0]["title"] = "EDITED BY HAND"
    edited = json.dumps(g).encode("utf-8")
    mp.write_bytes(edited)
    rows = (_logs(case) / "narrative_map_audit.jsonl").read_bytes()
    r = _inv(a, "a2")
    assert not r["ok"], "a cached instance wrote its map over a hand-edited narrative_map.json"
    assert (r.get("error") or "").strip()
    assert (_logs(case) / "narrative_map_audit.jsonl").read_bytes() == rows, "a row was sealed anyway"
    kept = [p for p in _logs(case).iterdir() if p.is_file() and p.read_bytes() == edited]
    assert kept, "the hand-edited file was not kept as evidence"
    assert not a.integrity()["ok"], "the instance does not report the edited map"


# --------------------------------------------------------------------------- #
# (b) never append onto a chain that does not verify
# --------------------------------------------------------------------------- #
def test_b_no_commit_onto_a_broken_chain(case):
    a = NarrativeMapService(case, model_name="g")
    for i in range(3):
        assert _inv(a, f"s{i}")["ok"]
    lp = _logs(case) / "narrative_map_audit.jsonl"
    rows = lp.read_text(encoding="utf-8").splitlines()
    mid = json.loads(rows[1])
    mid["reason"] = "forged"
    rows[1] = json.dumps(mid)
    lp.write_text("\n".join(rows) + "\n", encoding="utf-8")
    before = lp.read_bytes()
    b = NarrativeMapService(case, model_name="g")
    assert not json.loads(b.load_graph_json())["chain_intact"]
    r = _inv(b, "b0")
    assert not r["ok"], "a change was appended onto an audit chain that does not verify"
    assert (r.get("error") or "").strip()
    assert lp.read_bytes() == before, "the log grew on a broken chain"


# --------------------------------------------------------------------------- #
# L-a one corrupt copy
# --------------------------------------------------------------------------- #
def test_la_one_corrupt_copy_for_repeated_refusals(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"] and _inv(a, "s1")["ok"]
    (_logs(case) / "narrative_map.json").write_bytes(b"{not json")
    b = NarrativeMapService(case, model_name="g")
    for i in range(5):
        assert not _inv(b, f"b{i}")["ok"]
    copies = [p for p in _logs(case).iterdir() if p.is_file() and p.read_bytes() == b"{not json"
              and p.name != "narrative_map.json"]
    assert len(copies) == 1, f"{len(copies)} copies of the same corrupt map"


# --------------------------------------------------------------------------- #
# L-b held vs read-only
# --------------------------------------------------------------------------- #
def _words_when_map(case, how):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    mp = _logs(case) / "narrative_map.json"
    f = open(mp, "rb") if how == "held" else None
    if how == "read-only":
        os.chmod(mp, stat.S_IREAD)
    try:
        r1, r2 = _inv(a, "x1"), _inv(a, "x2")
        words = " ".join([r1.get("error") or "", r2.get("error") or ""] + a.integrity()["issues"])
    finally:
        if f:
            f.close()
        os.chmod(mp, stat.S_IREAD | stat.S_IWRITE)
    return words


def test_lb_held_and_read_only_are_told_apart(case):
    held = _words_when_map(case, "held")
    d2 = tempfile.mkdtemp(prefix="dm9_ro_")
    try:
        ro = _words_when_map(d2, "read-only")
    finally:
        for p in _logs(d2).glob("*"):
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        shutil.rmtree(d2, ignore_errors=True)
    assert re.search(r"open", held, re.I), held
    assert re.search(r"read-only|read only", ro, re.I), f"a read-only map is not called read-only: {ro!r}"
    assert not re.search(r"another program", ro, re.I), f"a read-only map is blamed on another program: {ro!r}"


# --------------------------------------------------------------------------- #
# L-c a sealed change waiting to be published
# --------------------------------------------------------------------------- #
def test_lc_integrity_says_a_change_waits_to_be_written(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    f = open(_logs(case) / "narrative_map.json", "rb")
    try:
        r = _inv(a, "x1")
        ig = a.integrity()
    finally:
        f.close()
    if r["ok"]:
        words = " ".join(ig["issues"])
        assert not ig["ok"] and re.search(r"wait|not (yet )?(been )?written|pending", words, re.I) \
            and re.search(r"\b1\b", words), f"a sealed change waits silently: {ig}"
