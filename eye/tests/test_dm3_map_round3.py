"""
Round DM, round 3 - from the second fresh review of dm 0f7a91a. Locked with
DM-LOCK3.sha256; the contract is DM-TEST-CONTRACT-R3.md. Every test here fails on
0f7a91a.

Two rules, tested path by path instead of hole by hole:

  RULE 1  The Eye side never changes, retitles, relinks, deletes or moves evidence
          off a card the investigator owns. The investigator owns a card's STATE
          when they set it (needs, absolute, negative, proven), and its CONTENT when
          they wrote or edited it. The verdict is a card. The Eye may still attach
          NEW evidence to an investigator's narrative, and add notes. Nothing proven
          ever changes its claim text.
  RULE 2  Every audit-log I/O failure leaves the chain continuous, or refuses
          further commits until the map is reloaded. Never a torn chain, never a
          false tampering report.

INVENTORY (0f7a91a). "tested by" names the test in this file, or the earlier
round's test that already holds the path.

Eye-side paths that change the map (the narrative_map_service API with actor
'eye', and every query_processor flow that reaches it):
  E1  NarrativeMapService.commit(actor='eye', EDIT narrative title/reason) ....... test_rule1_eye_primitive[edit-*]
  E2  upsert_finding_narrative: EDIT of an existing card found by created_from .. test_rule1_eye_primitive[upsert-retitle-*]
  E3  upsert_finding_narrative: CREATE (new card only) ........................... creates, touches no owned card
  E4  attach_evidence: CREATE evidence onto a narrative (allowed on owned cards) . test_rule1_eye_primitive[attach-new-evidence-allowed]
  E5  attach_evidence -> set_state(proven) ...................................... round 2 R4/R6
  E6  set_state (STATE_CHANGE/MARK_NEGATIVE by the Eye) .......................... round 2 R4 (investigator-set states)
  E7  commit(actor='eye', MAKE_ABSOLUTE/MAKE_BASE, needs/absolute) ............... round 1 B4
  E8  commit(actor='eye', ATTACH that moves evidence off a card) ................. test_rule1_eye_primitive[attach-move-*]
  E9  commit(actor='eye', DETACH) ............................................... test_rule1_eye_primitive[detach-*]
  E10 commit(actor='eye', DELETE evidence) ...................................... test_rule1_eye_primitive[delete-evidence-*]
  E11 commit(actor='eye', DELETE narrative) ..................................... test_rule1_eye_primitive[delete-narrative]
  E12 remove_narratives_by_title (triage dedupe -> DELETE) ....................... test_rule1_eye_primitive[remove-by-title]
  E13 commit(actor='eye', LINK) ................................................. test_rule1_eye_primitive[link-*]
  E14 commit(actor='eye', UNLINK) ............................................... test_rule1_eye_primitive[unlink]
  E15 commit(actor='eye', MOVE) ................................................. test_rule1_eye_primitive[move]
  E16 commit(actor='eye', EDIT evidence) ........................................ test_rule1_eye_primitive[edit-evidence]
  E17 commit(actor='eye', EDIT global) / upsert_global(card_id) EDIT ............. test_rule1_eye_primitive[edit-global, upsert-global]
  E18 commit(actor='eye', DELETE global) ........................................ test_rule1_eye_primitive[delete-global]
  E19 set_verdict (EDIT verdict) ................................................ test_rule1_eye_primitive[verdict-*]
  E20 set_verdict_state (STATE_CHANGE verdict) .................................. test_rule1_eye_primitive[verdict-state-*]
  E21 sync_from_plan (CREATE only, skips an existing title) ...................... creates, touches no owned card
  E22 commit(actor='eye', NOTE) ................................................. allowed
  E23 rule-made changes (_enforce_invariant) sealed inside another actor's row ... test_rule_change_is_its_own_row
  E24 grounding: an investigator claim with no evidence grounds an Eye claim ...... test_l6_ungrounded_investigator_support
  query_processor flows:
  F1  _sync_narratives_from_findings, flat main claim (key = sub-question only) ... test_h1_*
  F2  _sync_narratives_from_findings, flat behaviours (key = position) ........... test_h1_*
  F3  _sync_narratives_from_findings, focus ("dive deeper") -> attach_evidence ... round 1 B8 (E4/E5)
  F4  _finalize_verdict -> set_verdict / set_verdict_state ....................... test_m2_flat_finalize_keeps_the_investigators_verdict
  F5  early goal-claim set_verdict (process_query, decomposed flat question) ..... E19 [verdict-edit-state-owned]
  F6  _seed_hierarchy_map -> set_verdict + set_verdict_state('open') + upserts .... test_m2_hierarchy_keeps_the_investigators_verdict
  F7  _resolve_substep -> attach_evidence / set_state ............................ round 2 R4/R6
  F8  _mark_moot -> set_state ................................................... round 2 R4 (E6)
  F9  triage -> upsert_global x2 + remove_narratives_by_title .................... E12, E17
  F10 investigator 'proven' on an Eye card the rule reverses in the same commit .. test_l7_*

Audit-log I/O paths:
  A1  startup: exists() + read_bytes() in _recover_chain ......................... test_m4_failed_startup_read
  A2  startup: torn-line repair (tmp write_text + replace) ....................... test_a2_failed_torn_repair
  A3  startup: torn line kept aside (_keep_aside write_bytes) .................... reported "(could not be kept)"; chain unaffected
  A4  append: stat() size before the append (None on a new case) ................. test_m3_first_append_on_a_new_case
  A5  append: open('a') + write + flush in _seal ................................. round 2 R1
  A6  append failure: os.truncate cut-back ...................................... test_m5_failed_cut_back
  A7  verify_chain read ......................................................... round 2 L6
  A8  recent_audit file read (more rows than kept in memory) ..................... read only
  A9  map save tmp + replace after the seal ...................................... round 2 L1
  A10 corrupt map kept aside .................................................... round 1 B9

Counts: 34 Eye-side paths (24 service, 10 query_processor), 10 audit I/O paths.
"""

