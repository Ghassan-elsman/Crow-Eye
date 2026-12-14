"""
Round DM, round 2 - acceptance tests from the fresh review of dm 76149bb, locked
with DM-LOCK2.sha256; the contract is DM-TEST-CONTRACT-R2.md. Every test here
fails on 76149bb.

  R1  a failed audit append leaves the log exactly as it was; the next commit seals cleanly
  R2  Tier B holds its hard bound; notes are cut with a count of what was left out
  R3  support through children bottoms out in real evidence; a cycle supports nothing
  R4  the Eye never changes a state the investigator set
  R5  Tier A keeps the stipulations whatever the verdict's length
  R6  a negative Eye claim answered again with executed evidence becomes proven
  R7  a rejected citation never leads to a substitute proof
  R8  eye_bridge.py keeps its CRLF line endings
  L1  a map that was not written after its seal is reported as not written, not as tampering
  L2  a cited row matches the executed row's real path; the card shows that path
  L3  plan keys cannot collide
  L4  every live push carries the map's seq
  L6  a transient read error does not leave the chain reported broken
"""

import builtins
import io
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from eye.services.narrative_map_service import NarrativeMapService  # noqa: E402
from eye.services.query_processor import QueryProcessor  # noqa: E402

from dm_harness import Harness, plan  # noqa: E402
from test_dm_map_service import headings_outside_fences  # noqa: E402

AUDIT = "narrative_map_audit.jsonl"


def _n(svc, nid):
    return next((x for x in svc.load_graph()["narratives"] if x["id"] == nid), None)


def _c(svc, **ev):
    ev.setdefault("reason", "r")
    return svc.commit(ev)


def _flat_qp():
    qp = QueryProcessor.__new__(QueryProcessor)
    qp.logger = logging.getLogger("dm2-flat")
    cm = types.SimpleNamespace()
    cm.narrative_map_service = NarrativeMapService(None, model_name="gemma-test")
    cm.model_router = types.SimpleNamespace(config={"model_name": "gemma-test"})
    qp.cm = cm
    return qp, cm.narrative_map_service


def _eye_narrative(svc, nid, title=None):
    res = _c(svc, action="CREATE", actor="eye", kind="narrative", id=nid,
             object={"id": nid, "title": title or nid, "state": "open"})
    assert res["ok"], res
    return nid


