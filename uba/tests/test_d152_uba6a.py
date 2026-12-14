"""Round D152-UBA6A (desktop 0.15.2, build #6 live test): each finding with a
test, on synthetic cases built on the shared fixture (conftest.artifacts_dir:
the system drive D:, the machine's zone Egypt, UTC+02:00).

  #1  red is for real risk (and the review): a file in a ProgramData folder
      only SYSTEM and administrators can write (Defender's own Platform
      folder, on the case's system drive) is not "user-writable"; a start-up
      entry whose program sits in an application's own folder in one
      person's profile (AppData Local or Roaming, then a vendor folder; a generic
      layout rule, never a list) is worth a look, notable, not red - only
      where the case itself records that folder as installed (an Uninstall
      entry or AmCache's application record; the re-review); Temp,
      Downloads, the Desktop, the Startup folder, AppData's root, a shared
      profile, a short name, a second path outside the vendor's folder (a
      relative '..' too), or a script host or library loader running a file
      from the profile stay red; a command is judged by its program and every
      argument but the log file a non-loader outside %windir% names after its
      own log switch; a short name path_geometry knows is read long; the
      Autorecover MOFs
      list is judged file by file. The rows are rated as the desktop's slim
      edition rates them. The vendors in these tests are made up.
  #2  every time a sentence says is said in the view's one zone: the stored
      descriptions of a case in a non-UTC zone, rendered as the window renders
      them (story_digest.in_zone, which the bridge's unfolded lists, Replay
      the day, one event's evidence and the folded story's members use; the
      folded story), hold no UTC time the stored words held; quoted words (a
      command) and a time with its own zone (Z, UTC) are kept byte for byte
  #4  the Workday's apps line says Time in front's figures as Time in front
      says them: seconds under a minute, "not active" only with no active use,
      and says what it leaves out (Windows' own helpers, the largest named);
      Explorer stays a helper (locked UBA-R3 tests) and is named there

(#3, an app's active time over the day's work time, is not changed here: the
locked D152-UBATIME3 promise P2 holds ruling B, a write with 10% or
more keyboard and mouse active for all of its time in front.)
"""
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

DAY = "2026-06-12"


# ----------------------------------------------------------------- helpers --
def _exec(path, sql, rows=()):
    conn = sqlite3.connect(str(path))
    if rows:
        conn.executemany(sql, rows)
    else:
        conn.executescript(sql)
    conn.commit()
    conn.close()


def _run(d):
    """The engine's rows of a case, as the desktop's slim edition rates them:
    Crow-Eye Sentinel's attribution pass (the full edition, present in this
    tree) re-rates start-up rows by its own holds, and is not run."""
    from unittest import mock
    from uba import edition
    from uba.engine.behavior_engine import BehaviorEngine
    eng = BehaviorEngine(str(d), disabled_rules=[])
    with mock.patch.object(edition, "is_slim", lambda: True):
        eng.run()
    timed = eng.store.query_events(page_size=20000)["events"]
    timeless = eng.store.query_events(filters={"timeless": True}, page_size=20000)["events"]
    out = []
    for e in timed + timeless:
        e = dict(e)
        if not isinstance(e.get("details"), dict):
            e["details"] = json.loads(e.get("details_json") or "{}")
        out.append(e)
    try:
        eng.close()
    except Exception:
        pass
    return out


def _of(events, rule):
    return [e for e in events if e["rule_id"] == rule]


def _task(d, name, command, run_as="Author", registered=DAY + " 09:00:00"):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO ScheduledTasks (task_path, task_guid, command, arguments, working_dir, run_context, "
          "triggers_index, task_registered, last_run, last_completed, last_result, parsed_at) "
          "VALUES (?, '', ?, '', '', ?, '', ?, '', '', '0', '')",
          [("\\" + name, command, run_as, registered)])


def _autostart(d, location, name, command):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO AutoStartPrograms (location, program_name, command, startup_state, disabled_at, timestamp) "
          "VALUES (?, ?, ?, 'unknown', '', '')", [(location, name, command)])


def _task_row(events, name):
    rows = [e for e in _of(events, "scheduled_task_registered") if e["details"].get("task") == name]
    assert len(rows) == 1, [e["description"] for e in _of(events, "scheduled_task_registered")]
    return rows[0]


def _autostart_row(events, name):
    rows = [e for e in _of(events, "autostart_persistence") if e["details"].get("program") == name]
    assert len(rows) == 1, [e["description"] for e in _of(events, "autostart_persistence")]
    return rows[0]


RED = ("suspicious", "critical")
TRICK = "user-writable"
APP_HOME = "application's own folder in the user's profile"