import builtins
import copy
import io
import json
import logging
import os
import pathlib
import re
import shutil
import tempfile
import types
from pathlib import Path

import pytest

from eye.services.narrative_map_service import NarrativeMapService
from eye.services.query_processor import QueryProcessor

from dm_harness import Harness, plan

AUDIT = "narrative_map_audit.jsonl"


def _c(svc, **ev):
    ev.setdefault("reason", "r")
    return svc.commit(ev)


def _n(svc, nid):
    return next((x for x in svc.load_graph()["narratives"] if x["id"] == nid), None)


# --------------------------------------------------------------------------- #
# RULE 1, primitive by primitive
# --------------------------------------------------------------------------- #
def _owned_map():
    """A map holding every kind of investigator-owned card, plus Eye cards."""
    svc = NarrativeMapService(None, model_name="gemma-test")
    inv = lambda **e: _c(svc, actor="investigator", **e)  # noqa: E731
    # I_AUTH: written by the investigator, with an evidence card the investigator made.
    assert inv(action="CREATE", kind="narrative", id="I_AUTH",
               object={"id": "I_AUTH", "title": "System Identity", "state": "absolute"})["ok"]
    assert inv(action="CREATE", kind="evidence", id="e_inv",
               object={"id": "e_inv", "kicker": "warrant", "data": "Seizure report p.3"}, to="I_AUTH")["ok"]
    assert inv(action="MOVE", kind="narrative", id="I_AUTH", x=10, y=20)["ok"]
    # E_STATE: an Eye claim whose state the investigator set (proven, with its evidence).
    sid = svc.upsert_finding_narrative("Mimikatz executed", "Prefetch shows it.", "q:state",
                                       evidence=[{"kicker": "prefetch", "data": "MIMIKATZ.EXE run 3x",
                                                  "ref": "prefetch.db:prefetch_data:12"}])
    assert inv(action="STATE_CHANGE", kind="narrative", id=sid, state="proven")["ok"]
    # E_EDIT: an Eye claim the investigator re-worded.
    eid = svc.upsert_finding_narrative("Rclone ran", "SRUM shows it.", "q:edit", evidence=[], state="open")
    assert inv(action="EDIT", kind="narrative", id=eid, patch={"title": "Rclone ran twice (investigator)"})["ok"]
    # E_FREE: a plain Eye claim (a destination).
    fid = svc.upsert_finding_narrative("Something else", "r", "q:free", evidence=[], state="open")
    # Globals: one the investigator wrote, one the Eye wrote and the investigator edited.
    assert inv(action="CREATE", kind="global", id="g_inv",
               object={"id": "g_inv", "kicker": "note", "title": "Interview notes", "body": "Suspect denies."})["ok"]
    svc.upsert_global("system identity", "System Identity", "DESKTOP-01", card_id="g_sys_identity")
    assert inv(action="EDIT", kind="global", id="g_sys_identity", patch={"body": "DESKTOP-01 (confirmed by IT)"})["ok"]
    # The verdict, written by the investigator.
    assert inv(action="EDIT", kind="verdict", id="verdict",
               patch={"title": "Insider copied the payroll file", "reason": "Interview + DLP"})["ok"]
    assert inv(action="STATE_CHANGE", kind="verdict", id="verdict", state="proven")["ok"]
    e_s = _n(svc, sid)["evs"][0]
    return svc, {"I_AUTH": "I_AUTH", "E_STATE": sid, "E_EDIT": eid, "E_FREE": fid, "e_s": e_s}


