"""Round RAM48-R2 (level 1): the always-on process
snapshot, in the engine.

Design: sections 1.4, 2.1 (tables 2.1.1, collector 2.1.2),
2.6 (privacy), the R2 row of section 5; decision D1 (collectors live in the
engine; the agent owns triggers and throttle) and D3 (command lines
`redacted` by default). The contract is RAM48-R2-TEST-CONTRACT.md beside
this file:

  Artifacts_Collectors/Process_Claw.py
      DB_NAME = "processes.db"; TABLES; COLUMNS; IDENTITY
      snapshot(db_path, command_lines=None, trigger="scheduled",
               trigger_ref=None, throttle_level=None) -> dict
          one snapshot into db_path: Tally.as_result() keys, success,
          snapshot_id; rows written through utils.dedupe_insert
      parse_process_data(case_artifacts_dir, command_lines=None, ...) -> dict
          the live entry: <dir>/processes.db, the folder made if missing
      command_lines: "full" | "redacted" | "off"; None reads the global
          setting `processes_command_lines` (default "redacted"; an unknown
          value is "redacted", never "full")
  utils/redaction.py
      redact_command_line(text) -> str   (test_ram48_r2_redaction.py)

LIGHT BY CONSTRUCTION. Every snapshot runs in a child interpreter capped at
F.MEMORY_LIMIT (384 MB) by a job object, its tree killed after
F.CHILD_TIMEOUT; a collector that grows without bound fails here instead of
taking the machine's memory. This process keeps every `processes` row (a few
hundred) but only the planted processes' module and connection rows; the
rest is asked of SQLite with a LIMIT. Thirteen snapshots in all (nine, plus
four with injected faults).

The planted processes, the oracles and the hook are ram48_r2_fixture.py.
Nothing here needs admin; run elevated, the protected-process pins also run.

Run from Crow-Eye/ with the source venv (pytest and psutil):
    python -m pytest -p no:cacheprovider Artifacts_Collectors/tests/test_ram48_r2_snapshot.py
"""
import datetime
import json
import os
import re
import sqlite3
import sys
import uuid

import pytest

from Artifacts_Collectors.tests import ram48_r2_fixture as F

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the live process snapshot is Windows")

TRIGGER_REF = "job-ram48r2-" + uuid.uuid4().hex[:8]
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


# ---------------------------------------------------------------- harness
def _claw():
    from Artifacts_Collectors import Process_Claw
    return Process_Claw


def _redact(text):
    from utils.redaction import redact_command_line
    return redact_command_line(text)


def appdata(root, value=None):
    """An %APPDATA% whose Crow-Eye global settings (read by
    config.case_history_manager.read_global_setting) hold
    `processes_command_lines` = value, or nothing at all."""
    d = os.path.join(root, "appdata-" + uuid.uuid4().hex[:8])
    os.makedirs(os.path.join(d, "CrowEye", "config"))
    if value is not None:
        with open(os.path.join(d, "CrowEye", "config", "global_config.json"), "w", encoding="utf-8") as f:
            json.dump({F.COMMAND_LINE_SETTING: value}, f)
    return d


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)


