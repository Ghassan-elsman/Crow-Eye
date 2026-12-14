"""
Round DM test harness (locked with the DM tests): drives the real
QueryProcessor.process_query with a scripted text-protocol model, a real
NarrativeMapService on a temporary case directory, and a ContextManager double
built the way test_hierarchy_engine.TestHierarchyEndToEnd builds it.

What it records:
  prompts  every system prompt + user message the model was sent (Tier A is
           emulated: the system prompt carries nms.overview_block(), as
           ContextManager._build_system_prompt does)
  pushes   every (change, audit) the processor pushed to the map window through
           cm.narrative_map_update_callback
  calls    every tool call the model made

A script for one question:
  plan      the hierarchy planner's JSON (dict)
  outcomes  {sub-narrative claim: "PROVEN" | "NOT-PROVEN"}; a PROVEN step first runs
            one tool, sees its rows, then concludes
  rows      {sub-narrative claim: [row dicts]} the tool returns for that step
  flat      rows a tool returns when the model is asked without a step focus
            (a non-hierarchical run, e.g. a focused "dive deeper"); the model calls
            one tool there, then answers
"""

import json
import logging
import re
import shutil
import tempfile
from unittest.mock import MagicMock, patch

from eye.services.query_processor import QueryProcessor
from eye.services.narrative_map_service import NarrativeMapService
from eye.services.evidence_seal import EvidenceSeal
from eye.services.token_counter import TokenCounter
from eye.services.truncation_auditor import TruncationAuditor

_STEP = re.compile(r"CURRENT SUB-NARRATIVE \(\d+/\d+\):\s*(.+)")


def _parse_tool_calls(resp):
    from eye.services.context_manager import ContextManager
    real = ContextManager.__new__(ContextManager)
    real.logger = logging.getLogger("dm-parse")
    return real._parse_tool_calls(resp)