def _snapshot(svc, ids):
    g = svc.load_graph()
    out = {}
    for key in ("I_AUTH", "E_STATE", "E_EDIT"):
        n = next((x for x in g["narratives"] if x["id"] == ids[key]), None)
        out[key] = None if n is None else {
            "title": n.get("title"), "reason": n.get("reason"), "state": n.get("state"),
            "evs": list(n.get("evs") or []), "x": n.get("x"), "y": n.get("y"),
            "links": sorted((l["from"], l["to"]) for l in g["links"] if ids[key] in (l["from"], l["to"])),
        }
    for eid in ("e_inv", ids["e_s"]):
        e = g["evidence"].get(eid)
        out[eid] = None if e is None else {k: e.get(k) for k in ("kicker", "data", "reason", "ref", "free")}
    for gid in ("g_inv", "g_sys_identity"):
        c = next((x for x in g.get("globals", []) if x.get("id") == gid), None)
        out[gid] = None if c is None else {k: c.get(k) for k in ("kicker", "title", "body")}
    v = g["verdict"]
    out["verdict"] = {k: v.get(k) for k in ("title", "reason", "state")}
    return out


def _eye(svc, **ev):
    return _c(svc, actor="eye", **ev)


CASES = {
    "edit-investigator-narrative": lambda s, i: _eye(s, action="EDIT", kind="narrative", id=i["I_AUTH"],
                                                     patch={"title": "Eye title", "reason": "Eye reason"}),
    "edit-state-owned-narrative": lambda s, i: _eye(s, action="EDIT", kind="narrative", id=i["E_STATE"],
                                                    patch={"title": "Eye retitle"}),
    "edit-content-owned-narrative": lambda s, i: _eye(s, action="EDIT", kind="narrative", id=i["E_EDIT"],
                                                      patch={"reason": "Eye reason"}),
    "upsert-retitle-state-owned": lambda s, i: s.upsert_finding_narrative(
        "Rclone uploaded 4 GB to mega.nz", "Eye reason", "q:state", evidence=[], state="open"),
    "attach-move-off-state-owned": lambda s, i: _eye(s, action="ATTACH", kind="evidence", id=i["e_s"],
                                                     to=i["E_FREE"]),
    "attach-move-investigator-evidence": lambda s, i: _eye(s, action="ATTACH", kind="narrative", id=i["E_FREE"],
                                                           evidenceId="e_inv", **{"from": i["I_AUTH"]}),
    "detach-off-state-owned": lambda s, i: _eye(s, action="DETACH", kind="evidence", id=i["e_s"]),
    "detach-investigator-evidence": lambda s, i: _eye(s, action="DETACH", kind="narrative", id=i["I_AUTH"],
                                                      evidenceId="e_inv"),
    "delete-evidence-of-state-owned": lambda s, i: _eye(s, action="DELETE", kind="evidence", id=i["e_s"]),
    "delete-evidence-investigator-card": lambda s, i: _eye(s, action="DELETE", kind="evidence", id="e_inv"),
    "delete-narrative": lambda s, i: _eye(s, action="DELETE", kind="narrative", id=i["I_AUTH"]),
    "remove-by-title": lambda s, i: s.remove_narratives_by_title(["System Identity"]),
    "link-investigator-under-eye": lambda s, i: _eye(s, action="LINK", kind="narrative", id=i["I_AUTH"],
                                                     **{"from": i["I_AUTH"], "to": i["E_FREE"]}),
    "link-eye-under-investigator": lambda s, i: _eye(s, action="LINK", kind="narrative", id=i["E_FREE"],
                                                     **{"from": i["E_FREE"], "to": i["E_STATE"]}),
    "unlink": lambda s, i: _eye(s, action="UNLINK", kind="narrative", id=i["I_AUTH"],
                                **{"from": i["I_AUTH"], "to": "verdict"}),
    "move": lambda s, i: _eye(s, action="MOVE", kind="narrative", id=i["I_AUTH"], x=900, y=900),
    "edit-evidence": lambda s, i: _eye(s, action="EDIT", kind="evidence", id="e_inv", patch={"data": "Eye data"}),
    "edit-global": lambda s, i: _eye(s, action="EDIT", kind="global", id="g_inv", patch={"body": "Eye body"}),
    "upsert-global": lambda s, i: s.upsert_global("system identity", "System Identity", "DESKTOP-99",
                                                  card_id="g_sys_identity"),
    "delete-global": lambda s, i: _eye(s, action="DELETE", kind="global", id="g_inv"),
    "verdict-edit": lambda s, i: s.set_verdict("A USB drive was connected", "Goal of this investigation — still open."),
    "verdict-state": lambda s, i: s.set_verdict_state("open", reason="A new investigation started."),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_rule1_eye_primitive(case):
    svc, ids = _owned_map()
    before = _snapshot(svc, ids)
    try:
        CASES[case](svc, ids)
    except Exception as e:  # noqa: BLE001 - a raise is a failure too
        pytest.fail(f"{case}: the Eye path raised instead of refusing: {e!r}")
    after = _snapshot(svc, ids)
    changed = {k: (before[k], after[k]) for k in before if before[k] != after[k]}
    assert changed == {}, f"{case}: the Eye changed investigator-owned cards: {changed}"


def test_rule1_verdict_owned_by_state_alone():
    # The investigator decided the verdict's state but left its default title: the
    # Eye's early goal-claim (and any set_verdict) must not retitle it either.
    svc = NarrativeMapService(None, model_name="gemma-test")
    assert _c(svc, action="STATE_CHANGE", actor="investigator", kind="verdict", id="verdict",
              state="unproven")["ok"]
    before = {k: svc.load_graph()["verdict"].get(k) for k in ("title", "reason", "state")}
    svc.set_verdict("Whether a USB drive was connected", "Goal of this investigation — still open.")
    svc.set_verdict_state("open", reason="A new investigation started.")
    after = {k: svc.load_graph()["verdict"].get(k) for k in ("title", "reason", "state")}
    assert after == before, f"the Eye changed a verdict whose state the investigator set: {before} -> {after}"


def test_rule1_nothing_proven_changes_its_claim_text():
    svc = NarrativeMapService(None, model_name="gemma-test")
    nid = svc.upsert_finding_narrative("Mimikatz ran", "r", "q:mimi",
                                       evidence=[{"kicker": "pf", "data": "row", "ref": "pf.db:t:1"}])
    assert _n(svc, nid)["state"] == "proven"
    svc.upsert_finding_narrative("Data was exfiltrated", "r", "q:mimi", evidence=[], state="open")
    _c(svc, actor="eye", action="EDIT", kind="narrative", id=nid, patch={"title": "Rclone uploaded 4 GB"})
    titles = {n["id"]: n["title"] for n in svc.load_graph()["narratives"]}
    assert titles[nid] == "Mimikatz ran", f"a proven claim was retitled to {titles[nid]!r}"


def test_rule1_attach_new_evidence_still_allowed():
    # What the Eye may still do: attach NEW evidence to an investigator narrative (its
    # state does not move). And the triage dedupe (remove_narratives_by_title) leaves
    # the investigator's own "System Identity" narrative in place.
    svc, ids = _owned_map()
    res = svc.attach_evidence(ids["I_AUTH"], {"kicker": "amcache", "data": "new row", "ref": "am.db:t:4"})
    assert res and res["ok"], res
    assert len(_n(svc, "I_AUTH")["evs"]) == 2 and _n(svc, "I_AUTH")["state"] == "absolute"
    svc.remove_narratives_by_title(["System Identity"])
    assert _n(svc, "I_AUTH") is not None, "triage deleted the investigator's narrative"


# --------------------------------------------------------------------------- #
# E24 / L6: support from an investigator claim with no evidence grounds nothing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("child_state", ["proven", "absolute"])
def test_l6_ungrounded_investigator_support(child_state):
    svc = NarrativeMapService(None, model_name="gemma-test")
    act = {"proven": ("STATE_CHANGE", {"state": "proven"}), "absolute": ("MAKE_ABSOLUTE", {})}[child_state]
    assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="I",
              object={"id": "I", "title": "Investigator claim", "state": "needs"})["ok"]
    _c(svc, action=act[0], actor="investigator", kind="narrative", id="I", **act[1])
    assert _c(svc, action="CREATE", actor="eye", kind="narrative", id="E",
              object={"id": "E", "title": "Eye claim", "state": "open"})["ok"]
    # Whoever links it (the Eye is refused by rule 1; the investigator may), the Eye
    # claim is still not proven by a claim that has no evidence under it.
    _c(svc, action="LINK", actor="investigator", kind="narrative", id="I", **{"from": "I", "to": "E"})
    svc.set_state("E", "proven", reason="Supported by the investigator's claim.")
    e = _n(svc, "E")
    assert e["evs"] == []
    assert e["state"] != "proven", f"an Eye claim is proven with no evidence anywhere under it ({child_state} child)"


