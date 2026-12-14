"""Round AM (13.122) on the desktop: the evidence is shown, the inference is
not (the paid rule, decision "Evidence in desktop" of 11-04, memory note
feedback_agent_signals_paid). Written before the code (acceptance tests,
locked by LOCK.sha256 beside this file).

    the GUI       the AI Agents tab gains "Memory" and "Automations" sub-tabs:
                  AI_AGENT_TABS in Crow Eye.py, the AIAgents_memory_table and
                  AIAgents_automations_table sources (utils/table_sources.py),
                  ai_agents.db's list in data/database_manager.py, and Eye's
                  knowledge (parser_mappings.json, the live schema reference)
    no inference  the desktop UBA (uba/) gains no rule over the new tables and
                  none of Sentinel's risk rules; the parser writes no verdict
                  column (risk, bypass, self-modification, spread)

The no-inference tests pass before round AM as well: they are guards that
fail the day an inference lands on the desktop.
"""
import ast
import json
import os

from Artifacts_Collectors import AI_Agent_Claw as claw

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NEW_TABLES = ("ai_agent_memory", "ai_agent_automations")
# The server edition's own rules: never on the desktop
SENTINEL_RULES = ("shell_hook", "runs_as_other_account", "bypass_instructions",
                  "self_written_instructions", "secret_in_memory", "mcp_from_temp",
                  "instruction_spread", "automation_not_requested")
VERDICT_WORDS = ("risk", "bypass", "self_mod", "self_written", "spread", "suspicious", "danger")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


def _ai_agent_tabs():
    tree = ast.parse(_read("Crow Eye.py"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "AI_AGENT_TABS"
                                                for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("AI_AGENT_TABS not found in Crow Eye.py")


def test_the_gui_shows_both_tables_as_ai_agents_sub_tabs():
    tabs = {t[0]: t[1] for t in _ai_agent_tabs()}
    assert tabs.get("ai_agent_memory") == "Memory"
    assert tabs.get("ai_agent_automations") == "Automations"
    sources = _read("utils", "table_sources.py")
    assert '"AIAgents_memory_table": ("ai_agents", "ai_agents.db", "ai_agent_memory")' in sources
    assert ('"AIAgents_automations_table": ("ai_agents", "ai_agents.db", "ai_agent_automations")'
            in sources)
    manager = _read("data", "database_manager.py")
    start = manager.index('"ai_agents.db": [')
    listed = manager[start:manager.index("]", start)]
    for table in NEW_TABLES:
        assert '"%s"' % table in listed, table


def test_eye_knows_the_new_tables():
    mappings = _read("configs", "knowledge_base", "parser_mappings.json")
    reference = _read("configs", "knowledge_base", "Global_schema_database_Reference.md")
    for table in NEW_TABLES:
        assert table in mappings, table
        assert table in reference, table
    json.loads(mappings)


def test_the_desktop_uba_has_no_rule_over_the_new_tables():
    rules = json.loads(_read("uba", "config", "behavior_rules.json"))["rules"]
    for rule in rules:
        text = json.dumps(rule)
        for table in NEW_TABLES:
            assert table not in text, (rule.get("id"), table)
        assert rule.get("id") not in SENTINEL_RULES


def test_no_sentinel_risk_rule_lives_in_the_desktop_uba():
    hits = []
    for folder, _dirs, files in os.walk(os.path.join(ROOT, "uba")):
        if "tests" in folder.split(os.sep) or "node_modules" in folder or "react-uba" in folder:
            continue
        for name in files:
            if not name.endswith((".py", ".json")):
                continue
            with open(os.path.join(folder, name), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            hits += ["%s: %s" % (name, rid) for rid in SENTINEL_RULES if rid in text]
            hits += ["%s: %s" % (name, t) for t in NEW_TABLES if t in text]
    assert hits == []


def test_the_parser_writes_evidence_never_a_verdict():
    for columns in (claw.MEMORY_COLUMNS, claw.AUTOMATION_COLUMNS):
        for col in columns:
            assert not any(w in col.lower() for w in VERDICT_WORDS), col
    with open(claw.__file__, "r", encoding="utf-8") as f:
        source = f.read()
    for rid in SENTINEL_RULES:
        assert rid not in source, rid
