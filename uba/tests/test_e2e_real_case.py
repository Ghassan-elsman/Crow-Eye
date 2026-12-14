"""End-to-end: the whole engine over a case, start to finish.

It runs over the fixture case (conftest.artifacts_dir: every rule's tables,
shaped to fire each rule) on every run, and ALSO over a real parsed case when
CROW_EYE_UBA_TEST_CASE names one's Target_Artifacts folder. Every check is
stated against the case's own data - no user name, row count or date of one
particular machine is written here (round MX42, LO9: it was tied to another
case and skipped everywhere else).
"""

import glob
import json
import os
import re
import sqlite3

import pytest

from uba.engine.behavior_engine import BehaviorEngine

# A parsed case's Target_Artifacts folder, named by CROW_EYE_UBA_TEST_CASE.
# Not written into the test: a path here is one machine's private case.
REAL_CASE = os.environ.get("CROW_EYE_UBA_TEST_CASE", "")
CASES = ["fixture"] + (["real"] if REAL_CASE and os.path.isdir(REAL_CASE) else [])
_REAL = {}

ENGINE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
RULES_FILE = os.path.join(os.path.dirname(ENGINE_DIR), "config", "behavior_rules.json")

# A table name: letters, digits and underscores, not starting with a digit.
# The earlier [A-Za-z_]+ stopped at the first digit, so a query on
# clsid_inprocserver32 read as "clsid_inprocserver" and the quoted-literal
# pattern never matched it at all: the table looked unread.
TABLE_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
FROM_TABLE = re.compile(r'(?:FROM|JOIN)\s+"?(' + TABLE_NAME + r')"?', re.I)
QUOTED_NAME = re.compile(r"[\"']" + "(" + TABLE_NAME + ")" + r"[\"']")

EXCLUDED = {
    # raw MFT existence dumps — consumed via mft_usn_correlated + USN
    "mft_records", "mft_standard_info", "mft_file_names",
    "mft_data_attributes", "filename_changes",
    # amcache hardware/censuses & redundant inventories
    "InventoryDeviceContainer", "InventoryDeviceMediaClass",
    "InventoryDeviceInterface", "InventoryDeviceUsbHubClass",
    "InventoryMiscellaneous", "InventoryMiscellaneousMemorySlotArrayInfo",
    "InventoryMiscellaneousUupInfo", "InventoryMiscellaneousUser",
    "InventoryDriverPackage", "Mare", "DeviceCensus", "UnknownSubkeys",
    # srum non-activity
    "srum_energy_usage", "srum_metadata",
    # Retired verdict tables. Current Crow-Eye no longer creates either -
    # offline_RegClaw records "A verdict was written here" where they used
    # to be - and they only appear in cases parsed by an older build. Both
    # were risk judgements rolled up from machine_run, user_run and
    # InstalledSoftware, which UBA already reads, so nothing is lost.
    "AutoStartSuspicious", "SuspiciousIndicators",
    # registry raw mirrors / config snapshots not modeled as activity
    "machine_run", "user_run", "Windows_lastupdate",
    "Windows_lastupdate_subkeys", "computer_Name", "time_zone",
    "shutdown_information", "ComputerNameInfo", "NetworkInterfacesInfo",
    "WindowsUpdateInfo", "ShutdownInfo", "USBInstances",
    "network_interfaces",
    # log mirror consumed via SecurityLogs/SystemLogs
    "ApplicationLogs",

    # ---- browser_analysis.db ----
    # UBA reads history (both engines), downloads (both engines), address-
    # bar entries, sessions, media history, preferences, extensions,
    # credentials, payments, addresses, cookies (both engines), DIPS, and -
    # for presence only, counted and never read - extension storage, the
    # collected-profile list and its files. The rest are populated in a
    # real case but are not behaviour, or are not yet modelled. Listed
    # with the reason rather than left to fail the first time this suite is
    # pointed at a case that has browser data.
    #
    # Content caches and web storage - what a site left behind, not what
    # the person did:
    "browser_cache", "browser_indexeddb", "browser_gecko_localstorage",
    "browser_service_worker", "browser_push", "browser_favicons",
    # Never read, for privacy: what a person typed into forms and the
    # values autofill keeps. A rule may count rows; none reads them.
    "browser_autofill", "browser_gecko_formhistory",
    # Inert in practice: no is_default, no date_created, no usage_count,
    # so no honest default-search-hijack rule can be written from it.
    # See uba/engine/extractors/browser.py.
    "browser_search_engines",
    # Activity-bearing, no extractor written yet. Stated as the truth
    # rather than called non-activity - each is outstanding work.
    # (browser_top_sites, browser_network_predictor and
    # browser_reading_list are read since round MX42 by rules written as
    # data: behavior_rules.json "data" blocks.)
    "browser_network_state", "browser_media_router",
    # Jump List entry tables of an older LNK parse (JLCE / Custom_JLCE);
    # UBA reads LNK_Files, Automatic_JumpLists and Custom_JumpLists.
    "JLCE", "Custom_JLCE",
    # Identity and zone tables: read by attribution and the time zone,
    # not by a behaviour rule.
    "UserProfiles", "UserAccounts", "TimeZoneInfo", "audit_policy",
    "system_environment", "system_configuration",
}


