r"""Every user activity names the account its evidence belongs to (2026-11-12).

An audit of a live case of a real machine found user-class activities with no
account although the artifact names one, browser activities whose program name
no input record could ever match, and user-activity tables no rule read:

* five per-user registry rules (file type choices, Explorer's usage counters,
  volumes opened, Office documents, the Compatibility Assistant) built every
  event with an empty actor, while each row carries the hive it was read from;
* the taskbar's pinned list (a per-user key) did the same;
* Winlogon's sign-in and sign-out notifications (System 7001 / 7002) were
  called "account not named", while the record's payload carries the user's
  SID - only an old parse kept no payload;
* the registry's typed-URL history ignored its own user_name column;
* browser events carried the browser's label ("Edge") as the program, so the
  who-drove pass looked for edge.exe in SRUM and never found msedge.exe;
* a browser row with no SID fell back to the profile FOLDER name as if it were
  an account name, so a profile whose folder is not the account name (a
  Microsoft account's) was named but never bound to its SID;
* bookmarks, the programs that showed an Open/Save window (CIDSizeMRU) and the
  storage drives Windows' Partition log saw connected were read by no rule.

Each test builds a two-profile machine, so the only-profile fallback can never
make a test pass: an account is named only because the row names it. Every
positive has a negative beside it - a row that must stay unattributed or must
not produce an event.
"""
import os
import sqlite3

import pytest

from uba import edition
from uba.engine.behavior_engine import BehaviorEngine

ALICE = "S-1-5-21-111-222-333-1001"
BOB = "S-1-5-21-111-222-333-1002"


def _db(path, schema, rows_by_table):
    conn = sqlite3.connect(path)
    conn.executescript(schema)
    for table, rows in rows_by_table.items():
        for row in rows:
            cols = list(row)
            conn.execute("INSERT INTO {} ({}) VALUES ({})".format(
                table, ",".join(cols), ",".join("?" for _ in cols)), [row[c] for c in cols])
    conn.commit()
    conn.close()


def _reg_row(**kw):
    base = {"key_path": "", "last_written": "2026-06-10 17:00:00",
            "time_basis": "key upper bound", "parsed_at": ""}
    base.update(kw)
    return base