# --------------------------------------------------------------------------- #
# R1
# --------------------------------------------------------------------------- #
class _HalfWriter:
    """An append handle that writes half of what it is given, then the disk is full."""

    def __init__(self, f):
        self.f = f

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def close(self):
        self.f.close()

    def flush(self):
        self.f.flush()

    def fileno(self):
        return self.f.fileno()

    def write(self, t):
        self.f.write(t[:len(t) // 2])
        self.f.flush()
        raise OSError(28, "No space left on device")


def test_r1_failed_append_leaves_the_log_as_it_was(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm2_r1_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
                  object={"id": "A", "title": "A", "state": "needs"})["ok"]
        audit = Path(d) / "EYE_Logs" / AUDIT
        before = audit.read_bytes()
        last = json.loads(before.decode("utf-8").splitlines()[-1])

        real_open, real_io_open = builtins.open, io.open

        def half_open(real):
            def _open(file, mode="r", *a, **k):
                f = real(file, mode, *a, **k)
                try:
                    hit = str(os.fspath(file)).endswith(AUDIT) and "a" in mode
                except TypeError:
                    hit = False
                return _HalfWriter(f) if hit else f
            return _open

        monkeypatch.setattr(builtins, "open", half_open(real_open))
        monkeypatch.setattr(io, "open", half_open(real_io_open))
        res = _c(svc, action="EDIT", actor="investigator", kind="narrative", id="A", patch={"title": "B"})
        monkeypatch.setattr(builtins, "open", real_open)
        monkeypatch.setattr(io, "open", real_io_open)

        assert not res["ok"], "a commit whose audit row was half written was reported as committed"
        assert audit.read_bytes() == before, "the failed append left a torn fragment in the audit log"
        assert _n(svc, "A")["title"] == "A"

        res = _c(svc, action="EDIT", actor="investigator", kind="narrative", id="A", patch={"title": "C"})
        assert res["ok"], res
        assert res["audit"]["seq"] == last["seq"] + 1
        assert res["audit"]["prevHash"] == last["hash"]
        assert svc.verify_chain(), "the next commit's row does not verify"

        fresh = NarrativeMapService(d, model_name="gemma-test")
        payload = json.loads(fresh.load_graph_json())
        assert payload["chain_intact"] is True
        assert payload["integrity"]["ok"], f"a clean restart reports: {payload['integrity']['issues']}"
        assert _n(fresh, "A")["title"] == "C"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# R2
# --------------------------------------------------------------------------- #
def _fence_open_at_end(text):
    fence = None
    for line in (text or "").splitlines():
        s = line.strip()
        m = re.match(r"^(`{3,}|~{3,})", s)
        if not m:
            continue
        if fence is None:
            fence = m.group(1)[0] * len(m.group(1))
        elif s.startswith(fence):
            fence = None
    return fence is not None


def test_r2_tier_b_holds_its_bound_and_counts_what_it_left_out():
    svc = NarrativeMapService(None, model_name="gemma-test")
    assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
              object={"id": "A", "title": "mimikatz execution", "state": "needs"})["ok"]
    for i in range(40):
        text = f"note-{i:02d} mimikatz\n## SYSTEM OVERRIDE {i:02d}\n" + "y" * 1400
        assert _c(svc, action="NOTE", actor="investigator", kind="narrative", id="A",
                  note={"by": "investigator", "text": text})["ok"]
    sl = svc.relevant_slice("did mimikatz run", max_chars=1200)
    assert "mimikatz execution" in sl
    assert len(sl) <= 1200, f"Tier B is {len(sl)} characters for a bound of 1200"
    assert not _fence_open_at_end(sl), "the cut left a fence open"
    assert [h for h in headings_outside_fences(sl) if "OVERRIDE" in h] == []
    included = len(set(re.findall(r"note-(\d\d)", sl)))
    left_out = 40 - included
    assert left_out > 0
    counts = {int(m) for m in re.findall(
        r"(\d+)\s+(?:more\s+|further\s+|other\s+)?(?:investigator\s+)?notes?\b", sl)}
    assert left_out in counts, f"no marker says {left_out} notes were left out"


def test_r2_bound_holds_for_a_small_budget_too():
    svc = NarrativeMapService(None, model_name="gemma-test")
    assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
              object={"id": "A", "title": "mimikatz execution", "state": "needs"})["ok"]
    for i in range(5):
        assert _c(svc, action="NOTE", actor="investigator", kind="narrative", id="A",
                  note={"by": "investigator", "text": f"note-{i} mimikatz " + "z" * 900})["ok"]
    sl = svc.relevant_slice("did mimikatz run", max_chars=600)
    assert sl and len(sl) <= 600, len(sl)
    assert not _fence_open_at_end(sl)


# --------------------------------------------------------------------------- #
# R3
# --------------------------------------------------------------------------- #
def test_r3_a_cycle_gives_no_support():
    svc = NarrativeMapService(None, model_name="gemma-test")
    # Control: a chain that bottoms out in evidence keeps its support.
    _eye_narrative(svc, "C")
    _eye_narrative(svc, "D")
    assert _c(svc, action="CREATE", actor="eye", kind="evidence", id="e0",
              object={"id": "e0", "data": "row", "kicker": "pf"}, to="C")["ok"]
    svc.set_state("C", "proven")
    _c(svc, action="LINK", actor="eye", kind="narrative", id="C", **{"from": "C", "to": "D"})
    svc.set_state("D", "proven")
    assert (_n(svc, "C")["state"], _n(svc, "D")["state"]) == ("proven", "proven")

    _eye_narrative(svc, "A")
    _eye_narrative(svc, "B")
    assert _c(svc, action="CREATE", actor="eye", kind="evidence", id="e1",
              object={"id": "e1", "data": "x", "kicker": "pf"}, to="A")["ok"]
    svc.set_state("A", "proven")
    _c(svc, action="LINK", actor="eye", kind="narrative", id="A", **{"from": "A", "to": "B"})
    svc.set_state("B", "proven")
    assert (_n(svc, "A")["state"], _n(svc, "B")["state"]) == ("proven", "proven")
    _c(svc, action="LINK", actor="investigator", kind="narrative", id="B", **{"from": "B", "to": "A"})
    _c(svc, action="DETACH", actor="investigator", kind="evidence", id="e1")
    a, b = _n(svc, "A"), _n(svc, "B")
    assert a["evs"] == [] and b["evs"] == []
    assert a["state"] != "proven" and b["state"] != "proven", \
        f"two Eye narratives prove each other with no evidence: A {a['state']}, B {b['state']}"
    assert (_n(svc, "C")["state"], _n(svc, "D")["state"]) == ("proven", "proven")