DEFENDER = "D:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\MpCmdRun.exe"
# a made-up vendor's per-user install, never one of a list
CONTOSO = "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin\\Contoso.exe"
CONTOSO_TASK = "ContosoUpdateTaskUser-S-1-5-21-111-222-333-1001"
COM = "HKU\\PC\\alice COM InprocServer32"
EXT_CLSID = "{11111111-2222-3333-4444-555555555555}!(Default)"
EXT = "D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\12.1.0\\office6\\fabshell64.dll"


def _ctx(installed=()):
    from uba.engine.extractors.context import ExtractorContext
    ctx = ExtractorContext.__new__(ExtractorContext)
    ctx.system_drive = "d:"
    # the folders the case records as installed (artifacts._install_roots)
    ctx._uba6a_install_roots = frozenset(f.lower().rstrip("\\") for f in installed)
    return ctx


def _judged(command, installed=()):
    """(user-writable, the application folder it is installed in) of one
    command on a case whose system drive is D:, the case recording the
    folders `installed` as installed."""
    from uba.engine.extractors import artifacts
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(artifacts, "_evidence_env", lambda c: {"localappdata": "D:\\Users\\alice\\AppData\\Local",
                                                          "appdata": "D:\\Users\\alice\\AppData\\Roaming"})
        return (artifacts._is_user_writable_path(command, _ctx(installed)),
                artifacts._profile_app_home(_ctx(installed), command))


def _uninstall_entry(d, name, location="", uninstall=""):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO InstalledSoftware (display_name, display_version, publisher, install_date, "
          "install_location, uninstall_string, timestamp) VALUES (?, '1.0', 'Made-up vendor', '', ?, ?, '')",
          [(name, location, uninstall)])


def _amcache_application(d, name, root):
    _exec(Path(d) / "amcache.db",
          "INSERT INTO InventoryApplication (id, name, publisher, install_date, root_dir_path, parsed_at) "
          "VALUES (?, ?, 'Made-up vendor', '', ?, '')", [("0000" + name, name, root)])


# ------------------------------------------------------------------- #1 ----
def test_uba6a_1_defender_s_own_platform_folder_is_not_user_writable(artifacts_dir):
    _task(artifacts_dir, "Microsoft\\Windows\\Windows Defender\\Windows Defender Verification", DEFENDER,
          run_as="LocalSystem")
    _autostart(artifacts_dir, "HKLM AMSI Providers", "{2781761E-28E0-4109-99FE-B9D127C57AFE}",
               '"%ProgramData%\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\MpOav.dll"')
    events = _run(artifacts_dir)
    task = _task_row(events, "Windows Defender Verification")
    assert task["severity"] not in RED and TRICK not in task["description"], task
    amsi = _autostart_row(events, "{2781761E-28E0-4109-99FE-B9D127C57AFE}")
    assert amsi["severity"] not in RED and TRICK not in amsi["description"], amsi


@pytest.mark.parametrize("command", [
    # the same folder off the case's system drive
    "C:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\MpCmdRun.exe",
    # another ProgramData folder, and a look-alike beside Defender's own
    "D:\\ProgramData\\Updater\\MpCmdRun.exe",
    "D:\\ProgramData\\Microsoft\\Windows Defender Updates\\MpCmdRun.exe",
    # a '..' out of Defender's folder
    "D:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\..\\..\\Temp\\MpCmdRun.exe",
    # Temp and Downloads
    "D:\\Users\\alice\\AppData\\Local\\Temp\\MpCmdRun.exe",
    "D:\\Users\\alice\\Downloads\\invoice.exe",
    # Defender's folder written in short names (review #8)
    "D:\\PROGRA~3\\MICROS~1\\WINDOW~1\\Platform\\4.18.26110.10-0\\MpCmdRun.exe",
])
def test_uba6a_1_a_program_in_a_folder_a_user_can_write_stays_flagged(artifacts_dir, command):
    _task(artifacts_dir, "Windows Defender Verification", command, run_as="LocalSystem")
    task = _task_row(_run(artifacts_dir), "Windows Defender Verification")
    assert task["severity"] == "suspicious" and TRICK in task["description"], task


def test_uba6a_1_an_application_s_own_folder_in_the_profile_is_worth_a_look_not_red(artifacts_dir):
    # a vendor's updater task, its Run value and its Explorer extension, each
    # in the vendor's own folder under the profile's AppData (review #1), and
    # the case records each folder as installed (the re-review, #1): AmCache's
    # application record for Contoso's bin folder, an Uninstall entry's
    # InstallLocation for the parent of Fabrikam's office6 folder
    _amcache_application(artifacts_dir, "Contoso", "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin")
    _uninstall_entry(artifacts_dir, "Fabrikam Suite", location="D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\12.1.0\\")
    _task(artifacts_dir, CONTOSO_TASK, CONTOSO)
    _autostart(artifacts_dir, "HKU\\PC\\alice Run", "Contoso", '"' + CONTOSO + '" --action=UpdateSchedule')
    _autostart(artifacts_dir, COM, EXT_CLSID, EXT)
    events = _run(artifacts_dir)
    task = _task_row(events, CONTOSO_TASK)
    assert task["severity"] == "notable" and APP_HOME in task["description"], task["description"]
    assert task["details"]["profile_app_home"] == "D:\\Users\\alice\\AppData\\Roaming\\Contoso"
    for name in ("Contoso", EXT_CLSID):
        row = _autostart_row(events, name)
        assert row["severity"] == "notable", (row["severity"], row["description"])
        assert APP_HOME in row["description"] and "persistence trick" not in row["description"]
    assert _autostart_row(events, EXT_CLSID)["details"]["profile_app_home"] == \
        "D:\\Users\\alice\\AppData\\Local\\Fabrikam"