class Runs:
    """Each snapshot is taken once, in a capped child, when a test first
    asks for it. A child that failed fails every test that needs it, with
    the child's own traceback.

    S1 full, into A (fresh)          the planted rows; the schema
    S2 full, into A again            re-parse: nothing new
    S3 full, into B (fresh)          the server's view of "unchanged"; CPU
    S4 full, into C (fresh)          after the victim is killed: tombstone
    S5 parse_process_data(new dir)   the default: redacted; the entry point
    S6 setting full, argument off    off; the argument wins
    S7 setting full, no argument     the setting is read
    S8 setting "bogus"               redacted, never full
    S9 full, the listener's pid "reused" in the list (M2)
    S10 full, the listener's image names refused, the parent's module walk
        cut part-way (L4)
    S11 full, every UDP table read fails (M3)
    S12 full, the secure processes' tokens refused (L-a), the listener's
        command line answered not_found (L-b), the order of the list, the
        connection reads and the walk noted (L-c)
    """

    def __init__(self, planted, root):
        self.p, self.root, self.cache = planted, root, {}

    def db(self, name):
        return os.path.join(self.root, name + ".db")

    def _take(self, target, setting=None, call="snapshot", faults=None, **kw):
        out = F.run_snapshot(self.root, call, target, kw, appdata(self.root, setting), faults=faults)
        if out.get("skip"):
            pytest.skip("the snapshot child cannot run capped here: %s" % out["skip"])
        return out

    def get(self, name):
        if name not in self.cache:
            try:
                got = self._get(name)
                # The row counts of this run's database as the run left it:
                # a later run into the same database (S2 into A) must not
                # move what an earlier run's tests compare against.
                if got.get("rows") is not None and os.path.isfile(got["db"]):
                    got["counts"] = {t: _live_count(got["db"], t) for t in F.TABLES}
                self.cache[name] = got
            except AssertionError as e:
                self.cache[name] = e
        got = self.cache[name]
        if isinstance(got, AssertionError):
            raise got
        if got["child"].get("error"):
            raise AssertionError("%s failed in its child:\n%s" % (name, got["child"]["error"]))
        return got

    def _get(self, name):
        pids = set(self.p.pids().values())
        if name == "S1":
            before = F.stable_pids()
            t0 = _utcnow()
            child = self._take(self.db("A"), command_lines="full", trigger="on_demand",
                               trigger_ref=TRIGGER_REF, throttle_level=2)
            t1 = _utcnow()
            after = F.stable_pids()
            return {"child": child, "db": self.db("A"), "rows": dump(self.db("A"), pids), "t0": t0, "t1": t1,
                    "stable": {pid for pid, ct in before.items() if after.get(pid) == ct}}
        if name == "S2":
            self.get("S1")
            return {"child": self._take(self.db("A"), command_lines="full"), "db": self.db("A")}
        if name == "S3":
            self.get("S2")
            child = self._take(self.db("B"), command_lines="full")
            return {"child": child, "db": self.db("B"), "rows": dump(self.db("B"), pids)}
        if name == "S4":
            self.get("S3")
            self.p.kill_victim()
            child = self._take(self.db("C"), command_lines="full")
            return {"child": child, "db": self.db("C"), "rows": dump(self.db("C"), pids)}
        if name == "S5":
            folder = os.path.join(self.root, "case-" + uuid.uuid4().hex[:6], "Target_Artifacts")
            existed = os.path.exists(folder)
            child = self._take(folder, call="parse_process_data")
            db = os.path.join(folder, "processes.db")
            return {"child": child, "db": db, "existed": existed, "folder": folder,
                    "rows": dump(db, pids) if os.path.isfile(db) else None}
        if name == "S6":
            child = self._take(self.db("E"), setting="full", command_lines="off")
            return {"child": child, "db": self.db("E"), "rows": dump(self.db("E"), pids)}
        if name == "S7":
            child = self._take(self.db("F"), setting="full")
            return {"child": child, "db": self.db("F"), "rows": dump(self.db("F"), pids)}
        if name == "S8":
            child = self._take(self.db("G"), setting="bogus")
            return {"child": child, "db": self.db("G"), "rows": dump(self.db("G"), pids)}
        if name == "S9":
            child = self._take(self.db("R"), command_lines="full", faults={"reuse_pid": self.p.listener_pid})
            return {"child": child, "db": self.db("R"), "rows": dump(self.db("R"), pids)}
        if name == "S10":
            child = self._take(self.db("M"), command_lines="full",
                               faults={"unnamed_pid": self.p.listener_pid, "partial_pid": self.p.parent_pid})
            return {"child": child, "db": self.db("M"), "rows": dump(self.db("M"), pids)}
        if name == "S11":
            child = self._take(self.db("U"), command_lines="full", faults={"udp": True})
            return {"child": child, "db": self.db("U"), "rows": dump(self.db("U"), pids)}
        if name == "S12":
            secure = F.secure_pids()
            child = self._take(self.db("Q"), command_lines="full",
                               faults={"order": True, "token_denied_pids": secure,
                                       "command_line_not_found_pid": self.p.listener_pid})
            return {"child": child, "db": self.db("Q"), "rows": dump(self.db("Q"), pids), "secure": secure}
        raise KeyError(name)


def dump(db, pids):
    """Every snapshot and process row; module and connection rows only for
    the planted pids (the rest stays in SQLite)."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    marks = ",".join("?" for _ in pids)
    try:
        out = {}
        for t in F.TABLES:
            sql = "SELECT * FROM %s" % t
            args = ()
            if t in ("process_modules", "process_connections"):
                sql += " WHERE pid IN (%s)" % marks
                args = tuple(pids)
            try:
                out[t] = [dict(r) for r in conn.execute(sql, args)]
            except sqlite3.Error:
                out[t] = None
        return out
    finally:
        conn.close()


def sql(db, query, args=()):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def _live_count(db, t):
    try:
        return sql(db, "SELECT count(*) FROM %s" % t)[0][0]
    except sqlite3.Error:
        return None


def count(run, t):
    """Rows of `t` in the run's database as that run left it (any test
    order: S2 appends to S1's database A)."""
    if "counts" in run:
        return run["counts"][t]
    return _live_count(run["db"], t)


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    d = str(tmp_path_factory.mktemp("ram48r2_plant"))
    try:
        p = F.Planted(d)
    except F.Missing as e:
        pytest.skip(str(e))
    yield p
    p.stop()


@pytest.fixture(scope="module")
def runs(planted, tmp_path_factory):
    return Runs(planted, str(tmp_path_factory.mktemp("ram48r2_runs")))


_HOOKED = {}


@pytest.fixture(scope="module")
def hooked(planted, tmp_path_factory):
    if "r" not in _HOOKED:
        d = str(tmp_path_factory.mktemp("ram48r2_hook"))
        _HOOKED["r"] = F.run_snapshot(d, "snapshot", os.path.join(d, "hooked.db"), {"command_lines": "redacted"},
                                      appdata(d), hook=True, listener_pid=planted.listener_pid)
    r = _HOOKED["r"]
    if r.get("skip"):
        pytest.skip("the hook cannot be installed here: %s" % r["skip"])
    return r


def table(run, name):
    rows = run["rows"][name]
    assert rows is not None, "%s: no table %s" % (run["db"], name)
    return rows


def process_row(run, pid):
    hits = [r for r in table(run, "processes") if r["pid"] == pid]
    assert len(hits) == 1, "pid %d: %d rows in processes" % (pid, len(hits))
    return hits[0]


def _norm(p):
    return os.path.normcase(os.path.abspath(str(p or "")))


def _close(a, b, seconds=1):
    assert a, "no time where one was expected (%r)" % (a,)
    return abs((F.parse_text(a) - F.parse_text(b)).total_seconds()) <= seconds


def _items(not_read):
    return [x for x in str(not_read or "").split(";") if x]


def _state_ok(state, mode):
    """The mode applied, a refusal, or `none` (the process has no command
    line at all: review ruling L2)."""
    return state in (mode, "none") or str(state or "").startswith("not_read:")


