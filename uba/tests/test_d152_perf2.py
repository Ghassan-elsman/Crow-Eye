"""D152-PERF2: the UBA's first open reads the same rows, fewer bytes, and gives the same events.

A real case's first open took 181 s, most of it in reads of two databases of several GB:

* ai_agent_turns read every step's `is_sidechain`, `origin` and `session_name`, which sit after
  `text` and `output` in the row: reading them walked both overflow chains, 2.4 GB of a 2.9 GB
  ai_agents.db. It now reads the columns before `text` for every step, and the rest for the step
  that opens a turn that is told;
* file_copy_inferred walked the correlated table through its $SI-modified index (7.2 GB) and
  first_seen_signals scanned it whole for program names (2.4 GB). Each now finds its rows in an
  index that holds every column it tests, and asks for them in the order the old query gave
  (uba/utils/plan_order.py): the first row met per file is kept, so the order is the answer;
* the slim pass and the journal's bursts asked the same questions of the same values again
  (a private module's absence, a window path's package family, a folder's label), and every
  event built a JSON encoder twice for its id.

Each test pairs the answer - the same rows in the same order, the same events field for field,
as the code before (copied here or switched back) - with a count that shows the shortcut is
taken.
"""
import json
import os
import random
import sqlite3
from datetime import datetime

import pytest

from uba import edition
from uba.engine import aggregation, description, models, path_geometry
from uba.engine.behavior_engine import BehaviorEngine
from uba.engine.extractors import EXTRACTORS
from uba.engine.extractors import ai_agents as ai_mod
from uba.engine.extractors.artifacts import _rows
from uba.utils import plan_order
from uba.utils.db_access import table_columns


def _all_events(store):
    cols = [r[1] for r in store.conn.execute("PRAGMA table_info(events)")]
    rows = store.conn.execute("SELECT * FROM events ORDER BY event_id").fetchall()
    return [dict(zip(cols, r)) for r in rows]


# --------------------------------------------------------------------------- the old turns
def _old_ai_agent_turns(ctx, rules):
    """ai_agent_turns as D152-PERF left it: one query for every column of every step."""
    from collections import defaultdict
    rule = rules[0]
    if not ctx.pool.has_table("ai_agents", "ai_agent_steps"):
        return []
    conn = ctx.pool.get("ai_agents")
    have = {c.lower() for c in table_columns(conn, "ai_agent_steps")} if conn is not None else set()
    has_origin = "origin" in have
    rows = _rows(ctx, "ai_agents",
                 "SELECT rowid, agent, user_name, session_id, step_id, ts, role, kind, command, "
                 "target, cwd, is_sidechain, substr(text, 1, 600), {}, {} FROM ai_agent_steps "
                 "WHERE kind IN ('prompt', 'notice', 'command', 'file_write', 'file_edit') "
                 "ORDER BY agent, user_name, session_id, ts, rowid".format(
                     "origin" if has_origin else "''",
                     "session_name" if "session_name" in have else "''"))
    events = []
    seen = defaultdict(set)
    turn = None
    epochs = ai_mod._Epochs()
    for (rowid, agent, user, session, step_id, ts, role, kind, command, target, cwd,
         side, text, origin, session_name) in rows:
        key = (agent, user, session)
        starts = kind == "prompt" and role in ("user", "agent", "system")
        woken = kind == "notice"
        repeat = step_id in seen[agent]
        seen[agent].add(step_id)
        if repeat and not (starts or woken):
            continue
        gap = turn is not None and turn["key"] == key and epochs.gap(turn["last"], ts) > ai_mod.TURN_GAP_SECONDS
        if turn is None or turn["key"] != key or starts or woken or gap:
            if turn is not None:
                ai_mod._flush(rule, ctx, turn, events)
            turn = {"key": key, "agent": agent, "user": user, "session": session,
                    "sidechain": int(side or 0), "cwd": cwd or "", "first": ts, "last": ts,
                    "prompt": text if starts and not repeat else "",
                    "prompt_rowid": rowid if starts and not repeat else None,
                    "prompt_role": role if starts else "", "origin": origin if starts else "",
                    "session_name": session_name or "",
                    "woken": woken, "commands": [], "files": []}
            if starts or woken:
                continue
        if role != "assistant":
            continue
        if ts and (not turn["first"] or ts < turn["first"]):
            turn["first"] = ts
        if ts and (not turn["last"] or ts > turn["last"]):
            turn["last"] = ts
        if cwd and not turn["cwd"]:
            turn["cwd"] = cwd
        if kind == "command" and command:
            turn["commands"].append((command, rowid))
        elif kind in ("file_write", "file_edit") and target:
            turn["files"].append((target, rowid))
    if turn is not None:
        ai_mod._flush(rule, ctx, turn, events)
    return events