def test_uba6a_1_the_same_folders_with_no_install_record_stay_red(artifacts_dir):
    # the re-review, #1: the layout alone is what malware copies; without the
    # case's own record of the install, red stays red
    _task(artifacts_dir, CONTOSO_TASK, CONTOSO)
    _autostart(artifacts_dir, "HKU\\PC\\alice Run", "Contoso", '"' + CONTOSO + '" --action=UpdateSchedule')
    _autostart(artifacts_dir, COM, EXT_CLSID, EXT)
    events = _run(artifacts_dir)
    rows = [_task_row(events, CONTOSO_TASK), _autostart_row(events, "Contoso"), _autostart_row(events, EXT_CLSID)]
    for row in rows:
        assert row["severity"] == "suspicious" and TRICK in row["description"], (row["severity"], row["description"])
        assert APP_HOME not in row["description"] and "profile_app_home" not in row["details"]


def test_uba6a_1_an_uninstall_entry_s_uninstaller_folder_is_install_evidence(artifacts_dir):
    _uninstall_entry(artifacts_dir, "Contoso", uninstall='"D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin\\'
                                                         'uninstall.exe" /S')
    _task(artifacts_dir, CONTOSO_TASK, CONTOSO)
    task = _task_row(_run(artifacts_dir), CONTOSO_TASK)
    assert task["severity"] == "notable" and APP_HOME in task["description"], task["description"]


@pytest.mark.parametrize("command, installed", [
    # the re-review's layouts, each with no install record of its own folder
    ("%APPDATA%\\x\\evil.exe", ("D:\\Users\\alice\\AppData\\Roaming\\Contoso",)),
    ("D:\\Users\\alice\\AppData\\Local\\a8f3k2\\svc.exe", ()),
    ("D:\\Users\\alice\\AppData\\Roaming\\Microsoft\\Xyzq\\x.exe",
     ("D:\\Users\\alice\\AppData\\Roaming\\Microsoft\\Teams",)),
    ("D:\\Users\\alice\\AppData\\Local\\Microsoft\\Edge\\evil.exe", ()),
    # an interpreter renamed, and a Temp with a Cyrillic 'е'
    ("D:\\Users\\alice\\AppData\\Local\\Contoso\\updater.exe -c payload", ()),
    ("D:\\Users\\alice\\AppData\\Local\\T\u0435mp\\x.exe", ()),
    # AppData itself recorded as a folder: the vendor's parent is no install
    ("D:\\Users\\alice\\AppData\\Local\\a8f3k2\\svc.exe", ("D:\\Users\\alice\\AppData\\Local",)),
    # another vendor's install, and another person's
    ("D:\\Users\\alice\\AppData\\Local\\Contosso\\x.exe", ("D:\\Users\\alice\\AppData\\Local\\Contoso",)),
    ("D:\\Users\\alice\\AppData\\Local\\Contoso\\x.exe", ("D:\\Users\\bob\\AppData\\Local\\Contoso",)),
    # a program three folders below the recorded install
    ("D:\\Users\\alice\\AppData\\Local\\Contoso\\a\\b\\x.exe", ("D:\\Users\\alice\\AppData\\Local\\Contoso",)),
])
def test_uba6a_1_no_install_record_of_that_folder_is_no_exemption(command, installed):
    assert _judged(command, installed) == (True, "")


@pytest.mark.parametrize("command", [
    # the re-review's layouts, rated on a case, no install record
    "%APPDATA%\\x\\evil.exe",
    "D:\\Users\\alice\\AppData\\Local\\a8f3k2\\svc.exe",
    "D:\\Users\\alice\\AppData\\Roaming\\Microsoft\\Xyzq\\x.exe",
    "D:\\Users\\alice\\AppData\\Local\\Microsoft\\Edge\\evil.exe",
    "D:\\Users\\alice\\AppData\\Local\\T\u0435mp\\x.exe",
])
def test_uba6a_1_the_re_review_s_layouts_stay_red(artifacts_dir, command):
    _amcache_application(artifacts_dir, "Contoso", "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin")
    _autostart(artifacts_dir, "HKU\\PC\\alice Run", "Helper", command)
    row = _autostart_row(_run(artifacts_dir), "Helper")
    assert row["severity"] == "suspicious" and TRICK in row["description"], (row["severity"], row["description"])


