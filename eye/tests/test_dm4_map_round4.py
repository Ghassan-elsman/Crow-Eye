"""
Round DM, round 4 - from the third fresh review of dm 0606a2a. Locked with
DM-LOCK4.sha256; the contract is DM-TEST-CONTRACT-R4.md. Every test here fails on
0606a2a.

Three reviews in a row found new holes in the same two rules, so this round adds
two GENERAL tests that a narrow fix cannot satisfy, and keeps specific cases:

  test_rule1_property[*]   Rule 1 as a property: seeded sequences of Eye-side
                           operations (every E/F path of DM-TEST-CONTRACT-R3's
                           inventory) over maps holding investigator-owned cards of
                           every kind; after every operation, every investigator-owned
                           card's state, title, reason, evidence, links (both
                           directions) and position are as they were, the
                           investigator's evidence still exists, and nothing proven
                           (by anyone) had its title or reason changed by the Eye.
  test_rule2_fault_matrix  Rule 2 as a fault-injection matrix: every I/O primitive
                           the service reaches (open for read/append/write, the
                           handle's write and flush, os.stat, os.replace,
                           os.truncate, os.remove, os.mkdir, os.open, os.write,
                           os.fsync, os.ftruncate) fails at its Nth call, for every
                           N it is called, across a script with a restart; also two
                           failures in a row, a half-written row, a row written
                           without its newline, and the same over a log that starts
                           torn or without its last newline (a failure during the
                           repair). After each run a fault-free restart must show an
                           intact chain, no sealed change silently lost (a stale map
                           is reported and refuses commits), and never a tampering
                           or "changed outside the Narrative Map" report.

Specific cases kept: H1, H2 (both shapes), M3, P4, the rule row whose append fails,
H3, H4, M1, M2, legacy-map ownership, the Compliance feed's "rule" label.
"""

import builtins
import io
import json
import logging
import os
import random
import re
import shutil
import sys
import tempfile
import types
from pathlib import Path

import pytest

from eye.services.narrative_map_service import NarrativeMapService
from eye.services.query_processor import QueryProcessor

AUDIT = "narrative_map_audit.jsonl"
EV = {"kicker": "prefetch", "data": "X.EXE ran", "ref": "prefetch.db:prefetch_data:1"}
TAMPER = re.compile(r"outside the Narrative Map|tamper|was changed|changed, removed|does not verify", re.I)


def _c(svc, **ev):
    ev.setdefault("reason", "r")
    return svc.commit(ev)


def _n(svc, nid):
    return next((x for x in svc.load_graph()["narratives"] if x["id"] == nid), None)


def _inv(svc, **ev):
    res = _c(svc, actor="investigator", **ev)
    assert res["ok"], (ev, res)
    return res


# =========================================================================== #
# RULE 1 - the property
# =========================================================================== #
def _owned_map(verdict_mode):
    """Investigator-owned cards of every kind, plus Eye cards around them.

    Returns (svc, owned) where owned = {"narratives": [...], "evidence": [...],
    "globals": [...], "verdict": bool}."""
    svc = NarrativeMapService(None, model_name="gemma-test")
    owned_n, owned_e, owned_g = [], [], []
    # Written by the investigator, in each stipulated state, one with its own evidence.
    for nid, st in (("I_NEEDS", "needs"), ("I_ABS", "absolute")):
        _inv(svc, action="CREATE", kind="narrative", id=nid,
             object={"id": nid, "title": f"Investigator {st}", "state": st})
        owned_n.append(nid)
    _inv(svc, action="CREATE", kind="evidence", id="e_inv", object={"id": "e_inv", "kicker": "warrant",
                                                                      "data": "Seizure report p.3"}, to="I_ABS")
    owned_e.append("e_inv")
    # Eye cards whose STATE the investigator set: proven (grounded), negative, needs, absolute.
    k = svc.upsert_finding_narrative("Prefetch shows the run", "r", "q:k", evidence=[EV])
    p = svc.upsert_finding_narrative("Parent the investigator proved", "r", "q:p", evidence=[], state="open")
    _inv(svc, action="LINK", kind="narrative", id=k, **{"from": k, "to": p})
    _inv(svc, action="STATE_CHANGE", kind="narrative", id=p, state="proven")     # grounded via k (H2)
    owned_n.append(p)
    for key, act in (("q:neg", ("MARK_NEGATIVE", {})), ("q:base", ("MAKE_BASE", {})),
                     ("q:abs", ("MAKE_ABSOLUTE", {}))):
        nid = svc.upsert_finding_narrative(f"Eye claim {key}", "r", key, evidence=[], state="open")
        _inv(svc, action=act[0], kind="narrative", id=nid, **act[1])
        owned_n.append(nid)
    # An Eye claim proven by its own evidence whose state the investigator confirmed.
    c = svc.upsert_finding_narrative("Amcache lists the tool", "r", "q:conf", evidence=[
        {"kicker": "amcache", "data": "tool.exe sha1", "ref": "amcache.db:t:4"}])
    _inv(svc, action="STATE_CHANGE", kind="narrative", id=c, state="proven")
    owned_n.append(c)
    # Eye cards whose CONTENT the investigator wrote or whose POSITION they set.
    ed = svc.upsert_finding_narrative("Eye wording", "Eye reason", "q:ed", evidence=[], state="open")
    _inv(svc, action="EDIT", kind="narrative", id=ed, patch={"title": "Investigator wording"})
    owned_n.append(ed)
    dr = svc.upsert_finding_narrative("Dragged claim", "r", "q:dr", evidence=[], state="open")
    _inv(svc, action="MOVE", kind="narrative", id=dr, x=11, y=22)
    owned_n.append(dr)
    # An Eye narrative carrying the investigator's evidence, link and note (H1).
    host = svc.upsert_finding_narrative("System Identity", "seed", "q:host", evidence=[], state="open")
    _inv(svc, action="CREATE", kind="evidence", id="e_inv2",
         object={"id": "e_inv2", "kicker": "warrant", "data": "Hostname from IT"}, to=host)
    owned_e.append("e_inv2")
    _inv(svc, action="LINK", kind="narrative", id="I_NEEDS", **{"from": "I_NEEDS", "to": host})
    _inv(svc, action="NOTE", kind="narrative", id=host, note={"by": "investigator", "text": "Check with IT"})
    # Plain Eye cards the Eye may change.
    svc.upsert_finding_narrative("Eye proven claim", "Eye reason", "q:ea", evidence=[
        {"kicker": "srum", "data": "rclone 4 GB", "ref": "srum.db:t:7"}])
    svc.upsert_finding_narrative("Eye open claim", "r", "q:eb", evidence=[], state="open")
    # Globals.
    _inv(svc, action="CREATE", kind="global", id="g_inv",
         object={"id": "g_inv", "kicker": "note", "title": "Interview", "body": "Suspect denies."})
    svc.upsert_global("system identity", "System Identity", "DESKTOP-01", card_id="g_sys_identity")
    _inv(svc, action="EDIT", kind="global", id="g_sys_identity", patch={"body": "DESKTOP-01 (IT)"})
    owned_g += ["g_inv", "g_sys_identity"]
    svc.upsert_global("technical observation", "Immediate Technical Observations", "eye", card_id="g_tech_obs")
    # The verdict.
    if verdict_mode == "investigator":
        _inv(svc, action="EDIT", kind="verdict", id="verdict",
             patch={"title": "Insider copied the payroll file", "reason": "Interview + DLP"})
        _inv(svc, action="STATE_CHANGE", kind="verdict", id="verdict", state="proven")
    else:   # an Eye verdict the Eye proved
        svc.set_verdict("Mimikatz was used on this host", "Established by: Prefetch shows the run")
        svc.set_verdict_state("proven", reason="A main claim was established.")
        assert svc.load_graph()["verdict"]["state"] == "proven"
    return svc, {"narratives": owned_n, "evidence": owned_e, "globals": owned_g,
                 "verdict": verdict_mode == "investigator", "host": host}