# ================================================================ 0. controls
def test_0_the_planted_processes_are_what_the_test_says(planted):
    """Harness control: Windows holds the command lines, parents, port and
    module the tests below look for."""
    import psutil
    lst = psutil.Process(planted.listener_pid)
    assert lst.cmdline() == planted.listener_args
    assert lst.ppid() == planted.parent_pid
    assert psutil.Process(planted.victim_pid).ppid() == planted.parent_pid
    assert psutil.Process(planted.parent_pid).ppid() == os.getpid()
    ports = [c.laddr.port for c in lst.net_connections(kind="tcp4") if c.status == psutil.CONN_LISTEN]
    assert planted.port in ports
    assert _norm(planted.dll) in [_norm(m.path) for m in lst.memory_maps()]


def test_0_the_hook_sees_a_vm_read_open(hooked, planted):
    """Harness control: with the hook in place, opening the listener with
    PROCESS_VM_READ (ctypes, _winapi, psutil) and its token is recorded, with
    the mask asked for. Without this, an empty log would prove nothing."""
    ctl = hooked["opens_control"]
    assert any(n == "NtOpenProcess" and m & F.PROCESS_VM_READ and t == planted.listener_pid
               for n, m, t in ctl), ctl
    assert any(n == "NtOpenProcess" and m == F.PROCESS_QUERY_LIMITED_INFORMATION and t == planted.listener_pid
               for n, m, t in ctl), ctl
    assert any(n in F.TOKEN_OPENS and m == F.TOKEN_QUERY for n, m, t in ctl), ctl
    assert sum(1 for n, m, t in ctl if n == "NtOpenProcess" and m & F.PROCESS_VM_READ) >= 2, ctl


def test_0_the_server_rule_reference_says_what_the_rule_says():
    """Control for F.server_rule: identical -> touched, changed -> new,
    absent from a complete run -> tombstone."""
    a = [{"pid": 1, "t": "x", "v": 1, "parsed_at": "p1"}, {"pid": 2, "t": "x", "v": 1, "parsed_at": "p1"},
         {"pid": 3, "t": "x", "v": 1, "parsed_at": "p1"}]
    b = [{"pid": 1, "t": "x", "v": 1, "parsed_at": "p2"}, {"pid": 2, "t": "x", "v": 2, "parsed_at": "p2"},
         {"pid": 4, "t": "x", "v": 1, "parsed_at": "p2"}]
    new, touched, tomb = F.server_rule(a, b, ("pid", "t"))
    assert sorted(new) == [(2, "x"), (4, "x")]
    assert touched == [(1, "x")]
    assert tomb == [(3, "x")]


# ================================================================ 1. the module and its tables
def test_1_the_module_declares_the_design_tables():
    m = _claw()
    assert m.DB_NAME == "processes.db"
    assert set(m.TABLES) == set(F.TABLES)
    for t in F.TABLES:
        assert set(c for c in m.COLUMNS[t] if c != "id") == set(F.COLUMNS[t]), t
        assert tuple(m.IDENTITY[t]) == F.IDENTITY[t], t


def test_1_the_database_holds_the_four_tables_with_those_columns(runs):
    run = runs.get("S1")
    for t in F.TABLES:
        info = sql(run["db"], "PRAGMA table_info(%s)" % t)
        cols = [r[1] for r in info]
        assert cols, "%s is missing" % t
        assert set(c for c in cols if c != "id") == set(F.COLUMNS[t]), (t, cols)
        assert cols[-1] == "parsed_at", (t, cols)
        types = {r[1]: (r[2] or "").upper() for r in info}
        for c in F.INTEGER_COLUMNS[t]:
            assert types[c] == "INTEGER", (t, c, types[c])


def test_1_each_table_has_its_identity_index(runs):
    from utils.dedupe_insert import identity_index_name
    run = runs.get("S1")
    for t in F.TABLES:
        name = identity_index_name(t)
        cols = [r[2] for r in sql(run["db"], "PRAGMA index_info(%s)" % name)]
        assert tuple(cols) == F.IDENTITY[t], (t, name, cols)


def test_1_numbers_are_stored_as_numbers(runs):
    run = runs.get("S1")
    for t, cols in F.INTEGER_COLUMNS.items():
        for c in cols:
            bad = sql(run["db"], "SELECT %s, typeof(%s) FROM %s WHERE typeof(%s) NOT IN ('integer', 'null') "
                                 "LIMIT 5" % (c, c, t, c))
            assert not bad, (t, c, bad)


def test_1_times_are_naive_utc_text(runs):
    run = runs.get("S1")
    shape = "____-__-__ __:__:__"
    for t, cols in F.TIME_COLUMNS.items():
        for c in cols:
            bad = sql(run["db"], "SELECT %s FROM %s WHERE %s IS NOT NULL AND %s <> '' AND "
                                 "(length(%s) <> 19 OR %s NOT LIKE ? OR %s GLOB '*[^0-9 :-]*') LIMIT 5"
                      % (c, t, c, c, c, c, c), (shape,))
            assert not bad, (t, c, bad)
        empty = sql(run["db"], "SELECT count(*) FROM %s WHERE parsed_at IS NULL OR parsed_at = ''" % t)[0][0]
        assert empty == 0, (t, "rows without parsed_at", empty)


def test_1_the_result_reports_what_it_wrote(runs):
    run = runs.get("S1")
    res = run["child"]["result"]
    assert res.get("success") is True, res
    for k in ("records", "inserted", "duplicates"):
        assert isinstance(res.get(k), int), (k, res)
    snaps = table(run, "process_snapshots")
    assert len(snaps) == 1
    assert res.get("snapshot_id") == snaps[0]["snapshot_id"]
    assert UUID_RE.match(snaps[0]["snapshot_id"])