# --------------------------------------------------------------------------- #
# L7: the investigator's 'proven' on an ungrounded Eye narrative
# --------------------------------------------------------------------------- #
def test_l7_investigator_proven_on_an_ungrounded_eye_claim_is_refused_in_words():
    svc = NarrativeMapService(None, model_name="gemma-test")
    assert _c(svc, action="CREATE", actor="eye", kind="narrative", id="A",
              object={"id": "A", "title": "A", "state": "open"})["ok"]
    rows = len(svc.recent_audit(limit=10000))
    res = _c(svc, action="STATE_CHANGE", actor="investigator", kind="narrative", id="A", state="proven",
             reason="I am sure.")
    assert res["ok"] is False, "the commit was accepted and then reversed by the rule in the same row"
    assert re.search(r"evidence", res.get("error", ""), re.I) and re.search(r"absolute", res.get("error", ""), re.I), \
        f"the refusal does not say what to do (attach evidence, or make it absolute): {res.get('error')!r}"
    assert _n(svc, "A")["state"] == "open"
    assert len(svc.recent_audit(limit=10000)) == rows


# --------------------------------------------------------------------------- #
# Migration finding / E23: a rule-made change is its own row
# --------------------------------------------------------------------------- #
def test_rule_change_is_its_own_row():
    d = tempfile.mkdtemp(prefix="dm3_rule_")
    try:
        logs = Path(d) / "EYE_Logs"
        logs.mkdir(parents=True)
        # An old map (no audit log yet) holding an artefact the rule now rejects: an
        # Eye narrative proven with no evidence.
        old = {"verdict": {"id": "verdict", "title": "Old verdict", "reason": "r", "state": "open",
                           "authoredBy": "eye:gemma"},
               "narratives": [{"id": "OLD", "title": "Relabelled claim", "state": "proven",
                               "authoredBy": "eye:gemma", "evs": [], "notes": []}],
               "evidence": {}, "globals": [], "links": [{"id": "l_OLD", "from": "OLD", "to": "verdict"}]}
        (logs / "narrative_map.json").write_text(json.dumps(old), encoding="utf-8")
        svc = NarrativeMapService(d, model_name="gemma-test")
        res = _c(svc, action="MOVE", actor="investigator", kind="verdict", id="verdict", x=5, y=6,
                 reason="Moved the verdict.")
        assert res["ok"], res
        rows = svc.recent_audit(limit=100)[::-1]
        mine = [r for r in rows if r["actor"] == "investigator"]
        assert len(mine) == 1 and mine[0]["action"] == "MOVE"
        rule = [r for r in rows if r["actor"] == "rule"]
        assert rule, f"the rule's flip was sealed inside the investigator's row: {[(r['seq'], r['actor'], r['action']) for r in rows]}"
        assert any("OLD" in (r.get("card_id", "") + r.get("target", "")) for r in rule)
        assert _n(svc, "OLD")["state"] == "negative"
        assert svc.verify_chain()
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------- #
# H1: flat-path keys
# --------------------------------------------------------------------------- #
def _flat_qp(svc):
    qp = QueryProcessor.__new__(QueryProcessor)
    qp.logger = logging.getLogger("dm3-flat")
    qp.cm = types.SimpleNamespace(narrative_map_service=svc,
                                  model_router=types.SimpleNamespace(config={"model_name": "gemma-test"}))
    qp._watched_map = None
    return qp