def _owned_snapshot(svc, owned):
    g = svc.load_graph()
    narr = {n["id"]: n for n in g["narratives"]}
    out = {}
    for nid in owned["narratives"]:
        n = narr.get(nid)
        out[nid] = None if n is None else {
            "state": n.get("state"), "title": n.get("title"), "reason": n.get("reason"),
            "evs": list(n.get("evs") or []), "x": n.get("x"), "y": n.get("y"),
            "links": sorted((l["from"], l["to"]) for l in g["links"] if nid in (l["from"], l["to"])),
        }
    for eid in owned["evidence"]:
        e = g["evidence"].get(eid)
        out[eid] = None if e is None else {k: e.get(k) for k in ("kicker", "data", "reason", "ref", "x", "y")}
        out[eid + "@"] = sorted(n["id"] for n in g["narratives"] if eid in (n.get("evs") or []))
    for gid in owned["globals"]:
        c = next((x for x in g.get("globals", []) if x.get("id") == gid), None)
        out[gid] = None if c is None else {k: c.get(k) for k in ("kicker", "title", "body", "x", "y")}
    if owned["verdict"]:
        v = g["verdict"]
        out["verdict"] = {k: v.get(k) for k in ("title", "reason", "state", "x", "y")}
    return out


def _owned_diff(svc, start, now):
    """What changed on investigator-owned cards. The one change allowed: the Eye may
    ADD its own evidence to an investigator narrative (nothing removed, the
    investigator's order kept)."""
    ev = svc.load_graph()["evidence"]
    diff = {}
    for k in start:
        a, b = start[k], now[k]
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict) and "evs" in a:
            a2, b2 = dict(a, evs=None), dict(b, evs=None)
            kept = [e for e in b["evs"] if e in a["evs"]]
            added = [e for e in b["evs"] if e not in a["evs"]]
            if (a2 == b2 and kept == a["evs"]
                    and all(str((ev.get(e) or {}).get("authoredBy", "")).startswith("eye") for e in added)):
                continue
        diff[k] = (a, b)
    return diff


def _proven_texts(svc):
    g = svc.load_graph()
    out = {n["id"]: (n.get("title"), n.get("reason")) for n in g["narratives"] if n.get("state") == "proven"}
    if g["verdict"].get("state") == "proven":
        out["verdict"] = (g["verdict"].get("title"), g["verdict"].get("reason"))
    return out


def _qp(svc):
    qp = QueryProcessor.__new__(QueryProcessor)
    qp.logger = logging.getLogger("dm4")
    qp.cm = types.SimpleNamespace(narrative_map_service=svc,
                                  model_router=types.SimpleNamespace(config={"model_name": "gemma-test"}))
    qp._watched_map = None
    return qp