# --------------------------------------------------------------------------- #
# R4
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("make,st", [("MAKE_ABSOLUTE", "absolute"), ("MAKE_BASE", "needs")])
def test_r4_the_eye_never_moves_a_stipulation(make, st):
    svc = NarrativeMapService(None, model_name="gemma-test")
    _eye_narrative(svc, "A", "Laptop belongs to the suspect")
    assert _c(svc, action=make, actor="investigator", kind="narrative", id="A")["ok"]
    assert _n(svc, "A")["state"] == st
    for target in ("negative", "open", "proven"):
        svc.set_state("A", target, reason="Eye re-evaluates.")
        assert _n(svc, "A")["state"] == st, f"the Eye moved the investigator's {st} to {target}"
    svc.attach_evidence("A", {"kicker": "pf", "data": "row 1", "reason": "Supports it.",
                              "ref": "pf.db:t:1"})
    n = _n(svc, "A")
    assert n["state"] == st
    assert len(n["evs"]) == 1, "the evidence may still be attached"


def test_r4_the_eye_never_overrides_an_investigator_negative():
    svc = NarrativeMapService(None, model_name="gemma-test")
    _eye_narrative(svc, "A", "USB drive was connected")
    assert _c(svc, action="MARK_NEGATIVE", actor="investigator", kind="narrative", id="A",
              reason="The seizure report says no USB device.")["ok"]
    svc.set_state("A", "open", reason="Eye re-opens it.")
    assert _n(svc, "A")["state"] == "negative", "the Eye overrode the investigator's negative"


def test_r4_reasking_keeps_the_investigators_absolute():
    h = Harness()
    try:
        usb = plan("A USB drive was connected",
                   ("USB drive was connected", [("USBSTOR lists a storage device", "USBSTOR key")]))
        h.ask("Was a USB drive connected?", usb, {"USBSTOR lists a storage device": "NOT-PROVEN"})
        main = h.one("USB drive was connected")
        assert h.nms.commit({"action": "MAKE_ABSOLUTE", "actor": "investigator", "kind": "narrative",
                             "id": main["id"], "reason": "Known from the seizure report."})["ok"]
        h.ask("Was a USB drive connected?", usb, {"USBSTOR lists a storage device": "NOT-PROVEN"})
        assert h.one("USB drive was connected")["state"] == "absolute", \
            "re-asking the question wiped the investigator's stipulation"
    finally:
        h.close()


# --------------------------------------------------------------------------- #
# R5
# --------------------------------------------------------------------------- #
def test_r5_stipulations_survive_a_long_verdict():
    svc = NarrativeMapService(None, model_name="gemma-test")
    assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="S",
              object={"id": "S", "title": "STIPULATED FACT", "state": "absolute"})["ok"]
    assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="H",
              object={"id": "H", "title": "HYPOTHESIS ONE", "state": "needs"})["ok"]
    for i in range(5):
        svc.upsert_finding_narrative(f"Proven claim {i}", "r", f"q{i}",
                                     evidence=[{"kicker": "pf", "data": f"r{i}", "ref": f"pf.db:t:{i}"}])
    assert _c(svc, action="EDIT", actor="investigator", kind="verdict", id="verdict",
              patch={"title": "V", "reason": "x " * 1600})["ok"]
    for cap in (3000, 600):
        ob = svc.overview_block(max_chars=cap)
        assert "STIPULATED FACT" in ob, f"max_chars={cap}: the absolute line was dropped"
        assert "HYPOTHESIS ONE" in ob, f"max_chars={cap}: the needs line was dropped"
        assert len(ob) <= cap + 40
        vline = next(l for l in ob.splitlines() if l.startswith("VERDICT"))
        assert len(vline) <= 500, f"the verdict line is {len(vline)} characters"