MIMI_ROWS = [{"tool_name": "query_database", "success": True, "parameters": {"database_name": "prefetch.db"},
              "result": {"success": True, "data": [{"database": "prefetch.db", "table": "prefetch_data",
                                                    "row_id": 12, "name": "MIMIKATZ.EXE"}]}}]
CK = [{"q": "What ran on the host?", "status": "answered", "kind": "question", "why": ""}]


def _mimi_trace(conclusion="Mimikatz ran", claim="Prefetch shows MIMIKATZ.EXE ran"):
    return {"sub_questions": [{"conclusion": conclusion, "status": "answered", "behaviors": [
        {"claim": claim, "why": "p", "evidence": [{"ref": "prefetch.db:prefetch_data:12", "note": "n"}]}]}]}


def test_h1_another_question_never_relabels_a_flat_claim():
    svc = NarrativeMapService(None, model_name="gemma-test")
    qp = _flat_qp(svc)
    qp._sync_narratives_from_findings(CK, MIMI_ROWS, _mimi_trace(), lambda *a, **k: None, "Was mimikatz used?", "x")
    before = {n["id"]: (n["title"], n["state"], list(n["evs"])) for n in svc.load_graph()["narratives"]}
    assert ("Prefetch shows MIMIKATZ.EXE ran", "proven") in {(t, s) for t, s, _ in before.values()}
    t2 = {"sub_questions": [{"conclusion": "Data was exfiltrated", "status": "answered", "behaviors": [
        {"claim": "Rclone uploaded 4 GB to mega.nz", "why": "p",
         "evidence": [{"ref": "srum.db:network:7", "note": "invented"}]}]}]}
    qp._sync_narratives_from_findings(CK, [], t2, lambda *a, **k: None, "Was data exfiltrated?", "x")
    after = {n["id"]: (n["title"], n["state"], list(n["evs"])) for n in svc.load_graph()["narratives"]}
    for nid, v in before.items():
        assert after.get(nid) == v, f"question 2 changed question 1's card: {v} -> {after.get(nid)}"
    new = [v for k, v in after.items() if k not in before]
    assert any(t == "Rclone uploaded 4 GB to mega.nz" and s != "proven" and evs == [] for t, s, evs in new)