TIMES = (["2026-06-12 14:%02d:%02d" % (m, s) for m in range(0, 59, 6) for s in (0, 30)]
         + ["2026-06-13 09:00:00", "2026-06-12T15:00:00Z", "2026-06-12 15:20:00.250", "", None,
            "garbage", "2026-02-30 10:00:00", "1999-12-31 23:59:59", "2026-06-12 16:00:00"])
ORIGINS = ["", None, "scheduled task 7d874395", "a program (claude -p)", "automatic continuation",
           "another session", "x"]


def _add_ai_steps(d, rnd, n):
    """Steps built to tie, repeat (a resumed session), fork, cross sessions, carry the columns a
    turn reads from its first step, and come in an order unlike their rowids."""
    conn = sqlite3.connect(os.path.join(str(d), "ai_agents.db"))
    rows = []
    for i in range(n):
        agent = rnd.choice(["Claude Code", "Codex", "Claude Code"])
        sid = "p2-%d" % rnd.randrange(6)
        kind = rnd.choice(["prompt", "command", "command", "file_write", "file_edit", "notice", "text"])
        role = rnd.choice(["user", "assistant", "assistant", "agent", "system"])
        step = "s-%d" % (i if rnd.random() < 0.8 else rnd.randrange(max(i, 1)))   # repeats
        rows.append((agent, rnd.choice(["Alice", "Alice", "Bob"]), sid, step, rnd.choice(TIMES), role, kind,
                     rnd.choice(["git status", "npm test", "", None, "cd x && make"]),
                     rnd.choice(["C:\\w\\a.py", "C:\\w\\b.py", "", None]),
                     rnd.choice(["C:\\w", "", None, "D:\\other"]),
                     "please do %d " % i + "x" * rnd.choice([0, 10, 900]),
                     rnd.choice([0, 1, None]), rnd.choice(ORIGINS), rnd.choice(["", None, "night build"]),
                     "out" * rnd.choice([0, 500])))
    rnd.shuffle(rows)
    conn.executemany("INSERT INTO ai_agent_steps (agent, user_name, session_id, step_id, ts, role, kind,"
                     " command, target, cwd, text, is_sidechain, origin, session_name, output)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


# --------------------------------------------------------------------------- the correlated MFT
CORR_COLS = ("mft_record_number INTEGER, mft_sequence_number INTEGER, volume_letter TEXT, fn_filename TEXT, "
             "reconstructed_path TEXT, is_deleted INTEGER, is_directory INTEGER, has_mft_record INTEGER, "
             "usn_reason TEXT, usn_timestamp TEXT, si_creation_time TEXT, si_modification_time TEXT, "
             "fn_creation_time TEXT, created_at TEXT")
CORR_INDEXES = [
    # as mft_usn_correlator.py writes them
    "CREATE INDEX idx_corr_path ON mft_usn_correlated(reconstructed_path)",
    "CREATE INDEX idx_corr_timestamps ON mft_usn_correlated(si_creation_time, si_modification_time, usn_timestamp)",
    "CREATE INDEX idx_corr_si_modified ON mft_usn_correlated"
    "(si_modification_time, volume_letter, mft_record_number) WHERE has_mft_record = 1",
]
FOLDERS = ["./Users/Alice/Documents", "./Users/Alice/Downloads", "./Users/Alice/Desktop",
           "./Windows/WinSxS/x", "./Program Files/App", "./Users/Alice/AppData/Local/Temp"]
NAMES = ["report.docx", "movie.mp4", "setup.exe", "SETUP.EXE", "tool.exe. ", "x.com", "s.SCR", "a.exe.txt",
         "\u00e9t\u00e9.exe", "notepad.exe", "b.pdf", "c"]
TS = ["2026-05-01 08:00:00", "2026-05-01 08:00:00", "2026-06-12 14:00:00", "2026-06-12 14:00:00",
      "2026-06-13 09:30:00", "", None, 5, "2026-04-01"]


def _correlated(d, rnd, n):
    p = os.path.join(str(d), "mft_usn_correlated_analysis.db")
    if os.path.exists(p):
        os.remove(p)
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE mft_usn_correlated (%s)" % CORR_COLS)
    rows = []
    for i in range(n):
        rec = rnd.randrange(40)                     # one file, many journal rows
        rows.append((rec, rnd.choice([1, 1, 2]), rnd.choice(["C", "D", None]), rnd.choice(NAMES),
                     "%s/%s" % (rnd.choice(FOLDERS), rnd.choice(NAMES)) if rnd.random() < 0.95 else None,
                     0, rnd.choice([0, 0, 1, None]), rnd.choice([1, 1, 0, None]),
                     rnd.choice(["FILE_CREATE", "DATA_EXTEND", ""]), rnd.choice(TS), rnd.choice(TS),
                     rnd.choice(TS), rnd.choice(TS), "2026-06-14 00:00:00"))
    rnd.shuffle(rows)
    conn.executemany("INSERT INTO mft_usn_correlated VALUES (%s)" % ",".join("?" * 14), rows)
    for sql in CORR_INDEXES:
        conn.execute(sql)
    conn.commit()
    conn.close()


def _checked_through_index(calls):
    """plan_order.through_index, its rows checked against the old query's, in order."""
    real = plan_order.through_index

    def spy(conn, old_sql, table, select, where, index, outer_where="", old_params=()):
        cur = real(conn, old_sql, table, select, where, index, outer_where, old_params)
        if cur is None:
            calls.append((index, None))
            return None
        got = [tuple(r) for r in cur]
        want = [tuple(r) for r in conn.execute(old_sql, old_params)]
        assert got == want, (index, len(got), len(want))
        calls.append((index, len(got)))
        return iter(got)
    return spy


def test_the_analysis_is_the_same_event_for_event(artifacts_dir, monkeypatch):
    """The whole slim pass on the shared fixture with AI steps and a correlated MFT built to tie
    and repeat: once as now, once with every D152-PERF2 change switched back."""
    rnd = random.Random(52)
    _add_ai_steps(artifacts_dir, rnd, 700)
    _correlated(artifacts_dir, rnd, 1500)

    calls = []
    monkeypatch.setattr(plan_order, "through_index", _checked_through_index(calls))
    heavy = []
    real_heavy = ai_mod._heavy
    monkeypatch.setattr(ai_mod, "_heavy", lambda ctx, ids, *a: heavy.append(len(ids)) or real_heavy(ctx, ids, *a))
    now = _all_events(BehaviorEngine(str(artifacts_dir)).run(progress_cb=lambda p, l: None))
    fast = {index: n for index, n in calls if n is not None}
    assert fast.get("idx_corr_timestamps", 0) > 50, calls      # the copies, read through the index
    assert fast.get("idx_corr_path", 0) > 50, calls            # the program files too

    with monkeypatch.context() as m:
        m.setattr(plan_order, "through_index", lambda *a, **k: None)
        m.setitem(EXTRACTORS, "ai_agent_turns", _old_ai_agent_turns)
        m.setattr(path_geometry, "family_of", path_geometry._family_of)
        m.setattr(models, "_ID_JSON", lambda o: json.dumps(o, default=str, sort_keys=True))
        from uba.engine import input_windows
        m.setattr(input_windows, "_dt", _old_dt)
        before = _all_events(BehaviorEngine(str(artifacts_dir)).run(progress_cb=lambda p, l: None))

    by_rule = {}
    for e in now:
        by_rule[e["rule_id"]] = by_rule.get(e["rule_id"], 0) + 1
    assert by_rule.get("ai_agent_turn", 0) > 40, by_rule
    assert by_rule.get("file_copy_inferred", 0) > 3, by_rule
    # the heavy columns were read for the turns that are told (a turn with no readable time is
    # told nothing), not for the 700 steps
    assert heavy and by_rule["ai_agent_turn"] <= heavy[0] < 700 // 4, (heavy, by_rule)
    assert now == before


# --------------------------------------------------------------------------- plan_order
def _table(rnd, n, with_index):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (a, b TEXT, c INTEGER, d TEXT COLLATE NOCASE, e)")
    vals = [None, 1, 1.0, 2, "1", "a", "A", "b", b"\x00", ""]
    conn.executemany("INSERT INTO t VALUES (?,?,?,?,?)",
                     [(rnd.choice(vals), rnd.choice(vals), rnd.choice(vals), rnd.choice(vals), rnd.random())
                      for _ in range(n)])
    if with_index:
        conn.execute("CREATE INDEX ix_bd ON t (b DESC, d, c) WHERE e < 0.9")
        conn.execute("CREATE INDEX ix_cover ON t (a, b, c, d, e)")
    return conn


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_order_said_is_the_order_the_plan_gave(seed):
    """Ties, NULLs, numbers next to text, a descending column, a NOCASE column: the ORDER BY
    plan_order writes gives the old query's rows in the old query's order."""
    rnd = random.Random(seed)
    conn = _table(rnd, 600, True)
    old = "SELECT rowid, a, b, c, d FROM t WHERE b > '' AND e < 0.9"
    plan = " ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + old))
    assert "ix_bd" in plan, plan
    order = plan_order.plan_order(conn, old, table="t", alias="t")
    assert order.startswith('t."b" COLLATE BINARY DESC, t."d" COLLATE NOCASE'), order
    cur = plan_order.through_index(conn, old, "t", ["rowid", "a", "b", "c", "d"], "a IS NOT NULL OR a IS NULL",
                                   "ix_cover", "t.b > '' AND t.e < 0.9")
    assert cur is not None
    assert [tuple(r) for r in cur] == [tuple(r) for r in conn.execute(old)]
    # a scan of the table: rowid order
    scan = "SELECT rowid, a FROM t WHERE e + 0 > 0.5"
    assert plan_order.plan_order(conn, scan) == "rowid"
    cur = plan_order.through_index(conn, scan, "t", ["rowid", "a"], "e + 0 > 0.5", "ix_cover")
    assert [tuple(r) for r in cur] == [tuple(r) for r in conn.execute(scan)]


def test_a_plan_whose_order_is_not_read_runs_the_old_query():
    conn = _table(random.Random(4), 50, True)
    for sql in ("SELECT a FROM t WHERE b = 'a' OR c = 2",           # two indexes, or a sort
                "SELECT a, count(*) FROM t GROUP BY a",
                "SELECT a FROM t ORDER BY e"):
        order = plan_order.plan_order(conn, sql)
        if order is not None:
            plan = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            assert len(plan) == 1 and "TEMP" not in plan[0], (sql, plan, order)
    assert plan_order.plan_order(conn, "SELECT nonsense FROM") is None
    assert plan_order.through_index(conn, "SELECT a FROM t", "t", ["a"], "1", "no_such_index") is None


# --------------------------------------------------------------------------- the step times
def test_a_step_time_reads_as_before():
    fast = ai_mod._FastEpoch()
    values = TIMES + ["2026-06-12 23:59:59", "2026-06-12 24:00:00", "2026-06-12 12:60:00",
                      "2026-06-12 12:00:60", "2026-13-01 00:00:00", "0000-01-01 00:00:00",
                      "%d-01-01 00:00:00" % (datetime.now().year + 3), "2026-06-12 12:00:0\u0661",
                      "\u0662026-06-12 12:00:00", " 2026-06-12 12:00:00", 1780000000, 1780000000.5,
                      True, b"2026-06-12 12:00:00"]
    for v in values * 2:
        assert fast(v) == ai_mod._ts_epoch(v), v
        assert type(fast(v)) is type(ai_mod._ts_epoch(v)), v


# --------------------------------------------------------------------------- the slim pass
def test_a_package_family_is_the_same_kept_or_not():
    values = ["C:\\Program Files\\WindowsApps\\Microsoft.WindowsTerminal_1.0.0.0_x64__8wekyb3d8bbwe\\wt.exe",
              "\\Device\\HarddiskVolume3\\Program Files\\WindowsApps\\A.B_1.0_x64__abc\\x.exe",
              "D:\\Program Files\\WindowsApps\\Microsoft.WindowsTerminal_1.0.0.0_x64__8wekyb3d8bbwe\\wt.exe",
              "Microsoft.Photos_8wekyb3d8bbwe",
              "Microsoft.Photos_8wekyb3d8bbwe!App", "notepad.exe", "", None, 5, "x!y.exe"]
    for v in values * 3:
        assert path_geometry.family_of(v) == path_geometry._family_of(v), v
    geo = path_geometry.Geometry("d:", {"harddiskvolume3": "c:"})
    for v in values:
        assert path_geometry.family_of(v, geo) == path_geometry._family_of(v, geo), v
    # a case whose system drive is D: is never answered from the kept C: answers
    v = values[2]
    assert path_geometry.family_of(v) == ""
    assert path_geometry.family_of(v, geo) == path_geometry._family_of(v, geo) != ""


def test_a_kept_absence_is_asked_again_when_the_path_changes(monkeypatch):
    import sys
    name = edition.FULL_MODULES[0].rsplit(".", 1)[1]
    asked = []

    class Blocker:
        def find_spec(self, full, path=None, target=None):
            if full == "uba.engine." + name:
                asked.append(full)
                raise ModuleNotFoundError("absent", name=full)
            return None

    monkeypatch.delitem(sys.modules, "uba.engine." + name, raising=False)
    monkeypatch.setattr(sys, "meta_path", [Blocker()] + list(sys.meta_path))
    monkeypatch.setattr(edition, "_ABSENT", {})
    for _ in range(3):
        assert edition.private_module(name) is None
    assert len(asked) == 1
    monkeypatch.setattr(sys, "path", list(sys.path) + ["C:/nowhere"])
    assert edition.private_module(name) is None
    assert len(asked) == 2
    monkeypatch.setattr(sys, "meta_path", [Blocker()] + list(sys.meta_path[1:]))
    assert edition.private_module(name) is None
    assert len(asked) == 3
    assert edition.private_module(name) is None
    assert len(asked) == 3


def test_a_folder_is_labelled_once_per_path_and_the_bursts_are_the_same(monkeypatch):
    rnd = random.Random(9)
    paths = ["Users/Alice/Documents/a.txt", "Windows/System32/x.dll", "$Recycle.Bin/S-1/x", None, "",
             "a.txt", "./", "Users/Alice/Downloads/b/c/d/e/f.zip"]
    rows = [aggregation.UsnRow(rowid=i, volume=rnd.choice(["C:", "D:", ""]), filename="f%d" % (i % 7),
                               usn=i, frn=i, parent_frn=0, ts="2026-06-12 14:00:00", reason="",
                               epoch=1780000000 + i * rnd.choice([1, 30, 4000]), path=rnd.choice(paths))
            for i in range(2000)]
    agg = aggregation.BurstAggregator(case_rules=None) if "case_rules" in \
        aggregation.BurstAggregator.__init__.__code__.co_varnames else aggregation.BurstAggregator()
    asked = []
    real = description.folder_label
    monkeypatch.setattr(description, "folder_label", lambda *a: asked.append(a) or real(*a))
    got = agg.aggregate(iter(rows), "create")
    assert len(asked) <= len({(r.path or r.filename, r.volume) for r in rows})
    monkeypatch.setattr(description, "folder_label", real)
    for burst in got:
        for row in burst.rows:
            assert burst.folder_bucket == real(row.path or row.filename, agg.case_rules, row.volume)
            assert burst.volume == row.volume


def test_an_event_id_is_the_one_json_dumps_gave():
    odd = {"b": 1, "a": [datetime(2026, 6, 12), {3, 1}], "c": {"z": None, "y": b"x"}}
    for v in (odd, [odd, "\u00e9", 1.5, None], "x", {"k": float("nan")}):
        assert models._ID_JSON(v) == json.dumps(v, default=str, sort_keys=True)


def test_an_input_window_time_reads_as_strptime_read_it():
    from uba.engine import input_windows

    def old(ts):
        try:
            return datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    values = TIMES + ["2026-06-12 23:59:59", "2026-06-12 24:00:00", "2026-06-12 12:60:00",
                      "2026-02-30 00:00:00", "0000-01-01 00:00:00", "2026-06-12 12:00:00.123456",
                      "2026-06-12T12:00:00", "2026-6-12 1:2:3", "2026-06-12 12:00:0\u0661",
                      " 2026-06-12 12:00:00", "", None, 1780000000, b"2026-06-12 12:00:00"]
    for v in values:
        assert input_windows._dt(v) == old(v), v


def test_a_sid_is_classified_as_before_kept_or_not():
    from uba.utils import sid_utils
    values = ["S-1-5-18", "s-1-5-18", "S-1-5-19", "S-1-5-20", "S-1-5-21-1-2-3-1001",
              "S-1-5-21-1-2-3-500", " S-1-5-21-1-2-3-1001 ", "S-1-5-80-1-2", "S-1-5-90-0-1",
              "S-1-5-96-0-1", "S-1-12-1-2-3-4-5", "S-1-5-32-544", "", "nonsense"]
    for v in values * 2:
        assert sid_utils.classify_sid(v) == sid_utils._classify_sid(v), v
    for v in (None, 5):
        assert sid_utils.classify_sid(v) == sid_utils._classify_sid(v), v


def _old_dt(ts):
    """input_windows._dt before D152-PERF2."""
    try:
        return datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def test_an_analysis_that_read_a_database_while_it_was_written_is_never_current(artifacts_dir, tmp_path):
    """Review F2 (c): the sources compared at the start and the end of a run; a database written
    between them (a parse) leaves the analysis kept but stale, and the next open analyses again."""
    store = str(tmp_path / "uba_events.db")
    engine = BehaviorEngine(str(artifacts_dir), store_path=store)
    sources = engine.current_stamp()["sources"]
    logical, val = sorted(sources.items())[0]
    target = os.path.join(str(artifacts_dir), val[0])
    real_run = engine.run

    def run_while_a_parse_writes(*a, **k):
        out = real_run(*a, **k)
        conn = sqlite3.connect(target)
        try:
            # a write that leaves the file's size as it was: the stamp's sources (sizes) cannot
            # see it, only the start-and-end comparison can
            size = os.path.getsize(target)
            for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                col = conn.execute('PRAGMA table_info("%s")' % table).fetchall()[0][1]
                if conn.execute('SELECT 1 FROM "%s" LIMIT 1' % table).fetchone():
                    conn.execute('UPDATE "%s" SET "%s" = "%s" WHERE rowid = (SELECT min(rowid) FROM "%s")'
                                 % (table, col, col, table))
                    break
            conn.commit()
        finally:
            conn.close()
        assert os.path.getsize(target) == size
        return out
    engine.run = run_while_a_parse_writes
    engine.run_or_load()
    assert engine.stamp is None and engine.stats.get("case_changed_during_run") is True, logical
    assert not engine.is_current()

    again = BehaviorEngine(str(artifacts_dir), store_path=store)
    ran = []
    real_again = again.run
    again.run = lambda *a, **k: ran.append(1) or real_again(*a, **k)
    again.run_or_load()
    assert ran == [1], "a stale analysis was loaded as current"
    assert again.stamp is not None and not again.stats.get("case_changed_during_run")
    third = BehaviorEngine(str(artifacts_dir), store_path=store)
    third.run = lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran again"))
    third.run_or_load()
    assert third.loaded_from_store


def test_a_retired_pool_connection_keeps_its_cursor_reading(tmp_path):
    """Review N2: when its database changed, the pool's immutable connection is taken out of the
    pool, never closed under a cursor still reading it; the run's end (close) closes it."""
    from uba.utils.db_access import DbPool
    d = tmp_path / "Target_Artifacts"
    d.mkdir()
    p = str(d / "prefetch_data.db")
    conn = sqlite3.connect(p)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x)")
    conn.executemany("INSERT INTO t (x) VALUES (?)", [("old",)] * 1000)
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    pool = DbPool(str(d))
    writer = None
    try:
        old = pool.get("prefetch")
        assert getattr(old, "uba_evidence", None) is not None, "not opened immutable"
        cur = old.execute("SELECT id FROM t ORDER BY id")
        first = cur.fetchmany(100)
        writer = sqlite3.connect(p)                     # a parse, its rows still in the -wal
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executemany("INSERT INTO t (x) VALUES (?)", [("new",)] * 500)
        writer.commit()
        new = pool.get("prefetch")
        assert new is not old
        assert new.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1500
        rest = cur.fetchall()                           # the old cursor reads on
        assert [r[0] for r in first + rest] == list(range(1, 1001))
    finally:
        pool.close()
        if writer is not None:
            writer.close()
    with pytest.raises(sqlite3.ProgrammingError):
        old.execute("SELECT 1")


