"""
Round DM, round 5 - a proven verdict keeps its STATE. Locked with DM-LOCK5.sha256;
the contract is DM-TEST-CONTRACT-R5.md. Every test here fails on dm 03df7d0.

The coordinator's ruling (2026-11-20): once the verdict is proven, the Eye never
changes its state, through any path (set_verdict_state, the flat finalize, the
hierarchy's seeding, the roll-up). If the verdict's grounding is later lost, the
rule only FLAGS it (``groundingLost``, in words for the investigator, in its own
``actor: "rule"`` row), the same as a claim the investigator proved. Only the
investigator changes a proven verdict's state. An open or unproven verdict is still
decided by the roll-up.
"""

import json
import logging
import random
import re
import types

import pytest

from eye.services.narrative_map_service import NarrativeMapService
from eye.services.query_processor import QueryProcessor

from dm_harness import Harness
from test_dm_map_investigation import Q_MIMI, PLAN_MIMI, OUT_MIMI, ROWS_MIMI, Q_USB, PLAN_USB, OUT_USB
from test_dm4_map_round4 import (EV, SEEDS, STEPS, _eye_ops, _owned_diff, _owned_map, _owned_snapshot,
                                 _proven_texts, _qp)


def _verdict(svc):
    v = svc.load_graph()["verdict"]
    return v


def _eye_proven_verdict():
    svc = NarrativeMapService(None, model_name="gemma-test")
    a = svc.upsert_finding_narrative("Mimikatz ran", "Prefetch shows it.", "q:a", evidence=[EV])
    assert next(n for n in svc.load_graph()["narratives"] if n["id"] == a)["state"] == "proven"
    svc.set_verdict("Mimikatz was used on this host", "Established by: Mimikatz ran")
    svc.set_verdict_state("proven", reason="A main claim was established.")
    assert _verdict(svc)["state"] == "proven"
    return svc, a


# --------------------------------------------------------------------------- #
# Question 2, both investigation paths
# --------------------------------------------------------------------------- #
def test_question_2_leaves_a_proven_verdict_proven():
    h = Harness()
    try:
        h.ask(Q_MIMI, PLAN_MIMI, OUT_MIMI, ROWS_MIMI)
        v1 = dict(h.graph()["verdict"])
        assert v1["state"] == "proven"
        h.ask(Q_USB, PLAN_USB, OUT_USB)
        v = h.graph()["verdict"]
        assert (v["title"], v["reason"], v["state"]) == (v1["title"], v1["reason"], "proven"), \
            f"question 2 changed a proven verdict: {v['state']!r}"
        assert next(n for n in h.graph()["narratives"] if n["title"] == "USB drive was connected")["state"] == "negative"
    finally:
        h.close()


def test_flat_finalize_leaves_a_proven_verdict_proven():
    svc, _ = _eye_proven_verdict()
    qp = QueryProcessor.__new__(QueryProcessor)
    qp.logger = logging.getLogger("dm5")
    qp.cm = types.SimpleNamespace(narrative_map_service=svc,
                                  model_router=types.SimpleNamespace(config={"model_name": "gemma-test"}))
    qp._watched_map = None
    q = "Was a USB drive connected?"
    mains = qp._sync_narratives_from_findings(
        [{"q": q, "status": "answered", "kind": "question", "why": ""}], [],
        {"sub_questions": [{"conclusion": "", "status": "inconclusive", "behaviors": []}]},
        lambda *a, **k: None, q, "No.")
    qp._finalize_verdict("No USB device is recorded.", q, mains_ids=mains or [], goal_from_query=True)
    v = _verdict(svc)
    assert (v["title"], v["state"]) == ("Mimikatz was used on this host", "proven"), \
        f"the flat finalize changed a proven verdict: {v['title']!r} {v['state']!r}"


