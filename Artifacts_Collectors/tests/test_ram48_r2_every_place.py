"""Round RAM48-R2: every place in the engine where the `processes` family
must appear, or its rows are written and never seen (CLAUDE.md, "Update
every one of these"; docs/changing-a-parser.md section 3).

Read from the source, so nothing here needs a snapshot or admin:

  1. A schema reader reads THIS module: it derives the endpoint schema
     from one file per family. Every table must be a
     literal CREATE TABLE in Process_Claw.py itself, with the design's
     columns, and written by a literal INSERT or insert_new(conn, "<table>")
     (a table nothing writes is marked dead). Strategies 1 and 2 of the
     gate are re-implemented here: a ("name", "... TEXT ...") pair in the
     file is a phantom table to the gate.
  2. utils/logging_setup.PARSER_MODULES (parsers.log).
  3. The Timeline map (timeline/data/artifact_map.py), which Sentinel's
     timeline_map.py is generated from: the process start and the
     connection start.
  4. Parse Status (utils/parse_status.py) and the live runner
     (utils/concurrency/standalone_parsers.py).
  5. The Eye: Global_schema_database_Reference.md, parser_mappings.json
     (version bumped), a processes_knowledge.md.
  6. The correlation engine's artifact types (the Feather Builder list).
  7. The desktop GUI: a PROCESS_TABS list in Crow Eye.py and a widget per
     table in utils/table_sources.py, as AI_AGENT_TABS does for ai_agents.

The Sentinel-side places (the family list, FAMILY_TO_TYPES, the dispatch,
the identities and derivedTimes, the setting in config.py) are in another
repository and are not tested here: see the contract.
"""
import json
import os
import re

import pytest

from Artifacts_Collectors.tests import ram48_r2_fixture as F

ROOT = F.CROW_EYE
CLAW = os.path.join(ROOT, "Artifacts_Collectors", "Process_Claw.py")
KB = os.path.join(ROOT, "configs", "knowledge_base")


def read(*parts):
    p = os.path.join(ROOT, *parts)
    assert os.path.isfile(p), "missing: %s" % p
    with open(p, encoding="utf-8") as f:
        return f.read()


def claw_source():
    assert os.path.isfile(CLAW), "missing: Artifacts_Collectors/Process_Claw.py"
    with open(CLAW, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------- 1. the schema gate's view
def _split_top(body):
    out, depth, cur = [], 0, ""
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def gate_tables(src):
    """The schema reader's strategies 1 (literal CREATE TABLE, parentheses
    balanced) and 2 (("name", "col TEXT, ...") pairs): {table: [columns]}."""
    out = {}
    lit = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`']?([A-Za-z_{][A-Za-z0-9_{}]*)[\s\"'`]*\(",
                     re.I)
    for m in lit.finditer(src):
        name = m.group(1)
        if name.upper() == "IF" or "{" in name:
            continue
        i, depth, body = m.end(), 1, ""
        while i < len(src) and depth > 0:
            c = src[i]
            depth += (c == "(") - (c == ")")
            if depth > 0:
                body += c
            i += 1
        body = re.sub(r"[\"'`]", " ", body)
        cols = []
        for part in _split_top(body):
            words = part.split()
            if not words or words[0].upper() in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "CONSTRAINT"):
                continue
            cols.append(words[0])
        out[name] = cols
    for m in re.finditer(r"\(\s*\"([A-Za-z_][A-Za-z0-9_]*)\"\s*,\s*\"([^\"]*\bTEXT\b[^\"]*)\"\s*\)", src):
        out.setdefault(m.group(1), ["<pair-list>"])
    return out


