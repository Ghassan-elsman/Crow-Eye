"""Fixtures: build miniature Target_Artifacts databases with the exact
schemas of a real case so extractor logic can be tested deterministically.
"""

import os
import sqlite3

import pytest


def _mk(path, schema, rows_by_table):
    conn = sqlite3.connect(path)
    conn.executescript(schema)
    for table, rows in rows_by_table.items():
        if not rows:
            continue
        cols = list(rows[0].keys())
        conn.executemany(
            "INSERT INTO {} ({}) VALUES ({})".format(
                table, ",".join(cols), ",".join("?" for _ in cols)),
            [[r[c] for c in cols] for r in rows])
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path_factory, monkeypatch):
    """Every UBA test reads and writes its own global_config.json.

    Rule switches (uba_disabled_rules) live in Crow-Eye's global settings.
    Without this a rule the analyst turned off in the real app would vanish
    from these tests, and a test that turns one off would turn it off in the
    real app.
    """
    home = tmp_path_factory.mktemp("crow_eye_settings")
    monkeypatch.setenv("APPDATA", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    return home


@pytest.fixture
def artifacts_dir(tmp_path):
    """A small but schema-accurate Target_Artifacts directory."""
    d = tmp_path / "Target_Artifacts"
    d.mkdir()

    # registry_data.db --------------------------------------------------
    _mk(str(d / "registry_data.db"), """
        CREATE TABLE UserProfiles (user_sid TEXT, username TEXT, profile_path TEXT,
            profile_image_path TEXT, profile_loaded TEXT, timestamp TEXT);
        -- SAM / ProfileList account history (user_identity.py). Note the SID is
        -- stored in the "SID (MACHINE\\username)" form apply_identity() rewrites
        -- it into, so nothing may join on a bare SID here.
        CREATE TABLE UserAccounts (user_sid TEXT PRIMARY KEY, rid INTEGER,
            username TEXT, display_name TEXT, full_name TEXT, comment TEXT,
            account_type TEXT, well_known TEXT, account_enabled INTEGER,
            account_flags TEXT, last_logon TEXT, password_last_set TEXT,
            account_expires TEXT, last_incorrect_password TEXT,
            login_count INTEGER, bad_password_count INTEGER, profile_path TEXT,
            profile_loaded INTEGER, source TEXT, parsed_at TEXT);
        -- SECURITY hive audit policy (security_hive.py) - proves whether Windows
        -- was configured to record sign-ins at all.
        CREATE TABLE audit_policy (name TEXT, key_path TEXT, decoded TEXT,
            raw_hex TEXT, raw_size INTEGER, last_write TEXT, note TEXT,
            parsed_at TEXT);
        CREATE TABLE UserAssist (program_path TEXT, run_count INTEGER,
            last_execution TEXT, focus_count INTEGER, focus_time INTEGER,
            user_sid TEXT, timestamp TEXT);
        CREATE TABLE BAM (subkey TEXT, name TEXT, row_data TEXT, type TEXT,
            app_name TEXT, process_path TEXT, sid TEXT, last_execution TEXT,
            execution_flags TEXT, parsed_at TEXT);
        CREATE TABLE Shellbags (file_name TEXT, parent_path TEXT,
            accessed_date TEXT, modified_date TEXT, created_date TEXT,
            registry_path TEXT, bag_views TEXT, user_name TEXT);
        CREATE TABLE USBDevices (device_id TEXT, description TEXT,
            manufacturer TEXT, friendly_name TEXT, last_connected TEXT);
        CREATE TABLE USBStorageVolumes (device_id TEXT, volume_guid TEXT,
            volume_name TEXT, drive_letter TEXT, parsed_at TEXT);
        CREATE TABLE InstalledSoftware (display_name TEXT, display_version TEXT,
            publisher TEXT, install_date TEXT, install_location TEXT,
            uninstall_string TEXT, timestamp TEXT);
        CREATE TABLE Network_list (subkey TEXT, name TEXT, data TEXT, type TEXT,
            network_name TEXT, connection_date TEXT, gateway_mac TEXT, is_hidden TEXT);
        CREATE TABLE MUICache (app_path TEXT, app_name TEXT, file_extension TEXT,
            parsed_at TEXT);
        CREATE TABLE TimeZoneInfo (time_zone_name TEXT, standard_name TEXT,
            daylight_name TEXT, bias TEXT, active_time_bias TEXT, timestamp TEXT);
        CREATE TABLE RecentDocs (subkey TEXT, name TEXT, data TEXT, type TEXT);
        CREATE TABLE AutoStartPrograms (location TEXT, program_name TEXT,
            command TEXT, startup_state TEXT, disabled_at TEXT, timestamp TEXT);
        -- The artifacts the registry parsers collect that had no rule until
        -- 2026-09-03. RecentDocs above deliberately keeps its OLD `data`
        -- column so the extractor's row_data/data fallback stays exercised.
        CREATE TABLE ScheduledTasks (task_path TEXT, task_guid TEXT,
            command TEXT, arguments TEXT, working_dir TEXT, run_context TEXT,
            triggers_index TEXT, task_registered TEXT, last_run TEXT,
            last_completed TEXT, last_result TEXT, parsed_at TEXT);
        CREATE TABLE DefenderExclusions (exclusion_type TEXT, value TEXT,
            source TEXT, key_path TEXT, last_written TEXT, time_basis TEXT,
            parsed_at TEXT);
        CREATE TABLE SecurityPosture (setting TEXT, value_raw TEXT,
            value_decoded TEXT, default_value TEXT, assessment TEXT,
            meaning TEXT, key_path TEXT, last_written TEXT, time_basis TEXT,
            parsed_at TEXT);
        CREATE TABLE file_exts (user_name TEXT, extension TEXT,
            choice_type TEXT, progid TEXT, key_path TEXT, last_written TEXT,
            time_basis TEXT, parsed_at TEXT);
        CREATE TABLE clsid_inprocserver32 (hive TEXT, key_path TEXT,
            name TEXT, data TEXT, data_decoded TEXT, type TEXT,
            user_name TEXT, parsed_at TEXT);
        CREATE TABLE FeatureUsage (user_name TEXT, usage_type TEXT,
            program TEXT, count INTEGER, key_path TEXT, last_written TEXT,
            time_basis TEXT, parsed_at TEXT);
        CREATE TABLE app_permissions (capability TEXT, app TEXT, user_name TEXT,
            packaged INTEGER, permission TEXT, last_used_start TEXT, last_used_stop TEXT,
            key_path TEXT, last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE CompatibilityAssistant (user_name TEXT, program_path TEXT,
            blob_size INTEGER, key_path TEXT, last_written TEXT,
            time_basis TEXT, parsed_at TEXT);
        CREATE TABLE OpenSaveMRU (subkey TEXT, name TEXT, type TEXT,
            file_path TEXT, file_name TEXT, extension TEXT, drive_letter TEXT,
            access_date TEXT, key_last_write TEXT, row_data TEXT,
            parsed_at TEXT, user_name TEXT);
        CREATE TABLE ConnectedDevices (device_type TEXT, device_id TEXT,
            friendly_name TEXT, details TEXT, key_path TEXT,
            last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE MountPoints2 (user_name TEXT, mount_id TEXT,
            mount_type TEXT, key_path TEXT, last_written TEXT,
            time_basis TEXT, parsed_at TEXT);
        CREATE TABLE OfficeDocuments (user_name TEXT, application TEXT,
            version TEXT, kind TEXT, document TEXT, raw TEXT, key_path TEXT,
            last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE system_configuration (setting TEXT, value_raw TEXT,
            value_decoded TEXT, area TEXT, meaning TEXT, key_path TEXT,
            last_written TEXT, time_basis TEXT, parsed_at TEXT);
        CREATE TABLE system_environment (name TEXT, value TEXT,
            value_decoded TEXT, key_path TEXT, last_written TEXT,
            time_basis TEXT, parsed_at TEXT);
        CREATE TABLE SystemServices (service_name TEXT, display_name TEXT,
            description TEXT, image_path TEXT, start_type TEXT, service_type TEXT,
            error_control TEXT, status TEXT, timestamp TEXT);
    """, {
        "UserProfiles": [
            {"user_sid": "S-1-5-21-111-222-333-1001", "username": "Alice",
             "profile_path": "", "profile_image_path": "", "profile_loaded": "1",
             "timestamp": ""}],
        "UserAccounts": [
            {"user_sid": "S-1-5-21-111-222-333-1001 (PC\\Alice)", "rid": 1001,
             "username": "Alice", "display_name": "Alice", "full_name": "",
             "comment": "", "account_type": "Local user", "well_known": "",
             "account_enabled": 1, "account_flags": "", "last_logon":
             "2026-06-12 19:30:00", "password_last_set": "2026-01-02 08:00:00",
             "account_expires": "", "last_incorrect_password":
             "2026-06-12 09:55:00", "login_count": 42, "bad_password_count": 6,
             "profile_path": "", "profile_loaded": 1, "source": "SAM",
             "parsed_at": ""},
            {"user_sid": "S-1-5-21-111-222-333-1002 (PC\\Bob)", "rid": 1002,
             "username": "Bob", "display_name": "Bob", "full_name": "",
             "comment": "", "account_type": "Local user", "well_known": "",
             "account_enabled": 0, "account_flags": "", "last_logon": "",
             "password_last_set": "", "account_expires": "",
             "last_incorrect_password": "", "login_count": 0,
             "bad_password_count": 0, "profile_path": "", "profile_loaded": 0,
             "source": "SAM", "parsed_at": ""}],
        "audit_policy": [
            {"name": "Logon", "key_path": "Policy\\PolAdtEv", "decoded":
             "Success and Failure", "raw_hex": "", "raw_size": 0,
             "last_write": "", "note": "", "parsed_at": ""},
            {"name": "Logoff", "key_path": "Policy\\PolAdtEv", "decoded":
             "Success", "raw_hex": "", "raw_size": 0, "last_write": "",
             "note": "", "parsed_at": ""}],
        "UserAssist": [
            {"program_path": "C:\\Apps\\notepad.exe", "run_count": 3,
             "last_execution": "2026-06-12 10:00:00", "focus_count": 0,
             "focus_time": 0, "user_sid": "S-1-5-21-111-222-333-1001", "timestamp": ""},
            {"program_path": "C:\\Apps\\ghost.exe", "run_count": 5,
             "last_execution": "", "focus_count": 0, "focus_time": 0,
             "user_sid": "S-1-5-21-111-222-333-1001", "timestamp": ""}],
        "BAM": [
            {"subkey": "", "name": "", "row_data": "", "type": "",
             "app_name": "Version", "process_path": "", "sid": "S-1-5-18",
             "last_execution": "", "execution_flags": "", "parsed_at": ""},
            {"subkey": "", "name": "", "row_data": "", "type": "",
             "app_name": "chrome.exe", "process_path": "C:\\Apps\\chrome.exe",
             "sid": "S-1-5-21-111-222-333-1001", "last_execution": "2026-06-12 11:30:00",
             "execution_flags": "", "parsed_at": ""}],
        # Three rows on purpose: a bag whose view kind is unknown - an
        # older case, or a key with no NodeSlot - and one of each kind, so the
        # extractor's three branches are all reached. Before this the fixture
        # had no bag_views column at all and two of them never ran.
        "Shellbags": [
            # user_name is the hive the row was read from - the person key a
            # multi-profile machine needs (user_identity.USER_NAME_TABLES).
            {"file_name": "Secret", "parent_path": "C:\\Users\\Alice\\Documents",
             "accessed_date": "2026-06-12 13:30:00", "modified_date": "",
             "created_date": "", "registry_path": "", "bag_views": None,
             "user_name": "Alice"},
            {"file_name": "Reports", "parent_path": "C:\\Users\\Alice\\Documents",
             "accessed_date": "2026-06-12 13:31:00", "modified_date": "",
             "created_date": "", "registry_path": "", "bag_views": "Shell",
             "user_name": "Alice"},
            {"file_name": "Exports", "parent_path": "C:\\Users\\Alice\\Documents",
             "accessed_date": "2026-06-12 13:32:00", "modified_date": "",
             "created_date": "", "registry_path": "", "bag_views": "ComDlg",
             "user_name": "Alice"}],
        "USBDevices": [
            {"device_id": "USB\\VID_1234", "description": "Kingston",
             "manufacturer": "Kingston", "friendly_name": "Kingston DataTraveler",
             "last_connected": "2026-06-12 09:00:00"}],
        "InstalledSoftware": [
            {"display_name": "7-Zip", "display_version": "23.01",
             "publisher": "Igor Pavlov", "install_date": "20260601",
             "install_location": "", "uninstall_string": "", "timestamp": ""}],
        "Network_list": [
            {"subkey": "", "name": "", "data": "", "type": "",
             "network_name": "OfficeWiFi", "connection_date": "2026-06-12 08:00:00",
             "gateway_mac": "aa:bb", "is_hidden": "0"}],
        "MUICache": [
            {"app_path": "C:\\Apps\\paint.exe.FriendlyAppName", "app_name": "Paint",
             "file_extension": "", "parsed_at": ""},
            {"app_path": "C:\\Windows\\System32\\calc.exe", "app_name": "Calculator",
             "file_extension": "", "parsed_at": ""}],
        "TimeZoneInfo": [
            {"time_zone_name": "Egypt Standard Time", "standard_name": "",
             "daylight_name": "", "bias": "-120", "active_time_bias": "",
             "timestamp": ""}],
        "RecentDocs": [
            {"subkey": "main key", "name": "MRUListEx", "data": "b'\\x01\\x00'", "type": "REG_BINARY"},
            {"subkey": "main key", "name": "0", "data": "Budget.xlsx", "type": "REG_BINARY"},
            {"subkey": ".xlsx", "name": "0", "data": "Budget.xlsx", "type": "REG_BINARY"},
            {"subkey": "main key", "name": "1", "data": "Notes.txt", "type": "REG_BINARY"}],
        "AutoStartPrograms": [
            {"location": "HKCU Run", "program_name": "OneDrive",
             "command": "C:\\Users\\Alice\\AppData\\Local\\Microsoft\\OneDrive\\OneDrive.exe",
             "startup_state": "enabled", "disabled_at": "", "timestamp": ""},
            {"location": "HKLM Run", "program_name": "Sketchy",
             "command": "C:\\Users\\Alice\\AppData\\Roaming\\evil.exe",
             "startup_state": "unknown", "disabled_at": "", "timestamp": ""},
            # Switched off by the user. Reported as live persistence - and
            # escalated to suspicious for its user-writable path - until the
            # extractor started reading startup_state.
            {"location": "HKCU Run", "program_name": "Dormant",
             "command": "C:\\Users\\Alice\\AppData\\Roaming\\dormant.exe",
             "startup_state": "disabled", "disabled_at": "2026-02-14 02:11:00",
             "timestamp": ""}],
        # One row per new rule, each shaped to produce exactly one event. A
        # rule whose fixture yields nothing passes its test by finding nothing.
        "ScheduledTasks": [
            # %windir% is expanded from system_environment below, not from the
            # machine running the tests.
            {"task_path": "\\Microsoft\\Windows\\Demo\\Updater",
             "task_guid": "{1111}", "command": "%windir%\\system32\\demo.exe",
             "arguments": "/quiet", "working_dir": "", "run_context": "SYSTEM",
             "triggers_index": "", "task_registered": "2026-06-01 09:00:00",
             "last_run": "2026-06-02 09:00:00", "last_completed": "",
             "last_result": "0", "parsed_at": ""}],
        "DefenderExclusions": [
            {"exclusion_type": "Path", "value": "C:\\Tools\\imager",
             "source": "local", "key_path": "SOFTWARE\\...\\Exclusions\\Paths",
             "last_written": "2026-06-03 10:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        "SecurityPosture": [
            # Assessed 'changed', so the rule has something to fire on. A
            # machine at its defaults produces none, which is why this row
            # exists at all.
            {"setting": "EnableLUA", "value_raw": "0", "value_decoded": "disabled",
             "default_value": "1 / absent", "assessment": "changed",
             "meaning": "UAC is switched off", "key_path": "SOFTWARE\\...\\System",
             "last_written": "2026-06-04 11:00:00",
             "time_basis": "value (txn log)", "parsed_at": ""},
            # At its default: must NOT produce an event.
            {"setting": "SaveZoneInformation", "value_raw": "1",
             "value_decoded": "enabled", "default_value": "1 / absent",
             "assessment": "default", "meaning": "", "key_path": "",
             "last_written": "", "time_basis": "", "parsed_at": ""}],
        "file_exts": [
            {"user_name": "Alice", "extension": ".txt",
             "choice_type": "UserChoice", "progid": "Notepad.exe",
             "key_path": "", "last_written": "2026-06-05 12:00:00",
             "time_basis": "key upper bound", "parsed_at": ""},
            # OpenWithList is the "Open with" menu, not the handler in force.
            # Counting it would report every listed program as a choice.
            {"user_name": "Alice", "extension": ".txt",
             "choice_type": "OpenWithList", "progid": "wordpad.exe",
             "key_path": "", "last_written": "", "time_basis": "",
             "parsed_at": ""}],
        "clsid_inprocserver32": [
            {"hive": "HKCU", "key_path": "Software\\Classes\\CLSID",
             "name": "{2222}!(Default)",
             "data": "C:\\Users\\Alice\\AppData\\Local\\app\\ext.dll",
             "data_decoded": "", "type": "REG_SZ", "user_name": "Alice",
             "parsed_at": ""},
            # ThreadingModel lives in the same key and is not a library path.
            {"hive": "HKCU", "key_path": "Software\\Classes\\CLSID",
             "name": "{2222}!ThreadingModel", "data": "Apartment",
             "data_decoded": "", "type": "REG_SZ", "user_name": "Alice",
             "parsed_at": ""}],
        "FeatureUsage": [
            {"user_name": "Alice", "usage_type": "AppLaunch",
             "program": "notepad.exe", "count": 7, "key_path": "",
             "last_written": "2026-06-06 13:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        # round MX42 LO6: a user's camera use, the machine's location use, and
        # a microphone consent never used (no event).
        "app_permissions": [
            {"capability": "webcam", "app": "C:\\Apps\\meet.exe", "user_name": "Alice",
             "packaged": 0, "permission": "Allow", "last_used_start": "2026-06-12 09:05:00",
             "last_used_stop": "2026-06-12 09:41:00", "key_path": ""},
            {"capability": "location", "app": "C:\\Program Files\\Maps\\mapsvc.exe", "user_name": "",
             "packaged": 0, "permission": "Allow", "last_used_start": "2026-06-10 08:00:00",
             "last_used_stop": "2026-06-10 08:00:05", "key_path": ""},
            {"capability": "microphone", "app": "C:\\Apps\\meet.exe", "user_name": "Alice",
             "packaged": 0, "permission": "Allow", "last_used_start": "", "last_used_stop": "",
             "key_path": ""},
            {"capability": "contacts", "app": "C:\\Apps\\meet.exe", "user_name": "Alice",
             "packaged": 0, "permission": "Allow", "last_used_start": "2026-06-12 09:00:00",
             "last_used_stop": "", "key_path": ""},
        ],
        "CompatibilityAssistant": [
            {"user_name": "Alice", "program_path": "C:\\Tools\\legacy.exe",
             "blob_size": 24, "key_path": "",
             "last_written": "2026-06-07 14:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        "OpenSaveMRU": [
            {"subkey": "txt", "name": "0", "type": "REG_BINARY",
             "file_path": "C:\\Users\\Alice\\Documents", "file_name": "notes.txt",
             "extension": "txt", "drive_letter": "C:", "access_date": "",
             "key_last_write": "2026-06-08 15:00:00", "row_data": "",
             "parsed_at": "", "user_name": "Alice"}],
        "ConnectedDevices": [
            {"device_type": "Bluetooth", "device_id": "BTHENUM\\DEV_1",
             "friendly_name": "Alice's Headset", "details": "",
             "key_path": "", "last_written": "2026-06-09 16:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        # E: and C: and the second GUID are internal; F: and the first GUID
        # are the USB stick's (USBStorageVolumes); one share.
        "MountPoints2": [
            {"user_name": "Alice", "mount_id": "E", "mount_type": "drive letter",
             "key_path": "", "last_written": "2026-06-10 17:00:00",
             "time_basis": "key upper bound", "parsed_at": ""},
            {"user_name": "Alice", "mount_id": "C", "mount_type": "drive letter",
             "key_path": "", "last_written": "2026-06-10 17:00:00",
             "time_basis": "key upper bound", "parsed_at": ""},
            {"user_name": "Alice", "mount_id": "F", "mount_type": "drive letter",
             "key_path": "", "last_written": "2026-06-10 17:00:00",
             "time_basis": "key upper bound", "parsed_at": ""},
            {"user_name": "Alice", "mount_id": "{aaaa1111-0000-0000-0000-000000000001}", "mount_type": "volume GUID",
             "key_path": "", "last_written": "2026-06-10 17:00:00",
             "time_basis": "key upper bound", "parsed_at": ""},
            {"user_name": "Alice", "mount_id": "{bbbb2222-0000-0000-0000-000000000002}", "mount_type": "volume GUID",
             "key_path": "", "last_written": "2026-06-10 17:00:00",
             "time_basis": "key upper bound", "parsed_at": ""},
            {"user_name": "Alice", "mount_id": "##fileserver#finance", "mount_type": "network share",
             "key_path": "", "last_written": "2026-06-10 17:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        "USBStorageVolumes": [
            {"device_id": "Disk&Ven_Kingston&Prod_DT&Rev_1.00\0011", "volume_guid":
             "{AAAA1111-0000-0000-0000-000000000001}", "volume_name": "",
             "drive_letter": "F:", "parsed_at": ""}],
        "OfficeDocuments": [
            {"user_name": "Alice", "application": "Word", "version": "16.0",
             "kind": "File MRU", "document": "C:\\Users\\Alice\\report.docx",
             "raw": "", "key_path": "", "last_written": "2026-06-11 18:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        "system_configuration": [
            {"setting": "Favorites", "value_raw": "003A01...",
             "value_decoded": "2 pinned: Brave.lnk, Explorer.lnk",
             "area": "taskbar", "meaning": "", "key_path": "",
             "last_written": "2026-06-12 19:00:00",
             "time_basis": "key upper bound", "parsed_at": ""}],
        "system_environment": [
            {"name": "windir", "value": "%SystemRoot%",
             "value_decoded": "D:\\Windows", "key_path": "",
             "last_written": "", "time_basis": "", "parsed_at": ""}],
        "SystemServices": [
            {"service_name": "Dnscache", "display_name": "DNS Client", "description": "",
             "image_path": "C:\\Windows\\System32\\svchost.exe", "start_type": "2",
             "service_type": "", "error_control": "", "status": "", "timestamp": ""},
            {"service_name": "EvilSvc", "display_name": "Evil Service", "description": "",
             "image_path": "C:\\Users\\Alice\\AppData\\Roaming\\evilsvc.exe", "start_type": "2",
             "service_type": "", "error_control": "", "status": "", "timestamp": ""},
            {"service_name": "ManualSvc", "display_name": "Manual Service", "description": "",
             "image_path": "C:\\Users\\Alice\\AppData\\Roaming\\manual.exe", "start_type": "3",
             "service_type": "", "error_control": "", "status": "", "timestamp": ""}],
    })

    # Log_Claw.db -------------------------------------------------------
    _mk(str(d / "Log_Claw.db"), """
        CREATE TABLE SecurityLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, TaskCategory TEXT, EventDescription TEXT);
        CREATE TABLE SystemLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, EventDescription TEXT);
        CREATE TABLE ApplicationLogs (EventID INTEGER, Source TEXT, EventType TEXT,
            Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
            Keywords TEXT, EventDescription TEXT);
    """, {
        "SecurityLogs": [
            # interactive logon type 2 for Alice
            {"EventID": 4624, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 09:59:58", "ComputerName": "PC",
             "User": "Alice",
             "Keywords": "S-1-5-18,PC$,WG,0x3e7,S-1-5-21-111-222-333-1001,Alice,PC,0x5fc1d,2,User32,Negotiate,-,-,-,-,0,0x0,C:\\Windows\\System32\\winlogon.exe,-,-",
             "TaskCategory": "", "EventDescription": "An account was successfully logged on."},
            # process creation matching notepad within 5s of UserAssist
            {"EventID": 4688, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 10:00:02", "ComputerName": "PC",
             "User": "-",
             "Keywords": "S-1-5-21-111-222-333-1001,Alice,PC,0x5fc1d,0x111,C:\\Apps\\notepad.exe,%%1936,0x30c,,S-1-0-0,-,-,0x0,C:\\Windows\\explorer.exe,S-1-16-8192",
             "TaskCategory": "", "EventDescription": "A new process has been created."},
            # logoff
            {"EventID": 4634, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 17:00:00", "ComputerName": "PC",
             "User": "Alice", "Keywords": "S-1-5-21-111-222-333-1001,Alice,PC,0x5fc1d,2",
             "TaskCategory": "", "EventDescription": "An account was logged off."},
            # account created (Bob) by SYSTEM
            {"EventID": 4720, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 12:30:00", "ComputerName": "PC",
             "User": "SYSTEM",
             "Keywords": "Bob,PC,S-1-5-21-111-222-333-1002,S-1-5-18,PC$,WORKGROUP,0x3e7,-",
             "TaskCategory": "", "EventDescription": "A user account was created."},
            # Alice added to Administrators by SYSTEM (leading-dummy style member)
            {"EventID": 4732, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 12:31:00", "ComputerName": "PC",
             "User": "SYSTEM",
             "Keywords": "-,S-1-5-21-111-222-333-1001,Administrators,Builtin,S-1-5-32-544,S-1-5-18,PC$,WORKGROUP,0x3e7,-",
             "TaskCategory": "", "EventDescription": "A member was added to a security-enabled local group."},
            # account changed (4738, leading-dummy layout)
            {"EventID": 4738, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 12:32:00", "ComputerName": "PC",
             "User": "SYSTEM",
             "Keywords": "-,Alice,PC,S-1-5-21-111-222-333-1001,S-1-5-18,PC$,WORKGROUP,0x3e7,-,-",
             "TaskCategory": "", "EventDescription": "A user account was changed."},
            # user-initiated logoff (4647). FOUR fields and no LogonType - that
            # is the real payload shape. It used to be written here with a fifth
            # field so it would survive parse_4634's "len >= 5" guard, which made
            # the test pass on a payload Windows never writes while every real
            # 4647 was silently dropped.
            {"EventID": 4647, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 16:59:00", "ComputerName": "PC",
             "User": "Alice", "Keywords": "S-1-5-21-111-222-333-1001,Alice,PC,0x5fc1d",
             "TaskCategory": "", "EventDescription": "User initiated logoff."},

            # --- same-second logoff, written BEFORE its own logon ------------
            # Windows records the logoff in the same second as the logon, and the
            # row order inside that second is insertion order. A single-pass
            # builder that popped the open logon when it met the logoff threw
            # away EVERY logoff on a real case (10 of 10), so no session closed
            # and each was reported with a fabricated multi-hour duration. These
            # two rows, in this order, are that regression.
            {"EventID": 4634, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 18:00:00", "ComputerName": "PC",
             "User": "Alice", "Keywords": "S-1-5-21-111-222-333-1001,Alice,PC,0xaaa01,2",
             "TaskCategory": "", "EventDescription": "An account was logged off."},
            {"EventID": 4624, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 18:00:00", "ComputerName": "PC",
             "User": "Alice",
             "Keywords": "S-1-5-18,PC$,WG,0x3e7,S-1-5-21-111-222-333-1001,Alice,PC,0xaaa01,2,User32,Negotiate,-,-,-,-,0,0x0,C:\\Windows\\System32\\winlogon.exe,-,-",
             "TaskCategory": "", "EventDescription": "An account was successfully logged on."},

            # --- Windows' duplicate logon -----------------------------------
            # Every interactive logon is written twice with different LogonIds.
            # Both rows must collapse into ONE activity (aggregate_count 2) and
            # ONE session, not two identical cards at the same second.
            {"EventID": 4624, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 19:30:00", "ComputerName": "PC",
             "User": "Alice",
             "Keywords": "S-1-5-18,PC$,WG,0x3e7,S-1-5-21-111-222-333-1001,Alice,PC,0xbbb01,2,User32,Negotiate,-,-,-,-,0,0x0,C:\\Windows\\System32\\winlogon.exe,-,-",
             "TaskCategory": "", "EventDescription": "An account was successfully logged on."},
            {"EventID": 4624, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 19:30:00", "ComputerName": "PC",
             "User": "Alice",
             "Keywords": "S-1-5-18,PC$,WG,0x3e7,S-1-5-21-111-222-333-1001,Alice,PC,0xbbb02,2,User32,Negotiate,-,-,-,-,0,0x0,C:\\Windows\\System32\\winlogon.exe,-,-",
             "TaskCategory": "", "EventDescription": "An account was successfully logged on."},

            # Workstation unlock (logon type 7) inside the 19:30 session. It must
            # attach to that session, never open an overlapping one of its own.
            {"EventID": 4624, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 20:15:00", "ComputerName": "PC",
             "User": "Alice",
             "Keywords": "S-1-5-18,PC$,WG,0x3e7,S-1-5-21-111-222-333-1001,Alice,PC,0xccc01,7,User32,Negotiate,-,-,-,-,0,0x0,C:\\Windows\\System32\\winlogon.exe,-,-",
             "TaskCategory": "", "EventDescription": "An account was successfully logged on."},

            # A service pseudo-account logging on interactively (type 2). DWM-1
            # and UMFD-* do this constantly; they are not people and must never
            # open a session or produce a "signed in" activity.
            {"EventID": 4624, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 09:00:00", "ComputerName": "PC",
             "User": "DWM-1",
             "Keywords": "S-1-5-18,PC$,WG,0x3e7,S-1-5-90-0-1,DWM-1,Window Manager,0x23a30,2,User32,Negotiate,-,-,-,-,0,0x0,C:\\Windows\\System32\\winlogon.exe,-,-",
             "TaskCategory": "", "EventDescription": "An account was successfully logged on."},
        ] + [
            # Six failed sign-ins for one account within one hour -> the burst
            # escalates to 'suspicious' rather than reporting six attempts.
            # TargetUserSid is S-1-0-0 on a failure: nothing was logged on.
            # Placed in the minutes BEFORE the 09:59:58 logon, so the session
            # that followed can report what preceded it.
            {"EventID": 4625, "Source": "", "EventType": "", "Category": "",
             "EventTimestampUTC": "2026-06-12 09:5{}:00".format(i),
             "ComputerName": "PC", "User": "-",
             "Keywords": ("S-1-5-18,PC$,WG,0x3e7,S-1-0-0,Alice,PC,0xC000006D,"
                          "%%2313,0xC000006A,2,User32,Negotiate,PC,-,-"),
             "TaskCategory": "", "EventDescription": "An account failed to log on."}
            for i in range(6)
        ],
        "SystemLogs": [
            {"EventID": 7045, "Source": "Service Control Manager", "EventType": "Information",
             "Category": "None", "EventTimestampUTC": "2026-06-12 08:30:00",
             "ComputerName": "PC", "User": "Carol", "Keywords": "N/A",
             "EventDescription": "A service was installed in the system."},
            {"EventID": 1, "Source": "Microsoft-Windows-Kernel-General", "EventType": "Information",
             "Category": "", "EventTimestampUTC": "2026-06-12 12:00:00",
             "ComputerName": "PC", "User": "", "Keywords": "",
             "EventDescription": "Description not available"},
            {"EventID": 7040, "Source": "Service Control Manager", "EventType": "Information",
             "Category": "None", "EventTimestampUTC": "2026-06-12 08:31:00",
             "ComputerName": "PC", "User": "Carol", "Keywords": "N/A",
             "EventDescription": "The start type of the service was changed."},
            # Winlogon's own sign-in / sign-out notifications. Note User and
            # Keywords are both 'N/A' - exactly as a real case records them, so
            # these events must resolve to an EMPTY actor, never to the only
            # profile on the machine.
            {"EventID": 7001, "Source": "Microsoft-Windows-Winlogon",
             "EventType": "Information", "Category": "",
             "EventTimestampUTC": "2026-06-12 07:45:00", "ComputerName": "PC",
             "User": "N/A", "Keywords": "N/A",
             "EventDescription": "The service started successfully."},
            {"EventID": 7002, "Source": "Microsoft-Windows-Winlogon",
             "EventType": "Information", "Category": "",
             "EventTimestampUTC": "2026-06-12 21:10:00", "ComputerName": "PC",
             "User": "N/A", "Keywords": "N/A",
             "EventDescription": "Description not available"},
            # Boot (6005) and clean shutdown (6006). 6005 was never read, so a
            # rule titled "Computer started or shut down" only ever reported
            # shutdowns and the machine never appeared to come on.
            {"EventID": 6005, "Source": "EventLog", "EventType": "Information",
             "Category": "", "EventTimestampUTC": "2026-06-12 07:40:00",
             "ComputerName": "PC", "User": "N/A", "Keywords": "N/A",
             "EventDescription": "The Event log service was started."},
            {"EventID": 6006, "Source": "EventLog", "EventType": "Information",
             "Category": "", "EventTimestampUTC": "2026-06-12 21:15:00",
             "ComputerName": "PC", "User": "N/A", "Keywords": "N/A",
             "EventDescription": "The Event log service was stopped."},
        ],
        "ApplicationLogs": [
            {"EventID": 1001, "Source": "Windows Error Reporting", "EventType": "Information",
             "Category": "", "EventTimestampUTC": "2026-06-12 15:10:00",
             "ComputerName": "PC", "User": "Alice",
             "Keywords": "1234,5,APPCRASH,Not available,0,winword.exe,16.0,,ntdll.dll",
             "EventDescription": "Fault bucket, application error."},
            # User Profile Service profile load / unload - the same moments as
            # Winlogon 7001/7002 from a different provider, used only to
            # corroborate those (1531 within 120s of the 7001 above).
            {"EventID": 1531, "Source": "Microsoft-Windows-User Profiles Service",
             "EventType": "Information", "Category": "",
             "EventTimestampUTC": "2026-06-12 07:45:02", "ComputerName": "PC",
             "User": "N/A", "Keywords": "N/A",
             "EventDescription": "Description not available"},
            {"EventID": 1532, "Source": "Microsoft-Windows-User Profiles Service",
             "EventType": "Information", "Category": "",
             "EventTimestampUTC": "2026-06-12 21:10:03", "ComputerName": "PC",
             "User": "N/A", "Keywords": "N/A",
             "EventDescription": "Description not available"},
        ],
    })

    # prefetch_data.db --------------------------------------------------
    _mk(str(d / "prefetch_data.db"), """
        CREATE TABLE prefetch_data (filename TEXT, executable_name TEXT, hash TEXT,
            run_count INTEGER, last_executed TEXT, run_times TEXT, volumes TEXT,
            directories TEXT, resources TEXT, created_on TEXT, modified_on TEXT,
            accessed_on TEXT);
    """, {
        "prefetch_data": [
            {"filename": "NOTEPAD.EXE-123.pf", "executable_name": "NOTEPAD.EXE",
             "hash": "123", "run_count": 3, "last_executed": "2026-06-12 10:00:00",
             "run_times": '["2026-06-12 10:00:00", "2026-06-11 09:00:00"]',
             "volumes": "", "directories": "", "resources": "",
             "created_on": "", "modified_on": "", "accessed_on": ""}],
    })

    # USN_journal.db ----------------------------------------------------
    _mk(str(d / "USN_journal.db"), """
        CREATE TABLE journal_events (volume_letter TEXT, filename TEXT, usn INTEGER,
            major_version INTEGER, frn TEXT, parent_frn TEXT, timestamp TEXT,
            reason TEXT, source_info TEXT, security_id TEXT, file_attributes TEXT,
            record_length INTEGER, parsed_at TEXT);
    """, {
        "journal_events": _usn_rows(),
    })

    # mft_usn_correlated_analysis.db -----------------------------------
    _mk(str(d / "mft_usn_correlated_analysis.db"), """
        CREATE TABLE mft_usn_correlated (mft_record_number INTEGER, fn_filename TEXT,
            reconstructed_path TEXT, is_deleted INTEGER, usn_reason TEXT,
            usn_timestamp TEXT, si_creation_time TEXT, si_modification_time TEXT);
    """, {
        "mft_usn_correlated": [
            {"mft_record_number": 100, "fn_filename": "report.docx",
             "reconstructed_path": "./Users/Alice/Documents/report.docx",
             "is_deleted": 0, "usn_reason": "", "usn_timestamp": "",
             "si_creation_time": "", "si_modification_time": ""},
            {"mft_record_number": 200, "fn_filename": "kernel32.dll",
             "reconstructed_path": "./Windows/System32/kernel32.dll",
             "is_deleted": 0, "usn_reason": "", "usn_timestamp": "",
             "si_creation_time": "", "si_modification_time": ""},
            # copy signature IN a user document area -> should be detected
            {"mft_record_number": 300, "fn_filename": "movie.mp4",
             "reconstructed_path": "./Users/Alice/Downloads/movie.mp4",
             "is_deleted": 0, "usn_reason": "", "usn_timestamp": "",
             "si_creation_time": "2026-06-12 14:00:00",
             "si_modification_time": "2026-05-01 08:00:00"},
            # copy signature in WinSxS (system) -> must be EXCLUDED
            {"mft_record_number": 400, "fn_filename": "sys.dll",
             "reconstructed_path": "./Windows/WinSxS/x/sys.dll",
             "is_deleted": 0, "usn_reason": "", "usn_timestamp": "",
             "si_creation_time": "2026-06-12 14:00:00",
             "si_modification_time": "2026-05-01 08:00:00"},
            # rename-chain file (frn 500) in Alice's Documents
            {"mft_record_number": 500, "fn_filename": "c.txt",
             "reconstructed_path": "./Users/Alice/Documents/c.txt",
             "is_deleted": 0, "usn_reason": "", "usn_timestamp": "",
             "si_creation_time": "", "si_modification_time": ""},
        ],
    })

    # amcache.db --------------------------------------------------------
    _mk(str(d / "amcache.db"), """
        CREATE TABLE InventoryApplication (id TEXT, name TEXT, publisher TEXT,
            install_date TEXT, root_dir_path TEXT, parsed_at TEXT);
        CREATE TABLE InventoryApplicationFile (id TEXT, name TEXT,
            lower_case_long_path TEXT, publisher TEXT, version TEXT,
            link_date TEXT, parsed_at TEXT);
        CREATE TABLE InventoryApplicationShortcut (id TEXT, shortcut_path TEXT,
            shortcut_target_path TEXT, parsed_at TEXT);
        CREATE TABLE InventoryDriverBinary (id TEXT, driver_name TEXT,
            driver_signed TEXT, driver_last_write_time TEXT, parsed_at TEXT);
        CREATE TABLE InventoryDevicePnp (id TEXT, class TEXT, model TEXT, parsed_at TEXT);
        CREATE TABLE InventoryMiscellaneousUser (id TEXT, user_name TEXT,
            user_sid TEXT, user_type TEXT, parsed_at TEXT);
    """, {
        "InventoryApplicationFile": [
            {"id": "1", "name": "sevenzip.exe",
             "lower_case_long_path": "c:\\program files\\7-zip\\7z.exe",
             "publisher": "Igor Pavlov", "version": "23", "link_date": "02/13/1977 00:06:50",
             "parsed_at": ""},
            {"id": "2", "name": "svc.exe",
             "lower_case_long_path": "c:\\windows\\system32\\svc.exe",
             "publisher": "MS", "version": "1", "link_date": "", "parsed_at": ""}],
        "InventoryApplicationShortcut": [
            {"id": "1", "shortcut_path": "c:\\users\\alice\\desktop\\game.lnk",
             "shortcut_target_path": "c:\\games\\game.exe", "parsed_at": ""}],
        "InventoryDriverBinary": [
            {"id": "1", "driver_name": "nicedriver.sys", "driver_signed": "1",
             "driver_last_write_time": "2026-06-10 00:00:00", "parsed_at": ""},
            {"id": "2", "driver_name": "evil.sys", "driver_signed": "0",
             "driver_last_write_time": "2026-06-11 00:00:00", "parsed_at": ""}],
        "InventoryDevicePnp": [
            {"id": "1", "class": "USB", "model": "Kingston DT", "parsed_at": ""},
            {"id": "2", "class": "processor", "model": "Intel", "parsed_at": ""}],
        "InventoryMiscellaneousUser": [
            {"id": "1", "user_name": "Alice", "user_sid": "S-1-5-21-111-222-333-1001",
             "user_type": "", "parsed_at": ""}],
    })

    # LnkDB.db ----------------------------------------------------------
    _mk(str(d / "LnkDB.db"), """
        CREATE TABLE LNK_Files (Source_Name TEXT, Source_Path TEXT,
            Local_Path TEXT, Time_Access TEXT, Time_Modification TEXT,
            Volume_Type TEXT, Network_Share_Name TEXT);
        CREATE TABLE Automatic_JumpLists (Source_Name TEXT, Source_Path TEXT,
            AppDesc TEXT, Local_Path TEXT, Time_Access TEXT);
        CREATE TABLE Custom_JumpLists (entry_id INTEGER, Source_Name TEXT,
            Source_Path TEXT, AppDesc TEXT, Local_Path TEXT, Time_Access TEXT);
    """, {
        # Source_Path is where the shortcut itself lives: the profile folder it
        # sits in names its owner. The table had no Volume_Type or
        # Network_Share_Name here, which the extractor selects, so the LNK
        # query failed and this row never produced an event.
        "LNK_Files": [
            {"Source_Name": "budget.lnk",
             "Source_Path": "C:\\Users\\Alice\\AppData\\Roaming\\Microsoft\\Windows\\Recent\\budget.lnk",
             "Local_Path": "C:\\Users\\Alice\\Documents\\budget.xlsx",
             "Time_Access": "2026-06-12 10:30:00", "Time_Modification": "",
             "Volume_Type": "Fixed", "Network_Share_Name": ""}],
        "Custom_JumpLists": [
            {"entry_id": 1, "Source_Name": "Windows Terminal",
             "Source_Path": "C:\\Users\\Alice\\AppData\\Roaming\\Microsoft\\Windows\\Recent\\CustomDestinations\\1a.customDestinations-ms",
             "AppDesc": "Windows Terminal",
             "Local_Path": "C:\\Users\\Alice\\project\\notes.txt",
             "Time_Access": "2026-06-12 11:00:00"}],
    })

    # srum_data.db ------------------------------------------------------
    _mk(str(d / "srum_data.db"), """
        CREATE TABLE srum_application_usage (id INTEGER, timestamp TEXT, app_name TEXT,
            app_path TEXT, user_sid TEXT, user_name TEXT, foreground_cycle_time INTEGER,
            background_cycle_time INTEGER, face_time INTEGER);
        CREATE TABLE srum_network_data_usage (id INTEGER, timestamp TEXT, app_name TEXT,
            app_path TEXT, user_sid TEXT, bytes_sent INTEGER, bytes_received INTEGER);
        CREATE TABLE srum_network_connectivity (id INTEGER, timestamp TEXT, app_name TEXT,
            app_path TEXT, user_sid TEXT, user_name TEXT, interface_luid TEXT,
            l2_profile_id TEXT, l2_profile_flags TEXT, connected_time TEXT,
            connect_start_time TEXT);
    """, {
        "srum_network_connectivity": [
            {"id": 1, "timestamp": "2026-06-12 08:00:00", "app_name": "System",
             "app_path": "", "user_sid": "S-1-5-18", "user_name": "NT AUTHORITY\\SYSTEM",
             "interface_luid": "", "l2_profile_id": "", "l2_profile_flags": "",
             "connected_time": "5m 12s", "connect_start_time": "2026-06-12 08:00:00"}],
    })

    # browser_analysis.db ------------------------------------------------
    # Only the tables the browser extractors read. Shaped to exercise each
    # rule exactly once, including the history gap, which a real case may well
    # not contain - the one in the case this was built against had no
    # corroborating activity inside it, so the rule correctly produced nothing
    # and could not be proven to work from real data alone.
    _mk(str(d / "browser_analysis.db"), """
        CREATE TABLE browser_network_predictor (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, user_text TEXT,
            url_id INTEGER, hit_count INTEGER, miss_count INTEGER);
        CREATE TABLE browser_top_sites (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, url TEXT,
            title TEXT, url_rank INTEGER);
        CREATE TABLE browser_reading_list (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, title TEXT,
            url TEXT, date_added TEXT, date_last_opened TEXT, read_status TEXT);
        CREATE TABLE browser_history (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, url TEXT,
            title TEXT, visit_count INTEGER, typed_count INTEGER,
            last_visit_time TEXT, visit_time TEXT, transition TEXT,
            from_visit_url TEXT, visit_id TEXT);
        CREATE TABLE browser_downloads (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT,
            target_path TEXT, source_url TEXT, referrer TEXT, tab_url TEXT,
            received_bytes INTEGER, total_bytes INTEGER, start_time TEXT,
            end_time TEXT, danger_type INTEGER, interrupt_reason TEXT,
            state INTEGER, opened INTEGER, mime_type TEXT, download_id TEXT);
        CREATE TABLE browser_preferences (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT,
            setting_key TEXT, setting_value TEXT, category TEXT);
        CREATE TABLE browser_extensions (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT,
            extension_id TEXT, name TEXT, version TEXT, description TEXT,
            permissions TEXT, install_time TEXT, from_webstore INTEGER,
            state INTEGER, manifest_path TEXT);
        CREATE TABLE browser_credentials (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT,
            origin_url TEXT, action_url TEXT, username_element TEXT,
            username_value TEXT, password_element TEXT,
            password_encrypted_b64 TEXT, encryption_version TEXT,
            signon_realm TEXT, date_created TEXT, date_last_used TEXT,
            date_password_modified TEXT, times_used INTEGER, blacklisted INTEGER);
        CREATE TABLE browser_payments (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT, kind TEXT,
            name_on_card TEXT, last_four TEXT, network TEXT,
            expiration_month TEXT, expiration_year TEXT, bank_name TEXT,
            card_number_encrypted_b64 TEXT, encryption_version TEXT,
            billing_address_id TEXT, nickname TEXT, use_count INTEGER,
            use_date TEXT, date_modified TEXT);
        CREATE TABLE browser_cookies (browser TEXT, vendor TEXT, user_name TEXT,
            sid TEXT, profile TEXT, source_path TEXT, parsed_at TEXT,
            host_key TEXT, name TEXT, path TEXT, creation_time TEXT,
            expires_time TEXT, last_access_time TEXT, is_secure INTEGER,
            is_httponly INTEGER, is_persistent INTEGER, samesite TEXT,
            source_scheme TEXT, has_expires INTEGER, encrypted_value_b64 TEXT,
            encryption_version TEXT);
    """, {
        # Two browsing days either side of a four-day silence.
        # round MX42 LO6: the predictor, top sites and the reading list.
        "browser_network_predictor": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "user_text": "intra", "url_id": 1, "hit_count": 3, "miss_count": 0},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "user_text": "payroll export", "url_id": 2, "hit_count": 0, "miss_count": 2},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "user_text": "", "url_id": 3, "hit_count": 0, "miss_count": 0},
        ],
        "browser_top_sites": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "url": "https://mail.example.com/inbox", "title": "Mail", "url_rank": 1},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "url": "https://intranet.example.com/", "title": "Intranet", "url_rank": 0},
        ],
        "browser_reading_list": [
            {"browser": "Edge", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "title": "Guide", "url": "https://docs.example.org/guide",
             "date_added": "2026-06-11 10:15:00", "date_last_opened": "", "read_status": "unread"},
        ],
        "browser_history": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001",
             "user_name": "Alice", "url": "https://example.test/a", "title": "A",
             "visit_count": 2, "typed_count": 1, "visit_time": "2026-06-10 09:15:00",
             "last_visit_time": "2026-06-10 09:15:00", "transition": "link"},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001",
             "user_name": "Alice", "url": "https://other.test/b", "title": "B",
             "visit_count": 1, "typed_count": 0, "visit_time": "2026-06-10 11:00:00",
             "last_visit_time": "2026-06-10 11:00:00", "transition": "typed"},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001",
             "user_name": "Alice", "url": "https://example.test/c", "title": "C",
             "visit_count": 1, "typed_count": 0, "visit_time": "2026-06-15 08:00:00",
             "last_visit_time": "2026-06-15 08:00:00", "transition": "link"}],
        # ...contradicted by a cookie written inside the gap.
        "browser_cookies": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001",
             "user_name": "Alice", "host_key": "quiet.test", "name": "sid",
             "path": "/", "creation_time": "2026-06-12 13:00:00",
             "encrypted_value_b64": "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo="}],
        "browser_downloads": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001",
             "user_name": "Alice", "target_path": "C:\\Users\\Alice\\Downloads\\report.pdf",
             "source_url": "https://files.test/report.pdf", "referrer": "",
             "received_bytes": 1024, "total_bytes": 1024,
             "start_time": "2026-06-10 10:00:00", "danger_type": 0,
             "interrupt_reason": "", "state": 1, "mime_type": "application/pdf"},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001",
             "user_name": "Alice", "target_path": "C:\\Users\\Alice\\Downloads\\tool.exe",
             "source_url": "https://unknown.test/tool.exe", "referrer": "",
             "received_bytes": 10, "total_bytes": 2048,
             "start_time": "2026-06-10 10:05:00", "danger_type": 6,
             "interrupt_reason": "20", "state": 2, "mime_type": "application/x-msdownload"}],
        "browser_preferences": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "setting_key": "profile.exit_type",
             "setting_value": "Crashed", "category": "preferences"},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "setting_key": "savefile.default_directory",
             "setting_value": "D:\\Staging", "category": "preferences"},
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "setting_key": "sync.has_been_enabled",
             "setting_value": "true", "category": "preferences"},
            # Identity the rules must never read or echo.
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "setting_key": "account_info[0].email",
             "setting_value": "alice.secret@example.test", "category": "preferences"},
            # The clear-data dialog's state - NOT evidence anything was cleared.
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "profile": "Default", "setting_key": "browser.clear_data.browsing_history",
             "setting_value": "True", "category": "preferences"}],
        "browser_extensions": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "extension_id": "aaaabbbbccccdddd", "name": "Wide Reach",
             "version": "1.2", "permissions": '["<all_urls>", "webRequest"]',
             "install_time": "2026-06-09 12:00:00", "from_webstore": 0, "state": 1},
            # Store origin alone must NOT flag this one: no risky permission.
            {"browser": "Edge", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "extension_id": "eeeeffffgggghhhh", "name": "Harmless",
             "version": "3.0", "permissions": '["storage"]',
             "install_time": "2026-06-09 12:05:00", "from_webstore": 0, "state": 1}],
        "browser_credentials": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "origin_url": "https://mail.test/", "signon_realm": "https://mail.test/",
             "username_value": "alice.secret@example.test",
             "password_encrypted_b64": "dGhpcy1pcy1jaXBoZXJ0ZXh0LW5vdC1hLXBhc3N3b3Jk",
             "encryption_version": "v10", "date_created": "2026-06-01 09:00:00",
             "date_last_used": "2026-06-10 09:20:00", "times_used": 4,
             "blacklisted": 0}],
        "browser_payments": [
            {"browser": "Chrome", "sid": "S-1-5-21-111-222-333-1001", "user_name": "Alice",
             "kind": "card", "name_on_card": "A SECRET NAME", "last_four": "4242",
             "network": "visa", "card_number_encrypted_b64": "Y2lwaGVydGV4dC1jYXJkLW51bWJlcg==",
             "use_count": 1, "use_date": "2026-06-10 09:30:00"}],
    })

    # ai_agents.db ---------------------------------------------------------
    # Written by the real parser from session records shaped like the
    # agents' own (Artifacts_Collectors/tests/ai_agent_transcripts.py), so the
    # rules read exactly the rows a profile produces.
    from Artifacts_Collectors.AI_Agent_Claw import parse_users_root
    from Artifacts_Collectors.tests.ai_agent_transcripts import write_users
    parse_users_root(write_users(str(tmp_path / "agent_profiles")), str(d / "ai_agents.db"))

    return str(d)