def _checkpointed_db(tmp_path, rows):
    d = tmp_path / "Target_Artifacts"
    d.mkdir()
    p = str(d / "prefetch_data.db")
    conn = sqlite3.connect(p)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x)")
    conn.executemany("INSERT INTO t (x) VALUES (?)", [("old",)] * rows)
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return str(d), p


def _change(writer):
    writer.execute("INSERT INTO t (x) VALUES ('new')")
    writer.commit()
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")     # each change checkpointed


def test_a_pooled_connection_a_caller_holds_keeps_working_after_a_change(tmp_path):
    """Review L2 of D152-PERF2b: files._OwnerIndex keeps pool.get("mft") for the whole run, with
    no cursor between its lookups. A change retires it from the pool; it is never closed under
    its holder, so its next lookup still answers (it had stopped them for the rest of the run)."""
    from uba.utils.db_access import DbPool
    d, p = _checkpointed_db(tmp_path, 100)
    pool = DbPool(d)
    writer = sqlite3.connect(p)
    try:
        held = pool.get("prefetch")
        assert held.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 100
        _change(writer)
        fresh = pool.get("prefetch")
        assert fresh is not held
        assert fresh.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 101
        pool.get("prefetch")
        _change(writer)
        pool.get("prefetch")                                    # and after another change
        assert held.execute("SELECT COUNT(*) FROM t WHERE id <= 100").fetchone()[0] == 100
    finally:
        pool.close()
        writer.close()
    with pytest.raises(sqlite3.ProgrammingError):                # the run's end closes it
        held.execute("SELECT 1")