@pytest.fixture
def case(tmp_path):
    d = tmp_path / "Target_Artifacts"
    d.mkdir()
    _db(str(d / "registry_data.db"), """
        CREATE TABLE UserProfiles (user_sid TEXT, username TEXT, profile_path TEXT,
            profile_image_path TEXT, profile_loaded TEXT, parsed_at TEXT);
        CREATE TABLE file_exts (user_name TEXT, extension TEXT, choice_type TEXT,
            progid TEXT, key_path TEXT, last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE FeatureUsage (user_name TEXT, usage_type TEXT, program TEXT,
            count INTEGER, key_path TEXT, last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE MountPoints2 (user_name TEXT, mount_id TEXT, mount_type TEXT,
            key_path TEXT, last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE OfficeDocuments (user_name TEXT, application TEXT, version TEXT,
            kind TEXT, document TEXT, raw TEXT, key_path TEXT, last_written TEXT,
            time_basis TEXT, parsed_at TEXT);
        CREATE TABLE CompatibilityAssistant (user_name TEXT, program_path TEXT,
            blob_size INTEGER, key_path TEXT, last_written TEXT, time_basis TEXT,
            parsed_at TEXT);
        CREATE TABLE system_configuration (setting TEXT, value_raw TEXT,
            value_decoded TEXT, area TEXT, meaning TEXT, key_path TEXT,
            last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE BrowserHistory (browser TEXT, url TEXT, title TEXT,
            visit_count INTEGER, last_visit TEXT, parsed_at TEXT, user_name TEXT);
        CREATE TABLE cid_size_mru (user_name TEXT, position INTEGER, application TEXT,
            key_path TEXT, last_written TEXT, time_basis TEXT, parsed_at TEXT);
    """, {
        # Bob's profile folder is not his account name, as a Microsoft
        # account's is not: only the profile list binds the two.
        "UserProfiles": [
            {"user_sid": ALICE, "username": "Alice", "profile_path": "C:\\Users\\Alice",
             "profile_image_path": "C:\\Users\\Alice", "profile_loaded": "1", "parsed_at": ""},
            {"user_sid": BOB, "username": "Bob", "profile_path": "C:\\Users\\bobfo",
             "profile_image_path": "C:\\Users\\bobfo", "profile_loaded": "1", "parsed_at": ""}],
        "file_exts": [
            _reg_row(user_name="PC\\Bob", extension=".pdf", choice_type="UserChoice",
                     progid="AcroExch.Document"),
            _reg_row(user_name="PC\\Mallory", extension=".txt", choice_type="UserChoice",
                     progid="txtfile")],
        "FeatureUsage": [
            _reg_row(user_name="PC\\Bob", usage_type="AppLaunch", program="notepad.exe", count=3),
            _reg_row(user_name="(LocalSystem)", usage_type="AppLaunch",
                     program="svchost.exe", count=1)],
        "MountPoints2": [
            _reg_row(user_name="PC\\Bob", mount_id="E", mount_type="drive letter")],
        "OfficeDocuments": [
            _reg_row(user_name="PC\\Bob", application="Word", version="16.0",
                     kind="File MRU", document="C:\\Users\\bobfo\\plan.docx", raw="")],
        "CompatibilityAssistant": [
            _reg_row(user_name="PC\\Bob", program_path="C:\\Tools\\legacy.exe", blob_size=24),
            _reg_row(user_name="(.DEFAULT profile)", program_path="C:\\Tools\\boot.exe",
                     blob_size=24)],
        "system_configuration": [
            _reg_row(setting="Favorites", value_raw="00", value_decoded="1 pinned: Brave.lnk",
                     area="taskbar", meaning="",
                     key_path="Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Taskband")],
        "BrowserHistory": [
            {"browser": "Internet Explorer", "url": "https://example.test/", "title": "x",
             "visit_count": 1, "last_visit": "2026-06-10 10:00:00", "parsed_at": "",
             "user_name": "PC\\Bob"}],
        "cid_size_mru": [
            _reg_row(user_name="PC\\Bob", position=0, application="brave.exe",
                     key_path="Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\ComDlg32\\CIDSizeMRU",
                     last_written="2026-06-10 18:00:00"),
            _reg_row(user_name="PC\\Bob", position=1, application="notepad.exe",
                     key_path="Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\ComDlg32\\CIDSizeMRU",
                     last_written="2026-06-10 18:00:00"),
            _reg_row(user_name="PC\\Mallory", position=0, application="calc.exe",
                     key_path="Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\ComDlg32\\CIDSizeMRU",
                     last_written="2026-06-10 18:00:00")],
    })
    _db(str(d / "Log_Claw.db"), """
        CREATE TABLE SecurityLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, TaskCategory TEXT, EventDescription TEXT);
        CREATE TABLE SystemLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, EventDescription TEXT);
        CREATE TABLE partition_diagnostic (EventID TEXT, EventTimestampUTC TEXT,
            ComputerName TEXT, RecordNumber TEXT, DiskNumber TEXT, BusType TEXT,
            Manufacturer TEXT, Model TEXT, Revision TEXT, SerialNumber TEXT,
            ParentId TEXT, Location TEXT, Capacity TEXT, PartitionStyle TEXT,
            PartitionCount TEXT, DiskId TEXT, AdapterId TEXT, RegistryId TEXT,
            UserRemovalPolicy TEXT, EventData TEXT);
    """, {
        "SystemLogs": [
            # The current live parser keeps the payload: TSId, UserSid.
            {"EventID": 7001, "Source": "Microsoft-Windows-Winlogon", "EventType": "",
             "Category": "", "EventTimestampUTC": "2026-06-12 07:45:00",
             "ComputerName": "PC", "User": "S-1-5-18", "Keywords": "1," + BOB,
             "EventDescription": "User logon notification for Customer Experience Improvement Program"},
            # An offline import keeps it as named EventData in the description.
            {"EventID": 7002, "Source": "Microsoft-Windows-Winlogon", "EventType": "",
             "Category": "", "EventTimestampUTC": "2026-06-12 21:10:00",
             "ComputerName": "PC", "User": "N/A", "Keywords": "0x8000000000000000",
             "EventDescription": "TSId: 1; UserSid: " + BOB},
            # A SID no profile on this machine has: nobody is named.
            {"EventID": 7001, "Source": "Microsoft-Windows-Winlogon", "EventType": "",
             "Category": "", "EventTimestampUTC": "2026-06-13 07:45:00",
             "ComputerName": "PC", "User": "S-1-5-18",
             "Keywords": "1,S-1-5-21-999-999-999-1009", "EventDescription": ""}],
        "partition_diagnostic": [
            # A USB drive arrives (partitions read) and is removed (empty).
            {"EventID": "1006", "EventTimestampUTC": "2026-06-12 09:00:00", "ComputerName": "PC",
             "RecordNumber": "1", "DiskNumber": "2", "BusType": "7", "Manufacturer": "Kingston",
             "Model": "DataTraveler", "Revision": "1.0", "SerialNumber": "KS-0001",
             "ParentId": "", "Location": "", "Capacity": "16008609792", "PartitionStyle": "1",
             "PartitionCount": "1", "DiskId": "{d1}", "AdapterId": "", "RegistryId": "",
             "UserRemovalPolicy": "true", "EventData": "{}"},
            {"EventID": "1006", "EventTimestampUTC": "2026-06-12 09:40:00", "ComputerName": "PC",
             "RecordNumber": "2", "DiskNumber": "2", "BusType": "7", "Manufacturer": "Kingston",
             "Model": "DataTraveler", "Revision": "1.0", "SerialNumber": "KS-0001",
             "ParentId": "", "Location": "", "Capacity": "0", "PartitionStyle": "0",
             "PartitionCount": "0", "DiskId": "{d1}", "AdapterId": "", "RegistryId": "",
             "UserRemovalPolicy": "true", "EventData": "{}"},
            # The internal NVMe disk, logged at every boot: not a device anyone plugged in.
            {"EventID": "1006", "EventTimestampUTC": "2026-06-12 07:40:00", "ComputerName": "PC",
             "RecordNumber": "3", "DiskNumber": "0", "BusType": "17", "Manufacturer": "",
             "Model": "WD SN5000", "Revision": "1", "SerialNumber": "NV-1",
             "ParentId": "", "Location": "", "Capacity": "1024209543168", "PartitionStyle": "1",
             "PartitionCount": "6", "DiskId": "{d0}", "AdapterId": "", "RegistryId": "",
             "UserRemovalPolicy": "false", "EventData": "{}"}],
    })
    _db(str(d / "browser_analysis.db"), """
        CREATE TABLE browser_history (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, url TEXT,
            title TEXT, visit_count INTEGER, typed_count INTEGER,
            last_visit_time TEXT, visit_time TEXT, transition TEXT,
            from_visit_url TEXT, visit_id TEXT);
        CREATE TABLE browser_bookmarks (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, folder TEXT,
            name TEXT, url TEXT, date_added TEXT, date_last_used TEXT, guid TEXT);
        CREATE TABLE browser_gecko_bookmarks (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, folder TEXT,
            title TEXT, url TEXT, date_added TEXT, last_modified TEXT);
    """, {
        "browser_history": [
            # No SID (a collected copy without the SOFTWARE hive): the folder
            # name is the owner, and the profile list binds it to Bob.
            {"browser": "Edge", "vendor": "Microsoft", "user_name": "bobfo", "sid": "",
             "profile": "Default", "source_path": "C:\\Users\\bobfo\\AppData\\Local\\Microsoft\\Edge\\User Data\\Default\\History",
             "parsed_at": "", "url": "https://example.test/a", "title": "A", "visit_count": 1,
             "typed_count": 0, "last_visit_time": "2026-06-12 10:00:00",
             "visit_time": "2026-06-12 10:00:00", "transition": "link",
             "from_visit_url": "", "visit_id": "1"},
            {"browser": "Opera GX", "vendor": "Opera", "user_name": "Alice", "sid": ALICE,
             "profile": "Default", "source_path": "", "parsed_at": "",
             "url": "https://example.test/b", "title": "B", "visit_count": 1,
             "typed_count": 0, "last_visit_time": "2026-06-12 11:00:00",
             "visit_time": "2026-06-12 11:00:00", "transition": "typed",
             "from_visit_url": "", "visit_id": "2"},
            # A folder no profile has and no SID: the name is kept, no SID is invented.
            {"browser": "Chrome", "vendor": "Google", "user_name": "Ghost", "sid": "",
             "profile": "Default", "source_path": "", "parsed_at": "",
             "url": "https://example.test/c", "title": "C", "visit_count": 1,
             "typed_count": 0, "last_visit_time": "2026-06-12 12:00:00",
             "visit_time": "2026-06-12 12:00:00", "transition": "link",
             "from_visit_url": "", "visit_id": "3"}],
        "browser_bookmarks": [
            {"browser": "Brave", "vendor": "Brave", "user_name": "Alice", "sid": ALICE,
             "profile": "Default", "source_path": "", "parsed_at": "",
             "folder": "bookmark_bar/Bookmarks bar", "name": "Docs",
             "url": "https://docs.example.test/page", "date_added": "2026-06-11 09:00:00",
             "date_last_used": "", "guid": "g1"},
            {"browser": "Brave", "vendor": "Brave", "user_name": "Alice", "sid": ALICE,
             "profile": "Default", "source_path": "", "parsed_at": "",
             "folder": "bookmark_bar/Bookmarks bar", "name": "Wiki",
             "url": "https://wiki.example.test/", "date_added": "2026-06-11 09:05:00",
             "date_last_used": "", "guid": "g2"}],
        "browser_gecko_bookmarks": [
            # Firefox writes this folder itself when it creates a profile.
            {"browser": "Firefox", "vendor": "Mozilla", "user_name": "Alice", "sid": ALICE,
             "profile": "x.default", "source_path": "", "parsed_at": "",
             "folder": "Mozilla Firefox", "title": "Get Help",
             "url": "https://support.mozilla.org/", "date_added": "2026-06-01 08:00:00",
             "last_modified": "2026-06-01 08:00:00"},
            {"browser": "Firefox", "vendor": "Mozilla", "user_name": "Alice", "sid": ALICE,
             "profile": "x.default", "source_path": "", "parsed_at": "",
             "folder": "toolbar", "title": "Mine", "url": "https://mine.example.test/",
             "date_added": "2026-06-12 08:00:00", "last_modified": "2026-06-12 08:00:00"}],
    })
    _db(str(d / "srum_data.db"), """
        CREATE TABLE srum_app_timeline (id INTEGER, timestamp TEXT, app_name TEXT,
            app_path TEXT, user_sid TEXT, user_name TEXT, end_time TEXT,
            duration_ms INTEGER, span_ms INTEGER, timeline_end INTEGER, flags INTEGER,
            in_focus_s REAL, user_input_s REAL, keyboard_input_s REAL,
            mouse_input_s REAL, in_focus_timeline INTEGER, user_input_timeline INTEGER,
            keyboard_input_timeline INTEGER);
    """, {
        # Keyboard and mouse input in msedge.exe across the Edge visit, for an
        # account the record names by a SID no profile has.
        "srum_app_timeline": [
            {"id": 1, "timestamp": "2026-06-12 10:30:00", "app_name": "msedge.exe",
             "app_path": "\\Device\\HarddiskVolume3\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
             "user_sid": "S-1-5-21-999-999-999-1009", "user_name": "", "end_time": "2026-06-12 10:30:00",
             "duration_ms": 3600000, "span_ms": 3600000, "timeline_end": 0, "flags": 256,
             "in_focus_s": 600.0, "user_input_s": 300.0, "keyboard_input_s": 120.0,
             "mouse_input_s": 180.0, "in_focus_timeline": 0, "user_input_timeline": 0,
             "keyboard_input_timeline": 0}],
    })
    return str(d)