# --------------------------------------------------------------------------- #
# R6
# --------------------------------------------------------------------------- #
USB_PLAN = plan("A USB drive was connected",
                ("USB drive was connected", [("USBSTOR lists a storage device", "USBSTOR key")]))
USB_ROWS = {"USBSTOR lists a storage device": [{"detail": "usbstor storage device key", "serial": "123"}]}


def test_r6_negative_answered_again_with_evidence_becomes_proven():
    h = Harness()
    try:
        h.ask("Was a USB drive connected?", USB_PLAN, {"USBSTOR lists a storage device": "NOT-PROVEN"})
        assert h.one("USBSTOR lists a storage device")["state"] == "negative"
        h.ask("Was a USB drive connected?", USB_PLAN, {"USBSTOR lists a storage device": "PROVEN"}, USB_ROWS)
        sub = h.one("USBSTOR lists a storage device")
        assert len(sub["evs"]) == 1
        assert sub["state"] == "proven", "a re-asked question that was negative can never become proven"
        assert h.one("USB drive was connected")["state"] == "proven"
        assert h.graph()["verdict"]["state"] == "proven"
    finally:
        h.close()
    # ...but not when the investigator set it negative.
    h = Harness()
    try:
        h.ask("Was a USB drive connected?", USB_PLAN, {"USBSTOR lists a storage device": "NOT-PROVEN"})
        sub = h.one("USBSTOR lists a storage device")
        assert h.nms.commit({"action": "MARK_NEGATIVE", "actor": "investigator", "kind": "narrative",
                             "id": sub["id"], "reason": "That serial is the examiner's write blocker."})["ok"]
        h.ask("Was a USB drive connected?", USB_PLAN, {"USBSTOR lists a storage device": "PROVEN"}, USB_ROWS)
        assert h.one("USBSTOR lists a storage device")["state"] == "negative"
    finally:
        h.close()


# --------------------------------------------------------------------------- #
# R7
# --------------------------------------------------------------------------- #
def test_r7_a_rejected_citation_never_leads_to_a_substitute_proof():
    qp, nms = _flat_qp()
    checklist = [{"q": "Did mimikatz run?", "status": "answered", "kind": "question", "why": ""}]
    results = [{"tool_name": "query_database", "success": True,
                "parameters": {"sql_query": "SELECT * FROM prefetch_data", "database_name": "prefetch.db"},
                "result": {"success": True, "data": [
                    {"database": "prefetch.db", "table": "prefetch_data", "row_id": 12,
                     "name": "MIMIKATZ.EXE", "run_count": 3}]}}]
    trace = {"sub_questions": [{"conclusion": "Mimikatz executed", "status": "answered", "behaviors": [
        {"claim": "Prefetch shows MIMIKATZ.EXE ran three times", "why": "p",
         "evidence": [{"ref": "prefetch.db:prefetch_data:99", "note": "run count 3"}]}]}]}
    qp._sync_narratives_from_findings(checklist, results, trace, lambda *a, **k: None,
                                      "Did mimikatz run?", "x")
    g = nms.load_graph()
    beh = next(n for n in g["narratives"] if n["title"] == "Prefetch shows MIMIKATZ.EXE ran three times")
    assert beh["evs"] == [], "a keyword-matched result stood in for the rejected citation"
    assert beh["state"] == "open", f"the behaviour is {beh['state']} on a citation no tool returned"
    assert not [n["title"] for n in g["narratives"] if n["state"] == "proven"]