# ================================================================ 2. the planted processes
def test_2_the_listener_row_says_what_windows_holds(runs, planted):
    run = runs.get("S1")
    r = process_row(run, planted.listener_pid)
    assert r["ppid"] == planted.parent_pid
    assert _close(r["process_create_time"], F.create_time(planted.listener_pid)), r["process_create_time"]
    assert _close(r["parent_create_time"], F.create_time(planted.parent_pid)), r["parent_create_time"]
    import psutil
    exe = psutil.Process(planted.listener_pid).exe()
    assert _norm(r["image_path"]) == _norm(exe)
    assert r["image_name"].lower() == os.path.basename(exe).lower()
    assert r["command_line"] == planted.listener_cmdline
    assert r["command_line_state"] == "full"
    user, sid = F.current_user()
    assert r["user_sid"] == sid
    assert str(r["user_name"]).lower() == user.lower()
    assert r["session_id"] == F.session_of(planted.listener_pid)
    assert r["integrity_level"] == F.current_integrity()
    assert r["elevated"] == int(F.is_admin())
    if sys.maxsize > 2 ** 32 and os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() == "AMD64":
        assert r["architecture"] == "x64"
    assert r["protection"] == "none"
    assert r["not_read"] in (None, ""), r["not_read"]
    assert r["thread_count"] >= 1 and r["handle_count"] >= 1 and r["working_set_bytes"] > 0


def test_2_the_parent_and_the_victim(runs, planted):
    run = runs.get("S1")
    parent = process_row(run, planted.parent_pid)
    victim = process_row(run, planted.victim_pid)
    assert parent["ppid"] == os.getpid()
    assert parent["command_line"] == planted.parent_cmdline
    assert victim["ppid"] == planted.parent_pid
    assert victim["command_line"] == planted.victim_cmdline
    assert victim["parent_create_time"] == parent["process_create_time"]


def test_2_the_planted_module_is_listed(runs, planted):
    run = runs.get("S1")
    me = process_row(run, planted.listener_pid)
    mods = [m for m in table(run, "process_modules")
            if m["pid"] == planted.listener_pid and m["process_create_time"] == me["process_create_time"]]
    hits = [m for m in mods if _norm(m["module_path"]) == _norm(planted.dll)]
    assert len(hits) == 1, [m["module_path"] for m in mods]
    m = hits[0]
    assert m["mapped_as"] == "image"
    assert m["size_bytes"] > 0
    assert re.match(r"^0x[0-9a-f]+$", m["base_address"]), m["base_address"]
    assert _norm(me["image_path"]) in [_norm(x["module_path"]) for x in mods]


def test_2_paths_are_dos_paths(runs):
    run = runs.get("S1")
    bad = sql(run["db"], "SELECT pid, mapped_as, module_path FROM process_modules WHERE mapped_as NOT IN "
                         "('image', 'image_no_file', 'image_unnamed') OR mapped_as IS NULL OR module_path LIKE '\\Device\\%' "
                         "OR module_path LIKE '\\??\\%' LIMIT 5")
    assert not bad, bad
    bad = sql(run["db"], "SELECT pid, image_path FROM processes WHERE image_path LIKE '\\Device\\%' "
                         "OR image_path LIKE '\\??\\%' LIMIT 5")
    assert not bad, bad


def test_2_the_listening_port(runs, planted):
    run = runs.get("S1")
    me = process_row(run, planted.listener_pid)
    hits = [c for c in table(run, "process_connections")
            if c["pid"] == planted.listener_pid and c["local_port"] == planted.port]
    assert len(hits) == 1, hits
    c = hits[0]
    assert c["process_create_time"] == me["process_create_time"]
    assert c["protocol"] == "tcp4"
    assert c["local_address"] == "127.0.0.1"
    assert str(c["state"]).lower().startswith("listen"), c["state"]


def test_2_a_service_host_names_its_services(runs):
    pid = F.service_pid("Schedule")
    if not pid:
        pytest.skip("the Task Scheduler service is not running here")
    run = runs.get("S1")
    r = process_row(run, pid)
    names = [s.strip().lower() for s in str(r["services"] or "").split(",")]
    assert "schedule" in names, r["services"]


def test_2_the_snapshot_row(runs):
    import psutil
    run = runs.get("S1")
    s = table(run, "process_snapshots")[0]
    assert s["trigger"] == "on_demand"
    assert s["trigger_ref"] == TRIGGER_REF
    assert s["throttle_level"] == 2
    t0, t1 = run["t0"] - datetime.timedelta(seconds=2), run["t1"] + datetime.timedelta(seconds=2)
    assert t0 <= F.parse_text(s["taken_at"]) <= F.parse_text(s["finished_at"]) <= t1, (s["taken_at"],
                                                                                       s["finished_at"])
    # Exact: pid 4's CreateTime (test_8_l8). psutil's boot time is the clock minus
    # the tick count, seconds away from it: a sanity bound only.
    assert _close(s["boot_time"], F.utc_text(psutil.boot_time()), 60), s["boot_time"]
    assert str(sys.getwindowsversion().build) in str(s["os_build"]), s["os_build"]
    assert s["process_count"] == count(run, "processes")
    assert s["module_count"] == count(run, "process_modules")
    assert s["connection_count"] == count(run, "process_connections")
    assert s["not_read_count"] == sum(1 for r in table(run, "processes") if r["not_read"])
    assert isinstance(s["duration_ms"], int) and s["duration_ms"] >= 0
    assert s["collector_version"]


def test_2_every_running_process_is_listed(runs):
    """SystemProcessInformation lists every process without opening any, so
    no process that was running before and after the snapshot is missing:
    other users', SYSTEM's and protected ones included."""
    run = runs.get("S1")
    listed = {r["pid"] for r in table(run, "processes")}
    missing = sorted(run["stable"] - listed)
    assert not missing, missing[:20]


