"""Round D152-COMRED (desktop 0.15.2): a per-user COM registration is no
start-up entry.

The registry parser writes an AutoStartPrograms row at "HKU\\<host>\\<user>
COM InprocServer32" only where a user's own CLSID registration (UsrClass)
overrides the computer's InprocServer32 for the same CLSID; its program_name
is "{CLSID}!(Default)", its command the DLL. Nothing starts with Windows: a
program that creates that COM object for that user loads the DLL in-process.
The time the row carries is the COMPUTER's registration key's (offline
RegClaw folds the user's Software\\Classes onto ROOT\\Classes), so it is no
bound on the user's own entry. The sentence said "'{CLSID}!(Default)' is set
to start with Windows ... its registry entry was written at or before
<time>": three wrong things.

  1  the COM row's sentence: the CLSID without '!(Default)', the user's own
     registration overriding the computer's, the program that uses the
     object for the user loads '<dll>', "(via <location>)"; never "start(s)
     with Windows"; the time said as the computer-wide registration of the
     object, never "its registry entry was written"; never the full
     edition's lane name (re-take 1: test_d152_slim7.py's test_3 bans it in
     a public extractor's text); details.clsid and details.library;
     app_name from the DLL
  2  the severity is exactly today's: suspicious with no install record,
     with " - it runs from a user-writable location, which is a common
     persistence trick" unchanged; notable with the case's install record,
     with the application-home words (test_d152_uba6a.py locks both)
  3  every other start-up row (Run, a CLSID overlay handler, Winlogon, a
     scheduled task, a service) is byte for byte as before

Synthetic cases on the shared fixture (conftest.artifacts_dir: the system
drive D:), rated as the desktop's slim edition rates them; the vendor, DLL
and CLSID are made up. Written by the round's test author before any fix;
locked by uba/tests/D152-COMRED-LOCK.sha256; the terms are
uba/tests/D152-COMRED-TEST-CONTRACT.md. A locked test changes only through
its test author.
"""
import json
import re
import sqlite3
from pathlib import Path

import pytest

from uba.engine import description

RED = ("suspicious", "critical")
CLSID = "{11111111-2222-3333-4444-555555555555}"
VALUE = CLSID + "!(Default)"
COM = "HKU\\PC\\alice COM InprocServer32"
DLL = "D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\12.1.0\\office6\\fabshell64.dll"
INSTALLED = "D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\12.1.0\\"
# the computer's registration key's last write, as the parser records it
KEY_TIME = "2026-06-12 07:30:00"
KEY_BASIS = "key last write"
TRICK = " - it runs from a user-writable location, which is a common persistence trick"
APP_HOME = "application's own folder in the user's profile"
# re-take 1 (2026-12-14): "computer-wide", never the full edition's lane name (SLIM7, test_3)
COMPUTER_TIME = "the computer-wide registration of this object was last written at or before " + KEY_TIME
LANE_NAME = "computer" + "'s own"


# ----------------------------------------------------------------- helpers --
def _exec(path, sql, rows=()):
    conn = sqlite3.connect(str(path))
    if rows:
        conn.executemany(sql, rows)
    else:
        conn.executescript(sql)
    conn.commit()
    conn.close()


def _with_write_times(d):
    """The parser's write-time columns on AutoStartPrograms (round CE48-2)."""
    _exec(Path(d) / "registry_data.db", "ALTER TABLE AutoStartPrograms ADD COLUMN last_written TEXT;"
                                        "ALTER TABLE AutoStartPrograms ADD COLUMN time_basis TEXT;")


def _autostart(d, location, name, command, written=KEY_TIME, basis=KEY_BASIS):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO AutoStartPrograms (location, program_name, command, startup_state, disabled_at, timestamp, "
          "last_written, time_basis) VALUES (?, ?, ?, 'unknown', '', '', ?, ?)",
          [(location, name, command, written, basis)])


def _uninstall_entry(d, name, location):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO InstalledSoftware (display_name, display_version, publisher, install_date, "
          "install_location, uninstall_string, timestamp) VALUES (?, '1.0', 'Made-up vendor', '', ?, '', '')",
          [(name, location)])


def _task(d, name, command):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO ScheduledTasks (task_path, task_guid, command, arguments, working_dir, run_context, "
          "triggers_index, task_registered, last_run, last_completed, last_result, parsed_at) "
          "VALUES (?, '', ?, '', '', 'Author', '', '2026-06-12 09:00:00', '', '', '0', '')",
          [("\\" + name, command)])


