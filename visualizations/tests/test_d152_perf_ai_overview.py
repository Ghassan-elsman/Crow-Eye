"""D152-PERF: the AI Agents overview counts in SQLite and reads only the rows it shows.

getAiOverview read every command and every file step into Python (about 100,000 rows on a real
case) to count programs, failed commands, changed files and credential reads, and opened a
connection for each of its ~60 questions. SQLite hands Python its lock back for every row, so
beside another busy Python thread (the UBA, the timeline's day map) each row waited its turn:
1.4 s alone, minutes beside it.

What is checked:

* parity, by content: the answer is the one the 0.15.2 code gave (copied below as the
  reference, with the 0.15.2 AiLinks.program_presence), for every filter, on a case built so that
  every tie the old code broke by the order rows came back in is there: programs with equal
  counts, more than 500 failed commands with equal times across agents and sessions (the old
  code read them back in chunks of 500), more than 60 credential reads including targets only
  Unicode case folding or a trailing newline make match, more than 60 refused calls and prompts
  nobody typed with equal times;
* the speed-up, by count: the rows that leave SQLite do not grow with the case (doubling the
  commands and file steps leaves them as they were), the slot asks on one connection, the
  presence lookup reads only the rows that can name a program, and a second call with the same
  filter is answered without a query until a database it reads changes;
* the refused calls' partial index is made by the parser, and only there (D152-PERF2: viewing
  never writes to the evidence): an older case is read without it, by a scan, and gives the
  answer the index gives; the case-wide lists are kept beside the case until it changes.
"""
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    from PyQt5 import QtCore  # noqa: F401
    HAVE_QT = True
except Exception:                                     # pragma: no cover
    HAVE_QT = False

AGENTS = ["Claude Code", "Codex", "Gemini CLI"]
USERS = ["a", "b"]
PROGS = ["git", "python", "node", "npm", "rg", "pytest", "cargo", "go", "GIT", "Python"]
CRED = ["C:\\Users\\a\\.ssh\\id_rsa", "C:\\Users\\a\\.aws\\credentials", "D:\\x\\key4.db",
        "C:\\Users\\a\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Login Data",
        "C:\\Users\\a\\.\u017fsh\\config",            # long s: matches \.ssh\ only by case folding
        "C:\\Users\\a\\.\u212aube\\config",           # Kelvin sign: \.kube\ by case folding
        "C:\\Users\\a\\Cookies\\Cookies\n",           # $ before a trailing newline
        "C:\\certs\\server.PEM", "C:\\proj\\.env", "C:\\Users\\a\\x\\id_ed25519.pub"]
PLAIN = ["C:\\proj\\src\\mod%02d.py" % i for i in range(40)] + ["", None, "C:\\proj\\\u00e9t\u00e9.txt"]