def _connect_ro(path):
    return sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)


def _rows_in(case, db_file, table, where=""):
    """Rows of a table in the case (0 when the database or table is absent)."""
    path = os.path.join(case, db_file)
    if not os.path.isfile(path):
        return 0
    try:
        conn = _connect_ro(path)
    except sqlite3.Error:
        return 0
    try:
        return conn.execute('SELECT COUNT(*) FROM "%s" %s' % (table, where)).fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _event_logs_populated(case):
    """True when the case actually holds parsed event-log records.

    Log_Claw.db is created with SystemLogs, ApplicationLogs and SecurityLogs
    whether or not any .evtx was parsed into it, so its presence proves
    nothing; asserting log-built behaviour against an empty database would
    report a product failure when the evidence was never collected."""
    return any(_rows_in(case, "Log_Claw.db", t) for t in ("SystemLogs", "ApplicationLogs", "SecurityLogs"))


@pytest.fixture(params=CASES)
def engine(request, artifacts_dir):
    """The engine run over the fixture case, or over the real one (run once
    and kept for the module, it takes a while)."""
    if request.param == "real":
        if "real" not in _REAL:
            eng = BehaviorEngine(REAL_CASE)
            eng.run()
            _REAL["real"] = eng
        eng = _REAL["real"]
        eng.case_dir_for_test = REAL_CASE
        yield eng
        return
    eng = BehaviorEngine(str(artifacts_dir))
    eng.run()
    eng.case_dir_for_test = str(artifacts_dir)
    yield eng
    eng.close()


def _case(engine):
    return engine.case_dir_for_test


def _needs_logs(engine):
    if not _event_logs_populated(_case(engine)):
        pytest.skip("case has no parsed event-log records (Log_Claw.db is empty)")


def _total(engine, activity, timeless=None):
    filters = {"activities": [activity]}
    if timeless is not None:
        filters["timeless"] = timeless
    return engine.store.query_events(filters=filters, page_size=1)["total"]


def test_completes_and_has_events(engine):
    assert engine.stats["total_events"] > 0
    assert engine.stats["elapsed_seconds"] < 60


def test_sessions_reconstructed(engine):
    _needs_logs(engine)
    assert len(engine.sessions.sessions) >= 1


def test_time_change_surfaced(engine):
    _needs_logs(engine)
    if not _rows_in(_case(engine), "Log_Claw.db", "SystemLogs",
                    "WHERE EventID = 1 AND Source LIKE '%Kernel-General%'"):
        pytest.skip("the case's System log holds no Kernel-General event 1")
    events = engine.store.query_events(
        filters={"activities": ["time_changed"]}, page_size=100)["events"]
    assert events, "Kernel-General EID 1 time changes should be surfaced"
    # The clock changed by Windows itself (Kernel-General has no account, a
    # 4616 by the time service names Local Service) is never a person's.
    assert all(e["actor_type"] != "User" for e in events if not e["actor_sid"].startswith("S-1-5-21"))
    assert all(e["actor_name"] == "" for e in events if e["actor_type"] == "")