def writes(src, t):
    n = len(re.findall(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+[\"`']?%s[\"`']?\b" % t, src, re.I))
    n += len(re.findall(r"(?:^|[^\w])(?:insert_new|_store_rows)\(\s*\w+\s*,\s*[\"']%s[\"']" % t, src))
    return n


def test_1_the_gate_finds_exactly_the_four_tables_in_the_module():
    found = gate_tables(claw_source())
    assert set(found) == set(F.TABLES), sorted(found)


def test_1_the_gate_reads_the_design_columns():
    found = gate_tables(claw_source())
    for t in F.TABLES:
        cols = [c for c in found.get(t, []) if c != "id"]
        assert set(cols) == set(F.COLUMNS[t]), (t, cols)
        assert cols and cols[-1] == "parsed_at", (t, cols)


def test_1_no_table_reads_dead_to_the_gate():
    src = claw_source()
    dead = [t for t in F.TABLES if writes(src, t) == 0]
    assert not dead, "nothing the gate can see writes: %s" % dead


def test_1_the_module_names_its_database():
    assert re.search(r"^DB_NAME\s*=\s*[\"']processes\.db[\"']", claw_source(), re.M)


# ---------------------------------------------------------------- 2. parsers.log
def test_2_the_module_is_a_parser_module():
    from utils import logging_setup
    assert "Process_Claw" in logging_setup.PARSER_MODULES


# ---------------------------------------------------------------- 3. the Timeline
def test_3_the_timeline_knows_the_database_and_the_two_starts():
    from timeline.data import artifact_map as am
    assert am.ARTIFACT_DB_MAPPING.get("Processes") == "processes.db"
    entries = am.TIMESTAMP_MAPPINGS.get("Processes") or []
    pairs = {(e[0], e[1]): e for e in entries}
    assert ("processes", "process_create_time") in pairs, entries
    assert pairs[("processes", "process_create_time")][2] == "executed"
    assert ("process_connections", "connection_create_time") in pairs, entries
    assert not any(e[1] == "parsed_at" for e in entries), "parse time is not activity"


# ---------------------------------------------------------------- 4. Parse Status and the live runner
def test_4_parse_status_knows_the_artifact():
    from utils import parse_status
    label, dbs = parse_status.ARTIFACTS["processes"]
    assert "processes.db" in dbs
    assert "process" in label.lower()
    assert parse_status.canonical_artifact("processes") == "processes"


def test_4_a_live_parse_takes_a_snapshot(tmp_path):
    from utils.concurrency import standalone_parsers as sp
    from Artifacts_Collectors import Process_Claw
    art = str(tmp_path / "Target_Artifacts")
    tasks = sp._build_parallel_tasks({"case_root": str(tmp_path), "artifacts_dir": art}, "C:")
    hits = [t for t in tasks if t[5] == "processes"]
    assert len(hits) == 1, [t[5] for t in tasks]
    func, args, kwargs = hits[0][:3]
    assert func is Process_Claw.parse_process_data
    assert kwargs.get("case_artifacts_dir") == art or (args and args[0] == art), (args, kwargs)


# ---------------------------------------------------------------- 5. the Eye
def test_5_the_schema_reference_documents_every_column():
    ref = read("configs", "knowledge_base", "Global_schema_database_Reference.md")
    for t in F.TABLES:
        m = re.search(r"^### Table: `%s`\s*$(.*?)(?=^### |\Z)" % re.escape(t), ref, re.M | re.S)
        assert m, "%s: no section in the schema reference" % t
        documented = set(re.findall(r"^\|\s*`(\w+)`\s*\|", m.group(1), re.M))
        missing = [c for c in F.COLUMNS[t] if c not in documented]
        assert not missing, (t, missing)


def test_5_parser_mappings_name_the_parser_and_its_database():
    with open(os.path.join(KB, "parser_mappings.json"), encoding="utf-8") as f:
        data = json.load(f)
    hits = [v for v in data["parser_mappings"].values()
            if isinstance(v, dict) and v.get("parser_file") == "Artifacts_Collectors/Process_Claw.py"]
    assert len(hits) == 1, "no parser_mappings entry for Process_Claw.py"
    assert hits[0].get("database") == "processes.db"
    major, minor = (int(x) for x in str(data["version"]).split(".")[:2])
    assert (major, minor) > (3, 27), "bump parser_mappings.json's version (was 3.27)"


def test_5_a_knowledge_file_says_what_the_tables_are():
    text = read("configs", "knowledge_base", "processes_knowledge.md")
    for t in F.TABLES:
        assert t in text, t
    assert "not_read" in text and "redacted" in text


# ---------------------------------------------------------------- 6. correlation
def test_6_the_feather_builder_lists_the_artifact():
    from correlation_engine.wings.core.artifact_detector import ArtifactDetector
    assert "Processes" in ArtifactDetector.get_all_artifact_types()


# ---------------------------------------------------------------- 7. the desktop GUI
def test_7_every_table_has_a_tab_and_a_why_empty_source():
    main = read("Crow Eye.py")
    m = re.search(r"^PROCESS_TABS\s*=\s*\[(.*?)\n\]", main, re.S | re.M)
    assert m, "no PROCESS_TABS list in Crow Eye.py"
    tabs = re.findall(r"\(\s*\"(\w+)\",\s*\"[^\"]+\",\s*\"[^\"]+\"\s*\)", m.group(1))
    sources = read("utils", "table_sources.py")
    for t in F.TABLES:
        assert t in tabs, "%s: not in PROCESS_TABS" % t
        assert re.search(r"\"\w+\":\s*\(\"processes\",\s*\"processes\.db\",\s*\"%s\"\)" % t, sources), \
            "%s: no widget in utils/table_sources.py" % t


# ---------------------------------------------------------------- 8. review pins (lead's ruling, 12-10)
def _flat(text):
    return re.sub(r"\s+", " ", text).lower()


def _string_constants(path):
    """Every string literal in a Python file, adjacent literals joined (the
    way Python joins them), so wording split over lines reads whole."""
    import ast
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


PROMISE = "known secret patterns are replaced"
OVER_PROMISE = "secrets replaced by [redacted]"


def test_8_m1_the_settings_promise_known_patterns_not_every_password():
    """M1. The Processes setting says what redaction does: known secret
    patterns are replaced. Not a promise that every password goes."""
    texts = [_flat(s) for s in _string_constants(os.path.join(ROOT, "ui", "settings_dialog.py"))]
    assert any(PROMISE in t for t in texts), "ui/settings_dialog.py: no %r" % PROMISE
    assert not [t for t in texts if OVER_PROMISE in t], "ui/settings_dialog.py still says %r" % OVER_PROMISE


def test_8_m1_the_knowledge_file_says_the_same_and_what_is_not_caught():
    """M1. processes_knowledge.md says the same, and that a positional
    password (`net use ... /user:u <password>`) is not caught."""
    text = _flat(read("configs", "knowledge_base", "processes_knowledge.md"))
    assert PROMISE in text, "processes_knowledge.md: no %r" % PROMISE
    assert OVER_PROMISE not in text, "processes_knowledge.md still says %r" % OVER_PROMISE
    assert "positional" in text and "not caught" in text, "processes_knowledge.md: positional passwords"


REPO = os.path.dirname(ROOT)
EXE_MODULES = ("Artifacts_Collectors.Process_Claw", "utils.redaction", "Artifacts_Collectors.Authenticode_Claw")


@pytest.mark.parametrize("build_file", ["crow_eye.spec", "build_exe.py"])
def test_8_l10_the_exe_bundles_the_new_modules(build_file):
    """L10. The frozen build imports what static analysis cannot see only
    through its hiddenimports: Process_Claw and utils.redaction (this round)
    and R1's Authenticode_Claw, in both the spec and the script that writes it."""
    if not any(os.path.isfile(os.path.join(REPO, n)) for n in ("crow_eye.spec", "build_exe.py")):
        pytest.skip("neither crow_eye.spec nor build_exe.py is beside Crow-Eye: a public clone has no EXE build")
    path = os.path.join(REPO, build_file)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"^hiddenimports\s*=\s*\[(.*?)^\]", text, re.S | re.M)
    assert m, "%s: no hiddenimports = [ ... ] list" % build_file
    listed = set(re.findall(r"['\"]([\w.]+)['\"]", m.group(1)))
    missing = [mod for mod in EXE_MODULES if mod not in listed]
    assert not missing, "%s hiddenimports lacks %s" % (build_file, missing)