def _eye_ops():
    """Every Eye-side path (E1-E24, F1-F9 of the round-3 inventory), as generators of
    one random operation each: op(rng, svc, qp) -> description."""
    def pick(rng, xs):
        xs = list(xs)
        return rng.choice(xs) if xs else None

    def nids(s):
        return [n["id"] for n in s.load_graph()["narratives"]]

    def eids(s):
        return list(s.load_graph()["evidence"])

    def gids(s):
        return [c["id"] for c in s.load_graph().get("globals", [])]

    def keys(s):
        return [(n.get("meta") or {}).get("created_from") for n in s.load_graph()["narratives"]
                if (n.get("meta") or {}).get("created_from")]

    def links(s):
        return s.load_graph()["links"]

    def eye(s, **ev):
        ev.setdefault("reason", "Eye")
        return s.commit(dict(ev, actor="eye"))

    words = ["Rclone uploaded 4 GB", "USB drive connected", "Mimikatz ran twice", "Nothing found", "Retitled"]

    def op_set_state(r, s, q):
        n = pick(r, nids(s)); st = pick(r, ["proven", "negative", "open"]); s.set_state(n, st, reason="Eye")
        return f"set_state({n},{st})"

    def op_edit_narr(r, s, q):
        n = pick(r, nids(s)); patch = pick(r, [{"title": pick(r, words)}, {"reason": "Eye rewrote"},
                                              {"title": pick(r, words), "reason": "Eye rewrote"}])
        eye(s, action="EDIT", kind="narrative", id=n, patch=patch); return f"EDIT narrative {n} {patch}"

    def op_edit_ev(r, s, q):
        e = pick(r, eids(s)); eye(s, action="EDIT", kind="evidence", id=e, patch={"data": "Eye data"})
        return f"EDIT evidence {e}"

    def op_edit_glob(r, s, q):
        gid = pick(r, gids(s)); eye(s, action="EDIT", kind="global", id=gid, patch={"body": "Eye body"})
        return f"EDIT global {gid}"

    def op_edit_verdict(r, s, q):
        s.set_verdict(pick(r, words), pick(r, ["Goal of this investigation — still open.", "Eye reason"]))
        return "set_verdict"

    def op_verdict_state(r, s, q):
        st = pick(r, ["open", "proven", "unproven"]); s.set_verdict_state(st, reason="Eye"); return f"set_verdict_state({st})"

    def op_delete_narr(r, s, q):
        n = pick(r, nids(s)); eye(s, action="DELETE", kind="narrative", id=n); return f"DELETE narrative {n}"

    def op_delete_ev(r, s, q):
        e = pick(r, eids(s)); eye(s, action="DELETE", kind="evidence", id=e); return f"DELETE evidence {e}"

    def op_delete_glob(r, s, q):
        gid = pick(r, gids(s)); eye(s, action="DELETE", kind="global", id=gid); return f"DELETE global {gid}"

    def op_attach(r, s, q):
        e = pick(r, eids(s)); n = pick(r, nids(s))
        if r.random() < 0.5:
            eye(s, action="ATTACH", kind="evidence", id=e, to=n)
        else:
            eye(s, action="ATTACH", kind="narrative", id=n, evidenceId=e)
        return f"ATTACH {e} -> {n}"

    def op_detach(r, s, q):
        e = pick(r, eids(s))
        if r.random() < 0.5:
            eye(s, action="DETACH", kind="evidence", id=e)
        else:
            owner = next((n["id"] for n in s.load_graph()["narratives"] if e in n.get("evs", [])), None)
            eye(s, action="DETACH", kind="narrative", id=owner, evidenceId=e)
        return f"DETACH {e}"

    def op_link(r, s, q):
        a, b = pick(r, nids(s)), pick(r, nids(s) + ["verdict"])
        eye(s, action="LINK", kind="narrative", id=a, **{"from": a, "to": b}); return f"LINK {a}->{b}"

    def op_unlink(r, s, q):
        l = pick(r, links(s))
        if l is None:
            return "UNLINK none"
        if r.random() < 0.5:
            eye(s, action="UNLINK", kind="narrative", id=l["from"], **{"from": l["from"], "to": l["to"]})
        else:
            eye(s, action="UNLINK", kind="narrative", link_id=l["id"], id=l["id"])
        return f"UNLINK {l['from']}->{l['to']}"

    def op_move(r, s, q):
        kind, cid = pick(r, [("narrative", pick(r, nids(s))), ("evidence", pick(r, eids(s))),
                             ("global", pick(r, gids(s))), ("verdict", "verdict")])
        eye(s, action="MOVE", kind=kind, id=cid, x=r.randint(0, 999), y=r.randint(0, 999))
        return f"MOVE {kind} {cid}"

    def op_upsert(r, s, q):
        key = pick(r, keys(s) + ["q:new"]); title = pick(r, words)
        ev = [dict(EV, data=f"row {r.randint(1, 9)}")] if r.random() < 0.4 else []
        parent = pick(r, nids(s)) if r.random() < 0.3 else None
        s.upsert_finding_narrative(title, "Eye reason", key, evidence=ev,
                                   state=pick(r, ["proven", "open", "negative"]), parent=parent)
        return f"upsert({key!r},{title!r})"

    def op_attach_new(r, s, q):
        n = pick(r, nids(s)); s.attach_evidence(n, dict(EV, data=f"new row {r.randint(1, 99)}"))
        return f"attach_evidence({n})"

    def op_upsert_global(r, s, q):
        gid = pick(r, gids(s) + ["g_new"]); s.upsert_global("note", "System Identity", "Eye body", card_id=gid)
        return f"upsert_global({gid})"

    def op_triage(r, s, q):
        titles = [n["title"] for n in s.load_graph()["narratives"]]
        pickt = [pick(r, titles)] if titles else []
        s.remove_narratives_by_title(pickt + ["System Identity", "Immediate Technical Observations"])
        return f"remove_narratives_by_title({pickt})"

    def op_sync_plan(r, s, q):
        s.sync_from_plan([{"q": pick(r, words), "why": "Eye"}]); return "sync_from_plan"

    def op_flat(r, s, q):
        sq = pick(r, ["What ran on the host?", "Was data exfiltrated?"])
        rows = [{"tool_name": "query_database", "success": True, "parameters": {"database_name": "prefetch.db"},
                 "result": {"success": True, "data": [{"database": "prefetch.db", "table": "prefetch_data",
                                                       "row_id": 1, "name": "X.EXE"}]}}]
        trace = {"sub_questions": [{"conclusion": pick(r, words), "status": "answered", "behaviors": [
            {"claim": pick(r, words), "why": "p",
             "evidence": [{"ref": pick(r, ["prefetch.db:prefetch_data:1", "srum.db:t:9"]), "note": "n"}]}]}]}
        uq = pick(r, ["Was mimikatz used?", "Was data exfiltrated?"])
        mains = q._sync_narratives_from_findings([{"q": sq, "status": "answered", "kind": "question", "why": ""}],
                                                 rows, trace, lambda *a, **k: None, uq, "x")
        q._finalize_verdict("Answer.", uq, mains_ids=mains or [], goal_from_query=True)
        return f"flat({uq!r})"

    def op_focus(r, s, q):
        q.cm._focus_narrative_id = pick(r, nids(s))
        rows = [{"tool_name": "query_database", "success": True, "parameters": {"database_name": "evt.db"},
                 "result": {"success": True, "data": [{"detail": f"4688 event {r.randint(1, 99)}"}]}}]
        q._sync_narratives_from_findings([], rows, None, lambda *a, **k: None, "deeper", "x")
        q.cm._focus_narrative_id = None
        return "dive deeper"

    def op_hierarchy(r, s, q):
        uq = pick(r, ["Was mimikatz used?", "Was a USB drive connected?"])
        claim = pick(r, ["Parent the investigator proved", "Eye proven claim", "Mimikatz executed"])
        plan = {"verdict": pick(r, words), "narratives": [{"claim": claim, "why": "w", "sub_narratives": [
            {"claim": "Prefetch shows the run", "evidence_needed": "prefetch", "tools": []},
            {"claim": pick(r, words), "evidence_needed": "x", "tools": []}]}]}
        steps = q._seed_hierarchy_map(plan, uq)
        for i, st in enumerate(steps):
            if r.random() < 0.3:
                q._mark_moot(steps[i:], "answered")
                break
            sv = pick(r, ["PROVEN", "NOT-PROVEN"])
            res = [{"tool_name": "query_database", "success": True, "parameters": {},
                    "result": {"success": True, "data": [{"detail": st["claim"] + " " + st["evidence_needed"]}]}}]
            q._resolve_substep(st, sv, "Eye", res)
        q._finalize_verdict("Answer.", uq, mains_ids=[nar.get("id") for nar in plan["narratives"]])
        return f"hierarchy({uq!r},{claim!r})"

    return [op_set_state, op_edit_narr, op_edit_ev, op_edit_glob, op_edit_verdict, op_verdict_state,
            op_delete_narr, op_delete_ev, op_delete_glob, op_attach, op_detach, op_link, op_unlink, op_move,
            op_upsert, op_attach_new, op_upsert_global, op_triage, op_sync_plan, op_flat, op_focus, op_hierarchy]