@pytest.fixture
def events(case):
    eng = BehaviorEngine(case, disabled_rules=[], user_rules=[])
    eng.run()
    rows = [dict(r) for r in eng.store.conn.execute("SELECT * FROM events")]
    return rows


def _of(events, rule_id):
    return [e for e in events if e["rule_id"] == rule_id]


# --------------------------------------------------- per-user registry rules
@pytest.mark.parametrize("rule_id", ["file_association_choice", "feature_usage",
                                     "mounted_volume", "office_document",
                                     "compat_assistant_execution"])
def test_a_per_user_registry_row_names_the_hive_it_was_read_from(events, rule_id):
    bob = [e for e in _of(events, rule_id) if e["actor_sid"] == BOB]
    assert bob, "%s: Bob's hive row has no account: %s" % (
        rule_id, [(e["actor_type"], e["actor_name"]) for e in _of(events, rule_id)])
    assert all(e["actor_type"] == "User" and e["actor_name"] == "Bob" for e in bob)
    assert all("Bob" in e["actor_basis"] for e in bob)


def test_a_hive_no_profile_owns_stays_unattributed(events):
    mallory = [e for e in _of(events, "file_association_choice")
               if "txtfile" in e["description"]]
    assert len(mallory) == 1
    assert mallory[0]["actor_type"] == "" and mallory[0]["actor_sid"] == "", \
        "an owner no profile has must not be bound to anyone"


