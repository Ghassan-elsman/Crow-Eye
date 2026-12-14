"""
Round DM (desktop Narrative Map) - acceptance tests for the bridge and the map
window's Python side, locked with DM-LOCK.sha256; the contract is
DM-TEST-CONTRACT.md.

  B4   commitMapEdit (the window) always writes as the investigator - never as
       the Eye, whatever actor, authoredBy or note.by the page sends
  B6   a note written in the window reaches the prompt labelled as the
       investigator's (flat mode, Tier B)
  U11  a commit does not re-read the whole audit file on the GUI thread
  U12  a focus request is kept until the map window has loaded, not fired after a
       fixed 350 ms
  U-LOW the map window is opened with the case name (&case=)
"""

import ast
import builtins
import json
import os
import shutil
import sys
import tempfile
import time
import types
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5 import QtWidgets  # noqa: E402

from eye.bridge.eye_bridge import EYEBridge  # noqa: E402
from eye.services.narrative_map_service import NarrativeMapService  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def case(app):
    d = tempfile.mkdtemp(prefix="dm_bridge_")
    svc = NarrativeMapService(d, model_name="gemma-test")
    cm = types.SimpleNamespace(narrative_map_service=svc, case_directory=d)
    bridge = EYEBridge(context_manager=cm)
    envelopes = []
    bridge.narrative_map_updated.connect(lambda s: envelopes.append(json.loads(s)))
    yield types.SimpleNamespace(dir=d, svc=svc, cm=cm, bridge=bridge, envelopes=envelopes, app=app)
    shutil.rmtree(d, ignore_errors=True)


def _commit(case, event):
    return json.loads(case.bridge.commitMapEdit(json.dumps(event)))


def _pump(app, ms):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


# --------------------------------------------------------------------------- #
# B4 (bridge side)
# --------------------------------------------------------------------------- #
def test_b4_window_create_is_always_the_investigator(case):
    # Exactly what NarrativeMap.tsx sends today with its default actor.
    res = _commit(case, {"action": "CREATE", "actor": "eye", "kind": "narrative", "id": "n_w1",
                         "label": "New narrative", "reason": "Describe the claim.", "evidence": [],
                         "object": {"id": "n_w1", "state": "open", "title": "New narrative",
                                    "reason": "Describe the claim.", "authoredBy": "eye:gemma-4-31b-it",
                                    "evs": [], "notes": []}})
    assert res["ok"], res
    n = next(x for x in case.svc.load_graph()["narratives"] if x["id"] == "n_w1")
    assert n["authoredBy"] == "investigator", f"the window wrote as {n['authoredBy']!r}"
    assert res["audit"]["actor"] == "investigator"
    assert res["audit"]["gep"]["r11"] != "PASS", "a window edit was sealed as an Eye write (R11)"


def test_b4_window_note_is_the_investigators(case):
    nid = case.svc.upsert_finding_narrative(
        "Mimikatz executed", "Prefetch shows it.", "q:mimi",
        evidence=[{"kicker": "prefetch", "data": "MIMIKATZ.EXE run 3x", "ref": "prefetch.db:t:12"}])
    res = _commit(case, {"action": "NOTE", "actor": "eye", "kind": "narrative", "id": nid,
                         "label": "Mimikatz executed", "reason": "note: the 02:14 run matters",
                         "evidence": [], "note": {"by": "eye", "text": "the 02:14 run matters"}})
    assert res["ok"], res
    n = next(x for x in case.svc.load_graph()["narratives"] if x["id"] == nid)
    assert [x.get("by") for x in n["notes"]] == ["investigator"]
    # B6: and the prompt reads it as the investigator's.
    sl = case.svc.relevant_slice("did mimikatz execute on this host")
    assert "the 02:14 run matters" in sl
    assert "Eye note" not in sl
    line = next(l for l in sl.splitlines() if "02:14" in l)
    assert "nvestigator" in line


def test_b4_window_cannot_stipulate_for_the_eye(case):
    # A state change the page labels as the Eye's is still the investigator's.
    nid = case.svc.upsert_finding_narrative("Claim", "r", "q:claim", evidence=[], state="open")
    res = _commit(case, {"action": "MAKE_ABSOLUTE", "actor": "eye", "kind": "narrative", "id": nid,
                         "reason": "Known from the warrant.", "evidence": [], "state": "absolute"})
    assert res["ok"], res
    assert res["audit"]["actor"] == "investigator"


# --------------------------------------------------------------------------- #
# U11 (bridge side): no full audit re-read per commit
# --------------------------------------------------------------------------- #
def test_u11_commit_does_not_reread_the_audit_file(case, monkeypatch):
    nid = case.svc.upsert_finding_narrative("Claim", "r", "q:claim", evidence=[], state="open")
    for i in range(300):
        case.svc.commit({"action": "NOTE", "actor": "investigator", "kind": "narrative", "id": nid,
                         "reason": "bulk", "note": {"by": "investigator", "text": f"n{i}"}})
    audit = os.path.normcase(os.path.abspath(os.path.join(case.dir, "EYE_Logs", "narrative_map_audit.jsonl")))
    reads = []
    real_open = builtins.open

    def counting_open(file, mode="r", *a, **k):
        try:
            if "r" in mode and "+" not in mode and \
                    os.path.normcase(os.path.abspath(os.fspath(file))) == audit:
                reads.append(mode)
        except TypeError:
            pass
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", counting_open)
    real_read_text = Path.read_text

    def counting_read_text(self, *a, **k):
        if os.path.normcase(os.path.abspath(str(self))) == audit:
            reads.append("read_text")
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    for i in range(5):
        res = _commit(case, {"action": "MOVE", "actor": "investigator", "kind": "narrative", "id": nid,
                             "reason": "Moved on the board.", "x": 10 * i, "y": 20})
        assert res["ok"], res
    assert len(case.envelopes) >= 5, "the commits were not pushed to the window"
    assert reads == [], f"5 commits read the whole audit log {len(reads)} times"


# --------------------------------------------------------------------------- #
# U12: a focus request waits for the map to load
# --------------------------------------------------------------------------- #
def test_u12_focus_is_kept_until_the_map_loads(case):
    nid = case.svc.upsert_finding_narrative("Claim", "r", "q:claim", evidence=[], state="open")
    case.bridge.focus_narrative_map(nid)
    _pump(case.app, 600)    # longer than the old fixed 350 ms; no map page is listening
    payload = json.loads(case.bridge.getNarrativeMap())
    assert payload.get("focus") == nid, \
        "a map window that loads after the focus request never learns which card to open"


# --------------------------------------------------------------------------- #
# U-LOW: the case name reaches the map window
# --------------------------------------------------------------------------- #
def test_ulow_map_window_url_carries_the_case_name():
    src = Path(ROOT, "eye", "ui", "eye_window.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    parts = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "EYENarrativeMapPopupWindow":
            parts.append(ast.get_source_segment(src, node))
        if isinstance(node, ast.FunctionDef) and node.name == "_open_narrative_map_window":
            parts.append(ast.get_source_segment(src, node))
    assert len(parts) == 2, "the map window class or its opener moved"
    text = "\n".join(parts)
    assert "view=map" in text
    assert "case=" in text, "the map window is opened without &case=, so the page never shows the case name"