def test_2_command_line_states_follow_the_mode(runs):
    run = runs.get("S1")
    bad = [(r["pid"], r["command_line_state"]) for r in table(run, "processes")
           if not _state_ok(r["command_line_state"], "full")]
    assert not bad, bad[:10]


def test_2_not_read_names_a_field_and_a_reason(runs):
    run = runs.get("S1")
    for r in table(run, "processes"):
        for item in _items(r["not_read"]):
            assert re.match(r"^[a-z_]+:[a-z_]+", item), (r["pid"], r["not_read"])


# ================================================================ 3. no VM_READ, ever
def test_3_no_handle_asks_for_vm_read(hooked, planted):
    """Every process handle the snapshot opens asks only for QUERY_LIMITED,
    QUERY_INFORMATION or SYNCHRONIZE, and every token handle for TOKEN_QUERY.
    Seen by the hook on ntdll's syscall stubs, whatever route opened it."""
    assert hooked["error"] is None, hooked["error"]
    opens = hooked["opens_snapshot"]
    procs = [o for o in opens if o[0] in F.PROCESS_OPENS]
    assert any(o[0] == "NtOpenProcess" and o[2] == planted.listener_pid for o in procs), \
        "the hook saw no open of the planted listener: %d opens" % len(procs)
    bad = [(n, hex(m), t) for n, m, t in procs if m & ~F.ALLOWED_PROCESS_ACCESS]
    assert not bad, "process opens beyond QUERY_LIMITED/QUERY_INFORMATION/SYNCHRONIZE: %s" % bad[:20]
    assert not [o for o in procs if o[1] & F.PROCESS_VM_READ]
    tokens = [(n, hex(m), t) for n, m, t in opens if n in F.TOKEN_OPENS and m & ~F.ALLOWED_TOKEN_ACCESS]
    assert not tokens, "token opens beyond TOKEN_QUERY: %s" % tokens[:20]


def test_3_the_collector_uses_no_psutil_and_no_gui(hooked):
    """Design 2.1.2: ctypes Win32, no psutil, so the access rights are the
    collector's own; and it runs headless in the agent's parse child."""
    assert hooked["error"] is None, hooked["error"]
    assert hooked["psutil_loaded"] is False
    assert hooked["pyqt_loaded"] == []


# ================================================================ 4. protected processes
def _protected_rows(run):
    rows = table(run, "processes")
    out = [r for r in rows if r["pid"] == F.SYSTEM_PID]
    out += [r for r in rows if str(r["image_name"] or "").lower() in F.KNOWN_PROTECTED]
    return out


def _expected_protection(r):
    if r["pid"] == F.SYSTEM_PID:
        return F.SYSTEM_PROTECTION
    return F.KNOWN_PROTECTED[str(r["image_name"]).lower()]


def test_4_protected_processes_are_listed(runs):
    run = runs.get("S1")
    rows = _protected_rows(run)
    names = {str(r["image_name"] or "").lower() for r in rows}
    assert any(r["pid"] == F.SYSTEM_PID for r in rows), "System (pid 4) is not listed"
    for n in ("smss.exe", "csrss.exe", "wininit.exe", "services.exe"):
        assert n in names, "%s is not listed" % n


def test_4_protected_rows_say_not_read_protected(runs):
    """A protected process refuses QUERY_INFORMATION, so its modules are not
    read: the row says `modules:protected`, nothing is bypassed and no module
    row appears. Elevated, QUERY_LIMITED is granted on every one of them, so
    the protection level must be read; not elevated, only the rows whose
    protection the collector could read are judged."""
    run = runs.get("S1")
    judged = []
    for r in _protected_rows(run):
        prot = str(r["protection"] or "")
        if not re.match(r"^(PPL|PP)\b", prot):
            assert not F.is_admin(), "pid %d %s: protection not read elevated (%r, %r)" % (
                r["pid"], r["image_name"], prot, r["not_read"])
            continue
        judged.append(r)
        assert prot.split()[0] == _expected_protection(r), (r["pid"], r["image_name"], prot)
        assert "modules:protected" in _items(r["not_read"]), (r["pid"], r["image_name"], r["not_read"])
        n = sql(run["db"], "SELECT count(*) FROM process_modules WHERE pid = ?", (r["pid"],))[0][0]
        assert n == 0, (r["pid"], r["image_name"], n)
    if not judged:
        pytest.skip("not elevated, and no protected process's level was readable here")


def test_4_a_protected_refusal_is_never_called_access_denied(runs):
    run = runs.get("S1")
    for r in table(run, "processes"):
        if re.match(r"^(PPL|PP)\b", str(r["protection"] or "")):
            for item in _items(r["not_read"]):
                if item.startswith("modules:"):
                    assert item == "modules:protected", (r["pid"], r["image_name"], r["not_read"])


# ================================================================ 5. dedup and tombstones
def test_5_a_second_snapshot_into_the_same_database_adds_no_rows_for_unchanged_processes(runs, planted):
    """The desktop keeps its case database: a re-parse adds only new rows
    (utils.dedupe_insert on the identity)."""
    s2 = runs.get("S2")
    db = s2["db"]
    for t in ("processes", "process_modules", "process_connections"):
        key = ", ".join(F.IDENTITY[t])
        dup = sql(db, "SELECT %s, count(*) FROM %s GROUP BY %s HAVING count(*) > 1 LIMIT 5" % (key, t, key))
        assert not dup, (t, dup)
    for pid in planted.pids().values():
        n = sql(db, "SELECT count(*) FROM processes WHERE pid = ?", (pid,))[0][0]
        assert n == 1, (pid, n)
    assert sql(db, "SELECT count(*) FROM process_snapshots")[0][0] == 2
    res2 = s2["child"]["result"]
    assert res2.get("success") is True, res2
    assert res2.get("duplicates", 0) >= 3, res2