def _build(path, extra=0, seed=7):
    """A case where row order, rowid order and time order all disagree; `extra` more commands
    (failed among them) and file steps on files that hold no credential."""
    from Artifacts_Collectors import AI_Agent_Claw as claw
    rnd = random.Random(seed)
    conn = claw._open(path)
    rows = []
    base = "2026-11-%02d %02d:%02d:%02d"
    for i in range(extra):
        rows.append(("Codex", "a", "s01", base % (2, 9, i % 60, 0), "assistant", "command", "Bash",
                     "make %d" % i, "", "", "git", (0, 1)[i % 2], ""))
        rows.append(("Codex", "a", "s01", base % (2, 9, i % 60, 0), "assistant", "file_write", "Edit",
                     "", "C:\\proj\\gen\\out%05d.py" % i, "", None, None, ""))
    for i in range(1400):
        agent, user = rnd.choice(AGENTS), rnd.choice(USERS)
        sid = "s%02d" % rnd.randrange(12)
        # few distinct times: many ties
        ts = base % (1 + rnd.randrange(6), 9 + rnd.randrange(2), rnd.randrange(3) * 20, 0)
        prog = ", ".join(rnd.sample(PROGS, rnd.choice([1, 1, 2]))) if rnd.random() < 0.95 else None
        code = rnd.choice([None, 0, 0, 1, 2, 127, 0.0])
        rows.append((agent, user, sid, ts, "assistant", "command", "Bash", "%s --run %d" % (prog, i), "",
                     "", prog, code, ""))
    for i in range(900):
        agent, user = rnd.choice(AGENTS), rnd.choice(USERS)
        sid = "s%02d" % rnd.randrange(12)
        ts = base % (1 + rnd.randrange(6), 9 + rnd.randrange(3), rnd.randrange(60), 0)
        kind = rnd.choice(["file_read", "file_write", "file_edit"])
        target = rnd.choice(CRED) if rnd.random() < 0.1 else rnd.choice(PLAIN)
        rows.append((agent, user, sid, ts, "assistant", kind, "Edit", "", target, "", None, None, ""))
    for i in range(150):
        agent, user = rnd.choice(AGENTS), rnd.choice(USERS)
        ts = base % (1 + rnd.randrange(6), 10, 0, 0)
        role = rnd.choice(["user", "system", "agent"])
        rows.append((agent, user, "s%02d" % rnd.randrange(12), ts, role, "prompt", "", "", "", "",
                     None, None, rnd.choice(["", "scheduled task 1", "another session"])))
    for i in range(140):
        agent, user = rnd.choice(AGENTS), rnd.choice(USERS)
        ts = base % (1 + rnd.randrange(6), 11, 0, 0)
        rows.append((agent, user, "s%02d" % rnd.randrange(12), ts, "assistant", rnd.choice(["command", "file_write"]),
                     "Bash", "rm -rf x%d" % i, "C:\\t%d" % i, "rejected", None, None, ""))
    rnd.shuffle(rows)
    for i, (agent, user, sid, ts, role, kind, tool, cmd, target, status, prog, code, origin) in enumerate(rows):
        conn.execute(
            "INSERT INTO ai_agent_steps (agent, user_name, session_id, step_id, ts, role, kind, tool, command,"
            " target, status, text, is_sidechain, program, exit_code, origin, approval, source_path, parsed_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (agent, user, sid, "st%d" % i, ts, role, kind, tool, cmd, target, status,
             "please do %d" % i if kind == "prompt" else "", rnd.choice([0, 0, 1]), prog, code, origin,
             "denied" if status == "rejected" else None, "x.jsonl", "2026-11-10 00:00:00"))
    for k in range(12):
        for agent in AGENTS:
            for user in USERS:
                conn.execute(
                    "INSERT INTO ai_agent_sessions (agent, user_name, session_id, title, project_path,"
                    " approval_mode, first_ts, last_ts, prompts, commands, file_changes, source_path, parsed_at)"
                    " VALUES (?,?,?,?,?,?,?,?,0,0,0,?,?)",
                    (agent, user, "s%02d" % k, "[transcript not found] x" if k == 3 else "t%d" % k, "C:\\p",
                     "bypassPermissions" if k % 5 == 0 else "default", "2026-11-01 08:00:00",
                     "2026-11-06 12:00:00", "%s-%s-%d.jsonl" % (agent, user, k), "2026-11-10 00:00:00"))
    conn.commit()
    conn.close()


def _presence_dbs(d):
    conn = sqlite3.connect(os.path.join(d, "prefetch_data.db"))
    conn.execute("CREATE TABLE prefetch_data (executable_name TEXT, run_count INTEGER, last_executed TEXT)")
    conn.executemany("INSERT INTO prefetch_data VALUES (?,?,?)",
                     [("GIT.EXE", 4, "2026-11-01 10:00:00"), ("git.exe", 2, "2026-11-03 10:00:00"),
                      ("PYTHON.EXE", 9, "2026-11-02 10:00:00"), ("NODE", 1, "2026-10-01 00:00:00"),
                      ("RG.EXE.EXE", 1, "2026-10-01 00:00:00"), (None, 3, None)]
                     + [("OTHER%04d.EXE" % i, i, "2026-09-01 00:00:00") for i in range(800)])
    conn.commit()
    conn.close()
    conn = sqlite3.connect(os.path.join(d, "amcache.db"))
    conn.execute("CREATE TABLE InventoryApplicationFile (name TEXT, lower_case_long_path TEXT, file_id TEXT)")
    conn.executemany("INSERT INTO InventoryApplicationFile VALUES (?,?,?)",
                     [("git.exe", "c:\\git\\git.exe", "0000aa"), ("Python.exe", "c:\\py\\python.exe", "0000bb")])
    conn.commit()
    conn.close()
    conn = sqlite3.connect(os.path.join(d, "shimcache.db"))
    conn.execute("CREATE TABLE shimcache_entries (filename TEXT)")
    conn.executemany("INSERT INTO shimcache_entries VALUES (?)",
                     [("git.exe",), ("GIT.EXE",), ("npm",), ("\u00c9DIT.EXE",), ("pytest.exe",), (None,), (7,)]
                     + [("noise%05d.exe" % i,) for i in range(3000)])
    conn.commit()
    conn.close()