SEEDS = list(range(1, 41))     # 40 sequences per map
STEPS = 10                     # Eye operations per sequence


@pytest.mark.parametrize("verdict_mode", ["investigator", "eye-proven"])
def test_rule1_property(verdict_mode):
    ops = _eye_ops()
    failures = []
    for seed in SEEDS:
        rng = random.Random(seed * 7919 + (1 if verdict_mode == "investigator" else 2))
        svc, owned = _owned_map(verdict_mode)
        qp = _qp(svc)
        start = _owned_snapshot(svc, owned)
        done = []
        for step in range(STEPS):
            op = rng.choice(ops)
            proven_before = _proven_texts(svc)
            try:
                desc = op(rng, svc, qp)
            except Exception as e:  # noqa: BLE001
                failures.append(f"seed {seed} step {step} {op.__name__}: raised {e!r}")
                break
            done.append(desc)
            now = _owned_snapshot(svc, owned)
            diff = _owned_diff(svc, start, now)
            graph = svc.load_graph()
            g = {n["id"]: n for n in graph["narratives"]}
            text = {}
            for k, v in proven_before.items():
                card = graph["verdict"] if k == "verdict" else g.get(k)
                if card is not None and (card.get("title"), card.get("reason")) != v:
                    text[k] = (v, (card.get("title"), card.get("reason")))
            if diff or text:
                failures.append(f"[{verdict_mode}] seed {seed} after {done}: owned changed {diff}; "
                                f"proven text changed {text}")
                break
    assert not failures, f"{len(failures)} of {len(SEEDS)} sequences broke rule 1. First: {failures[0][:1500]}"


# --------------------------------------------------------------------------- #
# Rule 1, the reviewer's cases
# --------------------------------------------------------------------------- #
def test_h1_eye_delete_keeps_the_investigators_evidence_and_links():
    svc = NarrativeMapService(None, model_name="gemma-test")
    x = svc.upsert_finding_narrative("System Identity", "seed", "q:x", evidence=[], state="open")
    _inv(svc, action="CREATE", kind="evidence", id="e_inv", object={"id": "e_inv", "kicker": "warrant",
                                                                      "data": "Seizure p.3"}, to=x)
    _inv(svc, action="CREATE", kind="narrative", id="I1", object={"id": "I1", "title": "Inv claim", "state": "absolute"})
    _inv(svc, action="LINK", kind="narrative", id="I1", **{"from": "I1", "to": x})
    svc.remove_narratives_by_title(["System Identity"])
    _c(svc, actor="eye", action="DELETE", kind="narrative", id=x)
    g = svc.load_graph()
    assert "e_inv" in g["evidence"], "the investigator's evidence was dropped"
    on = [n["id"] for n in g["narratives"] if "e_inv" in n.get("evs", [])]
    assert on == [x] or (not on and g["evidence"]["e_inv"].get("free")), \
        f"the investigator's evidence was cut loose without a place: on {on}, free {g['evidence']['e_inv'].get('free')}"
    assert any(l["from"] == "I1" and l["to"] == x for l in g["links"]), "the investigator's link was dropped"


