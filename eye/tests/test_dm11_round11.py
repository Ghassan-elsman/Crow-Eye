"""
Round DM, round 11 - structural guarantees, from the review of dm 7461057. Locked with
DM-LOCK11.sha256; the contract is DM-TEST-CONTRACT-R11.md. Every test here fails on
7461057.

  1  no commit or lock wait runs on the GUI thread: commitMapEdit and getNarrativeMap
     go through callAsync (worker thread), answered by asyncResult
  2  the real Windows error tells "in use" (sharing) from "denied" (ACL, a folder)
  3  ONE function writes narrative_map.json, and it never replaces a map that is not
     a sealed map without keeping it aside (the restart and other-instance paths)
  4  a read without the lock never shows unverified content as verified
  5  an open instance notices a same-size forge with a new modified time
  6  the hand-edit block's words do not contradict each other
Windows only (share modes, ACLs). Holders are in-process; no child processes.
"""

import ast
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
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from eye.bridge.eye_bridge import EYEBridge  # noqa: E402
import eye.services.narrative_map_service as nms_mod  # noqa: E402
from eye.services.narrative_map_service import NarrativeMapService  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="share modes and ACLs are Windows'")

TAMPER = re.compile(r"outside the Narrative Map|tamper|changed, removed|does not verify|was changed|edited", re.I)
FAST = 3.0


def _hold(path, secs):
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


def _ev(nid):
    return {"action": "CREATE", "actor": "investigator", "kind": "narrative", "id": nid, "reason": "r",
            "object": {"id": nid, "title": nid, "state": "needs"}}


def _inv(s, nid):
    return s.commit(_ev(nid))


def _logs(d):
    return Path(d) / "EYE_Logs"


def _ids(s):
    return {n["id"] for n in s.load_graph()["narratives"]}


@pytest.fixture
def case():
    d = tempfile.mkdtemp(prefix="dm11_")
    yield d
    for p in [_logs(d)] + list(_logs(d).glob("*")):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 1 - off the GUI thread
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def app():
    from PyQt5 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _await(app, got, rid, secs):
    end = time.time() + secs
    while rid not in got and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    return got.get(rid)


def test_1_commit_and_read_go_off_the_gui_thread(case, app):
    svc = NarrativeMapService(case, model_name="g")
    assert _inv(svc, "seed")["ok"]
    bridge = EYEBridge(context_manager=types.SimpleNamespace(narrative_map_service=svc, case_directory=case))
    got = {}
    bridge.asyncResult.connect(lambda rid, payload: got.__setitem__(rid, json.loads(payload)))
    t = _hold(_logs(case) / "narrative_map.lock", 3.0)
    try:
        t0 = time.time()
        bridge.callAsync("commitMapEdit", "c1", json.dumps([json.dumps(_ev("x1"))]))
        took = time.time() - t0
        assert took < 0.1, f"the commit held the GUI thread {took:.2f} s"
        t0 = time.time()
        bridge.callAsync("getNarrativeMap", "g1", json.dumps([]))
        assert time.time() - t0 < 0.1
        res = _await(app, got, "c1", 25)
    finally:
        t.join()
    assert res is not None, "the window never got the commit's answer"
    assert "__asyncError" not in res, f"commitMapEdit is not callable off the GUI thread: {res}"
    assert res.get("ok"), res
    g = _await(app, got, "g1", 25)
    assert g and "__asyncError" not in g and "narratives" in g, f"getNarrativeMap is not callable off the GUI thread: {g}"
    bridge.wait_for_async_calls(30000)
    assert "x1" in _ids(NarrativeMapService(case, model_name="g"))


# --------------------------------------------------------------------------- #
# 2 - "in use" vs "denied"
# --------------------------------------------------------------------------- #
def _denied(case, make, undo):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    make()
    try:
        t0 = time.time()
        r = _inv(a, "x1")
        took = time.time() - t0
    finally:
        undo()
    assert took < FAST, f"a lock the investigator may not write was waited on for {took:.1f} s"
    assert not r["ok"]
    words = r.get("error") or ""
    assert re.search(r"denied|cannot be written|not allowed|no permission|read-only", words, re.I), words
    assert not re.search(r"in use|another program", words, re.I), f"a denied lock is called in use: {words!r}"
    assert _inv(a, "x2")["ok"], "no recovery once the lock can be written again"