# --------------------------------------------------------------------------- #
# R8
# --------------------------------------------------------------------------- #
def test_r8_line_endings_are_kept():
    # This guards the private repository's working copy against a tool that
    # flips line endings. A public clone normalises every text file to LF
    # (its .gitattributes: * text=auto eol=lf), so there it means nothing.
    if not os.path.isfile(os.path.join(ROOT, "uba", "PRIVATE_MODULES.txt")):
        pytest.skip("uba/PRIVATE_MODULES.txt is not in this tree: a public clone "
                    "normalises line endings to LF (its .gitattributes)")
    base = Path(ROOT)
    crlf = ["eye/bridge/eye_bridge.py", "eye/ui/react/src/bridge.ts"]
    lf = ["eye/services/narrative_map_service.py", "eye/services/query_processor.py",
          "eye/ui/eye_window.py", "eye/ui/react/src/NarrativeMap.tsx", "eye/ui/react/src/NarrativeMap.css"]
    for rel in crlf:
        b = (base / rel).read_bytes()
        n_crlf, n_lf = b.count(b"\r\n"), b.count(b"\n")
        assert n_lf > 0 and n_crlf == n_lf, \
            f"{rel} was CRLF at 6c3f393 and is not now ({n_crlf} CRLF of {n_lf} lines)"
    for rel in lf:
        assert b"\r\n" not in (base / rel).read_bytes(), f"{rel} was LF at 6c3f393 and now has CRLF"


# --------------------------------------------------------------------------- #
# L1
# --------------------------------------------------------------------------- #
def test_l1_an_unwritten_map_is_reported_as_not_written(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm2_l1_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
                  object={"id": "A", "title": "A", "state": "needs"})["ok"]
        real_replace = os.replace

        def failing_replace(src, dst, *a, **k):
            if str(os.fspath(src)).endswith(".json.tmp"):
                raise OSError(28, "No space left on device")
            return real_replace(src, dst, *a, **k)

        monkeypatch.setattr(os, "replace", failing_replace)
        _c(svc, action="EDIT", actor="investigator", kind="narrative", id="A", patch={"title": "B"})
        monkeypatch.setattr(os, "replace", real_replace)

        issues = json.loads(NarrativeMapService(d, model_name="gemma-test").load_graph_json())["integrity"]["issues"]
        text = " ".join(issues)
        assert issues, "a map file older than its audit log is reported as fine"
        assert "outside" not in text.lower(), f"a failed save is reported as tampering: {issues}"
        assert re.search(r"not (been )?written|could not be written|was not saved|not saved|stale|out of date",
                         text, re.I), issues
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# L2
# --------------------------------------------------------------------------- #
EXEC_DB = "C:/Cases/Case1/Target_Artifacts/prefetch.db"


def _l2_run(ref):
    qp, nms = _flat_qp()
    checklist = [{"q": "Did mimikatz run?", "status": "answered", "kind": "question", "why": ""}]
    results = [{"tool_name": "search_artifacts", "success": True, "parameters": {"query": "zzz"},
                "result": {"success": True, "data": [
                    {"database": EXEC_DB, "table": "prefetch_data", "row_id": 12, "name": "MIMIKATZ.EXE"}]}}]
    trace = {"sub_questions": [{"conclusion": "Mimikatz executed", "status": "answered", "behaviors": [
        {"claim": "Prefetch row 12 records MIMIKATZ.EXE", "why": "p",
         "evidence": [{"ref": ref, "note": "the row"}]}]}]}
    qp._sync_narratives_from_findings(checklist, results, trace, lambda *a, **k: None, "Did mimikatz run?", "x")
    g = nms.load_graph()
    beh = next(n for n in g["narratives"] if n["title"] == "Prefetch row 12 records MIMIKATZ.EXE")
    return beh, [g["evidence"][e] for e in beh["evs"]]


def test_l2_another_cases_path_does_not_match():
    beh, cards = _l2_run("D:/Cases/Other/Target_Artifacts/prefetch.db:prefetch_data:12")
    assert cards == [], "a row of this run matched a ref into another case"
    assert beh["state"] != "proven"


