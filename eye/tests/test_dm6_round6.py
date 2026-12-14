"""
Round DM, round 6 - from the fresh review of dm 74ef4b0. Locked with
DM-LOCK6.sha256; the contract is DM-TEST-CONTRACT-R6.md.

  M2  B1's other direction: an EARLIER question's proven claim never decides a NEW
      question's verdict. This one passes on 74ef4b0 (the code is right) and fails on
      the round-1 code (6c3f393); every other test here fails on 74ef4b0.
  L1  a row group's grp/grp_n are inside the hashed metadata: editing them is
      tampering, never a silent cut of valid rows; rows without them still verify
  L2  two service instances on one case never fork the chain
  L3  the triage dedupe never deletes an Eye card that carries an investigator's note
  L4  the Eye may not edit the data of its own evidence that grounds a claim the
      investigator proved
  L5  an evidence id that does not exist grounds nothing
  L6  a verdict proven with no grounding from the start is flagged "has no
      grounding", not "grounding lost"
"""

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from eye.services.narrative_map_service import NarrativeMapService

from dm_harness import Harness, plan
from test_dm_map_investigation import USB_NAR, USBSTOR

AUDIT = "narrative_map_audit.jsonl"
TAMPER = re.compile(r"outside the Narrative Map|tamper|changed, removed|does not verify|was changed", re.I)


def _c(svc, **ev):
    ev.setdefault("reason", "r")
    return svc.commit(ev)


def _n(svc, nid):
    return next((x for x in svc.load_graph()["narratives"] if x["id"] == nid), None)


# --------------------------------------------------------------------------- #
# M2 - B1's other direction
# --------------------------------------------------------------------------- #
def test_m2_an_earlier_proven_claim_never_decides_a_new_verdict():
    staged, stage_sub = "Data was staged for copying", "LNK files point at a staging folder"
    q1 = "Was a USB drive used to take data?"
    plan1 = plan("A USB drive was used to take data",
                 (staged, [(stage_sub, "lnk staging folder")]),
                 (USB_NAR, [(USBSTOR, "USBSTOR key")]))
    q2 = "Did mimikatz run on this host?"
    plan2 = plan("Mimikatz ran on this host",
                 ("Mimikatz ran", [("Prefetch records a MIMIKATZ.EXE run", "prefetch entry")]))
    h = Harness()
    try:
        h.ask(q1, plan1, {stage_sub: "NOT-PROVEN", USBSTOR: "NOT-PROVEN"})
        assert h.graph()["verdict"]["state"] != "proven"
        # A later "dive deeper" proves question 1's USB claim without re-deciding the verdict.
        sub = h.one(USBSTOR)["id"]
        h.nms.attach_evidence(sub, {"kicker": "usbstor", "data": "USBSTOR Disk&Ven_SanDisk",
                                    "ref": "registry_data.db:usbstor:1"})
        h.nms.set_state(sub, "proven", reason="Supporting evidence attached.")
        h.nms.set_state(h.one(USB_NAR)["id"], "proven", reason="Established by a proven sub-narrative.")
        assert h.one(USB_NAR)["state"] == "proven"
        # Question 2 proves nothing.
        h.ask(q2, plan2, {"Prefetch records a MIMIKATZ.EXE run": "NOT-PROVEN"})
        v = h.graph()["verdict"]
        assert v["title"] == "Mimikatz ran on this host"
        assert v["state"] == "unproven", "question 1's proven claim decided question 2's verdict"
        assert h.one(USB_NAR)["state"] == "proven", "question 2 changed question 1's proven claim"
    finally:
        h.close()