@pytest.mark.parametrize("command", [
    # AppData's root, Temp, Downloads, the Desktop, the Startup folder
    "D:\\Users\\alice\\AppData\\Roaming\\evil.exe",
    "D:\\Users\\alice\\AppData\\Local\\Temp\\Contoso\\x.exe",
    "D:\\Users\\alice\\Downloads\\Contoso\\x.exe",
    "D:\\Users\\alice\\Desktop\\Contoso\\x.exe",
    "D:\\Users\\alice\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\x.exe",
    # the shared profiles (review #5)
    "D:\\Users\\Public\\AppData\\Local\\Contoso\\x.exe",
    "D:\\Users\\Default\\AppData\\Local\\Contoso\\x.exe",
    "D:\\Users\\All Users\\AppData\\Local\\Contoso\\x.exe",
    # a '..' out of the vendor folder, a short name, another drive
    "D:\\Users\\alice\\AppData\\Local\\Contoso\\..\\..\\Temp\\x.exe",
    "D:\\Users\\alice\\APPDAT~1\\Local\\Contoso\\x.exe",
    "C:\\Users\\alice\\AppData\\Local\\Contoso\\x.exe",
    # a second path outside the vendor folder, with either slash (review #6)
    '"D:\\Users\\alice\\AppData\\Local\\Contoso\\app.exe" --plugin D:\\Users\\alice\\AppData\\Local\\Temp\\p.dll',
    '"D:\\Users\\alice\\AppData\\Local\\Contoso\\app.exe" --plugin D:/Users/alice/AppData/Local/Other/p.dll',
    # a script host or library loader running a file from the profile
    "D:\\Windows\\System32\\rundll32.exe D:\\Users\\alice\\AppData\\Local\\Contoso\\x.dll,Start",
    "D:\\Windows\\System32\\wscript.exe D:\\Users\\alice\\AppData\\Roaming\\Contoso\\run.js",
    "D:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -File "
    "\"D:\\Users\\alice\\AppData\\Local\\Contoso\\run me.ps1\"",
    "D:\\Users\\alice\\AppData\\Local\\Contoso\\rundll32.exe x",
])
def test_uba6a_1_real_persistence_from_the_profile_stays_red(artifacts_dir, command):
    _autostart(artifacts_dir, "HKU\\PC\\alice Run", "Helper", command)
    row = _autostart_row(_run(artifacts_dir), "Helper")
    assert row["severity"] == "suspicious" and TRICK in row["description"], (row["severity"], row["description"])
    assert APP_HOME not in row["description"]


LOCAL = "D:\\Users\\alice\\AppData\\Local\\"
INSTALLED = ("D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin", LOCAL + "Programs\\Litware",
             LOCAL + "Contoso", LOCAL + "Fabrikam\\Suite")


@pytest.mark.parametrize("command, writable, home", [
    ('"' + CONTOSO + '" --action=UpdateSchedule', True, "D:\\Users\\alice\\AppData\\Roaming\\Contoso"),
    # the install record is the program's folder's parent, strictly inside
    # the vendor folder (round D152-UBA6D, #2)
    (LOCAL + "Fabrikam\\Suite\\bin\\ext.dll", True, LOCAL + "Fabrikam"),
    # the bare vendor folder recorded vouches for no folder below it (#2)
    (LOCAL + "Programs\\Litware\\Launcher\\ext.amd64.dll", True, ""),
    (LOCAL + "Programs\\Litware\\ext.amd64.dll", True, LOCAL + "Programs\\Litware"),
    # a second path inside the same vendor folder, a switch with a slash
    ('"' + LOCAL + 'Contoso\\app.exe" --config=' + LOCAL + 'Contoso\\c.json /background', True, LOCAL + "Contoso"),
    # %LOCALAPPDATA% as the record writes it, resolved from the evidence
    ("%LOCALAPPDATA%\\Contoso\\app.exe", True, LOCAL + "Contoso"),
    # a file directly in Programs is in no vendor's folder
    (LOCAL + "Programs\\x.exe", True, ""),
    # a relative '..' argument out of the vendor folder (the re-review, #3)
    ('"' + LOCAL + 'Contoso\\vendor.exe" ..\\..\\Temp\\e.dll', True, ""),
    ('"' + LOCAL + 'Contoso\\vendor.exe" --plugin=..\\x.dll', True, ""),
    (LOCAL + "Contoso\\vendor.exe ..", True, ""),
    # a short name in the profile, known or not, earns no exemption (#4)
    ("D:\\Users\\alice\\APPDAT~1\\Local\\Contoso\\x.exe", True, ""),
    (LOCAL + "CONTOS~1\\x.exe", True, ""),
])
def test_uba6a_1_the_profile_layout_rule(command, writable, home):
    assert _judged(command, INSTALLED) == (writable, home)