class Harness:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="dm_case_")
        self.nms = NarrativeMapService(self.dir, model_name="gemma-test")
        self.prompts = []
        self.pushes = []
        self.calls = []
        self.script = {}
        self._ran = set()
        self._flat_ran = False
        self._tags = {}

        cm = MagicMock()
        cm.case_directory = self.dir
        cm.narrative_map_service = self.nms
        cm.truncation_auditor = TruncationAuditor(self.dir)
        cm.evidence_seal = EvidenceSeal(self.dir)
        cm.token_counter = TokenCounter(backend="gpt-4")
        cm.max_total_tokens = 200000
        cm.token_budget = {"conversation_history": 80000, "system_prompt": 40000,
                           "rag_context": 20000, "tool_results": 40000}
        cm.history_manager = MagicMock()
        cm.history_manager.history = []
        cm.history_manager.pop_last_message.return_value = None
        cm.intent_engine = MagicMock()
        cm.intent_engine.detect_keywords.return_value = []
        cm.rag_service = MagicMock()
        cm.rag_service.retrieve_context.return_value = ""
        cm.rag_service.last_sources = []
        cm._focus_narrative_id = None
        cm.model_router = MagicMock()
        cm.model_router.config = {"model_name": "gemma-test"}
        cm.report_engine = MagicMock()
        cm.report_engine.get_report_json.return_value = {"metadata": {"block_count": 0, "last_modified": ""}}
        cm._build_system_prompt.side_effect = lambda *a, **k: "SYS\n" + (self.nms.overview_block() or "")
        cm._get_tool_definitions.return_value = [
            {"name": "query_database", "parameters": {"properties": {"database_name": {}, "sql_query": {}}}},
        ]
        cm._parse_tool_calls.side_effect = _parse_tool_calls
        cm._execute_tool.side_effect = self._execute
        cm._extract_data_viewers.return_value = []
        cm._generate_action_chips.return_value = []
        cm.reasoning_config = {
            "enable_hierarchy": True, "max_narratives": 5, "max_sub_narratives": 4,
            "enable_reasoning_trace": False, "enable_decomposition": False,
            "rag_subquestion_aware": False, "enable_question_memory": False,
        }
        cm.model_router.generate.side_effect = self._generate
        cm.narrative_map_update_callback = self._on_push
        self.cm = cm
        self.qp = QueryProcessor(cm)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    # ── recording ──────────────────────────────────────────────────────
    def _on_push(self, change=None, audit=None):
        self.pushes.append((change, audit))

    def _tag(self, claim):
        if claim not in self._tags:
            self._tags[claim] = f"s{len(self._tags) + 1}"
        return self._tags[claim]

    def _tool(self, tag, db="case.db"):
        return ('```tool_call\n' + json.dumps({"name": "query_database", "parameters": {
            "database_name": db, "sql_query": f"SELECT * FROM evidence WHERE step = '{tag}'"}}) + '\n```')

    def _execute(self, call, hitl_callback=None, **_):
        params = call.get("parameters") or {}
        self.calls.append(params)
        m = re.search(r"step = '([^']+)'", params.get("sql_query") or "")
        tag = m.group(1) if m else ""
        rows = []
        if tag == "flat":
            rows = self.script.get("flat") or []
        else:
            claim = next((c for c, t in self._tags.items() if t == tag), None)
            rows = (self.script.get("rows") or {}).get(claim, [])
        return {"tool_name": "query_database", "success": True, "parameters": params,
                "result": {"success": True, "columns": list(rows[0].keys()) if rows else [],
                           "data": rows, "row_count": len(rows)}}

    def _generate(self, *a, **k):
        system = k.get("system_prompt", "") or (a[0] if a else "")
        message = k.get("user_message", "") or (a[1] if len(a) > 1 else "")
        history = k.get("history") or []
        hist_text = "\n".join(str(h.get("content", "")) if isinstance(h, dict) else str(h) for h in history)
        self.prompts.append(f"{system}\n{message}\n{hist_text}")
        if "sub_narratives" in message and self.script.get("plan"):
            return {"content": json.dumps(self.script["plan"]), "tool_calls": []}
        m = _STEP.search(message)
        if m:
            claim = m.group(1).strip()
            outcome = (self.script.get("outcomes") or {}).get(claim, "NOT-PROVEN")
            if outcome == "PROVEN":
                if claim not in self._ran:
                    self._ran.add(claim)
                    return {"content": self._tool(self._tag(claim))}
                return {"content": f"SUBVERDICT: PROVEN || {claim}: the rows show it"}
            return {"content": "SUBVERDICT: NOT-PROVEN || searched, nothing recorded"}
        if self.script.get("flat") and not self._flat_ran:
            self._flat_ran = True
            return {"content": self._tool("flat")}
        return {"content": self.script.get("final", "Findings recorded on the map.")}

    # ── driving ────────────────────────────────────────────────────────
    def ask(self, question, plan=None, outcomes=None, rows=None, flat=None, final=None):
        self.script = {"plan": plan, "outcomes": outcomes or {}, "rows": rows or {},
                       "flat": flat or [], "final": final or "Findings recorded on the map."}
        self._ran = set()
        self._flat_ran = False
        with patch("time.sleep", return_value=None):
            return self.qp.process_query(question)

    # ── reading the map ────────────────────────────────────────────────
    def graph(self):
        return self.nms.load_graph()

    def by_title(self, title):
        return [n for n in self.graph()["narratives"] if n.get("title") == title]

    def one(self, title):
        found = self.by_title(title)
        assert len(found) == 1, f"expected one narrative titled {title!r}, found {len(found)}: " \
                                f"{[n.get('title') for n in self.graph()['narratives']]}"
        return found[0]


def plan(verdict, *narratives):
    """plan("V", ("Narrative claim", [("sub claim", "evidence needed"), ...]), ...)"""
    return {"verdict": verdict, "narratives": [
        {"claim": c, "why": "matters to the verdict", "sub_narratives": [
            {"claim": s, "evidence_needed": e, "tools": ["query_database"]} for s, e in subs]}
        for c, subs in narratives]}