# --------------------------------------------------------------------------- #
# L1 - grp/grp_n are chained
# --------------------------------------------------------------------------- #
def _rows(d):
    p = Path(d) / "EYE_Logs" / AUDIT
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _write_rows(d, rows):
    with open(Path(d) / "EYE_Logs" / AUDIT, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def test_l1_editing_a_row_group_is_tampering_never_a_silent_cut():
    d = tempfile.mkdtemp(prefix="dm6_l1_")
    try:
        s = NarrativeMapService(d, model_name="g")
        _c(s, action="CREATE", actor="eye", kind="narrative", id="A", object={"id": "A", "title": "A"})
        _c(s, action="CREATE", actor="eye", kind="evidence", id="e1", object={"id": "e1", "data": "row"}, to="A")
        _c(s, action="STATE_CHANGE", actor="eye", kind="narrative", id="A", state="proven")
        # Rows without grp/grp_n (single changes) verify as before.
        assert all("grp" not in r for r in _rows(d))
        j = json.loads(NarrativeMapService(d, model_name="g").load_graph_json())
        assert j["chain_intact"] and j["integrity"]["ok"], j["integrity"]
        # An investigator DETACH the rule follows with its own row: a group of two.
        res = _c(s, action="DETACH", actor="investigator", kind="evidence", id="e1", evidenceId="e1", x=1, y=1)
        assert res["ok"] and res.get("rule_rows"), res
        rows = _rows(d)
        assert rows[-1].get("grp_n") == 2, "no row group to edit"
        rows[-1]["grp_n"] = 9
        rows[-2]["grp_n"] = 9
        _write_rows(d, rows)
        before = (Path(d) / "EYE_Logs" / AUDIT).read_bytes()
        s2 = NarrativeMapService(d, model_name="g")
        j = json.loads(s2.load_graph_json())
        assert (Path(d) / "EYE_Logs" / AUDIT).read_bytes() == before, \
            "valid rows were cut from the log because a group size was edited"
        assert len(_rows(d)) == len(rows)
        assert not j["chain_intact"] or any(re.search(r"does not verify|changed|tamper", i, re.I)
                                            for i in j["integrity"]["issues"]), \
            f"an edited row group was not reported as a changed chain: {j['integrity']}"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# L2 - two instances on one case
# --------------------------------------------------------------------------- #
def test_l2_two_instances_never_fork_the_chain():
    d = tempfile.mkdtemp(prefix="dm6_l2_")
    try:
        a = NarrativeMapService(d, model_name="g")
        b = NarrativeMapService(d, model_name="g")
        a.load_graph()
        b.load_graph()
        ra = _c(a, action="CREATE", actor="investigator", kind="narrative", id="A",
                object={"id": "A", "title": "A", "state": "needs"})
        rb = _c(b, action="CREATE", actor="investigator", kind="narrative", id="B",
                object={"id": "B", "title": "B", "state": "needs"})
        if not rb.get("ok"):
            assert rb.get("error"), "the second instance refused with no words"
            assert not b.integrity()["ok"], "the second instance refuses but its map does not say why"
        c = NarrativeMapService(d, model_name="g")
        j = json.loads(c.load_graph_json())
        assert j["chain_intact"] and c.verify_chain(), f"two instances forked the chain: {j['integrity']}"
        assert not any(TAMPER.search(i) for i in j["integrity"]["issues"]), j["integrity"]
        ids = {n["id"] for n in c.load_graph()["narratives"]}
        for nid, res in (("A", ra), ("B", rb)):
            if res.get("ok"):
                assert nid in ids, f"narrative {nid} was sealed and then lost"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# L3 - the triage dedupe and the investigator's note
# --------------------------------------------------------------------------- #
def test_l3_triage_dedupe_keeps_a_card_with_an_investigators_note():
    s = NarrativeMapService(None, model_name="g")
    _c(s, action="CREATE", actor="eye", kind="narrative", id="SI", reason="seed",
       object={"id": "SI", "title": "System Identity", "reason": "DESKTOP-01, Win10"})
    assert _c(s, action="NOTE", actor="investigator", kind="narrative", id="SI",
              note={"by": "investigator", "text": "Hostname confirmed with IT on 11-19; asset tag 4471."})["ok"]
    s.remove_narratives_by_title(["System Identity", "Immediate Technical Observations"])
    si = _n(s, "SI")
    assert si is not None, "the triage dedupe deleted a card carrying the investigator's note"
    assert "asset tag 4471" in json.dumps(si)


# --------------------------------------------------------------------------- #
# L4 - the Eye's evidence under the investigator's proven claim
# --------------------------------------------------------------------------- #
def test_l4_eye_may_not_edit_evidence_grounding_an_investigator_claim():
    s = NarrativeMapService(None, model_name="g")
    _c(s, action="CREATE", actor="eye", kind="narrative", id="A", object={"id": "A", "title": "Mimikatz ran"})
    _c(s, action="CREATE", actor="eye", kind="evidence", id="e1",
       object={"id": "e1", "data": "MIMIKATZ.EXE ran 3 times", "kicker": "prefetch"}, to="A")
    _c(s, action="STATE_CHANGE", actor="eye", kind="narrative", id="A", state="proven")
    assert _c(s, action="STATE_CHANGE", actor="investigator", kind="narrative", id="A", state="proven")["ok"]
    res = _c(s, action="EDIT", actor="eye", kind="evidence", id="e1", patch={"data": "NOTEPAD.EXE ran once"})
    assert not res["ok"], "the Eye rewrote the evidence under the investigator's proven claim"
    assert s.load_graph()["evidence"]["e1"]["data"] == "MIMIKATZ.EXE ran 3 times"


# --------------------------------------------------------------------------- #
# L5 - a ghost evidence id
# --------------------------------------------------------------------------- #
def test_l5_an_evidence_id_that_does_not_exist_grounds_nothing():
    s = NarrativeMapService(None, model_name="g")
    _c(s, action="CREATE", actor="eye", kind="narrative", id="G",
       object={"id": "G", "title": "Ghost-proven", "state": "proven", "evs": ["no_such_evidence"]})
    g = _n(s, "G")
    assert g is None or g["state"] != "proven", "an Eye claim is proven by an evidence id that does not exist"
    _c(s, action="CREATE", actor="eye", kind="narrative", id="H", object={"id": "H", "title": "Open claim"})
    _c(s, action="ATTACH", actor="eye", kind="narrative", id="H", evidenceId="no_such_evidence_2")
    s.set_state("H", "proven", reason="Eye")
    assert _n(s, "H")["state"] != "proven", "an ATTACH of an id that does not exist grounded a claim"


# --------------------------------------------------------------------------- #
# L6 - never grounded is not "lost"
# --------------------------------------------------------------------------- #
def test_l6_a_verdict_proven_with_no_grounding_is_flagged_as_such():
    s = NarrativeMapService(None, model_name="g")
    res = s.set_verdict_state("proven", reason="x")
    v = s.load_graph()["verdict"]
    if res and res.get("ok") and v["state"] == "proven":
        flag = v.get("groundingLost") or ""
        assert re.search(r"\bno\b.{0,40}(ground|evidence)|not grounded", flag, re.I), \
            f"a verdict proven on nothing carries no flag in words: {flag!r}"
        assert not re.search(r"\blost\b|any more|no longer|\bgone\b", flag, re.I), \
            f"a verdict that never had grounding is told it lost it: {flag!r}"