# ----------------------------------------------------------------- the reference: 0.15.2's code
def _old_presence(case_dir, programs):
    """data/ai_agent_links.AiLinks.program_presence as 0.15.2 shipped it."""
    progs = sorted({str(p).strip().lower() for p in programs if p})
    out = {p: {"prefetch_runs": 0, "prefetch_last": "", "amcache": [], "shimcache": 0} for p in progs}
    if not progs:
        return out
    path = os.path.join(case_dir, "prefetch_data.db")
    if os.path.isfile(path):
        conn = sqlite3.connect(path)
        try:
            for exe, count, last in conn.execute(
                    "SELECT executable_name, run_count, last_executed FROM prefetch_data"):
                p = str(exe or "").lower()
                p = p[:-4] if p.endswith(".exe") else p
                if p in out:
                    out[p]["prefetch_runs"] += int(count or 0)
                    if str(last or "") > out[p]["prefetch_last"]:
                        out[p]["prefetch_last"] = str(last)
        finally:
            conn.close()
    path = os.path.join(case_dir, "amcache.db")
    if os.path.isfile(path):
        conn = sqlite3.connect(path)
        try:
            for name, lpath, fid in conn.execute(
                    "SELECT name, lower_case_long_path, file_id FROM InventoryApplicationFile WHERE "
                    "lower(name) IN (%s)" % ",".join("?" * len(progs)), [p + ".exe" for p in progs]):
                p = str(name).lower()[:-4]
                if p in out and len(out[p]["amcache"]) < 5:
                    out[p]["amcache"].append({"path": lpath, "file_id": fid})
        finally:
            conn.close()
    path = os.path.join(case_dir, "shimcache.db")
    if os.path.isfile(path):
        conn = sqlite3.connect(path)
        try:
            for (fname,) in conn.execute("SELECT filename FROM shimcache_entries"):
                p = str(fname or "").lower()
                p = p[:-4] if p.endswith(".exe") else p
                if p in out:
                    out[p]["shimcache"] += 1
        finally:
            conn.close()
    return out