def test_the_system_accounts_hives_are_the_computers_own(events):
    svc = [e for e in _of(events, "feature_usage") if "svchost" in e["description"]]
    boot = [e for e in _of(events, "compat_assistant_execution") if "boot.exe" in e["description"]]
    assert svc and svc[0]["actor_type"] == "System" and svc[0]["actor_sid"] == "S-1-5-18"
    assert boot and boot[0]["actor_type"] == "System"
    assert boot[0]["actor_sid"] == "", ".DEFAULT is no account's SID"


def test_the_taskbar_list_on_a_two_profile_machine_names_nobody(events):
    """The value names no hive: with two profiles there is no honest owner."""
    pinned = _of(events, "taskbar_pinned")
    assert len(pinned) == 1 and pinned[0]["actor_sid"] == ""


def test_the_taskbar_list_on_a_one_profile_machine_is_that_profiles(artifacts_dir):
    eng = BehaviorEngine(artifacts_dir, disabled_rules=[], user_rules=[])
    eng.run()
    pinned = [dict(r) for r in eng.store.conn.execute(
        "SELECT * FROM events WHERE rule_id = 'taskbar_pinned'")]
    assert pinned and pinned[0]["actor_name"] == "Alice" and pinned[0]["actor_sid"] == ALICE


# ------------------------------------------------------------------ Winlogon
def test_winlogon_notifications_name_the_account_their_payload_carries(events):
    logon = [e for e in _of(events, "winlogon_logon_notification")
             if e["ts_start"].startswith("2026-06-12")]
    logoff = _of(events, "winlogon_logoff_notification")
    assert len(logon) == 1 and len(logoff) == 1
    for e in logon + logoff:
        assert e["actor_sid"] == BOB and e["actor_name"] == "Bob", e
        assert "not named" not in e["description"]
        assert "Bob" in e["description"]