@pytest.mark.parametrize("command", [
    # the review's bypasses of a log file's exemption (review #2)
    'D:\\Windows\\System32\\rundll32.exe "D:\\Users\\alice\\AppData\\Local\\Temp\\payload.log",Entry',
    "rundll32 D:\\Users\\alice\\AppData\\Local\\Temp\\payload.log,Entry",
    "D:\\Windows\\System32\\regsvr32.exe /s D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
    "regsvr32 /s /n /u /i:D:\\Users\\alice\\AppData\\Local\\Temp\\x.log scrobj.dll",
    "D:\\Windows\\System32\\wscript.exe //E:jscript D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
    "mshta D:\\Users\\alice\\Downloads\\x.log",
    "D:\\Windows\\System32\\cmd.exe /c D:\\Users\\alice\\AppData\\Local\\Temp\\run.etl",
    "D:\\Windows\\System32\\evil.exe D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
    # a log switch on a loader is still a loader's argument
    "D:\\Windows\\System32\\rundll32.exe -f D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
    # a log's name with no log switch before it
    "D:\\Program Files\\Contoso\\app.exe D:\\ProgramData\\Contoso\\x.log",
    # Windows' own programs read the file after such a switch: netsh -f runs
    # it as a script (the re-review, #2), named bare, in %windir% or written
    # with the variable
    "netsh -f %APPDATA%\\x.log",
    "netsh.exe -f D:\\Users\\alice\\AppData\\Roaming\\x.log",
    "D:\\Windows\\System32\\netsh.exe -f D:\\Users\\alice\\AppData\\Roaming\\x.log",
    "%windir%\\system32\\netsh.exe -f D:\\ProgramData\\x.log",
    "D:\\Windows\\SysWOW64\\contoso.exe --log D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
    "contoso --log-file D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
    # a program written with a short name nobody knows earns no exemption (#4)
    '"D:\\FOOBAR~1\\app.exe" --log D:\\Users\\alice\\AppData\\Local\\Temp\\x.log',
])
def test_uba6a_1_a_log_file_s_name_lets_no_loader_out_of_red(command):
    assert _judged(command)[0] is True


@pytest.mark.parametrize("command", [
    # a browser's background task names its log after its log switch
    "D:\\Program Files\\Contoso Browser\\browser.exe --MOZ_LOG sync,timestamp --MOZ_LOG_FILE "
    "D:\\ProgramData\\Contoso-1de4eec8\\updates\\308046B0AF4A39CB\\backgroundupdate.moz_log "
    "--backgroundtask backgroundupdate",
    # a container service's -f log, quoted with spaces
    '"D:\\Program Files\\Contoso Corporation\\Container\\container.exe" -s LocalSystem -a -f '
    '"D:\\ProgramData\\Contoso Corporation\\App\\Container\\LocalSystem.log" -l 3 '
    '-d "D:\\Program Files\\Contoso Corporation\\Container\\plugins\\LocalSystem" -r',
    "D:\\Program Files\\Contoso\\app.exe --log=D:\\ProgramData\\Contoso\\app.log",
    # Program Files in its short name is Program Files (#4); '~1' inside an
    # ordinary folder name is no short name
    "D:\\PROGRA~1\\Contoso\\app.exe --log=D:\\ProgramData\\Contoso\\app.log",
    "D:\\Program Files\\Contoso\\build~1final\\app.exe --log=D:\\ProgramData\\Contoso\\app.log",
])
def test_uba6a_1_a_program_s_own_log_after_its_log_switch_is_not_red(command):
    assert _judged(command)[0] is False


@pytest.mark.parametrize("command, writable", [
    ('"D:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\MsMpEng.exe"', False),
    ('"D:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\..\\..\\..\\x.exe"', True),
    # Defender's own program told to run a script from the profile
    ("D:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\MpCmdRun.exe "
     "-File D:\\Users\\alice\\AppData\\Local\\Temp\\x.ps1", True),
    # a container's plug-in folder in ProgramData is judged
    ('"D:\\Program Files\\Contoso\\container.exe" -f "D:\\ProgramData\\Contoso\\c.log" '
     '-d "D:\\ProgramData\\Contoso\\plugins"', True),
    # a short name path_geometry knows is read long (the re-review, #4):
    # Program Files stays a place a user cannot write
    ("D:\\PROGRA~1\\Contoso\\x.exe", False),
    ("D:\\PROGRA~2\\Contoso\\x.exe", False),
    ('"D:\\PROGRA~1\\Contoso\\x.exe" --data D:\\PROGRA~3\\Contoso\\d.dat', True),
    ("D:\\Users\\alice\\DOWNLO~1\\x.exe", True),
    # an unknown short name is no reason for red by itself, nor is a real
    # file named with '~1'
    ("D:\\FOOBAR~1\\Contoso\\x.exe", False),
    ("D:\\Program Files\\Contoso\\x~1.exe", False),
    ("D:\\Users\\alice\\AppData\\Local\\Temp\\svc.exe", True),
])
def test_uba6a_1_a_command_is_judged_by_its_program_and_its_arguments(command, writable):
    assert _judged(command)[0] is writable