# --------------------------------------------------------------------------- #
# The Eye's set_verdict_state on a proven verdict
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("target", ["unproven", "open"])
def test_eye_set_verdict_state_on_a_proven_verdict_is_refused(target):
    svc, _ = _eye_proven_verdict()
    rows = len(svc.recent_audit(limit=10000))
    res = svc.set_verdict_state(target, reason="Eye re-decides.")
    assert res is not None and res.get("ok") is False, f"the Eye moved a proven verdict to {target}"
    assert _verdict(svc)["state"] == "proven"
    assert len(svc.recent_audit(limit=10000)) == rows
    # The investigator still decides it.
    res = svc.commit({"action": "STATE_CHANGE", "actor": "investigator", "kind": "verdict", "id": "verdict",
                      "state": target, "reason": "The investigator re-decides."})
    assert res["ok"], res
    assert _verdict(svc)["state"] == target


def test_an_open_or_unproven_verdict_is_still_decided_by_the_roll_up():
    # The Eye decides a verdict that is not proven (open -> unproven -> proven), and
    # from then on keeps it.
    svc = NarrativeMapService(None, model_name="gemma-test")
    svc.upsert_finding_narrative("USBSTOR lists a device", "r", "q:u", evidence=[EV])
    svc.set_verdict("A USB drive was connected", "Goal of this investigation — still open.")
    assert svc.set_verdict_state("unproven", reason="None established.")["ok"]
    assert svc.set_verdict_state("proven", reason="A main claim was established.")["ok"]
    res = svc.set_verdict_state("unproven", reason="Eye re-decides.")
    assert res is not None and res.get("ok") is False and _verdict(svc)["state"] == "proven"


# --------------------------------------------------------------------------- #
# Grounding lost: a flag, never a state change
# --------------------------------------------------------------------------- #
def test_a_proven_verdict_that_loses_its_grounding_is_flagged_not_changed():
    svc, a = _eye_proven_verdict()
    e = next(n for n in svc.load_graph()["narratives"] if n["id"] == a)["evs"][0]
    res = svc.commit({"action": "DELETE", "actor": "investigator", "kind": "evidence", "id": e,
                      "reason": "Wrong host's prefetch."})
    assert res["ok"], res
    assert next(n for n in svc.load_graph()["narratives"] if n["id"] == a)["state"] == "negative"
    v = _verdict(svc)
    assert v["state"] == "proven", f"the rule changed the proven verdict's state to {v['state']!r}"
    flag = v.get("groundingLost")
    assert isinstance(flag, str) and re.search(r"evidence|ground", flag, re.I), \
        f"the verdict lost its grounding with no flag in words: {flag!r}"
    rows = [r for r in svc.recent_audit(limit=100) if r["actor"] == "rule" and r.get("kind") == "verdict"]
    assert rows, "the verdict's flag has no rule row of its own"


# --------------------------------------------------------------------------- #
# The rule-1 property, with the verdict's state among "proven never changes"
# --------------------------------------------------------------------------- #
def test_rule1_property_proven_verdict_state():
    ops = _eye_ops()
    failures = []
    for seed in SEEDS:
        rng = random.Random(seed * 104729 + 5)
        svc, owned = _owned_map("eye-proven")
        qp = _qp(svc)
        start = _owned_snapshot(svc, owned)
        done = []
        for step in range(STEPS):
            op = rng.choice(ops)
            before = _proven_texts(svc)
            v_before = _verdict(svc)["state"]
            try:
                done.append(op(rng, svc, qp))
            except Exception as e:  # noqa: BLE001
                failures.append(f"seed {seed} step {step} {op.__name__}: raised {e!r}")
                break
            diff = _owned_diff(svc, start, _owned_snapshot(svc, owned))
            graph = svc.load_graph()
            g = {n["id"]: n for n in graph["narratives"]}
            text = {}
            for k, val in before.items():
                card = graph["verdict"] if k == "verdict" else g.get(k)
                if card is not None and (card.get("title"), card.get("reason")) != val:
                    text[k] = (val, (card.get("title"), card.get("reason")))
            v_state = graph["verdict"].get("state")
            if diff or text or (v_before == "proven" and v_state != "proven"):
                failures.append(f"seed {seed} after {done}: owned {diff}; text {text}; "
                                f"verdict {v_before} -> {v_state}")
                break
    assert not failures, f"{len(failures)} of {len(SEEDS)} sequences broke rule 1. First: {failures[0][:1500]}"