def test_h1_same_question_different_claim_keeps_the_proven_text():
    svc = NarrativeMapService(None, model_name="gemma-test")
    qp = _flat_qp(svc)
    qp._sync_narratives_from_findings(CK, MIMI_ROWS, _mimi_trace(), lambda *a, **k: None, "Was mimikatz used?", "x")
    qp._sync_narratives_from_findings(CK, MIMI_ROWS,
                                      _mimi_trace("Mimikatz ran twice", "Prefetch shows two MIMIKATZ.EXE runs"),
                                      lambda *a, **k: None, "Was mimikatz used?", "x")
    proven = {n["title"] for n in svc.load_graph()["narratives"] if n["state"] == "proven"}
    assert "Prefetch shows MIMIKATZ.EXE ran" in proven, f"a proven claim changed its text: {proven}"
    assert "Mimikatz ran" in {n["title"] for n in svc.load_graph()["narratives"]}


# --------------------------------------------------------------------------- #
# M2: the investigator's verdict through both investigation paths
# --------------------------------------------------------------------------- #
def _own_verdict(svc):
    assert _c(svc, action="EDIT", actor="investigator", kind="verdict", id="verdict", reason="my conclusion",
              patch={"title": "Insider copied the payroll file", "reason": "Interview + DLP"})["ok"]
    assert _c(svc, action="STATE_CHANGE", actor="investigator", kind="verdict", id="verdict",
              reason="decided", state="proven")["ok"]
    return {k: svc.load_graph()["verdict"].get(k) for k in ("title", "reason", "state")}


def test_m2_hierarchy_keeps_the_investigators_verdict():
    h = Harness()
    try:
        before = _own_verdict(h.nms)
        P = plan("A USB drive was connected", ("USB drive was connected", [("USBSTOR lists a storage device", "USBSTOR key")]))
        h.ask("Was a USB drive connected?", P, {"USBSTOR lists a storage device": "NOT-PROVEN"})
        after = {k: h.graph()["verdict"].get(k) for k in ("title", "reason", "state")}
        assert after == before, f"a hierarchical investigation overwrote the investigator's verdict: {after}"
    finally:
        h.close()


def test_m2_flat_finalize_keeps_the_investigators_verdict():
    svc = NarrativeMapService(None, model_name="gemma-test")
    before = _own_verdict(svc)
    qp = _flat_qp(svc)
    mains = qp._sync_narratives_from_findings(
        [{"q": "Was a USB drive connected?", "status": "answered", "kind": "question", "why": ""}], [],
        {"sub_questions": [{"conclusion": "", "status": "inconclusive", "behaviors": []}]},
        lambda *a, **k: None, "Was a USB drive connected?", "No.")
    qp._finalize_verdict("No USB device is recorded.", "Was a USB drive connected?",
                         mains_ids=mains or [], goal_from_query=True)
    after = {k: svc.load_graph()["verdict"].get(k) for k in ("title", "reason", "state")}
    assert after == before, f"the flat finalize overwrote the investigator's verdict: {after}"


