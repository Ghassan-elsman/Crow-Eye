"""
Round DM, round 12 - from the review of dm e22c8b3. Locked with DM-LOCK12.sha256; the
contract is DM-TEST-CONTRACT-R12.md. Every test here fails on e22c8b3.

  1  STRUCTURAL: with the case lock held by another program and the Eye's own commit
     waiting on its worker thread, EVERY bridge slot that reaches the Narrative Map
     service (found by a static scan of eye_bridge.py) returns on the GUI thread
     within ~100 ms, with a correct answer
  2  closing the Eye window never blocks on an in-flight commit; the change ends
     sealed or cleanly refused
  LOWs: a failed keep-aside never lets an unreadable map be overwritten; an ACL deny
     on EYE_Logs is worded as cannot be written; CreateFileW errors other than
     32/33/5 are worded as unavailable/offline
Windows only. Holders are in-process; every handle and ACL is released in a finally.
"""

import ast
import builtins
import ctypes
import io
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
import eye.bridge.eye_bridge as bridge_mod  # noqa: E402
from eye.bridge.eye_bridge import EYEBridge  # noqa: E402
import eye.services.narrative_map_service as nms_mod  # noqa: E402
from eye.services.narrative_map_service import NarrativeMapService  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="share modes and ACLs are Windows'")

GUI_BUDGET = 0.2      # "~100 ms", with room for a loaded test machine
TAMPER = re.compile(r"outside the Narrative Map|tamper|changed, removed|does not verify", re.I)


def _hold(path, secs):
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


def _logs(d):
    return Path(d) / "EYE_Logs"


def _ids(d):
    return {n["id"] for n in NarrativeMapService(d, model_name="g").load_graph()["narratives"]}


@pytest.fixture(scope="module")
def app():
    from PyQt5 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def case():
    d = tempfile.mkdtemp(prefix="dm12_")
    yield d
    for p in [_logs(d)] + list(_logs(d).glob("*")):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
    shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 1 - every slot that reaches the service