def _old_overview(self, args_json):
    """AiAgentsBridge.getAiOverview as 0.15.2 shipped it (rel-0152-final), `self` the bridge."""
    from visualizations import aiagents_bridge as m
    _loads, _insight, _subject, _plain, _one_line, _session_key = (
        m._loads, m._insight, m._subject, m._plain, m._one_line, m._session_key)
    SERIES_CASE, ACT_WHERE, CREDENTIAL_RX, BYPASS_MODES = m.SERIES_CASE, m.ACT_WHERE, m.CREDENTIAL_RX, \
        m.BYPASS_MODES
    args = _loads(args_json)
    where, params = self._filter(args)
    acts = self._query(
        "SELECT %s AS series, count(*) AS n, count(DISTINCT substr(ts, 1, 10)) AS days "
        "FROM ai_agent_steps WHERE %s AND %s GROUP BY series" % (SERIES_CASE, ACT_WHERE, where), params)
    n_of = {r["series"]: r["n"] for r in acts}
    days = self._query("SELECT count(DISTINCT substr(ts, 1, 10)) AS d FROM ai_agent_steps WHERE %s AND %s"
                       % (ACT_WHERE, where), params)[0]["d"]
    s_where, s_params = [], []
    for col, key in (("agent", "agent"), ("user_name", "user")):
        if args.get(key):
            s_where.append("%s = ?" % col)
            s_params.append(args[key])
    if args.get("start"):
        s_where.append("last_ts >= ?")
        s_params.append(args["start"])
    if args.get("end"):
        s_where.append("first_ts < date(?, '+1 day')")
        s_params.append(args["end"])
    sessions = self._query("SELECT count(*) AS n FROM ai_agent_sessions WHERE %s"
                           % (" AND ".join(s_where) or "1"), s_params)[0]["n"]
    by_agent = self._query(
        "SELECT agent, count(DISTINCT session_id) AS sessions, "
        "sum(kind = 'command' AND role = 'assistant') AS commands, "
        "sum(kind IN ('file_write', 'file_edit')) AS file_changes FROM ai_agent_steps "
        "WHERE %s AND %s GROUP BY agent ORDER BY sessions DESC" % (ACT_WHERE, where), params)
    progs = {}
    failed_ids = []
    for r in self._query("SELECT rowid AS rowid, program, exit_code FROM ai_agent_steps WHERE kind = 'command' "
                         "AND role = 'assistant' AND %s" % where, params):
        if r["exit_code"] not in (None, 0):
            failed_ids.append(r["rowid"])
        for p in str(r["program"] or "").split(","):
            p = p.strip()
            if p:
                progs[p] = progs.get(p, 0) + 1
    file_rows = self._query("SELECT agent, session_id, kind, target, ts FROM ai_agent_steps WHERE kind IN "
                            "('file_read', 'file_write', 'file_edit') AND %s" % where, params)
    totals = {"sessions": sessions, "prompts": n_of.get("prompts", 0), "commands": n_of.get("commands", 0),
              "files": len({r["target"] for r in file_rows if r["kind"] != "file_read" and r["target"]}),
              "pages": n_of.get("browser", 0), "days": days}
    top = sorted(progs.items(), key=lambda kv: kv[1], reverse=True)[:15]
    presence = _old_presence(self.case_dir, [p for p, _n in top])
    top_programs = [{"program": p, "n": n, "prefetchRuns": presence.get(p, {}).get("prefetch_runs", 0),
                     "amcache": len(presence.get(p, {}).get("amcache", []))} for p, n in top]

    def sess_subjects(rows, note_of):
        return [_subject("%s - %s" % (r["agent"], r.get("title") or r["session_id"][:12]),
                         _session_key(r["agent"], r["session_id"]), note_of(r)) for r in rows]

    failed = []
    for i in range(0, len(failed_ids), 500):
        chunk = failed_ids[i:i + 500]
        failed += self._query("SELECT agent, session_id, command, exit_code, ts FROM ai_agent_steps "
                              "WHERE rowid IN (%s)" % ",".join("?" * len(chunk)), chunk)
    failed.sort(key=lambda r: r["ts"] or "", reverse=True)
    reads = [r for r in file_rows if CREDENTIAL_RX.search(str(r["target"] or ""))]
    bypass = [r for r in self._query(
        "SELECT agent, session_id, title, approval_mode, first_ts FROM ai_agent_sessions "
        "WHERE approval_mode IS NOT NULL AND approval_mode != ''")
        if any(mm in str(r["approval_mode"]).lower() for mm in BYPASS_MODES)]
    gone = self._query("SELECT agent, session_id, title, project_path, first_ts FROM ai_agent_sessions "
                       "WHERE title LIKE '[transcript not found%' OR title LIKE '[chat file not found%'")
    cols = self._step_columns()
    sent, refused = [], []
    if "origin" in cols:
        sent = self._query(
            "SELECT agent, session_id, origin, substr(text, 1, 200) AS text, ts FROM ai_agent_steps "
            "WHERE kind = 'prompt' AND (role = 'system' OR (role = 'agent' AND is_sidechain = 0)) "
            "ORDER BY ts DESC LIMIT 2000")
    if "approval" in cols:
        refused = self._query(
            "SELECT agent, session_id, kind, command, target, approval, ts FROM ai_agent_steps "
            "WHERE status = 'rejected' ORDER BY ts DESC LIMIT 2000")
    insights = {
        "failedCommands": _insight(len(failed), [
            _subject(_one_line(r["command"], 90), _session_key(r["agent"], r["session_id"]),
                     "exit %s - %s" % (r["exit_code"], str(r["ts"])[:16])) for r in failed]),
        "credentialFiles": _insight(len(reads), [
            _subject(str(r["target"]), _session_key(r["agent"], r["session_id"]),
                     "%s - %s" % (r["agent"], str(r["ts"])[:16])) for r in reads]),
        "bypassSessions": _insight(len(bypass), sess_subjects(
            bypass, lambda r: "%s - %s" % (r["approval_mode"], str(r["first_ts"])[:16]))),
        "goneTranscripts": _insight(len(gone), sess_subjects(
            gone, lambda r: "%s - %s" % (r.get("project_path") or "", str(r["first_ts"])[:16]))),
        "notFromPerson": _insight(len(sent), [
            _subject(_one_line(r["text"], 90), _session_key(r["agent"], r["session_id"]),
                     "%s - %s" % (r["origin"] or "not the person", str(r["ts"])[:16])) for r in sent]),
        "refusedCalls": _insight(len(refused), [
            _subject(_one_line(r["command"] or r["target"] or r["kind"], 90),
                     _session_key(r["agent"], r["session_id"]),
                     "%s - %s" % (r["approval"] or "refused", str(r["ts"])[:16])) for r in refused]),
        "distinctPrograms": _plain(len(progs)),
    }
    counts = {}
    for t in ("ai_agent_file_versions", "ai_agent_processes", "ai_agent_settings"):
        if t in self._tables():
            counts[t] = self._query("SELECT count(*) AS n FROM %s" % t)[0]["n"]
    if "ai_agent_memory" in self._tables():
        counts["ai_agent_memory"] = self._query(
            "SELECT count(*) AS n FROM ai_agent_memory WHERE is_current = 1")[0]["n"]
    if "ai_agent_automations" in self._tables():
        counts["ai_agent_automations"] = self._query(
            "SELECT count(*) AS n FROM ai_agent_automations")[0]["n"]
    return json.dumps({"totals": totals, "byAgent": by_agent, "topPrograms": top_programs,
                       "insights": insights, "counts": counts})