@pytest.mark.parametrize("how", ["set_state", "detach"])
def test_h2_a_rule_flip_never_overturns_the_investigator(how):
    svc = NarrativeMapService(None, model_name="gemma-test")
    p = svc.upsert_finding_narrative("Parent claim", "r", "q:p", evidence=[], state="open")
    k = svc.upsert_finding_narrative("Child claim", "r", "q:k", evidence=[EV], parent=p)
    _inv(svc, action="STATE_CHANGE", kind="narrative", id=p, state="proven")
    before = json.dumps(_n(svc, p), sort_keys=True)
    if how == "set_state":
        svc.set_state(k, "negative", reason="Eye re-check")
    else:
        _c(svc, actor="eye", action="DETACH", kind="evidence", id=_n(svc, k)["evs"][0])
    parent = _n(svc, p)
    assert parent["state"] == "proven", f"the rule overturned the investigator's proven ({parent['state']})"
    assert parent.get("stateBy") == "investigator", f"ownership moved to {parent.get('stateBy')!r}"
    after = json.dumps(parent, sort_keys=True)
    if after != before:
        # Allowed: a flag in words for the investigator that the grounding is lost.
        assert re.search(r"ground|no evidence|evidence .{0,40}(lost|gone|removed)", after, re.I), after
    _c(svc, actor="eye", action="EDIT", kind="narrative", id=p, patch={"title": "Eye rewrote it"})
    _c(svc, actor="eye", action="DELETE", kind="narrative", id=p)
    assert _n(svc, p) is not None and _n(svc, p)["title"] == "Parent claim"


def test_m3_the_eye_never_retitles_a_proven_verdict():
    svc = NarrativeMapService(None, model_name="gemma-test")
    svc.set_verdict("Mimikatz was used", "first")
    svc.set_verdict_state("proven", reason="A main claim was established.")
    svc.set_verdict("A different question", "second")
    v = svc.load_graph()["verdict"]
    assert (v["title"], v["reason"], v["state"]) == ("Mimikatz was used", "first", "proven"), v


def test_p4_the_eye_never_edits_the_reason_of_a_proven_claim():
    svc = NarrativeMapService(None, model_name="gemma-test")
    k = svc.upsert_finding_narrative("Claim", "orig reason", "q:k", evidence=[EV])
    assert _n(svc, k)["state"] == "proven"
    _c(svc, actor="eye", action="EDIT", kind="narrative", id=k, patch={"reason": "changed"})
    svc.upsert_finding_narrative("Claim", "changed again", "q:k", evidence=[], state="open")
    assert _n(svc, k)["reason"] == "orig reason"


def test_legacy_map_ownership():
    """Old maps carry no stateBy/movedBy: a card authored by the investigator is the
    investigator's; an old Eye-stamped card stays the Eye's (the real logs hold no
    investigator rows for them). The proven Eye verdict keeps its text (M3)."""
    d = tempfile.mkdtemp(prefix="dm4_legacy_")
    try:
        logs = Path(d) / "EYE_Logs"
        logs.mkdir(parents=True)
        old = {"verdict": {"id": "verdict", "title": "Eye verdict", "reason": "old", "state": "proven",
                           "authoredBy": "eye:g", "x": 5, "y": 5},
               "narratives": [
                   {"id": "A", "title": "Eye A", "state": "negative", "authoredBy": "eye:g", "evs": [], "x": 100, "y": 100},
                   {"id": "I", "title": "Investigator I", "state": "proven", "authoredBy": "investigator",
                    "evs": [], "x": 300, "y": 100}],
               "evidence": {}, "globals": [],
               "links": [{"id": "l_A", "from": "A", "to": "verdict"}, {"id": "l_I", "from": "I", "to": "A"}]}
        (logs / "narrative_map.json").write_text(json.dumps(old), encoding="utf-8")
        svc = NarrativeMapService(d, model_name="g")
        # The old Eye card stays the Eye's: the Eye may still prove it with evidence.
        svc.attach_evidence("A", EV)
        assert _n(svc, "A")["state"] == "proven"
        # The investigator's card and its link are the investigator's.
        svc.set_state("I", "negative", reason="Eye")
        _c(svc, actor="eye", action="EDIT", kind="narrative", id="I", patch={"title": "Eye"})
        _c(svc, actor="eye", action="DELETE", kind="narrative", id="A")
        assert _n(svc, "I")["state"] == "proven" and _n(svc, "I")["title"] == "Investigator I"
        assert any(l["from"] == "I" and l["to"] == "A" for l in svc.load_graph()["links"])
        # A proven verdict keeps its text, even the Eye's own.
        svc.set_verdict("Eye retitles", "new")
        v = svc.load_graph()["verdict"]
        assert (v["title"], v["reason"]) == ("Eye verdict", "old"), v
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_compliance_feed_labels_rule_rows():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from eye.bridge.eye_bridge import EYEBridge
    from PyQt5 import QtWidgets
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    svc = NarrativeMapService(None, model_name="gemma-test")
    a = svc.upsert_finding_narrative("Claim", "r", "q", evidence=[EV])
    res = _inv(svc, action="DELETE", kind="evidence", id=_n(svc, a)["evs"][0])
    rule = [r for r in svc.recent_audit(limit=100) if r["actor"] == "rule"]
    assert rule, "no rule row to label"
    out = json.loads(EYEBridge(context_manager=types.SimpleNamespace(
        narrative_map_service=svc, conversation_history=[])).get_activity_audit())
    rows = [e for e in out["data"]["entries"] if e["type"] == "narrative_map"
            and e["summary"].startswith(f"#{rule[0]['seq']} ")]
    assert rows, "the rule row is not in the Compliance feed"
    assert "Investigator" not in rows[0]["summary"] and re.search(r"rule", rows[0]["summary"], re.I), \
        f"the rule's row is labelled {rows[0]['summary']!r}"