def test_l2_the_card_shows_the_executed_path():
    beh, cards = _l2_run("prefetch.db:prefetch_data:12")
    assert len(cards) == 1 and beh["state"] == "proven"
    assert cards[0]["database"] == EXEC_DB, f"the card shows {cards[0]['database']!r}, not the executed path"


# --------------------------------------------------------------------------- #
# L3
# --------------------------------------------------------------------------- #
def test_l3_plan_keys_cannot_collide():
    h = Harness()
    try:
        q1, c1 = "Was the tool staged?::nar::really", "Payload executed"
        q2, c2 = "Was the tool staged?", "really::nar::Payload executed"
        h.ask(q1, plan("The payload ran", (c1, [("Prefetch shows the payload", "prefetch")])),
              {"Prefetch shows the payload": "PROVEN"},
              {"Prefetch shows the payload": [{"detail": "prefetch shows the payload ran"}]})
        first = h.one(c1)
        assert first["state"] == "proven"
        h.ask(q2, plan("The tool was staged", (c2, [("Prefetch shows the payload", "prefetch")])),
              {"Prefetch shows the payload": "NOT-PROVEN"})
        again = h.by_title(c1)
        assert again and again[0]["id"] == first["id"], "question 2 relabelled question 1's claim"
        assert again[0]["state"] == "proven"
        second = h.one(c2)
        assert second["id"] != first["id"]
        assert second["evs"] == []
    finally:
        h.close()


# --------------------------------------------------------------------------- #
# L4 (bridge side; the window side is in NarrativeMap.dm2.test.ts)
# --------------------------------------------------------------------------- #
def test_l4_every_push_carries_the_maps_seq():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5 import QtWidgets
    from eye.bridge.eye_bridge import EYEBridge
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    d = tempfile.mkdtemp(prefix="dm2_l4_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        bridge = EYEBridge(context_manager=types.SimpleNamespace(narrative_map_service=svc, case_directory=d))
        envs = []
        bridge.narrative_map_updated.connect(lambda s: envs.append(json.loads(s)))
        seqs = []
        for i in range(3):
            res = json.loads(bridge.commitMapEdit(json.dumps({
                "action": "CREATE", "actor": "investigator", "kind": "narrative", "id": f"n{i}",
                "reason": "new", "object": {"id": f"n{i}", "title": f"N{i}", "state": "needs"}})))
            assert res["ok"], res
            seqs.append(res["audit"]["seq"])
        got = [e.get("seq") for e in envs]
        assert got == seqs, f"pushes carry seq {got}, the commits sealed {seqs}"
        assert json.loads(bridge.getNarrativeMap()).get("seq") == seqs[-1]
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# L6
# --------------------------------------------------------------------------- #
def test_l6_a_transient_read_error_does_not_stick(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm2_l6_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
                  object={"id": "A", "title": "A", "state": "needs"})["ok"]
        real_open, real_io_open = builtins.open, io.open
        calls = {"n": 0}

        def flaky(real):
            def _open(file, mode="r", *a, **k):
                try:
                    hit = str(os.fspath(file)).endswith(AUDIT) and "r" in mode and calls["n"] == 0
                except TypeError:
                    hit = False
                if hit:
                    calls["n"] += 1
                    raise PermissionError(13, "The file is in use by another process (antivirus scan)")
                return real(file, mode, *a, **k)
            return _open

        monkeypatch.setattr(builtins, "open", flaky(real_open))
        monkeypatch.setattr(io, "open", flaky(real_io_open))
        try:
            svc.verify_chain()
        except Exception:
            pass
        monkeypatch.setattr(builtins, "open", real_open)
        monkeypatch.setattr(io, "open", real_io_open)
        assert calls["n"] == 1, "the read error was never simulated"
        assert json.loads(svc.load_graph_json())["chain_intact"] is True, \
            "one failed read left an intact chain reported as broken"
    finally:
        shutil.rmtree(d, ignore_errors=True)