def test_recyclebin_fallback_used(engine):
    """Without recyclebin_analysis.db the USN fallback still serves the rule."""
    if not _rows_in(_case(engine), "USN_journal.db", "journal_events"):
        pytest.skip("no USN journal in the case")
    statuses = {r["rule_id"]: r["status"] for r in engine.coverage_report["rules"]}
    assert statuses.get("file_soft_deleted") != "unavailable"


def test_coverage_status_is_one_of_the_known_states(engine):
    statuses = {r["rule_id"]: r["status"] for r in engine.coverage_report["rules"]}
    assert statuses
    assert set(statuses.values()) <= {"active", "degraded", "unavailable", "off", "empty"}, set(statuses.values())


def test_attribution_integrity(engine):
    bad = engine.store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE actor_name != '' AND actor_basis = ''"
    ).fetchone()[0]
    assert bad == 0


def test_every_user_has_a_name(engine):
    users = engine.users()
    assert users
    assert all(u["username"] for u in users)


def test_new_coverage_tables_yield_events(engine):
    """Rules over populated tables must produce events from them."""
    case = _case(engine)
    for stat, db, table in (("events_amcache_file_presence", "amcache.db", "InventoryApplicationFile"),
                            ("events_device_present", "amcache.db", "InventoryDevicePnp")):
        if _rows_in(case, db, table):
            assert engine.stats.get(stat, 0) > 0, stat


def test_account_management_present(engine):
    _needs_logs(engine)
    events = engine.store.query_events(
        filters={"activities": ["account_management"]}, page_size=200)["events"]
    # the '-' target-label bug must not appear
    assert all("'-'" not in e["description"] for e in events)


def test_prefetch_run_history_expanded(engine):
    """At least one run event per prefetch row (per-run expansion gives more)."""
    rows = _rows_in(_case(engine), "prefetch_data.db", "prefetch_data")
    if not rows:
        pytest.skip("no prefetch in the case")
    assert engine.stats.get("events_prefetch_execution", 0) >= rows


def test_copy_inference_scoped_to_user_areas(engine):
    """Copy inference must stay far below the raw modified-before-created
    signature (which is dominated by system servicing)."""
    assert _total(engine, "file_copied") < 500


def test_timed_events_carry_session_user(engine):
    _needs_logs(engine)
    labelled = engine.store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE session_user != ''").fetchone()[0]
    assert labelled > 0


def test_rename_chains_present(engine):
    renames = engine.store.query_events(
        filters={"activities": ["file_renamed"]}, page_size=200)["events"]
    if not renames:
        pytest.skip("no renames in the case")
    chained = [e for e in renames if e["details"].get("rename_chain")]
    assert chained, "rename events should carry a name-history chain"
    assert all(len(e["details"]["rename_chain"]) >= 2 for e in chained)


def test_no_unknown_location(engine):
    bad = engine.store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE description LIKE '%unknown location%'").fetchone()[0]
    assert bad == 0


def test_recentdocs_decoded(engine):
    if not _rows_in(_case(engine), "registry_data.db", "RecentDocs"):
        pytest.skip("no RecentDocs in the case")
    rd = engine.store.query_events(
        filters={"activities": ["file_opened"], "timeless": True}, page_size=500)["events"]
    docs = [e for e in rd if "recently opened" in e["description"]]
    assert docs and docs[0]["details"].get("documents")


def test_coverage_artifacts_and_how(engine):
    rules = engine.coverage_report["rules"]
    assert all(r["how"] and r["artifacts"] for r in rules)


def test_apps_list_and_filter(engine):
    apps = engine.apps()
    assert apps
    top = apps[0]["app"]
    res = engine.store.query_events(filters={"apps": [top]}, page_size=500)
    assert res["total"] > 0
    assert all(e["app_name"] == top for e in res["events"])