def _planted_rows(run, t, pids):
    return [r for r in table(run, t) if r["pid"] in pids]


def test_5_unchanged_processes_arrive_unchanged(runs, planted):
    """The agent sends a fresh database every run; the server compares each
    row with the latest of its identity (F.server_rule). The planted
    processes, idle between S1 and S3, must arrive identical: no new row,
    nothing tombstoned. The volatile counters are left out (contract,
    question 1)."""
    s1, s3 = runs.get("S1"), runs.get("S3")
    pids = set(planted.pids().values())
    ign = ("parsed_at",) + F.VOLATILE["processes"]
    new, touched, tomb = F.server_rule(_planted_rows(s1, "processes", pids), _planted_rows(s3, "processes", pids),
                                       F.IDENTITY["processes"], ignore=ign)
    assert not new and not tomb, {"new": new, "tombstoned": tomb}
    assert len(touched) == 3
    for t in ("process_modules", "process_connections"):
        a, b = _planted_rows(s1, t, pids), _planted_rows(s3, t, pids)
        assert a, "%s: no rows for the planted processes" % t
        new, touched, tomb = F.server_rule(a, b, F.IDENTITY[t])
        changed = [k for k in new if k in {tuple(r[c] for c in F.IDENTITY[t]) for r in a}]
        assert not tomb and not changed, (t, {"tombstoned": tomb[:5], "changed": changed[:5]})


def test_5_a_killed_process_gets_a_tombstone(runs, planted):
    import psutil
    s3, s4 = runs.get("S3"), runs.get("S4")
    victim = process_row(s3, planted.victim_pid)
    vkey = (victim["pid"], victim["process_create_time"])
    assert not psutil.pid_exists(planted.victim_pid) or \
        F.create_time(planted.victim_pid) != victim["process_create_time"], "the victim is still running"
    assert s4["child"]["result"].get("success") is True, s4["child"]["result"]
    snap = table(s4, "process_snapshots")[0]
    assert snap["process_count"] == count(s4, "processes"), "the run is not complete"
    pids = set(planted.pids().values())
    ign = ("parsed_at",) + F.VOLATILE["processes"]
    new, touched, tomb = F.server_rule(_planted_rows(s3, "processes", pids), _planted_rows(s4, "processes", pids),
                                       F.IDENTITY["processes"], ignore=ign)
    assert tomb == [vkey], tomb
    assert not new, new
    assert sorted(touched) == sorted((r["pid"], r["process_create_time"]) for r in
                                     _planted_rows(s3, "processes", {planted.parent_pid, planted.listener_pid}))


# ================================================================ 6. command lines and the setting
def _listener(run, planted):
    return process_row(run, planted.listener_pid)


def _no_secret_in(db, planted):
    data = F.database_bytes(db)
    for s in planted.secret_values():
        assert s.encode("utf-8") not in data, "secret %s... is in %s" % (s[:6], db)
        assert s.encode("utf-16-le") not in data, "secret %s... (UTF-16) is in %s" % (s[:6], db)


def test_6_the_live_entry_point_makes_its_folder_and_database(runs):
    run = runs.get("S5")
    assert run["existed"] is False
    assert run["child"]["result"].get("success") is True, run["child"]["result"]
    assert os.path.isfile(run["db"]), run["db"]


def test_6_the_default_is_redacted_by_the_shared_function(runs, planted):
    run = runs.get("S5")
    r = _listener(run, planted)
    assert r["command_line_state"] == "redacted"
    assert r["command_line"] == _redact(planted.listener_cmdline)
    text = r["command_line"]
    assert planted.marker in text
    for s in planted.secret_values():
        assert s not in text, s
    assert planted.b64_sha256 in text.lower()
    assert re.search(r"(?<!\d)%d(?!\d)" % len(planted.b64), text)
    assert "example.invalid" in text and "Server=db.example.invalid" in text


def test_6_no_secret_reaches_the_database(runs, planted):
    _no_secret_in(runs.get("S5")["db"], planted)


def test_6_every_row_in_redacted_mode_says_so(runs):
    run = runs.get("S5")
    bad = [(r["pid"], r["command_line_state"]) for r in table(run, "processes")
           if not _state_ok(r["command_line_state"], "redacted")]
    assert not bad, bad[:10]
    snap = table(run, "process_snapshots")[0]
    assert snap["trigger"] == "scheduled"


def test_6_off_keeps_no_command_line_and_the_argument_beats_the_setting(runs, planted):
    run = runs.get("S6")
    for r in table(run, "processes"):
        assert r["command_line"] in (None, ""), (r["pid"], str(r["command_line"])[:80])
        assert _state_ok(r["command_line_state"], "off"), (r["pid"], r["command_line_state"])
    assert _listener(run, planted)["command_line_state"] == "off"
    _no_secret_in(run["db"], planted)
    assert planted.marker.encode() not in F.database_bytes(run["db"])


def test_6_full_comes_from_the_editable_setting(runs, planted):
    run = runs.get("S7")
    r = _listener(run, planted)
    assert r["command_line_state"] == "full"
    assert r["command_line"] == planted.listener_cmdline


def test_6_an_unknown_setting_is_redacted_never_full(runs, planted):
    run = runs.get("S8")
    r = _listener(run, planted)
    assert r["command_line_state"] == "redacted"
    for s in planted.secret_values():
        assert s not in (r["command_line"] or "")
    _no_secret_in(run["db"], planted)