# --------------------------------------------------------------------------- #
def _service_slots():
    """pyqtSlot methods of EYEBridge that reach the Narrative Map service, directly or
    through other methods of the bridge (a transitive scan of eye_bridge.py)."""
    src = Path(bridge_mod.__file__).read_text(encoding="utf-8")
    cls = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name == "EYEBridge")
    methods = {f.name: f for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    calls = {name: {n.attr for n in ast.walk(f) if isinstance(n, ast.Attribute)
                    and isinstance(n.value, ast.Name) and n.value.id == "self"} for name, f in methods.items()}
    reach = {name for name, f in methods.items() if "narrative_map_service" in ast.get_source_segment(src, f)}
    changed = True
    while changed:
        changed = False
        for name in methods:
            if name not in reach and calls[name] & reach:
                reach.add(name)
                changed = True
    slots = []
    for name in sorted(reach):
        f = methods[name]
        if any("pyqtSlot" in (ast.get_source_segment(src, d) or "") for d in f.decorator_list):
            slots.append((name, [a.arg for a in f.args.args[1:]]))
    return slots


ARGS = {"card_id": "seed", "narrative_id": "seed", "event_json": None, "method": "getNarrativeMap",
        "request_id": "slot-probe", "args_json": "[]"}


class _FakeWorker:
    """investigateNarrative starts a model run; here it must not."""

    def __init__(self, *a, **k):
        sig = types.SimpleNamespace(connect=lambda *x, **y: None)
        for s in ("status_updated", "dialogue_updated", "report_updated", "request_hitl", "finished",
                  "query_complete", "error_occurred", "progress"):
            setattr(self, s, sig)

    def start(self):
        pass

    def __getattr__(self, name):
        return types.SimpleNamespace(connect=lambda *x, **y: None)


def test_1_every_service_slot_answers_fast_while_the_lock_is_held(case, app, monkeypatch):
    slots = _service_slots()
    names = [s for s, _ in slots]
    for must in ("get_activity_audit", "focus_narrative_map", "getNarrativeMap", "commitMapEdit",
                 "investigateNarrative"):
        assert must in names, f"the scan no longer finds {must}: {names}"
    unknown = [(s, a) for s, args in slots for a in args if a not in ARGS]
    assert not unknown, f"a slot reaching the service takes arguments this contract does not name: {unknown}"
    monkeypatch.setattr(bridge_mod, "QueryWorker", _FakeWorker)

    svc = NarrativeMapService(case, model_name="g")
    assert svc.commit(_ev("seed"))["ok"]
    bridge = EYEBridge(context_manager=types.SimpleNamespace(narrative_map_service=svc, case_directory=case,
                                                             conversation_history=[]))
    got = {}
    bridge.asyncResult.connect(lambda rid, p: got.__setitem__(rid, json.loads(p)))
    slow, answers, eye_answers, sealed = [], {}, [], []
    for k, (name, args) in enumerate(slots):
        # Each slot is called in its own window: another program holds the case lock,
        # the Eye's own commit waits for it on a worker thread, and so does a window
        # commit sent through callAsync.
        t = _hold(_logs(case) / "narrative_map.lock", 4.0)
        try:
            eye_id, inv_id = f"eye{k}", f"inv{k}"
            th = threading.Thread(target=lambda i=eye_id: eye_answers.append((i, svc.commit(_ev(i)))))
            th.start()
            bridge.callAsync("commitMapEdit", inv_id, json.dumps([json.dumps(_ev(inv_id))]))
            time.sleep(0.4)
            vals = [json.dumps(_ev(f"sync{k}")) if a == "event_json" else ARGS[a] for a in args]
            t0 = time.perf_counter()
            out = getattr(bridge, name)(*vals)
            took = time.perf_counter() - t0
            answers[name] = (k, out)
            if took > GUI_BUDGET:
                slow.append(f"{name} {took:.2f} s")
        finally:
            t.join()
        th.join(30)
        end = time.time() + 30
        while inv_id not in got and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        sealed += [eye_id, inv_id]
    bridge.wait_for_async_calls(30000)
    app.processEvents()
    assert not slow, f"slots held the GUI thread while the case lock was held: {slow} (slots: {names})"
    # Correct answers.
    if answers.get("getNarrativeMap", (0, None))[1]:
        assert "seed" in {n["id"] for n in json.loads(answers["getNarrativeMap"][1]).get("narratives", [])}
    if answers.get("get_activity_audit", (0, None))[1]:
        assert json.loads(answers["get_activity_audit"][1]).get("success") is not False
    final = _ids(case)
    for i, res in eye_answers:
        assert res.get("ok") and i in final, f"the Eye's own commit {i}: {res}"
    for i in [x for x in sealed if x.startswith("inv")]:
        assert (got.get(i) or {}).get("ok") and i in final, (i, got.get(i))
    if "commitMapEdit" in answers and answers["commitMapEdit"][1]:
        k, raw = answers["commitMapEdit"]
        res = json.loads(raw)
        if res.get("ok") is False:
            assert (res.get("error") or "").strip(), "the synchronous slot refused with no words"
        elif res.get("ok") or res.get("pending"):
            assert f"sync{k}" in final, "the synchronous slot acknowledged a change that never landed"
    assert NarrativeMapService(case, model_name="g").verify_chain()


# --------------------------------------------------------------------------- #
# 2 - closing the window
# --------------------------------------------------------------------------- #
def test_2_closing_the_window_never_blocks_on_a_commit(case, app):
    from PyQt5 import QtCore, QtWidgets
    svc = NarrativeMapService(case, model_name="g")
    assert svc.commit(_ev("seed"))["ok"]
    win = QtWidgets.QWidget()
    bridge = EYEBridge(context_manager=types.SimpleNamespace(narrative_map_service=svc, case_directory=case),
                       parent=win)
    t = _hold(_logs(case) / "narrative_map.lock", 6.0)
    try:
        bridge.callAsync("commitMapEdit", "c1", json.dumps([json.dumps(_ev("x1"))]))
        time.sleep(0.3)
        t0 = time.perf_counter()
        win.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
        app.processEvents()
        took = time.perf_counter() - t0
    finally:
        t.join()
    deadline = time.time() + 25
    while time.time() < deadline and "x1" not in _ids(case):
        app.processEvents()
        time.sleep(0.1)
    assert took < 0.3, f"closing the Eye window held the GUI thread {took:.2f} s on an in-flight commit"
    fresh = NarrativeMapService(case, model_name="g")
    j = json.loads(fresh.load_graph_json())
    assert j["chain_intact"] and fresh.verify_chain(), j["integrity"]
    assert not any(TAMPER.search(i) or re.search(r"torn|stale|not written", i, re.I)
                   for i in j["integrity"]["issues"]), j["integrity"]


# --------------------------------------------------------------------------- #
# LOW - a failed keep-aside never lets an unreadable map be overwritten
# --------------------------------------------------------------------------- #
def test_low_failed_keep_aside_keeps_the_unreadable_map(case, monkeypatch):
    """A sealed change waits; the map becomes unreadable; the next instance would write
    the sealed map over it after keeping a copy - but the disk is full, so no copy can
    be kept. Then the unreadable map must not be written over."""
    a = NarrativeMapService(case, model_name="g")
    assert a.commit(_ev("s0"))["ok"]
    mp = _logs(case) / "narrative_map.json"
    with open(mp, "rb"):
        assert a.commit(_ev("x1"))["ok"]                  # waits to be published
    del a
    mp.write_bytes(b"{not json")
    allowed = {"narrative_map.json", "narrative_map_audit.jsonl", "narrative_map.lock"}
    real_open, real_io_open = builtins.open, io.open

    def disk_full(real):
        def _open(file, mode="r", *x, **k):
            try:
                p = Path(os.fspath(file))
            except TypeError:
                return real(file, mode, *x, **k)
            if (any(c in mode for c in "wxa") and p.parent == _logs(case) and p.name not in allowed
                    and not p.name.endswith((".json.tmp", ".jsonl.tmp"))):
                raise OSError(28, "No space left on device (simulated)")
            return real(file, mode, *x, **k)
        return _open

    monkeypatch.setattr(builtins, "open", disk_full(real_open))
    monkeypatch.setattr(io, "open", disk_full(real_io_open))
    try:
        b = NarrativeMapService(case, model_name="g")
        issues = json.loads(b.load_graph_json())["integrity"]["issues"]
    finally:
        monkeypatch.setattr(builtins, "open", real_open)
        monkeypatch.setattr(io, "open", real_io_open)
    survives = [p.name for p in _logs(case).iterdir() if p.is_file() and p.read_bytes() == b"{not json"]
    assert survives, f"the unreadable map was written over and no copy was kept: {issues}"
    assert issues, "nothing says the map could not be kept"
    assert not any(re.search(r"written over", i, re.I) for i in issues), issues


# --------------------------------------------------------------------------- #
# LOW - an ACL deny on EYE_Logs
# --------------------------------------------------------------------------- #
def test_low_an_acl_deny_on_the_logs_is_worded_as_cannot_be_written(case):
    a = NarrativeMapService(case, model_name="g")
    assert a.commit(_ev("s0"))["ok"]
    logs = str(_logs(case))
    user = os.environ.get("USERNAME", "")
    subprocess.run(["icacls", logs, "/deny", f"{user}:(OI)(CI)(W)"], capture_output=True, check=True)
    try:
        b = NarrativeMapService(case, model_name="g")
        issues = json.loads(b.load_graph_json())["integrity"]["issues"]
        r = b.commit(_ev("x1"))
    finally:
        subprocess.run(["icacls", logs, "/remove:d", user, "/T"], capture_output=True)
    words = " ".join(issues + [r.get("error") or ""])
    assert re.search(r"cannot be written|can't be written|denied|not allowed|no permission|read-only", words, re.I), words
    assert not re.search(r"another program", words, re.I), \
        f"a folder the investigator may not write is blamed on another program: {words!r}"


# --------------------------------------------------------------------------- #
# LOW - CreateFileW errors other than 32/33/5
# --------------------------------------------------------------------------- #
class _OfflineKernel32:
    """CreateFileW fails with ERROR_CLOUD_FILE_PROVIDER_NOT_RUNNING (362), as for an
    offline OneDrive folder."""

    def __init__(self):
        self.CreateFileW = self._create

    @staticmethod
    def _create(*a, **k):
        ctypes.set_last_error(362)
        return ctypes.c_void_p(-1).value

    def __getattr__(self, name):
        return getattr(ctypes.WinDLL("kernel32", use_last_error=True), name)


def test_low_an_offline_lock_is_worded_as_unavailable(case, monkeypatch):
    a = NarrativeMapService(case, model_name="g")
    assert a.commit(_ev("s0"))["ok"]
    assert hasattr(nms_mod, "_K32"), "the lock is opened through kernel32 held in narrative_map_service._K32"
    monkeypatch.setattr(nms_mod, "_K32", _OfflineKernel32())
    t0 = time.time()
    r = a.commit(_ev("x1"))
    took = time.time() - t0
    assert not r["ok"]
    words = r.get("error") or ""
    assert re.search(r"unavailable|offline|not available|cannot be reached|network|cloud", words, re.I), words
    assert not re.search(r"access is denied|in use", words, re.I), words
    assert took < 3.0, f"an offline lock was waited on for {took:.1f} s"