def test_precise_time_subrange_narrows(engine):
    """A half-hour window around the case's own middle event holds some
    events, fewer than the whole case, and only events that touch it."""
    times = [r[0] for r in engine.store.conn.execute(
        "SELECT ts_start FROM events WHERE ts_start IS NOT NULL ORDER BY ts_start")]
    if len(set(t[:16] for t in times)) < 2:
        pytest.skip("the case's events are all in one minute")
    from datetime import datetime, timedelta
    mid = datetime.strptime(times[len(times) // 2][:19], "%Y-%m-%d %H:%M:%S")
    lo = (mid - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    hi = (mid + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    full = engine.store.query_events(page_size=1)["total"]
    window = engine.store.query_events(filters={"start": lo, "end": hi}, page_size=2000)
    assert 0 < window["total"] < full
    # the store keeps an event whose span overlaps the window
    # (event_store._build_where: ts_end >= start, ts_start <= end)
    for e in window["events"]:
        if e["ts_start"] is not None:
            assert e["ts_start"] <= hi and (e["ts_end"] or e["ts_start"]) >= lo


def test_caveats_present_on_app_generatable_artifacts(engine):
    for activity in ("folder_browsing", "file_opened", "program_presence"):
        rows = engine.store.query_events(
            filters={"activities": [activity]}, page_size=5)["events"]
        rows += engine.store.query_events(
            filters={"activities": [activity], "timeless": True}, page_size=5)["events"]
        if rows:
            assert any(e["caveat"] for e in rows), activity


# ---- every populated activity-bearing table is read by some rule ----------

def referenced_tables(engine_dir=ENGINE_DIR, rules_file=RULES_FILE):
    """Tables the engine source names (FROM / JOIN, or a quoted identifier
    fed to formatted SQL), plus the tables of rules written as data."""
    referenced = set()
    for path in glob.glob(os.path.join(engine_dir, "**", "*.py"), recursive=True):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        referenced.update(FROM_TABLE.findall(text))
        referenced.update(n for n in QUOTED_NAME.findall(text) if len(n) >= 3)
    with open(rules_file, encoding="utf-8") as fh:
        for rule in json.load(fh)["rules"]:
            table = (rule.get("data") or {}).get("table")
            if table:
                referenced.add(table)
    return referenced


def populated_tables(case):
    populated = set()
    for db in glob.glob(os.path.join(case, "*.db")):
        try:
            con = _connect_ro(db)
        except sqlite3.Error:
            continue
        for (t,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            try:
                if con.execute('SELECT COUNT(*) FROM "{}"'.format(t)).fetchone()[0] > 0:
                    populated.add(t)
            except sqlite3.Error:
                pass
        con.close()
    return populated


def test_all_activity_bearing_tables_are_covered(engine):
    """Every populated activity-bearing table in the case must be read by at
    least one rule. Non-activity tables are excluded with a reason."""
    uncovered = populated_tables(_case(engine)) - referenced_tables() - EXCLUDED
    assert not uncovered, (
        "Populated activity-bearing tables not used by any extractor: "
        + ", ".join(sorted(uncovered)))


def test_a_table_name_with_digits_is_read_whole(tmp_path):
    src = tmp_path / "engine"
    src.mkdir()
    (src / "x.py").write_text(
        'SQL = "SELECT key_path FROM clsid_inprocserver32"\n'
        'TABLES = ("srum_app_timeline", "Win32Services2")\n', encoding="utf-8")
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"rules": [{"id": "r", "data": {"table": "browser_top_sites"}}]}),
                     encoding="utf-8")
    got = referenced_tables(str(src), str(rules))
    assert {"clsid_inprocserver32", "srum_app_timeline", "Win32Services2", "browser_top_sites"} <= got
    assert "clsid_inprocserver" not in got


def test_an_unread_populated_table_is_reported(tmp_path, artifacts_dir):
    # negative: a table no rule reads fails the coverage check
    conn = sqlite3.connect(os.path.join(str(artifacts_dir), "registry_data.db"))
    conn.execute("CREATE TABLE never_read_table2 (x TEXT)")
    conn.execute("INSERT INTO never_read_table2 VALUES ('a')")
    conn.commit()
    conn.close()
    uncovered = populated_tables(str(artifacts_dir)) - referenced_tables() - EXCLUDED
    assert uncovered == {"never_read_table2"}