def test_2_an_acl_write_deny_on_the_lock_is_denied_not_in_use(case):
    lock = str(_logs(case) / "narrative_map.lock")
    user = os.environ.get("USERNAME", "")
    NarrativeMapService(case, model_name="g")
    _inv(NarrativeMapService(case, model_name="g"), "pre")
    _denied(case,
            lambda: subprocess.run(["icacls", lock, "/deny", f"{user}:(W)"], capture_output=True, check=True),
            lambda: subprocess.run(["icacls", lock, "/remove:d", user], capture_output=True))


def test_2_a_lock_that_is_a_folder_is_denied_not_in_use(case):
    lock = _logs(case) / "narrative_map.lock"
    _inv(NarrativeMapService(case, model_name="g"), "pre")

    def make():
        os.remove(lock)
        os.mkdir(lock)

    _denied(case, make, lambda: os.rmdir(lock))


# --------------------------------------------------------------------------- #
# 3 - one writer of narrative_map.json
# --------------------------------------------------------------------------- #
def _waiting_then_edit(case, a):
    mp = _logs(case) / "narrative_map.json"
    with open(mp, "rb"):
        assert _inv(a, "x1")["ok"]                      # sealed, waiting to be published
    g = json.loads(mp.read_text(encoding="utf-8"))
    g["narratives"][0]["title"] = "EDITED BY HAND"
    edited = json.dumps(g).encode("utf-8")
    mp.write_bytes(edited)
    return edited


def _holds_x1(case):
    for p in _logs(case).iterdir():
        if p.is_file() and p.suffix in (".json", ".tmp"):
            try:
                if any(n.get("id") == "x1" for n in json.loads(p.read_text(encoding="utf-8")).get("narratives", [])):
                    return True
            except Exception:
                pass
    return False


def _kept(case, edited):
    return [p.name for p in _logs(case).iterdir() if p.is_file() and p.read_bytes() == edited]