# =========================================================================== #
# RULE 2 - the fault-injection matrix
# =========================================================================== #
class _Faults:
    """Counts calls of each I/O primitive on the case's files and fails the chosen
    one(s) at their Nth call."""

    PRIMS = ("open_r", "open_a", "open_w", "write", "flush", "os.stat", "os.replace", "os.truncate",
             "os.remove", "os.mkdir", "os.open", "os.write", "os.fsync", "os.ftruncate")

    def __init__(self, root, plan=(), write_mode="raise", then=()):
        self.root = os.path.normcase(os.path.abspath(root))
        self.plan = set(plan)          # {(prim, n)}
        self.then = set(then)          # prims that fail once, at their first call after a fault fired
        self.write_mode = write_mode   # raise | half | nonewline
        self.calls = {p: 0 for p in self.PRIMS}
        self.fired = []
        self._paused = 0

    def paused(self):
        """The test's own reads of the map: not counted, never failed."""
        f = self

        class _P:
            def __enter__(self):
                f._paused += 1

            def __exit__(self, *a):
                f._paused -= 1
        return _P()

    def ours(self, p):
        try:
            return os.path.normcase(os.path.abspath(os.fspath(p))).startswith(self.root)
        except TypeError:
            return isinstance(p, int)

    def hit(self, prim):
        if self._paused:
            return False
        self.calls[prim] += 1
        if (prim, self.calls[prim]) in self.plan or (self.fired and prim in self.then):
            self.then.discard(prim)
            self.fired.append((prim, self.calls[prim]))
            return True
        return False

    def install(self, mp):
        f = self
        real = {"open": builtins.open, "io.open": io.open}
        for name in ("stat", "replace", "truncate", "remove", "mkdir", "open", "write", "fsync", "ftruncate"):
            if hasattr(os, name):
                real["os." + name] = getattr(os, name)

        class Handle:
            def __init__(self, h):
                self._h = h

            def __getattr__(self, a):
                return getattr(self._h, a)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self._h.close()

            def __iter__(self):
                return iter(self._h)

            def write(self, t):
                if f.hit("write"):
                    if f.write_mode == "half":
                        self._h.write(t[:len(t) // 2]); self._h.flush()
                    elif f.write_mode == "nonewline" and t.endswith(("\n", b"\n")):
                        self._h.write(t[:-1]); self._h.flush()
                    raise OSError(28, "No space left on device")
                return self._h.write(t)

            def flush(self):
                if f.hit("flush"):
                    raise OSError(5, "Input/output error")
                return self._h.flush()

        def mk_open(r):
            def _open(file, mode="r", *a, **k):
                if f.ours(file) and not isinstance(file, int):
                    prim = "open_a" if "a" in mode else "open_w" if ("w" in mode or "x" in mode or "+" in mode) else "open_r"
                    if f.hit(prim):
                        raise PermissionError(13, "Access is denied (simulated)")
                    return Handle(r(file, mode, *a, **k))
                return r(file, mode, *a, **k)
            return _open

        mp.setattr(builtins, "open", mk_open(real["open"]))
        mp.setattr(io, "open", mk_open(real["io.open"]))

        def wrap(name, by_path=True):
            r = real["os." + name]

            def w(*a, **k):
                if (not by_path or (a and f.ours(a[0]))) and f.hit("os." + name):
                    raise PermissionError(13, f"{name} denied (simulated)")
                return r(*a, **k)
            mp.setattr(os, name, w)

        for name in ("stat", "replace", "truncate", "remove", "mkdir", "open"):
            if "os." + name in real:
                wrap(name)
        for name in ("write", "fsync", "ftruncate"):   # by file descriptor
            if "os." + name in real:
                wrap(name, by_path=False)


def _script(d, faults, mp, out):
    """A run: changes, an Eye claim the rule flips, a restart, more changes. Records
    every commit that returned ok (sealed) and every refusal."""
    expect = out["expect"]

    def commit(s, ev, title_key=None, title=None):
        try:
            res = _c(s, **ev)
        except Exception as e:  # noqa: BLE001
            out["raised"].append(repr(e))
            return {"ok": False}
        with faults.paused():
            if res.get("ok"):
                # An EDIT of a card that is not on the map changes nothing: no expectation.
                if title_key and not (ev.get("action") == "EDIT" and _n(s, title_key) is None):
                    expect[title_key] = title
            else:
                out["refused"].append((res.get("error", ""), s.integrity()))
        return res

    faults.install(mp)
    try:
        s = NarrativeMapService(d, model_name="gemma-test")
        commit(s, dict(action="CREATE", actor="investigator", kind="narrative", id="n0",
                       object={"id": "n0", "title": "T0", "state": "absolute"}), "n0", "T0")
        commit(s, dict(action="EDIT", actor="investigator", kind="narrative", id="n0", patch={"title": "T0-1"}),
               "n0", "T0-1")
        a = None
        try:
            a = s.upsert_finding_narrative("Eye claim", "r", "q:a", evidence=[EV])
        except Exception as e:  # noqa: BLE001
            out["raised"].append(repr(e))
        with faults.paused():
            na = _n(s, a) if a else None
        if na and na.get("state") == "proven" and na.get("evs"):
            res = commit(s, dict(action="DELETE", actor="investigator", kind="evidence", id=na["evs"][0]))
            if res.get("ok"):
                with faults.paused():
                    now = _n(s, a)
                if now and now["state"] == "proven":
                    out["violations"].append("an Eye claim stayed proven on nothing after its rule row failed")
                expect["rule:" + a] = "negative"
        s = NarrativeMapService(d, model_name="gemma-test")          # restart inside the faults
        commit(s, dict(action="EDIT", actor="investigator", kind="narrative", id="n0", patch={"title": "T0-2"}),
               "n0", "T0-2")
        commit(s, dict(action="CREATE", actor="investigator", kind="narrative", id="n1",
                       object={"id": "n1", "title": "T1", "state": "needs"}), "n1", "T1")
        commit(s, dict(action="EDIT", actor="investigator", kind="narrative", id="n1", patch={"title": "T1-1"}),
               "n1", "T1-1")
    finally:
        mp.undo()


def _seed_log(d, kind):
    """A case whose log starts torn, or without its last newline."""
    s = NarrativeMapService(d, model_name="gemma-test")
    _inv(s, action="CREATE", kind="narrative", id="p0", object={"id": "p0", "title": "P0", "state": "needs"})
    _inv(s, action="EDIT", kind="narrative", id="p0", patch={"title": "P0-1"})
    p = Path(d) / "EYE_Logs" / AUDIT
    raw = p.read_bytes()
    if kind == "torn":
        p.write_bytes(raw + b'{"seq": 3, "ts": "2026-11-19T10:00:0')
    elif kind == "nonewline":
        p.write_bytes(raw.rstrip(b"\r\n"))


def _judge(d, out):
    """After the run: a fault-free restart."""
    problems = list(out["violations"])
    s = NarrativeMapService(d, model_name="gemma-test")
    payload = json.loads(s.load_graph_json())
    issues = payload["integrity"]["issues"]
    if not payload["chain_intact"] or not s.verify_chain():
        problems.append(f"the chain is broken after a fault-free restart: {issues}")
    bad = [i for i in issues if TAMPER.search(i)]
    if bad:
        problems.append(f"a false tampering report: {bad}")
    g = s.load_graph()
    lost = []
    for key, want in out["expect"].items():
        if key.startswith("rule:"):
            n = _n(s, key[5:])
            if n is not None and n["state"] == "proven" and not n.get("evs"):
                lost.append(f"{key[5:]} proven on nothing")
            continue
        n = _n(s, key)
        if n is None or n["title"] != want:
            lost.append(f"{key}: sealed {want!r}, map has {n and n['title']!r}")
    if lost:
        # A sealed change missing from the map must be reported, and commits refused.
        if payload["integrity"]["ok"]:
            problems.append(f"sealed changes silently lost: {lost}")
        else:
            probe = _c(s, action="CREATE", actor="investigator", kind="narrative", id="probe",
                       object={"id": "probe", "title": "probe", "state": "needs"})
            if probe.get("ok"):
                problems.append(f"a commit was accepted on a map missing sealed changes {lost}")
    return problems


def _run(prestate, plan, write_mode, tmp_root, then=()):
    d = tempfile.mkdtemp(prefix="dm4_f_", dir=tmp_root)
    try:
        if prestate:
            _seed_log(d, prestate)
        faults = _Faults(d, plan, write_mode, then)
        out = {"expect": {}, "refused": [], "raised": [], "violations": []}
        if prestate:
            out["expect"]["p0"] = "P0-1"
        mp = pytest.MonkeyPatch()
        _script(d, faults, mp, out)
        if out["raised"]:
            return faults, [f"an exception escaped the service: {out['raised'][0]}"]
        return faults, _judge(d, out)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _matrix():
    """(prestate, plan, write_mode) for every primitive and every call it makes."""
    tmp = tempfile.mkdtemp(prefix="dm4_count_")
    try:
        runs = []
        for prestate in (None, "torn", "nonewline"):
            dry, _ = _run(prestate, (), "raise", tmp)
            for prim, count in dry.calls.items():
                for n in range(1, count + 1):
                    modes = ("raise", "half", "nonewline") if prim == "write" else ("raise",)
                    for mode in modes:
                        runs.append((prestate, ((prim, n),), mode, ()))
                    if n < count:
                        runs.append((prestate, ((prim, n), (prim, n + 1)), "half" if prim == "write" else "raise", ()))
        # A torn write, then the next stat / truncate / replace / remove / write-open /
        # read-open failing in the clean-up (H4), for every write the run makes.
        dry, _ = _run(None, (), "raise", tmp)
        for nth in range(1, dry.calls["write"] + 1):
            for second in ("os.stat", "os.truncate", "os.replace", "os.remove", "open_w", "open_r"):
                runs.append((None, (("write", nth),), "half", (second,)))
        return runs
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_rule2_fault_matrix():
    runs = _matrix()
    tmp = tempfile.mkdtemp(prefix="dm4_matrix_")
    failures = []
    try:
        for run in runs:
            prestate, plan, mode = run[:3]
            then = run[3] if len(run) > 3 else ()
            faults, problems = _run(prestate, plan, mode, tmp, then)
            if problems and faults.fired:
                failures.append(f"[{prestate or 'clean'}] {plan}+{list(then)} {mode}: fired {faults.fired}: "
                                f"{problems[0][:400]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    assert not failures, (f"{len(failures)} of {len(runs)} fault runs broke rule 2. First five:\n  "
                          + "\n  ".join(failures[:5]))


# --------------------------------------------------------------------------- #
# Rule 2, the reviewer's cases
# --------------------------------------------------------------------------- #
def _one(prestate, plan, mode):
    tmp = tempfile.mkdtemp(prefix="dm4_one_")
    try:
        faults, problems = _run(prestate, plan, mode, tmp)
        return faults, problems
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_h3_exists_fails_at_startup(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm4_h3_")
    try:
        s = NarrativeMapService(d, model_name="gemma-test")
        for i in range(2):
            _inv(s, action="CREATE", kind="narrative", id=f"n{i}", object={"id": f"n{i}", "title": "T", "state": "needs"})
        last = json.loads((Path(d) / "EYE_Logs" / AUDIT).read_text(encoding="utf-8").splitlines()[-1])
        real_stat = os.stat
        fired = {"n": 0}

        def stat_fail(p, *a, **k):
            if str(p).endswith(AUDIT) and fired["n"] == 0:
                fired["n"] += 1
                raise PermissionError(13, "Access is denied")
            return real_stat(p, *a, **k)

        monkeypatch.setattr(os, "stat", stat_fail)
        s2 = NarrativeMapService(d, model_name="gemma-test")
        monkeypatch.setattr(os, "stat", real_stat)
        assert fired["n"] == 1
        res = _c(s2, action="EDIT", actor="investigator", kind="narrative", id="n0", patch={"title": "x"})
        if res["ok"]:
            assert (res["audit"]["seq"], res["audit"]["prevHash"]) == (last["seq"] + 1, last["hash"]), \
                "a commit restarted the chain after exists() failed at startup"
        else:
            assert not s2.integrity()["ok"]
        j = json.loads(NarrativeMapService(d, model_name="gemma-test").load_graph_json())
        assert j["chain_intact"] and not any(TAMPER.search(i) for i in j["integrity"]["issues"]), j["integrity"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_h4_torn_write_then_stat_fails():
    tmp = tempfile.mkdtemp(prefix="dm4_h4_")
    try:
        dry, _ = _run(None, (), "raise", tmp)
        found = []
        for nth in range(1, dry.calls["write"] + 1):
            faults, problems = _run(None, (("write", nth),), "half", tmp, then=("os.stat",))
            if problems and len(faults.fired) == 2:
                found.append((nth, problems[0][:300]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    assert not found, f"a torn write followed by a stat failure broke rule 2: {found[:3]}"


def test_m1_stale_map_then_a_commit(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm4_m1_")
    try:
        s = NarrativeMapService(d, model_name="gemma-test")
        for i in range(2):
            _inv(s, action="CREATE", kind="narrative", id=f"n{i}", object={"id": f"n{i}", "title": f"T{i}", "state": "absolute"})
        real_replace = os.replace

        def rep_fail(a, b, *x, **k):
            if str(a).endswith(".json.tmp"):
                raise PermissionError(13, "locked")
            return real_replace(a, b, *x, **k)

        monkeypatch.setattr(os, "replace", rep_fail)
        res = _c(s, action="EDIT", actor="investigator", kind="narrative", id="n0", patch={"title": "SEALED"})
        monkeypatch.setattr(os, "replace", real_replace)
        sealed = res["ok"]
        s2 = NarrativeMapService(d, model_name="gemma-test")
        later = _c(s2, action="EDIT", actor="investigator", kind="narrative", id="n1", patch={"title": "next"})
        if sealed and _n(s2, "n0")["title"] != "SEALED":
            assert not later["ok"], "a commit was accepted on a stale map (the sealed change is lost for good)"
            assert not s2.integrity()["ok"]
        s3 = NarrativeMapService(d, model_name="gemma-test")
        if sealed and _n(s3, "n0")["title"] != "SEALED":
            assert not s3.integrity()["ok"], "the lost sealed change is no longer reported"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_m2_last_row_without_its_newline():
    d = tempfile.mkdtemp(prefix="dm4_m2_")
    try:
        _seed_log(d, "nonewline")
        s = NarrativeMapService(d, model_name="gemma-test")
        res = _c(s, action="EDIT", actor="investigator", kind="narrative", id="p0", patch={"title": "after"})
        assert res["ok"], res
        s2 = NarrativeMapService(d, model_name="gemma-test")
        j = json.loads(s2.load_graph_json())
        assert j["chain_intact"] and s2.verify_chain(), j["integrity"]
        assert not any(TAMPER.search(i) or "torn" in i for i in j["integrity"]["issues"]), j["integrity"]
        assert _n(s2, "p0")["title"] == "after"
        assert j["seq"] == 3
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_rule_row_append_fails(monkeypatch):
    d = tempfile.mkdtemp(prefix="dm4_rr_")
    try:
        s = NarrativeMapService(d, model_name="gemma-test")
        a = s.upsert_finding_narrative("Claim", "r", "q", evidence=[EV])
        e = _n(s, a)["evs"][0]
        real_open = builtins.open
        calls = {"n": 0}

        def open2(f, mode="r", *x, **k):
            if str(f).endswith(AUDIT) and "a" in mode:
                calls["n"] += 1
                if calls["n"] == 2:       # the rule's own row
                    raise OSError(28, "disk full")
            return real_open(f, mode, *x, **k)

        monkeypatch.setattr(builtins, "open", open2)
        res = _c(s, action="DELETE", actor="investigator", kind="evidence", id=e)
        monkeypatch.setattr(builtins, "open", real_open)
        assert calls["n"] >= 2, "the rule row was never attempted"
        if res["ok"]:
            assert _n(s, a)["state"] == "negative", \
                "the investigator's change was sealed but the rule's flip was not: an Eye claim is proven on nothing"
        else:
            assert e in _n(s, a)["evs"]
    finally:
        shutil.rmtree(d, ignore_errors=True)