def test_a_winlogon_sid_no_profile_has_names_nobody(events):
    other = [e for e in _of(events, "winlogon_logon_notification")
             if e["ts_start"].startswith("2026-06-13")]
    assert len(other) == 1 and other[0]["actor_type"] == "" and other[0]["actor_sid"] == ""


# ------------------------------------------------------------------- browser
def test_registry_typed_urls_belong_to_their_hive_and_name_the_program(events):
    (e,) = _of(events, "web_browsing")
    assert e["actor_sid"] == BOB
    assert e["app_name"] == "iexplore"


def test_a_browser_row_without_a_sid_is_bound_through_its_profile_folder(events):
    edge = [e for e in _of(events, "browser_web_history") if "Edge" in e["description"]]
    assert len(edge) == 1
    assert edge[0]["actor_name"] == "Bob" and edge[0]["actor_sid"] == BOB, edge[0]


def test_a_browser_folder_no_profile_has_keeps_the_name_and_no_sid(events):
    ghost = [e for e in _of(events, "browser_web_history") if "Chrome" in e["description"]]
    assert len(ghost) == 1
    assert ghost[0]["actor_name"] == "Ghost" and ghost[0]["actor_sid"] == ""


@pytest.mark.parametrize("label,program", [("Edge", "msedge"), ("Opera GX", "opera"),
                                           ("Chrome", "chrome")])