# --------------------------------------------------------------------------- #
# L8: Tier A hard bound with many stipulations
# --------------------------------------------------------------------------- #
def test_l8_tier_a_hard_bound_keeps_every_stipulation_known():
    svc = NarrativeMapService(None, model_name="gemma-test")
    for i in range(25):
        assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id=f"S{i}",
                  object={"id": f"S{i}", "title": f"Stipulated fact number {i} " + "w" * 250,
                          "state": "absolute"})["ok"]
    for cap in (3000, 600):
        ob = svc.overview_block(max_chars=cap)
        assert len(ob) <= cap, f"Tier A is {len(ob)} characters for a cap of {cap}"
        shown = {int(m) for m in re.findall(r"Stipulated fact number (\d+)", ob)}
        missing = 25 - len(shown)
        if cap == 3000:
            assert missing == 0, f"cap 3000 lost {missing} stipulations"
        if missing:
            counts = {int(m) for m in re.findall(
                r"(\d+)\s+(?:more\s+|further\s+|other\s+)?(?:investigator\s+)?(?:stipulat\w*|absolute\w*|fact\w*)", ob)}
            assert missing in counts, f"cap {cap}: {missing} stipulations vanished with no count"


# --------------------------------------------------------------------------- #
# RULE 2: audit-log I/O failures
# --------------------------------------------------------------------------- #
class _HalfWriter:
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

    def truncate(self, *a):
        raise PermissionError(13, "another process has the file open")

    def write(self, t):
        self.f.write(t[:len(t) // 2])
        self.f.flush()
        raise OSError(28, "No space left on device")


def _patch_half_append(monkeypatch):
    real_open, real_io_open = builtins.open, io.open

    def half(real):
        def _open(file, mode="r", *a, **k):
            f = real(file, mode, *a, **k)
            try:
                hit = str(os.fspath(file)).endswith(AUDIT) and "a" in mode
            except TypeError:
                hit = False
            return _HalfWriter(f) if hit else f
        return _open

    monkeypatch.setattr(builtins, "open", half(real_open))
    monkeypatch.setattr(io, "open", half(real_io_open))
    return lambda: (monkeypatch.setattr(builtins, "open", real_open), monkeypatch.setattr(io, "open", real_io_open))


def _rows(d):
    p = Path(d) / "EYE_Logs" / AUDIT
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def _clean_restart(d):
    fresh = NarrativeMapService(d, model_name="gemma-test")
    payload = json.loads(fresh.load_graph_json())
    return fresh, payload


def test_m3_first_append_on_a_new_case(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm3_m3_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        undo = _patch_half_append(monkeypatch)
        res = _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
                 object={"id": "A", "title": "A", "state": "needs"})
        undo()
        assert res["ok"] is False
        audit = Path(d) / "EYE_Logs" / AUDIT
        assert (not audit.exists()) or audit.read_bytes() == b"", "the first failed append left a torn row"
        res = _c(svc, action="CREATE", actor="investigator", kind="narrative", id="B",
                 object={"id": "B", "title": "B", "state": "needs"})
        assert res["ok"], res
        assert res["audit"]["seq"] == 1 and res["audit"]["prevHash"] == ""
        fresh, payload = _clean_restart(d)
        assert payload["chain_intact"] is True
        assert payload["integrity"]["ok"], payload["integrity"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_m4_failed_startup_read(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm3_m4_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        for i in range(3):
            assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id=f"A{i}",
                      object={"id": f"A{i}", "title": "A", "state": "needs"})["ok"]
        last = _rows(d)[-1]
        fails = {"n": 0}

        def is_audit(p):
            try:
                return str(os.fspath(p)).endswith(AUDIT)
            except TypeError:
                return False

        real_rb, real_open, real_io_open = pathlib.Path.read_bytes, builtins.open, io.open

        def flaky_rb(self):
            if is_audit(self) and fails["n"] == 0:
                fails["n"] += 1
                raise PermissionError(13, "locked by a backup")
            return real_rb(self)

        def flaky_open(real):
            def _open(file, mode="r", *a, **k):
                if is_audit(file) and "r" in mode and "+" not in mode and fails["n"] == 0:
                    fails["n"] += 1
                    raise PermissionError(13, "locked by a backup")
                return real(file, mode, *a, **k)
            return _open

        monkeypatch.setattr(pathlib.Path, "read_bytes", flaky_rb)
        monkeypatch.setattr(builtins, "open", flaky_open(real_open))
        monkeypatch.setattr(io, "open", flaky_open(real_io_open))
        reopened = NarrativeMapService(d, model_name="gemma-test")
        monkeypatch.setattr(pathlib.Path, "read_bytes", real_rb)
        monkeypatch.setattr(builtins, "open", real_open)
        monkeypatch.setattr(io, "open", real_io_open)
        assert fails["n"] == 1, "the startup read never failed (the simulation did not apply)"

        payload = json.loads(reopened.load_graph_json())
        res = _c(reopened, action="CREATE", actor="investigator", kind="narrative", id="B",
                 object={"id": "B", "title": "B", "state": "needs"})
        if res["ok"]:
            # Allowed only when the chain was read after all (a retry).
            assert res["audit"]["seq"] == last["seq"] + 1, "a commit restarted the chain at seq 1"
            assert res["audit"]["prevHash"] == last["hash"], "a commit restarted the chain from an empty hash"
        else:
            assert payload["integrity"]["ok"] is False, "commits are refused but the map does not say why"
            assert payload["integrity"]["issues"]
        fresh, payload = _clean_restart(d)
        assert payload["chain_intact"] is True
        assert not any("outside" in i for i in payload["integrity"]["issues"]), payload["integrity"]
        assert fresh.verify_chain()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_a2_failed_torn_repair(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm3_a2_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        for i in range(2):
            assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id=f"A{i}",
                      object={"id": f"A{i}", "title": "A", "state": "needs"})["ok"]
        last = _rows(d)[-1]
        with open(Path(d) / "EYE_Logs" / AUDIT, "a", encoding="utf-8") as f:
            f.write('{"seq": %d, "ts": "2026-11-19T10:00:0' % (last["seq"] + 1))
        real_replace = os.replace
        blocked = {"n": 0}

        def no_replace(src, dst, *a, **k):
            if str(os.fspath(dst)).endswith(AUDIT):
                blocked["n"] += 1
                raise PermissionError(13, "locked by a backup")
            return real_replace(src, dst, *a, **k)

        monkeypatch.setattr(os, "replace", no_replace)
        reopened = NarrativeMapService(d, model_name="gemma-test")
        monkeypatch.setattr(os, "replace", real_replace)
        assert blocked["n"] >= 1, "the torn-line repair never ran into the failure (the simulation did not apply)"
        payload = json.loads(reopened.load_graph_json())
        res = _c(reopened, action="CREATE", actor="investigator", kind="narrative", id="B",
                 object={"id": "B", "title": "B", "state": "needs"})
        if res["ok"]:
            assert res["audit"]["seq"] == last["seq"] + 1
            assert res["audit"]["prevHash"] == last["hash"]
            assert reopened.verify_chain(), "a commit landed on the unrepaired torn line"
        else:
            assert payload["integrity"]["ok"] is False and payload["integrity"]["issues"]
        fresh, payload = _clean_restart(d)
        assert payload["chain_intact"] is True
        assert not any("outside" in i for i in payload["integrity"]["issues"]), payload["integrity"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_m5_failed_cut_back(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm3_m5_")
    try:
        svc = NarrativeMapService(d, model_name="gemma-test")
        assert _c(svc, action="CREATE", actor="investigator", kind="narrative", id="A",
                  object={"id": "A", "title": "A", "state": "needs"})["ok"]
        undo = _patch_half_append(monkeypatch)
        real_trunc = os.truncate
        real_ftrunc = getattr(os, "ftruncate", None)

        def no_trunc(*a, **k):
            raise PermissionError(13, "another process has the file open")

        monkeypatch.setattr(os, "truncate", no_trunc)
        if real_ftrunc is not None:
            monkeypatch.setattr(os, "ftruncate", no_trunc)
        res = _c(svc, action="EDIT", actor="investigator", kind="narrative", id="A", patch={"title": "B"})
        undo()
        monkeypatch.setattr(os, "truncate", real_trunc)
        if real_ftrunc is not None:
            monkeypatch.setattr(os, "ftruncate", real_ftrunc)
        assert res["ok"] is False

        res = _c(svc, action="EDIT", actor="investigator", kind="narrative", id="A", patch={"title": "C"})
        if res["ok"]:
            assert svc.verify_chain(), "a commit was accepted on top of the torn row"
        else:
            assert svc.integrity()["ok"] is False, "commits are refused but the map does not say why"
        fresh, payload = _clean_restart(d)
        assert payload["chain_intact"] is True
        assert not any("outside" in i for i in payload["integrity"]["issues"]), \
            f"a false tampering report: {payload['integrity']['issues']}"
        title = _n(fresh, "A")["title"]
        assert title == ("C" if res["ok"] else "A"), f"a sealed change was lost (title {title!r})"
    finally:
        shutil.rmtree(d, ignore_errors=True)