def _service(d, name, image):
    _exec(Path(d) / "registry_data.db",
          "INSERT INTO SystemServices (service_name, display_name, description, image_path, start_type, "
          "service_type, error_control, status, timestamp) VALUES (?, ?, '', ?, '2', '16', '1', 'Running', '')",
          [(name, name, image)])


def _run(d):
    """The engine's rows of a case, as the desktop's slim edition rates them
    (test_d152_uba6a.py's _run)."""
    from unittest import mock
    from uba import edition
    from uba.engine.behavior_engine import BehaviorEngine
    eng = BehaviorEngine(str(d), disabled_rules=[])
    with mock.patch.object(edition, "is_slim", lambda: True):
        eng.run()
    out = []
    for e in eng.store.query_events(page_size=20000)["events"] + \
            eng.store.query_events(filters={"timeless": True}, page_size=20000)["events"]:
        e = dict(e)
        if not isinstance(e.get("details"), dict):
            e["details"] = json.loads(e.get("details_json") or "{}")
        out.append(e)
    try:
        eng.close()
    except Exception:
        pass
    return out


def _autostart_row(events, name):
    rows = [e for e in events if e["rule_id"] == "autostart_persistence" and e["details"].get("program") == name]
    assert len(rows) == 1, [e["description"] for e in events if e["rule_id"] == "autostart_persistence"]
    return rows[0]


def _com_row(d, installed=False):
    _with_write_times(d)
    if installed:
        _uninstall_entry(d, "Fabrikam Suite", INSTALLED)
    _autostart(d, COM, VALUE, DLL)
    return _autostart_row(_run(d), VALUE)


def _bare(guid):
    return str(guid or "").strip().strip("{}").upper()


# ------------------------------------------------------- 1: the sentence ---
@pytest.mark.parametrize("installed", [False, True], ids=["no_record", "install_location"])
def test_comred_1_the_row_says_the_user_s_own_com_registration_and_what_loads_it(artifacts_dir, installed):
    row = _com_row(artifacts_dir, installed)
    text = row["description"]
    assert "!(Default)" not in text and "!(default)" not in text.lower(), text
    assert CLSID in text, text
    assert re.search(r"(?:PC\\)?alice's own registration of", text), text
    assert "overrid" in text.lower(), text
    assert "loads '" + DLL + "'" in text, text
    assert "(via " + COM + ")" in text, text


@pytest.mark.parametrize("installed", [False, True], ids=["no_record", "install_location"])
def test_comred_1_nothing_is_said_to_start_with_windows(artifacts_dir, installed):
    text = _com_row(artifacts_dir, installed)["description"].lower()
    assert "start with windows" not in text and "starts with windows" not in text, text
    assert "at startup" not in text, text


@pytest.mark.parametrize("installed", [False, True], ids=["no_record", "install_location"])
def test_comred_1_the_time_is_the_computer_s_registration(artifacts_dir, installed):
    text = _com_row(artifacts_dir, installed)["description"]
    assert COMPUTER_TIME in text, text
    assert "its registry entry was written" not in text, text


@pytest.mark.parametrize("installed", [False, True], ids=["no_record", "install_location"])
def test_comred_1_the_sentence_never_names_the_full_edition_s_lane(artifacts_dir, installed):
    """Re-take 1: the full edition's lane name never appears in the COM
    row's sentence (any case, either apostrophe)."""
    text = _com_row(artifacts_dir, installed)["description"].lower().replace("\u2019", "'")
    assert LANE_NAME not in text, text


def test_comred_1_details_carry_the_clsid_and_the_library(artifacts_dir):
    row = _com_row(artifacts_dir)
    d = row["details"]
    assert _bare(d.get("clsid")) == _bare(CLSID), d
    assert d.get("library") == DLL, d
    # the row is still found by its recorded value name (test_d152_uba6a.py)
    assert d.get("program") == VALUE and d.get("command") == DLL and d.get("location") == COM, d
    assert row["app_name"] == description.app_display_name(DLL), row["app_name"]


# ---------------------------------------------- 2: the severity is today's ---
def test_comred_2_with_no_install_record_it_stays_red_and_says_the_trick(artifacts_dir):
    row = _com_row(artifacts_dir)
    assert row["severity"] == "suspicious", (row["severity"], row["description"])
    assert TRICK in row["description"] and APP_HOME not in row["description"], row["description"]
    assert "profile_app_home" not in row["details"] and "install_record" not in row["details"], row["details"]