def test_browser_events_name_the_browsers_program(events, label, program):
    hits = [e for e in _of(events, "browser_web_history") if " " + label in e["description"]]
    assert hits and all(e["app_name"] == program for e in hits), \
        [(e["description"], e["app_name"]) for e in hits]


def test_the_program_name_lets_the_browsers_input_be_read(events):
    """msedge.exe had keyboard and mouse input across the visit; with the
    label 'Edge' the pass looked for edge.exe and decided nothing.

    Renamed in round D152-SLIM2 (M3; it named the private pass): the verdict
    is Crow-Eye Sentinel's, so it is checked only in the full edition; the slim
    edition leaves it empty. A browser visit is not a program activity, so it
    has no foreground or background state in either edition (the state of a
    program activity in the slim edition is pinned by test_d152_slim2_runtime)."""
    (ghost,) = [e for e in _of(events, "browser_web_history") if "Chrome" in e["description"]]
    edge_case = [e for e in _of(events, "browser_web_history") if "Edge" in e["description"]]
    if edition.is_slim():
        assert ghost["operator"] == "" and edge_case[0]["operator"] == ""
        return
    assert ghost["operator"] == "unknown", "no chrome.exe input was recorded"
    assert edge_case[0]["operator"] in ("person", "unknown")


def test_bookmarks_are_read_and_firefoxs_own_are_not(events):
    marks = _of(events, "browser_bookmark_added")
    assert marks, "no bookmark event"
    assert all(e["behavior_class"] == "user" and e["actor_sid"] == ALICE for e in marks)
    text = " || ".join(e["description"] for e in marks)
    assert "support.mozilla.org" not in text, "Firefox's shipped bookmarks are not the person's"
    assert "mine.example.test" in text
    brave = [e for e in marks if e["app_name"] == "brave"]
    assert len(brave) == 1 and brave[0]["aggregate_count"] == 2


# ------------------------------------------------------------ CIDSizeMRU
def test_programs_that_showed_an_open_save_window_are_read(events):
    rows = _of(events, "file_dialog_program")
    bob = [e for e in rows if e["actor_sid"] == BOB]
    assert {e["app_name"] for e in bob} == {"brave", "notepad"}
    timed = [e for e in bob if e["ts_start"]]
    assert len(timed) == 1 and timed[0]["app_name"] == "brave", \
        "only the most recent entry may take the key's write time"
    assert timed[0]["caveat"]
    mallory = [e for e in rows if e["app_name"] == "calc"]
    assert mallory and mallory[0]["actor_sid"] == ""


# -------------------------------------------------- Partition/Diagnostic 1006
def test_storage_drives_the_partition_log_saw_connected_are_read(events):
    usb = _of(events, "usb_storage_connection")
    assert len(usb) == 1, [e["description"] for e in usb]
    e = usb[0]
    assert e["behavior_class"] == "user" and e["activity"] == "usb_connected"
    assert e["ts_start"] == "2026-06-12 09:00:00" and e["ts_end"] == "2026-06-12 09:40:00"
    assert "Kingston" in e["description"] and "removed" in e["description"]
    assert e["actor_sid"] == "", "the log names no account; nobody is named"


def test_an_internal_disk_in_the_partition_log_is_not_a_connection(events):
    assert not [e for e in _of(events, "usb_storage_connection") if "WD SN5000" in e["description"]]


# --------------------------------------------------------- no rule left out
def test_every_new_rule_has_an_action_group_kind():
    """A kind no group names falls to System on the desktop and the console."""
    import json
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rules = json.load(open(os.path.join(here, "config", "behavior_rules.json"), encoding="utf-8"))
    tokens = open(os.path.join(here, "react-uba", "src", "styles", "tokens.js"), encoding="utf-8").read()
    for rid in ("browser_bookmark_added", "file_dialog_program", "usb_storage_connection"):
        rule = next(r for r in rules["rules"] if r["id"] == rid)
        assert "'%s'" % rule["activity"] in tokens, rule["activity"]