# ================================================================ 7. cost
def test_7_a_warm_snapshot_stays_inside_the_cpu_target(runs):
    """Design 2.8: under 3 CPU seconds for 300 processes (no signer work in
    this round). Scaled to the machine's process count; the child's own CPU
    time around the call, measured on S3."""
    run = runs.get("S3")
    n = count(run, "processes")
    cpu = run["child"]["cpu"]
    budget = 3.0 * max(1.0, n / 300.0)
    assert cpu <= budget, "%.2f CPU s for %d processes (budget %.2f)" % (cpu, n, budget)


# ================================================================ 8. review pins (lead's ruling, 12-10)
# Each fault is injected in the snapshot child only (F.install_faults), only
# on a planted pid, and only while the collector's call runs.
def _faults(run):
    return run["child"].get("faults") or {}


def test_0_the_injected_faults_bite(runs, planted):
    """Harness control for section 8: every injected fault acted, so a pin
    below that fails is about the collector, not the injection."""
    f9 = _faults(runs.get("S9"))
    assert f9.get("reuse_rewritten", 0) >= 1, f9
    f10 = _faults(runs.get("S10"))
    assert f10.get("names_refused", 0) >= 1, f10
    assert f10.get("walk_images_seen", 0) >= F.PARTIAL_AFTER_IMAGES and f10.get("walk_refused", 0) >= 1, f10
    f11 = _faults(runs.get("S11"))
    assert f11.get("udp_patched") is True and f11.get("udp_after") == F.UDP_FAILURE, f11


def test_8_m2_a_reused_pid_is_recorded_exited_and_nothing_more_is_read(runs, planted):
    """M2. The list names the listener's pid with an older creation time, as
    if the pid had been freed and reused between the list and the open. After
    the open, the process's own creation time (GetProcessTimes, QUERY_LIMITED)
    is not the list's: the row says `exited` and nothing of the process that
    now holds the pid is read - no image path, command line, token, protection,
    architecture or module."""
    run = runs.get("S9")
    hits = [r for r in table(run, "processes") if r["pid"] == planted.listener_pid]
    assert len(hits) == 1, hits
    r = hits[0]
    assert r["process_create_time"] == F.filetime_text(F.OLD_CREATE_FILETIME), r["process_create_time"]
    assert r["command_line_state"] == "not_read:exited", r["command_line_state"]
    items = _items(r["not_read"])
    assert "command_line:exited" in items and "modules:exited" in items, items
    read = {c: r[c] for c in ("image_path", "command_line", "user_sid", "user_name", "logon_session_id",
                              "integrity_level", "elevated", "architecture", "protection") if r[c] not in (None, "")}
    assert not read, "read from the process now holding the pid: %s" % read
    n = sql(run["db"], "SELECT count(*) FROM process_modules WHERE pid = ?", (planted.listener_pid,))[0][0]
    assert n == 0, n
    parent = process_row(run, planted.parent_pid)
    assert parent["command_line"] == planted.parent_cmdline, "the check refused a process that was not reused"


def test_8_m3_a_complete_snapshot_says_so(runs):
    run = runs.get("S1")
    s = table(run, "process_snapshots")[0]
    assert "not_read" in s, "process_snapshots has no not_read column"
    assert s["not_read"] in (None, ""), s["not_read"]
    assert s["connection_count"] == count(run, "process_connections")


def test_8_m3_a_failed_connection_table_is_not_a_complete_snapshot(runs, planted):
    """M3. Every UDP read fails: the TCP rows are kept, the snapshot records
    `connections:<reason>` in its own not_read, and connection_count is NULL
    (unknown), never a count that looks complete."""
    run = runs.get("S11")
    s = table(run, "process_snapshots")[0]
    items = _items(s.get("not_read"))
    assert any(re.match(r"^connections:[a-z0-9_]+$", i) for i in items), s.get("not_read")
    assert s["connection_count"] is None, s["connection_count"]
    tcp = [c for c in table(run, "process_connections")
           if c["pid"] == planted.listener_pid and c["protocol"] == "tcp4" and c["local_port"] == planted.port]
    assert len(tcp) == 1, "the TCP rows were lost with the UDP read"
    udp = sql(run["db"], "SELECT count(*) FROM process_connections WHERE protocol IN ('udp4', 'udp6')")[0][0]
    assert udp == 0, udp


def test_8_l2_a_process_with_no_command_line_says_none(runs):
    """L2. System and the minimal processes (Registry, Memory Compression)
    have no command line: `none`, not a refusal, so no `command_line:` item."""
    run = runs.get("S1")
    rows = [r for r in table(run, "processes")
            if r["pid"] == F.SYSTEM_PID or str(r["image_name"] or "").lower() in ("registry", "memory compression")]
    assert any(r["pid"] == F.SYSTEM_PID for r in rows)
    for r in rows:
        assert r["command_line_state"] == "none", (r["pid"], r["image_name"], r["command_line_state"])
        assert r["command_line"] in (None, ""), (r["pid"], r["command_line"])
        assert not [i for i in _items(r["not_read"]) if i.startswith("command_line:")], (r["pid"], r["not_read"])


VBS_FIELDS = ("command_line", "modules", "image_path")


def _check_secure_items(r):
    """A secure process's command_line, modules and image_path items say
    `isolated` (modules may say `protected`, its protection level: the
    lead's ruling of 12-10); every other item keeps its real reason, never
    `isolated` (L-a, re-review of d22d2131f)."""
    items = _items(r["not_read"])
    assert "command_line:isolated" in items, (r["pid"], r["not_read"])
    for i in items:
        field, reason = i.split(":", 1)
        if field in VBS_FIELDS:
            ok = reason == "isolated" or (field == "modules" and reason == "protected")
            assert ok, (r["pid"], r["image_name"], i, r["not_read"])
        else:
            assert reason != "isolated", "a non-VBS item rewritten to isolated: %s (%s)" % (i, r["not_read"])
    return items