FILTERS = [
    {},
    {"terms": [], "mode": "or", "start": "2026-11-01", "end": "2026-11-06", "agent": "", "user": ""},
    {"agent": "Codex"},
    {"user": "b"},
    {"agent": "Claude Code", "start": "2026-11-02", "end": "2026-11-04"},
    {"terms": ["git", "ssh"], "mode": "or"},
    {"terms": ["python", "run"], "mode": "and", "user": "a"},
    {"start": "2026-11-03", "end": "2026-11-03"},
]


class _RowCounter:
    """Counts the rows every _query of a bridge returns, and its connections."""

    def __init__(self, bridge, monkey):
        self.rows = self.calls = self.connects = 0
        orig = bridge._query

        def counted(sql, params=()):
            out = orig(sql, params)
            self.calls += 1
            self.rows += len(out)
            return out
        monkey.append((bridge, "_query", orig))
        bridge._query = counted


@unittest.skipUnless(HAVE_QT, "PyQt5 unavailable")
class AiOverviewParityAndCost(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="d152perf_ai_")
        _build(os.path.join(cls.dir, "ai_agents.db"))
        _presence_dbs(cls.dir)
        from visualizations.aiagents_bridge import AiAgentsBridge
        cls.bridge = AiAgentsBridge(cls.dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        self.bridge.clear_cache()
        self._undo = []

    def tearDown(self):
        for obj, name, orig in reversed(self._undo):
            setattr(obj, name, orig)
        self.bridge.clear_cache()

    def test_the_case_holds_every_tie(self):
        conn = sqlite3.connect(os.path.join(self.dir, "ai_agents.db"))
        try:
            failed = conn.execute("SELECT count(*) FROM ai_agent_steps WHERE kind='command' AND "
                                  "role='assistant' AND exit_code IS NOT NULL AND exit_code != 0").fetchone()[0]
            same_newest = conn.execute(
                "SELECT count(*) FROM ai_agent_steps WHERE kind='command' AND exit_code != 0 AND ts = "
                "(SELECT max(ts) FROM ai_agent_steps WHERE kind='command' AND exit_code != 0)").fetchone()[0]
        finally:
            conn.close()
        self.assertGreater(failed, 500)
        self.assertGreater(same_newest, 1)
        old = json.loads(_old_overview(self.bridge, "{}"))
        ins = old["insights"]
        self.assertGreater(ins["credentialFiles"]["count"], 60)
        self.assertGreater(ins["refusedCalls"]["count"], 60)
        self.assertGreater(ins["notFromPerson"]["count"], 60)
        labels = {s["label"] for s in ins["credentialFiles"]["subjects"]}
        n = [t["n"] for t in old["topPrograms"]]
        self.assertNotEqual(len(n), len(set(n)), "the top programs hold no tie")
        self.assertTrue(labels)

    def test_same_answer_as_0152_for_every_filter(self):
        for args in FILTERS:
            with self.subTest(args=args):
                self.bridge.clear_cache()
                new = json.loads(self.bridge.getAiOverview(json.dumps(args)))
                old = json.loads(_old_overview(self.bridge, json.dumps(args)))
                for key in old:
                    self.assertEqual(new[key], old[key], "%s differs for %s" % (key, args))
                self.assertEqual(new, old)

    def test_unicode_and_newline_credential_reads_are_still_found(self):
        new = json.loads(self.bridge.getAiOverview("{}"))
        conn = sqlite3.connect(os.path.join(self.dir, "ai_agents.db"))
        try:
            targets = {r[0] for r in conn.execute("SELECT DISTINCT target FROM ai_agent_steps WHERE kind IN "
                                                  "('file_read','file_write','file_edit')")}
        finally:
            conn.close()
        from visualizations.aiagents_bridge import CREDENTIAL_RX
        want = {t for t in targets if CREDENTIAL_RX.search(str(t or ""))}
        self.assertIn("C:\\Users\\a\\.\u017fsh\\config", want)
        self.assertIn("C:\\Users\\a\\Cookies\\Cookies\n", want)
        old = json.loads(_old_overview(self.bridge, "{}"))
        self.assertEqual(new["insights"]["credentialFiles"], old["insights"]["credentialFiles"])

    def test_presence_is_0152s(self):
        from data.ai_agent_links import AiLinks
        names = ["git", "python", "node", "rg.exe", "npm", "pytest", "\u00e9dit", "nothing", "", " "]
        self.assertEqual(AiLinks(self.dir).program_presence(names), _old_presence(self.dir, names))

    def test_presence_reads_only_rows_that_can_name_a_program(self):
        from data import ai_agent_links
        seen = []
        orig = ai_agent_links._connect

        class Conn:
            def __init__(self, path):
                self._c = orig(path)

            def execute(self, sql, params=()):
                rows = self._c.execute(sql, params).fetchall()
                seen.append(len(rows))
                return iter(rows)

            def close(self):
                self._c.close()

        ai_agent_links._connect = Conn
        try:
            ai_agent_links.AiLinks(self.dir).program_presence(["git", "python", "\u00e9dit"])
        finally:
            ai_agent_links._connect = orig
        # 806 Prefetch rows and 3005 ShimCache rows: only the few naming a program leave SQLite
        self.assertLessEqual(sum(seen), 12, seen)

    def test_rows_read_do_not_grow_with_the_case(self):
        """3,000 more commands (half failed) and 3,000 more file steps leave the rows read as they
        were; 0.15.2 read every one of them."""
        counts, old_counts = [], []
        for extra in (0, 3000):
            d = tempfile.mkdtemp(prefix="d152perf_ai_scale_")
            try:
                _build(os.path.join(d, "ai_agents.db"), extra=extra)
                from visualizations.aiagents_bridge import AiAgentsBridge
                b = AiAgentsBridge(d)
                b.clear_cache()
                c = _RowCounter(b, self._undo)
                b.getAiOverview("{}")
                counts.append(c.rows)
                c.rows = 0
                _old_overview(b, "{}")
                old_counts.append(c.rows)
            finally:
                shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(counts[0], counts[1], counts)
        self.assertGreaterEqual(old_counts[1] - old_counts[0], 6000, old_counts)
        self.assertLess(counts[0], old_counts[0] / 3, (counts, old_counts))

    def test_one_connection_per_call(self):
        from visualizations import aiagents_bridge as m
        made = []
        orig = m._connect                     # every connection the bridge opens (read-only)

        def connect(path):
            made.append(path)
            return orig(path)
        m._connect = connect
        try:
            self.bridge.getAiOverview(json.dumps({"agent": "Codex"}))
        finally:
            m._connect = orig
        mine = [p for p in made if str(p).endswith("ai_agents.db")]
        self.assertEqual(len(mine), 1, made)

    def test_a_kept_answer_is_served_until_a_database_changes(self):
        args = json.dumps({"user": "a"})
        first = self.bridge.getAiOverview(args)
        c = _RowCounter(self.bridge, self._undo)
        self.assertEqual(self.bridge.getAiOverview(args), first)
        self.assertEqual(c.calls, 0, "a repeated question was asked again")
        conn = sqlite3.connect(os.path.join(self.dir, "ai_agents.db"))
        try:
            conn.execute("INSERT INTO ai_agent_steps (agent, user_name, session_id, step_id, ts, role, kind,"
                         " command, program, exit_code) VALUES ('Codex','a','s01','late','2026-11-06 23:00:00',"
                         "'assistant','command','zig build','zig',3)")
            conn.commit()
        finally:
            conn.close()
        try:
            after = json.loads(self.bridge.getAiOverview(args))
            self.assertGreater(c.calls, 0)
            self.assertEqual(after, json.loads(_old_overview(self.bridge, args)))
            self.assertEqual(after["totals"]["commands"], json.loads(first)["totals"]["commands"] + 1)
            # the presence databases are part of the key too
            calls = c.calls
            conn = sqlite3.connect(os.path.join(self.dir, "prefetch_data.db"))
            try:
                conn.execute("UPDATE prefetch_data SET run_count = run_count + 5 WHERE executable_name = 'GIT.EXE'")
                conn.commit()
            finally:
                conn.close()
            again = json.loads(self.bridge.getAiOverview(args))
            self.assertGreater(c.calls, calls)
            self.assertEqual(again, json.loads(_old_overview(self.bridge, args)))
        finally:
            conn = sqlite3.connect(os.path.join(self.dir, "ai_agents.db"))
            try:
                conn.execute("DELETE FROM ai_agent_steps WHERE step_id = 'late'")
                conn.commit()
            finally:
                conn.close()
            conn = sqlite3.connect(os.path.join(self.dir, "prefetch_data.db"))
            try:
                conn.execute("UPDATE prefetch_data SET run_count = run_count - 5 WHERE executable_name = 'GIT.EXE'")
                conn.commit()
            finally:
                conn.close()


class RefusedCallsIndex(unittest.TestCase):

    def test_the_parser_makes_it_and_the_refused_query_uses_it(self):
        from Artifacts_Collectors import AI_Agent_Claw as claw
        from visualizations.aiagents_bridge import AiAgentsBridge
        d = tempfile.mkdtemp(prefix="d152perf_idx_")
        try:
            conn = claw._open(os.path.join(d, "ai_agents.db"))
            try:
                names = {r[1] for r in conn.execute("PRAGMA index_list(ai_agent_steps)")}
                self.assertIn("ix_ai_agent_steps_rejected", names)
                self.assertIn("ix_ai_agent_steps_acts", names)
                plan = " ".join(r[-1] for r in conn.execute(
                    "EXPLAIN QUERY PLAN " + AiAgentsBridge._refused_sql("")))
                self.assertIn("ix_ai_agent_steps_rejected", plan)
                self.assertNotIn("TEMP B-TREE", plan)
            finally:
                conn.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


def _old_case_without_indexes(d):
    """An ai_agents.db parsed before the refused calls' and the acts' indexes existed."""
    p = os.path.join(d, "ai_agents.db")
    _build(p)
    conn = sqlite3.connect(p)
    conn.execute("DROP INDEX IF EXISTS ix_ai_agent_steps_rejected")
    conn.execute("DROP INDEX IF EXISTS ix_ai_agent_steps_acts")
    conn.commit()
    conn.close()
    _presence_dbs(d)
    return p


def _indexes(p):
    conn = sqlite3.connect("file:%s?mode=ro" % p.replace("\\", "/"), uri=True)
    try:
        return {r[1] for r in conn.execute("PRAGMA index_list(ai_agent_steps)")}
    finally:
        conn.close()


def _files(d):
    """{relative path: (size, mtime_ns, sha1)} of every file under `d`."""
    import hashlib
    out = {}
    for root, _dirs, names in os.walk(d):
        for name in names:
            p = os.path.join(root, name)
            st = os.stat(p)
            with open(p, "rb") as handle:
                out[os.path.relpath(p, d)] = (st.st_size, st.st_mtime_ns,
                                              hashlib.sha1(handle.read()).hexdigest())
    return out


@unittest.skipUnless(HAVE_QT, "PyQt5 unavailable")
class AnOlderCaseIsReadNotIndexed(unittest.TestCase):
    """D152-PERF2: the bridge built the two indexes on a case parsed before them, a write to the
    evidence (a 2.9 GB ai_agents.db's hash, mtime and size changed on the first view, and with its
    size the UBA's stored analysis went stale). Now it never writes: the case is read as it is."""

    def test_the_bridge_builds_no_index_and_writes_nothing(self):
        from visualizations.aiagents_bridge import AiAgentsBridge
        root = tempfile.mkdtemp(prefix="d152perf2_idx_")
        d = os.path.join(root, "Target_Artifacts")
        os.makedirs(d)
        try:
            p = _old_case_without_indexes(d)
            before = _files(d)
            b = AiAgentsBridge(d)
            for args in FILTERS:
                b.getAiOverview(json.dumps(args))
            b.getAiBounds()
            b.getAiTimeline("{}")
            self.assertTrue(b.wait_for_calls(30000))
            self.assertEqual(_files(d), before)
            self.assertNotIn("ix_ai_agent_steps_rejected", _indexes(p))
            self.assertFalse(hasattr(AiAgentsBridge, "_ensure_index"))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_the_refused_calls_and_prompts_are_the_indexed_answer(self):
        """The newest refused calls, read by a scan where the partial index is missing, are the
        ones the index gives: newest first, a tie in time by the newest row."""
        from visualizations.aiagents_bridge import AiAgentsBridge
        with_ix = tempfile.mkdtemp(prefix="d152perf2_ix_")
        without = tempfile.mkdtemp(prefix="d152perf2_noix_")
        try:
            _build(os.path.join(with_ix, "ai_agents.db"))
            _presence_dbs(with_ix)
            _old_case_without_indexes(without)
            want = AiAgentsBridge(with_ix)._insight_lists()
            got = AiAgentsBridge(without)._insight_lists()
            self.assertGreater(want[2], 60)
            self.assertEqual(got[2:], want[2:])
            # the prompts nobody typed: the same count; their rows in time order (a tie in time
            # is ordered by the plan, as in 0.15.2)
            self.assertEqual(got[0], want[0])
            self.assertEqual([r["ts"] for r in got[1]], [r["ts"] for r in want[1]])
            # and the 0.15.2 query on the indexed case (ORDER BY ts DESC alone) agrees
            old = AiAgentsBridge(with_ix)._query(
                "SELECT agent, session_id, kind, command, target, approval, ts FROM ai_agent_steps "
                "WHERE status = 'rejected' ORDER BY ts DESC LIMIT 2000")
            self.assertEqual(old[:len(want[3])], want[3])
            ties = {}
            for r in old:
                ties[r["ts"]] = ties.get(r["ts"], 0) + 1
            self.assertGreater(max(ties.values()), 1, "the refused calls hold no tie in time")
        finally:
            shutil.rmtree(with_ix, ignore_errors=True)
            shutil.rmtree(without, ignore_errors=True)

    def test_the_lists_are_kept_beside_the_case_until_it_changes(self):
        from visualizations.aiagents_bridge import AiAgentsBridge, ANSWERS_FILE
        root = tempfile.mkdtemp(prefix="d152perf2_keep_")
        d = os.path.join(root, "Target_Artifacts")
        os.makedirs(d)
        try:
            p = _old_case_without_indexes(d)
            first = AiAgentsBridge(d)._insight_lists()
            self.assertTrue(os.path.isfile(os.path.join(root, *ANSWERS_FILE)))
            b = AiAgentsBridge(d)
            c = _RowCounter(b, [])
            self.assertEqual(json.loads(json.dumps(b._insight_lists())), json.loads(json.dumps(first)))
            self.assertEqual(c.calls, 0, "a kept answer was asked again")
            conn = sqlite3.connect(p)
            try:
                conn.execute("INSERT INTO ai_agent_steps (agent, user_name, session_id, step_id, ts, role,"
                             " kind, command, status, approval) VALUES ('Codex','a','s01','late',"
                             "'2026-12-01 00:00:00','assistant','command','rm -rf x','rejected','denied')")
                conn.commit()
            finally:
                conn.close()
            after = AiAgentsBridge(d)._insight_lists()
            self.assertEqual(after[2], min(first[2] + 1, 2000))
            self.assertEqual(after[3][0]["command"], "rm -rf x")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_a_case_that_cannot_be_written_answers_alike(self):
        import stat
        from visualizations.aiagents_bridge import AiAgentsBridge
        d = tempfile.mkdtemp(prefix="d152perf2_ro_")
        ro = tempfile.mkdtemp(prefix="d152perf2_ro2_")
        try:
            _old_case_without_indexes(d)
            for name in os.listdir(d):
                shutil.copy2(os.path.join(d, name), os.path.join(ro, name))
            want = AiAgentsBridge(d)
            want.clear_cache()
            want_answer = want.getAiOverview(json.dumps({"agent": "Codex"}))
            rp = os.path.join(ro, "ai_agents.db")
            os.chmod(rp, stat.S_IREAD)
            try:
                b = AiAgentsBridge(ro)
                b.clear_cache()
                self.assertEqual(json.loads(b.getAiOverview(json.dumps({"agent": "Codex"}))),
                                 json.loads(want_answer))
            finally:
                os.chmod(rp, stat.S_IREAD | stat.S_IWRITE)
        finally:
            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(ro, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