MOFS = ("%ProgramFiles%\\windows defender\\clientwmiinstall.mof; "
        "D:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18.26110.10-0\\ProtectionManagement.mof; "
        "D:\\ProgramData\\Microsoft\\VisualStudio\\SetupWMI\\Microsoft.VisualStudio.Setup.Management.mof; "
        "%windir%\\system32\\wbem\\cimwin32.mof")


def test_uba6a_1_windows_mof_list_is_not_red(artifacts_dir):
    _autostart(artifacts_dir, "HKLM WMI Autorecover MOFs", "Autorecover MOFs", MOFS)
    row = _autostart_row(_run(artifacts_dir), "Autorecover MOFs")
    assert row["severity"] not in RED and TRICK not in row["description"], (row["severity"], row["description"])


@pytest.mark.parametrize("command", [
    MOFS + "; D:\\Users\\alice\\AppData\\Local\\Temp\\x.mof",
    "D:\\ProgramData\\VisualStudio\\SetupWMI\\Microsoft.VisualStudio.Setup.Management.mof",
])
def test_uba6a_1_a_writable_mof_stays_flagged(artifacts_dir, command):
    _autostart(artifacts_dir, "HKLM WMI Autorecover MOFs", "Autorecover MOFs", command)
    row = _autostart_row(_run(artifacts_dir), "Autorecover MOFs")
    assert row["severity"] == "suspicious" and TRICK in row["description"], (row["severity"], row["description"])


# ------------------------------------------------------------------- #2 ----
_DATED = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?")
_HOURS = re.compile(r"(?<![\d:-])\d{2}:\d{2}(?::\d{2})?(?![\d:])")


def _zone(d):
    from uba.engine import case_time_zone, workday
    from uba.utils.db_access import DbPool
    pool = DbPool(str(d))
    try:
        found = case_time_zone.case_time_zone(pool)
    finally:
        pool.close()
    assert found.get("known"), found
    return workday.Zone(dict(found, kind="machine"))


def _utc_left(stored, shown):
    """The UTC times of the stored words still in the words shown."""
    left = [t for t in _DATED.findall(stored) if t in shown]
    left += [t for t in _HOURS.findall(_DATED.sub("", stored)) if t in _DATED.sub("", shown)]
    return left


def test_uba6a_2_no_utc_time_is_left_in_a_sentence_in_the_machine_s_zone(artifacts_dir):
    from uba.engine import story_digest
    # a disabled start-up entry (its time of disabling is not the row's own),
    # a task, an exclusion and the fixture's own registry rows
    _autostart(artifacts_dir, "HKCU Run", "Helper", "D:\\Users\\alice\\AppData\\Local\\Temp\\helper.exe")
    events = _run(artifacts_dir)
    zone = _zone(artifacts_dir)
    with_times = [e for e in events if _DATED.search(str(e.get("description") or ""))]
    # the fixture's rows that carry a time in their words: the taskbar
    # counter, the Defender exclusion, the disabled start-up entry, ...
    assert len(with_times) >= 5, [e["description"] for e in events]
    for clock in ("24", "12"):
        rendered = {r["event_id"]: r for r in story_digest.in_zone(events, zone, clock)}
        for e in with_times:
            shown = rendered[e["event_id"]]["description"]
            assert not _utc_left(e["description"], shown), (e["rule_id"], e["description"], shown)
        # the folded story says them the same way
        for item in story_digest.group_repeats(events, zone=zone, clock=clock):
            text = item.get("text") if item.get("kind") == "group" else item.get("description")
            own = [e for e in with_times if e["event_id"] in (item.get("event_ids") or [item.get("event_id")])]
            for e in own[:1]:
                assert not _utc_left(e["description"], str(text)), (e["description"], text)