def test_8_l2_a_secure_process_is_isolated(runs):
    """L2. A secure (VBS) process - Secure System, LsaIso - refuses its
    memory because it is isolated: its command line, modules and image path
    say `isolated`, never not_found, unavailable or access_denied."""
    run = runs.get("S1")
    rows = [r for r in table(run, "processes") if str(r["image_name"] or "").lower() in F.SECURE_PROCESSES]
    if not rows:
        pytest.skip("no secure (VBS) process runs here")
    for r in rows:
        assert r["command_line_state"] == "not_read:isolated", (r["pid"], r["image_name"], r["command_line_state"])
        _check_secure_items(r)


# ---------------------------------------------------------------- 9. re-review pins (12-10, on d22d2131f)
def test_0_the_re_review_faults_bite(runs):
    """Harness control for section 9: the S12 faults acted and the order
    was noted, so a pin below that fails is about the collector."""
    run = runs.get("S12")
    f = _faults(run)
    if run["secure"]:
        assert f.get("token_refused", 0) >= 1, f
    assert f.get("command_line_not_found", 0) >= 1, f
    o = f.get("order") or {}
    assert o.get("list"), o
    assert [c for _s, c in o.get("net") or () if c >> 16 == F.FILE_DEVICE_NETWORK], o.get("net")
    assert o.get("open"), "no open of another process was noted"
    assert o.get("walk"), "no address-space walk was noted"


def test_9_la_a_secure_process_keeps_its_real_token_reason(runs):
    """L-a. Opening a secure process's token is refused (injected
    STATUS_ACCESS_DENIED): the item stays `token:access_denied`. Only the
    command_line, modules and image_path items become `isolated`."""
    run = runs.get("S12")
    if not run["secure"]:
        pytest.skip("no secure (VBS) process runs here")
    rows = [process_row(run, pid) for pid in run["secure"]]
    rows = [r for r in rows if r]
    assert rows, "no row for the secure pids %s" % run["secure"]
    for r in rows:
        assert r["command_line_state"] == "not_read:isolated", (r["pid"], r["command_line_state"])
        items = _check_secure_items(r)
        assert "token:access_denied" in items, (r["pid"], r["image_name"], r["not_read"])


def test_9_lb_a_user_process_answering_not_found_is_not_none(runs, planted):
    """L-b. `none` only when the extended basic information shows a NULL
    PebBaseAddress (System, Registry, Memory Compression). The listener - a
    user-mode process with a PEB - answering not_found for its command line
    (injected STATUS_NOT_FOUND) was not read: not_read:not_found."""
    run = runs.get("S12")
    r = process_row(run, planted.listener_pid)
    assert r["command_line_state"] == "not_read:not_found", r["command_line_state"]
    assert "command_line:not_found" in _items(r["not_read"]), r["not_read"]
    assert r["command_line"] in (None, ""), r["command_line"]


def test_9_lc_connections_are_read_right_after_the_list_before_the_walk(runs):
    """L-c. The connection tables (iphlpapi, through the NSI device:
    NtDeviceIoControlFile, device type FILE_DEVICE_NETWORK) are read right
    after the process list and before any other process is opened or its
    address space walked, so a pid reused during the walk cannot get another
    process's sockets."""
    o = _faults(runs.get("S12")).get("order") or {}
    net = [s for s, c in o.get("net") or () if c >> 16 == F.FILE_DEVICE_NETWORK]
    assert net, "no connection read after the process list: %s" % o
    first_open = min(s for s, _pid in o["open"]) if o.get("open") else None
    first_walk = min(s for s, _pid in o["walk"]) if o.get("walk") else None
    first = min(x for x in (first_open, first_walk) if x is not None)
    assert max(net) < first, "connections read at %s, the walk began at %s (open %s, walk %s)" % (
        net, first, first_open, first_walk)


def test_8_l4_an_image_windows_does_not_name_is_image_unnamed(runs, planted):
    """L4. GetMappedFileNameW refused for every image of the listener: each
    module row is `image_unnamed` with no path - never `image_no_file`, which
    says the file is gone."""
    run = runs.get("S10")
    mods = [m for m in table(run, "process_modules") if m["pid"] == planted.listener_pid]
    assert mods, "no module rows for the listener"
    bad = [(m["base_address"], m["mapped_as"], m["module_path"]) for m in mods
           if m["mapped_as"] != "image_unnamed" or m["module_path"] not in (None, "")]
    assert not bad, bad[:10]


def test_8_l4_a_module_walk_stopped_part_way_says_partial(runs, planted):
    """L4. The parent's address-space walk is refused after a few images:
    the row says `modules:partial`, and the images found before are kept."""
    run = runs.get("S10")
    p = process_row(run, planted.parent_pid)
    assert "modules:partial" in _items(p["not_read"]), p["not_read"]
    n = sql(run["db"], "SELECT count(*) FROM process_modules WHERE pid = ?", (planted.parent_pid,))[0][0]
    assert n >= 1, n


def test_8_l8_boot_time_is_the_system_process_start(runs):
    """L8. boot_time is pid 4's CreateTime as the process list gives it (not
    the clock minus the tick count, which drifts by a second either way)."""
    run = runs.get("S1")
    s = table(run, "process_snapshots")[0]
    ft = F.listed_create_filetime(F.SYSTEM_PID)
    assert ft, "pid 4 is not in the process list"
    assert s["boot_time"] == F.filetime_text(ft), (s["boot_time"], F.filetime_text(ft))
    assert s["boot_time"] == process_row(run, F.SYSTEM_PID)["process_create_time"]