def test_the_retired_list_holds_only_connections_still_held(tmp_path):
    """Review L2 (D152-PERF2c): the retired list does not grow with every change, without the cycle
    collector - each get() that retires a connection closes the retired ones nothing holds but
    their own cycle. One whose cursor is held stays, and works; once let go, it closes too."""
    import gc
    import weakref
    from uba.utils.db_access import DbPool
    d, p = _checkpointed_db(tmp_path, 100)
    pool = DbPool(d)
    writer = sqlite3.connect(p)
    was = gc.isenabled()
    gc.disable()                                    # the bound may not wait for the collector
    try:
        old = pool.get("prefetch")
        cur = old.execute("SELECT id FROM t ORDER BY id")
        assert len(cur.fetchmany(10)) == 10
        read = weakref.ref(old)
        del old
        dropped = []
        for n in range(200):
            dropped.append(weakref.ref(pool.get("prefetch")))
            _change(writer)
            assert pool.get("prefetch").execute("SELECT COUNT(*) FROM t").fetchone()[0] == 101 + n
            assert len(pool._retired) == 1, n                    # only the one still read
        assert pool._retired[0][2]() is read()
        assert read().execute("SELECT 1").fetchone()[0] == 1
        closed = 0
        for ref in dropped[1:]:                                  # retired, held by nobody: closed
            conn = ref()
            if conn is None:
                closed += 1
                continue
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
            closed += 1
            del conn
        assert closed == 199
        del cur
        _change(writer)
        pool.get("prefetch")
        assert pool._retired == []
        if read() is not None:                       # closing it broke its cycle: freed, or closed
            with pytest.raises(sqlite3.ProgrammingError):
                read().execute("SELECT 1")
    finally:
        if was:
            gc.enable()
        pool.close()
        writer.close()


def test_another_threads_cleanup_leaves_this_threads_retired_connections_to_it(tmp_path):
    """D152-PERF2c: cleanup_thread_connections(t) called from another thread cannot close t's
    retired connections; they stay listed, and t's own cleanup closes them."""
    import threading
    from uba.utils.db_access import DbPool
    d, p = _checkpointed_db(tmp_path, 100)
    pool = DbPool(d)
    writer = sqlite3.connect(p)
    me = threading.get_ident()
    try:
        old = pool.get("prefetch")
        cur = old.execute("SELECT id FROM t")                    # held: stays retired
        _change(writer)
        pool.get("prefetch")
        assert len(pool._retired) == 1
        other = threading.Thread(target=pool.cleanup_thread_connections, args=(me,))
        other.start()
        other.join()
        assert [r[0] for r in pool._retired] == [me]
        assert old.execute("SELECT 1").fetchone()[0] == 1
        pool.cleanup_thread_connections()
        assert pool._retired == []
        with pytest.raises(sqlite3.ProgrammingError):
            old.execute("SELECT 1")
        del cur
    finally:
        pool.close()
        writer.close()