def test_uba6a_2_the_times_are_the_machine_s_own(artifacts_dir):
    from uba.engine import story_digest
    events = _run(artifacts_dir)
    zone = _zone(artifacts_dir)
    counted = [e for e in _of(events, "feature_usage") if "counted" in e["description"]]
    assert counted, [e["description"] for e in events if "Explorer" in e["description"]]
    e = counted[0]
    assert "(counted at or before 2026-06-06 13:00:00)" in e["description"]
    (shown24,) = story_digest.in_zone([e], zone, "24")
    (shown12,) = story_digest.in_zone([e], zone, "12")
    assert "(counted at or before 2026-06-06 15:00:00)" in shown24["description"], shown24["description"]
    assert "(counted at or before 2026-06-06 3:00:00 PM)" in shown12["description"], shown12["description"]
    # a time that is not the row's own: the day the entry was switched off
    dormant = _autostart_row(events, "Dormant")
    (shown,) = story_digest.in_zone([dormant], zone, "24")
    assert "disabled at 2026-02-14 04:11:00" in shown["description"], shown["description"]
    # with no zone (the view in UTC) the words are as stored
    assert story_digest.in_zone([e], None, "24")[0]["description"] == e["description"]


def test_uba6a_2_a_time_inside_quoted_evidence_is_never_touched():
    from uba.engine import workday
    zone = workday.Zone({"known": True, "offset_minutes": 120, "kind": "machine", "name": "Egypt Standard Time"})
    row = {"description": "'run.exe --at \"2026-06-01 09:00:00\"' ran at 2026-06-12 10:00:00",
           "ts_start": "2026-06-12 10:00:00", "details": {}}
    assert workday.zoned_text(row, zone, "24") == "'run.exe --at \"2026-06-01 09:00:00\"' ran at 2026-06-12 12:00:00"


def test_uba6a_2_a_quoted_command_and_a_time_with_its_own_zone_stay_byte_identical():
    from uba.engine import story_digest, workday
    zone = workday.Zone({"known": True, "offset_minutes": 120, "kind": "machine", "name": "Egypt Standard Time"})
    quoted = ["ran `git log --since 02:12 && echo - 02:12Z run`",
              "ran \"schtasks /create /st 02:12 /tn x\"",
              "wrote 'at 02:12:00'",
              "logged 2026-12-12T02:12:00Z and 02:12 UTC and 02:12:00+00:00"]
    for rule in ("program_run", "ai_agent_tool", "defender_exclusion"):
        for words in quoted:
            row = {"rule_id": rule, "ts_start": "2026-12-12 02:12:00", "ts_end": "2026-12-12 02:12:00",
                   "description": words, "details": {}}
            for clock in ("12", "24"):
                assert story_digest.in_zone([row], zone, clock)[0]["description"] == words, (rule, words)
    # the same time outside the quotes is said in the zone
    row = {"rule_id": "program_run", "ts_start": "2026-12-12 02:12:00", "description":
           "at 02:12 ran `echo 02:12`", "details": {}}
    assert workday.zoned_text(row, zone, "24") == "at 04:12 ran `echo 02:12`"


def test_uba6a_2_a_quote_in_a_double_backtick_span_stays_whole():
    # the re-review's nit: backticks inside a quote no longer pair up wrongly
    from uba.engine import workday
    zone = workday.Zone({"known": True, "offset_minutes": 120, "kind": "machine", "name": "Egypt Standard Time"})
    row = {"rule_id": "program_run", "ts_start": "2026-12-12 02:12:00", "description":
           "at 02:12 ran ``sh -c `date` 02:12 `x` 02:13`` then 02:12", "details": {}}
    assert workday.zoned_text(row, zone, "24") == "at 04:12 ran ``sh -c `date` 02:12 `x` 02:13`` then 04:12"


@pytest.mark.parametrize("rule", ["ai_agent_turn", "ai_agent_session", "input_activity"])
def test_uba6a_2_a_row_s_own_hours_are_never_looked_for_inside_its_quoted_command(rule):
    """The rows whose stored words carry their own hours (an AI agent's
    turn) find them outside the words they quote (review #3)."""
    from uba.engine import story_digest, workday
    zone = workday.Zone({"known": True, "offset_minutes": 120, "kind": "machine", "name": "Egypt Standard Time"})
    quoted = "`git log --since \"at 02:12\" && echo at 02:12:00Z run`"
    row = {"rule_id": rule, "ts_start": "2026-12-12 02:12:00", "ts_end": "2026-12-12 02:12:00",
           "description": "The agent ran " + quoted + " at 02:12", "details": {}}
    (shown,) = story_digest.in_zone([row], zone, "24")
    assert quoted in shown["description"], shown["description"]
    assert shown["description"].endswith(" at 04:12"), shown["description"]
    # the folded story (a line of its own, or the row) never rewrites the quote
    rows = [dict(row, event_id="a%d" % i, actor_name="alice", actor_sid="S-1-5-21-1-2-3-1001")
            for i in range(2)] + [dict(row, event_id="b", rule_id="program_run")]
    for item in story_digest.group_repeats(rows, zone=zone, clock="24"):
        words = str(item.get("text") if item.get("kind") == "group" else item.get("description"))
        assert "04:12:00Z" not in words and '"at 04:12"' not in words, words
        if item.get("event_id") == "b":
            assert quoted in words, words