def _usn_rows():
    rows = []
    usn = 1
    # 5 file creations in Alice's Documents (frn 100 -> record 100)
    for i in range(5):
        rows.append({"volume_letter": "C", "filename": "report{}.docx".format(i),
                     "usn": usn, "major_version": 2, "frn": "100", "parent_frn": "100",
                     "timestamp": "2026-06-12 13:00:0{}".format(i),
                     "reason": "FILE_CREATE | CLOSE", "source_info": "",
                     "security_id": "", "file_attributes": "", "record_length": 0,
                     "parsed_at": ""})
        usn += 1
    # a rename pair (old -> new)
    rows.append({"volume_letter": "C", "filename": "draft.txt", "usn": usn,
                 "major_version": 2, "frn": "100", "parent_frn": "100",
                 "timestamp": "2026-06-12 14:00:00", "reason": "RENAME_OLD_NAME",
                 "source_info": "", "security_id": "", "file_attributes": "",
                 "record_length": 0, "parsed_at": ""})
    usn += 1
    rows.append({"volume_letter": "C", "filename": "final.txt", "usn": usn,
                 "major_version": 2, "frn": "100", "parent_frn": "100",
                 "timestamp": "2026-06-12 14:00:01", "reason": "RENAME_NEW_NAME | CLOSE",
                 "source_info": "", "security_id": "", "file_attributes": "",
                 "record_length": 0, "parsed_at": ""})
    usn += 1
    # a soft delete: rename into $Recycle.Bin
    rows.append({"volume_letter": "C", "filename": "secret.doc", "usn": usn,
                 "major_version": 2, "frn": "300", "parent_frn": "300",
                 "timestamp": "2026-06-12 15:00:00", "reason": "RENAME_OLD_NAME",
                 "source_info": "", "security_id": "", "file_attributes": "",
                 "record_length": 0, "parsed_at": ""})
    usn += 1
    rows.append({"volume_letter": "C", "filename": "$R123456.doc", "usn": usn,
                 "major_version": 2, "frn": "300", "parent_frn": "300",
                 "timestamp": "2026-06-12 15:00:01", "reason": "RENAME_NEW_NAME | CLOSE",
                 "source_info": "", "security_id": "", "file_attributes": "",
                 "record_length": 0, "parsed_at": ""})
    usn += 1
    # pure noise row (should be skipped)
    rows.append({"volume_letter": "C", "filename": "x.tmp", "usn": usn,
                 "major_version": 2, "frn": "400", "parent_frn": "400",
                 "timestamp": "2026-06-12 16:00:00", "reason": "CLOSE",
                 "source_info": "", "security_id": "", "file_attributes": "",
                 "record_length": 0, "parsed_at": ""})
    usn += 1
    # a THREE-name rename chain for one file (frn 500 -> /Users/Alice/Documents)
    for old, new in (("a.txt", "b.txt"), ("b.txt", "c.txt")):
        rows.append({"volume_letter": "C", "filename": old, "usn": usn,
                     "major_version": 2, "frn": "500", "parent_frn": "500",
                     "timestamp": "2026-06-12 17:00:0{}".format(usn % 10),
                     "reason": "RENAME_OLD_NAME", "source_info": "",
                     "security_id": "", "file_attributes": "", "record_length": 0,
                     "parsed_at": ""})
        usn += 1
        rows.append({"volume_letter": "C", "filename": new, "usn": usn,
                     "major_version": 2, "frn": "500", "parent_frn": "500",
                     "timestamp": "2026-06-12 17:00:0{}".format(usn % 10),
                     "reason": "RENAME_NEW_NAME | CLOSE", "source_info": "",
                     "security_id": "", "file_attributes": "", "record_length": 0,
                     "parsed_at": ""})
        usn += 1
    return rows


# Round 11 browser rules fixture (kept in its own module).
from uba.tests._browser_rich_fixture import browser_rich_dir  # noqa: E402,F401