def test_comred_2_with_the_install_recorded_it_stays_notable_and_says_the_app_home(artifacts_dir):
    row = _com_row(artifacts_dir, installed=True)
    assert row["severity"] == "notable", (row["severity"], row["description"])
    assert APP_HOME in row["description"] and "persistence trick" not in row["description"], row["description"]
    assert row["details"]["profile_app_home"] == "D:\\Users\\alice\\AppData\\Local\\Fabrikam", row["details"]
    assert row["details"]["install_record"]["source"] == "Uninstall entry (InstallLocation)", row["details"]


# ------------------------------------- 3: every other start-up row as before ---
RUN_CMD = '"D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin\\Contoso.exe" --background'
OVERLAY = "{0A1B2C3D-4E5F-4061-8293-A4B5C6D7E8F9} -> D:\\Program Files\\Contoso\\overlay64.dll"
GUARD_AUTOSTARTS = [
    ("HKU\\PC\\alice Run", "Contoso", RUN_CMD),
    ("HKLM Run", "Northwind", '"D:\\Program Files\\Northwind\\nw.exe" /tray'),
    ("HKLM ShellIconOverlayIdentifiers", " ContosoOverlay", OVERLAY),
    ("HKLM Winlogon", "Shell", "explorer.exe"),
]
GUARD_TASK = ("ContosoUpdate", "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin\\Contoso.exe")
GUARD_SERVICE = ("ContosoSvc", "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\svc.exe")
GUARD_FIELDS = ("rule_id", "ts_start", "severity", "description", "app_name", "details")


def _guard_rows(d):
    """The other start-up rows of a case that also holds the COM row, each
    as {key: its pinned fields}."""
    _with_write_times(d)
    for location, name, command in GUARD_AUTOSTARTS:
        _autostart(d, location, name, command)
    _autostart(d, COM, VALUE, DLL)
    _task(d, *GUARD_TASK)
    _service(d, *GUARD_SERVICE)
    out = {}
    for e in _run(d):
        rule = e["rule_id"]
        if rule == "autostart_persistence":
            if e["details"].get("location") == COM:
                continue
            key = "autostart:%s|%s|%s" % (e["details"]["location"], e["details"].get("program"),
                                          e["details"].get("command"))
        elif GUARD_TASK[0] in str(e["details"].get("task") or "") or GUARD_SERVICE[0] in json.dumps(e["details"]):
            key = rule + ":" + (GUARD_TASK[0] if GUARD_TASK[0] in str(e["details"].get("task") or "")
                                else GUARD_SERVICE[0])
        else:
            continue
        assert key not in out, key
        out[key] = json.loads(json.dumps(dict((k, e.get(k)) for k in GUARD_FIELDS)))
    return out


GUARD_FILE = str(Path(__file__).resolve().parent / "fixtures" / "d152_comred_guard.json")


def test_comred_3_every_other_start_up_row_is_byte_for_byte_as_before(artifacts_dir):
    """Run values (per-user and the computer's), a CLSID overlay handler,
    Winlogon, the shared fixture's own rows (one switched off), a scheduled
    task and a service: rule, time, severity, sentence, app name and details
    exactly as 9aa8d3b wrote them (fixtures/d152_comred_guard.json)."""
    with open(GUARD_FILE, encoding="utf-8") as fh:
        want = json.load(fh)["rows"]
    got = _guard_rows(artifacts_dir)
    assert sorted(got) == sorted(want), (sorted(got), sorted(want))
    for key in sorted(want):
        assert got[key] == want[key], "%s\nwas: %s\nnow: %s" % (key, json.dumps(want[key], sort_keys=True),
                                                                json.dumps(got[key], sort_keys=True))


def test_comred_3_the_guard_case_holds_what_it_pins():
    """The pinned rows cover the shapes they are for."""
    with open(GUARD_FILE, encoding="utf-8") as fh:
        rows = json.load(fh)["rows"]
    autos = [r for k, r in rows.items() if k.startswith("autostart:")]
    assert len(autos) >= 6
    assert any("start with Windows" in r["description"] and "its registry entry was written" in r["description"]
               for r in autos)
    assert any(r["severity"] == "suspicious" and TRICK in r["description"] for r in autos)
    assert any(r["details"]["startup_state"] == "disabled" for r in autos)
    assert "scheduled_task_registered:" + GUARD_TASK[0] in rows and "autostart_service:" + GUARD_SERVICE[0] in rows