def test_uba6a_2_the_folded_story_s_members_say_their_times_in_the_zone(artifacts_dir):
    import json as _json
    from types import SimpleNamespace
    from PyQt5.QtWidgets import QApplication
    from uba.uba_bridge import UBABridge
    QApplication.instance() or QApplication(["uba-tests"])
    rows = [{"event_id": "e%d" % i, "rule_id": "feature_usage", "activity": "feature_usage",
             "behavior_class": "user", "actor_name": "alice", "actor_sid": "S-1-5-21-1-2-3-1001",
             "app_name": "Explorer", "severity": "routine",
             "ts_start": "2026-06-12 09:%02d:12" % i, "ts_end": "2026-06-12 09:%02d:12" % i,
             "description": "alice switched to Explorer 3 times (counted at or before 2026-06-12 09:%02d:12)" % i,
             "details_json": "{}"} for i in range(5)]
    b = UBABridge(str(artifacts_dir))
    b.engine = SimpleNamespace(store=SimpleNamespace(lock=None, query_events=lambda **k: {"events": list(rows)}),
                               reading_rules=lambda pool: None)
    b._analysis_done = True
    page = _json.loads(b.getBehaviorEvents(_json.dumps({"grouped": True, "zone": "machine", "clock": "24"})))
    groups = [i for i in page["events"] if i.get("kind") == "group"]
    assert groups and len(groups[0]["members"]) == 5, page["events"]
    for m in groups[0]["members"]:
        assert "2026-06-12 09:" not in m["description"], m["description"]
        assert "(counted at or before 2026-06-12 11:0" in m["description"], m["description"]


# ------------------------------------------------------------------- #4 ----
def _win(app, a, b, focus=0.0, kb=0.0, mouse=0.0):
    return {"app": app, "start": DAY + " " + a, "end": DAY + " " + b, "focus_s": focus,
            "keyboard_s": kb, "mouse_s": mouse, "fg": focus > 0}


def _apps_line(windows):
    from uba.engine import workday
    w = workday.build_workday({"day": DAY, "account": "alice", "machine": "PC",
                               "zone": {"known": False, "kind": "machine"}, "sessions": [], "locks": [],
                               "input": windows, "events": [], "settings": {}})
    return next(l["text"] for l in w["lines"] if l.get("id") == "apps"), w


def test_uba6a_4_the_apps_line_says_time_in_front_s_figures_as_it_says_them():
    text, w = _apps_line([
        # an app in front 39 min with one write of 2 s active use
        _win("code.exe", "09:00:00", "09:39:00", focus=2340),
        _win("code.exe", "10:00:00", "10:00:30", focus=2, mouse=1),
        # an app 31 s in front, never active
        _win("redlauncher.exe", "11:00:00", "11:01:00", focus=31)])
    apps = {a["name"]: a for k in w["kinds"] for a in k["apps"]}
    assert apps["Visual Studio Code"]["active_seconds"] == 2.0, apps
    assert "Visual Studio Code 39 min in front, 2 s active" in text, text
    assert "redlauncher 31 s in front, not active" in text, text


def test_uba6a_4_the_apps_line_says_what_it_leaves_out():
    text, w = _apps_line([
        _win("code.exe", "09:00:00", "09:30:00", focus=1800, kb=900, mouse=300),
        # Windows' own helpers Time in front lists: the file picker, a shell host
        _win("pickerhost.exe", "10:00:00", "10:14:00", focus=836),
        _win("shellhost.exe", "10:20:00", "10:21:00", focus=40),
        _win("dllhost.exe", "10:30:00", "10:30:20", focus=10)])
    # the largest helpers named by their own names, one under 30 s never
    assert text.endswith("Not listed as apps: Windows' own helpers (pickerhost 14 min, shellhost 40 s), "
                         "15 min in front."), text
    assert "dllhost" not in text, text
    # under the line's own threshold, nothing is said
    text, _w = _apps_line([_win("code.exe", "09:00:00", "09:30:00", focus=1800, kb=900, mouse=300),
                           _win("pickerhost.exe", "10:20:00", "10:21:00", focus=29, mouse=20)])
    assert "Not listed" not in text, text


def test_uba6a_4_explorer_is_named_among_the_helpers_it_leaves_out():
    """Explorer at Windows' home stays one of Windows' own helpers (the
    locked UBA-R3 tests); the line names it with its time in front, so it is
    never left unsaid (round D152-UBA6A review, #7)."""
    text, w = _apps_line([
        _win("code.exe", "09:00:00", "09:30:00", focus=1800, kb=900, mouse=300),
        _win("explorer.exe", "10:20:00", "10:21:00", focus=34, mouse=30)])
    listed, _sep, left_out = text.partition("Not listed as apps:")
    assert "explorer" not in listed.lower(), text
    assert left_out.strip() == "Windows' own helpers (explorer 34 s), 34 s in front.", text