def test_3_restart_keeps_a_hand_edit_made_while_a_change_waits(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"] and _inv(a, "s1")["ok"]
    edited = _waiting_then_edit(case, a)
    del a
    c = NarrativeMapService(case, model_name="g")
    issues = json.loads(c.load_graph_json())["integrity"]["issues"]
    assert _kept(case, edited), "a new instance wrote the waiting change over a hand edit without a copy"
    assert any(TAMPER.search(i) for i in issues), f"the hand edit is not reported: {issues}"
    assert _holds_x1(case), "the waiting change was lost"


def test_3_another_instance_keeps_a_hand_edit_made_while_a_change_waits(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    b = NarrativeMapService(case, model_name="g")
    b.load_graph()
    edited = _waiting_then_edit(case, a)
    _inv(b, "b1")
    assert _kept(case, edited), "another instance wrote the waiting change over a hand edit without a copy"
    assert any(TAMPER.search(i) for i in b.integrity()["issues"]), b.integrity()["issues"]
    assert _holds_x1(case), "the waiting change was lost"


def test_3_one_function_writes_the_map():
    src = Path(nms_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)

    def is_map(node, names):
        seg = ast.get_source_segment(src, node) or ""
        return seg.strip() == "self._map_path" or (isinstance(node, ast.Name) and node.id in names)

    writers = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and (ast.get_source_segment(src, n.value) or "").strip() == "self._map_path":
                names |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        hit = False
        for n in ast.walk(fn):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            fname = ast.get_source_segment(src, f) or ""
            if fname in ("os.replace", "os.rename", "shutil.move", "shutil.copy", "shutil.copyfile", "shutil.copy2") \
                    and len(n.args) >= 2 and is_map(n.args[1], names):
                hit = True
            elif isinstance(f, ast.Attribute) and f.attr in ("write_bytes", "write_text") and is_map(f.value, names):
                hit = True
            elif isinstance(f, ast.Attribute) and f.attr in ("replace", "rename") and n.args and is_map(n.args[0], names):
                hit = True
            elif fname in ("open", "io.open") and n.args and is_map(n.args[0], names):
                mode = n.args[1] if len(n.args) > 1 else next((k.value for k in n.keywords if k.arg == "mode"), None)
                m = getattr(mode, "value", "r") if mode is not None else "r"
                if isinstance(m, str) and any(c in m for c in "wax+"):
                    hit = True
            elif isinstance(f, ast.Attribute) and f.attr == "open" and is_map(f.value, names):
                m = n.args[0].value if n.args and isinstance(n.args[0], ast.Constant) else "r"
                if isinstance(m, str) and any(c in m for c in "wax+"):
                    hit = True
            elif fname.endswith("_replace_retry") and len(n.args) >= 2 and is_map(n.args[1], names):
                hit = True
        if hit:
            writers.append(fn.name)
    assert len(writers) == 1, f"narrative_map.json is written from {len(writers)} functions: {writers}"


# --------------------------------------------------------------------------- #
# 4 - unverified content is not shown as verified
# --------------------------------------------------------------------------- #
def test_4_a_read_without_the_lock_is_marked_not_verified(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"] and _inv(a, "s1")["ok"]
    mp = _logs(case) / "narrative_map.json"
    g = json.loads(mp.read_text(encoding="utf-8"))
    g["narratives"][0]["title"] = "FORGED TITLE"
    mp.write_text(json.dumps(g), encoding="utf-8")
    t = _hold(_logs(case) / "narrative_map.lock", 3.5)
    try:
        b = NarrativeMapService(case, model_name="g")
        j = json.loads(b.load_graph_json())
    finally:
        t.join()
    shown = [n["title"] for n in j["narratives"]]
    if "FORGED TITLE" in shown:
        assert not j["integrity"]["ok"] and any(re.search(r"not (yet )?verified|unverified", i, re.I)
                                               for i in j["integrity"]["issues"]), \
            f"unverified content shown as verified: {j['integrity']}"
    j2 = json.loads(b.load_graph_json())                  # the lock is free now
    assert not j2["integrity"]["ok"] and any(TAMPER.search(i) for i in j2["integrity"]["issues"]), \
        f"the next read with the lock does not report the forged map: {j2['integrity']}"


# --------------------------------------------------------------------------- #
# 5 - same-size forge, new modified time
# --------------------------------------------------------------------------- #
def test_5_an_open_instance_notices_a_same_size_forge(case):
    a = NarrativeMapService(case, model_name="g")
    for i in range(3):
        assert _inv(a, f"s{i}")["ok"]
    lp = _logs(case) / "narrative_map_audit.jsonl"
    orig = lp.read_bytes()
    lines = orig.split(b"\n")
    lines[1] = lines[1].replace(b'"reason": "r"', b'"reason": "X"', 1)
    forged = b"\n".join(lines)
    assert len(forged) == len(orig)
    time.sleep(0.05)
    lp.write_bytes(forged)
    os.utime(lp, (time.time() + 5, time.time() + 5))
    r = _inv(a, "a1")
    assert not r["ok"], "an open instance appended onto a same-size forged log"
    assert (r.get("error") or "").strip()
    assert lp.read_bytes() == forged


# --------------------------------------------------------------------------- #
# 6 - the words do not contradict
# --------------------------------------------------------------------------- #
def test_6_the_hand_edit_words_do_not_contradict(case):
    a = NarrativeMapService(case, model_name="g")
    assert _inv(a, "s0")["ok"]
    _waiting_then_edit(case, a)
    r = _inv(a, "x2")
    words = " ".join([r.get("error") or ""] + a.integrity()["issues"])
    assert not (re.search(r"refused until", words, re.I) and re.search(r"written before the next change", words, re.I)), \
        f"the words say both that changes are refused and that the waiting one is written with the next: {words!r}"
