"""Round D152-UBANOISE (desktop 0.15.2): the slim UBA's rules that told the
wrong time or rated Windows' own records as notable or suspicious, found by the
audit of a real case. One test per finding, each on a synthetic case built on
the shared fixture (conftest.artifacts_dir), each failing on rel-0152-final.

  #1  a network is one event (by its profile GUID, in NetworkProfiles and in
      the Network_list fallback alike), its local DateLastConnected converted
      to UTC with the case's zone (Egypt, +2 h in the fixture); with no zone
      the sentence says "at or before"
  #5  Crow-Eye's own case folder (where a live collection writes) is never the
      person's file activity; the person's own files still are; a Temp folder
      is Crow-Eye's only on a live case and in tempfile's own shape
  #8  clock changes: one event per change (kernel + 4616 merged, a program's
      steps in one second merged), Windows Time's small corrections routine,
      a sleep never called a clock change; a change by any other program or
      account than Windows Time stays notable (test_d152_ubanoise_workday:
      the Workday lists only real ones)
  #9  account lookups name the calling program; a known program at its real
      install path is routine however often, net/whoami, look-alikes and any
      folder a user can write to are not (an unplaceable device, '.' or '..'
      never match)
  #10 USB records of a boot are no plug-in for a device seen before; the
      storage adapter and its disk are one device; a first sighting, or a
      resume, stays a connection
  #11 a Defender exclusion is one event, "set at or before" its key time
  #12 a Prefetch file recreated at start-up (or a restarted run list) is no
      program birth and no "replaced" row; with no MFT/USN parse the other
      births stand in, never inside a boot window
  #13 a virtual machine's own account (GUID name, its host in System32) and
      Windows' sign-in chain are routine; a look-alike stays notable
  #16 a custom jump list's item is never given an open time
  #19 a date-only install is a day (details.time_basis "date_only", ts_end
      its end); a value that says UTC is that UTC day
"""
import json
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
DAY = "2026-06-12"
ALICE = "S-1-5-21-111-222-333-1001"
D_WINLOGON = "D:\\Windows\\System32\\winlogon.exe"
KERNEL = "Microsoft-Windows-Kernel-General"
POWER = "Microsoft-Windows-Kernel-Power"
W32TIME = "Microsoft-Windows-Time-Service"
SVCHOST = "D:\\Windows\\System32\\svchost.exe"


# ----------------------------------------------------------------- helpers --
def _exec(path, sql, rows=()):
    conn = sqlite3.connect(str(path))
    if rows:
        conn.executemany(sql, rows)
    else:
        conn.executescript(sql)
    conn.commit()
    conn.close()


def _security(d, rows):
    """(EventID, ts, User, Keywords)"""
    _exec(Path(d) / "Log_Claw.db",
          "INSERT INTO SecurityLogs (EventID, Source, EventType, Category, EventTimestampUTC, ComputerName, User, "
          "Keywords, TaskCategory, EventDescription) VALUES (?, '', '', '', ?, 'PC', ?, ?, '', '')", rows)


def _system(d, rows):
    """(EventID, Source, ts, User, Keywords, EventDescription)"""
    _exec(Path(d) / "Log_Claw.db",
          "INSERT INTO SystemLogs (EventID, Source, EventType, Category, EventTimestampUTC, ComputerName, User, "
          "Keywords, EventDescription) VALUES (?, ?, '', '', ?, 'PC', ?, ?, ?)", rows)


def _run(d):
    from uba.engine.behavior_engine import BehaviorEngine
    eng = BehaviorEngine(str(d), disabled_rules=[])
    eng.run()
    timed = eng.store.query_events(page_size=20000)["events"]
    timeless = eng.store.query_events(filters={"timeless": True}, page_size=20000)["events"]
    out = []
    for e in timed + timeless:
        e = dict(e)
        if not isinstance(e.get("details"), dict):
            e["details"] = json.loads(e.get("details_json") or "{}")
        if not isinstance(e.get("evidence"), list):
            e["evidence"] = json.loads(e.get("evidence_json") or "[]")
        out.append(e)
    try:
        eng.close()
    except Exception:
        pass
    return out


def _of(events, rule):
    return [e for e in events if e["rule_id"] == rule]


def _rules():
    with open(os.path.join(HERE, "..", "config", "behavior_rules.json"), encoding="utf-8") as f:
        data = json.load(f)
    rules = data["rules"] if isinstance(data, dict) else data
    return {r["id"]: r for r in rules}


def _kernel(ts, user, new, old, delta_ms, reason, process=""):
    kw = "%s,%s,%d,%d" % (new, old, delta_ms, reason) + (",%s,0x4b8" % process if process else "")
    return (1, KERNEL, ts, user, kw, "The system time was changed.")


# ------------------------------------------------------------------- #1 --
PROFILES_SQL = """
    CREATE TABLE NetworkProfiles (profile_guid TEXT, profile_name TEXT, description TEXT, signature TEXT,
        first_network TEXT, gateway_mac TEXT, dns_suffix TEXT, category INTEGER, category_label TEXT,
        name_type INTEGER, name_type_label TEXT, managed INTEGER, managed_label TEXT, source INTEGER,
        date_created TEXT, date_last_connected TEXT, key_path TEXT, last_written TEXT, time_basis TEXT,
        parsed_at TEXT);
"""
GUID = "{11111111-2222-3333-4444-555555555555}"


def _profile(sig, mac, last="2026-06-12 13:51:38", written="2026-06-12 11:52:00"):
    """A NetworkProfiles row as Regclaw writes it: one per (profile, signature)."""
    return (GUID, "HomeNet", "HomeNet", sig, "HomeNet", mac, "<none>", 1, "Private", 71, "Wireless", 0,
            "Unmanaged", 8, "2026-06-01 09:00:00", last,
            "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\NetworkList\\Profiles\\" + GUID, written,
            "key upper bound", "")


def test_d152_1_a_network_is_one_event_at_its_utc_time(artifacts_dir):
    """A network seen through two gateways is two NetworkProfiles rows (one
    per signature): one event. Its DateLastConnected is the machine's local
    time (Egypt, +2 h)."""
    db = Path(artifacts_dir) / "registry_data.db"
    _exec(db, PROFILES_SQL)
    _exec(db, "INSERT INTO NetworkProfiles VALUES (%s)" % ",".join("?" * 20),
          [_profile("0101030000AA", "aa:bb:cc:00:00:01"), _profile("0101030000BB", "aa:bb:cc:00:00:02")])
    got = [e for e in _of(_run(artifacts_dir), "network_changed") if e["details"].get("network") == "HomeNet"]
    assert len(got) == 1, [(e["ts_start"], e["description"]) for e in got]
    assert got[0]["ts_start"] == "2026-06-12 11:51:38", got[0]["ts_start"]
    assert got[0]["details"].get("first_connected") == "2026-06-01 07:00:00", got[0]["details"]
    assert "aa:bb:cc:00:00:02" in got[0]["details"]["gateway_mac"], got[0]["details"]


def test_d152_1_the_network_list_is_joined_into_one_network(artifacts_dir):
    """With no NetworkProfiles, Network_list holds one row per registry VALUE,
    a Profiles key's and a Signatures key's on different subkeys, tied by
    the signature's ProfileGuid (Regclaw): one network, one event."""
    db = Path(artifacts_dir) / "registry_data.db"
    sig = "010103000F0000F0080000000F0000F0A1B2C3D4E5F6"
    rows = [(GUID, n, d, "REG_SZ", "CafeNet", "2026-06-12 13:51:38", "")
            for n, d in (("ProfileName", "CafeNet"), ("Description", "CafeNet"), ("Managed", "0"),
                         ("Category", "0"), ("DateCreated", "b'\\xea\\x07'"), ("NameType", "71"),
                         ("DateLastConnected", "b'\\xea\\x07'"))]
    rows += [(sig, n, d, "REG_SZ", "CafeNet", "", "aa:bb:cc:00:00:09")
             for n, d in (("ProfileGuid", GUID), ("Description", "CafeNet"), ("Source", "8"),
                          ("DnsSuffix", "<none>"), ("FirstNetwork", "CafeNet"),
                          ("DefaultGatewayMac", "b'\\xaa\\xbb'"))]
    _exec(db, "INSERT INTO Network_list (subkey, name, data, type, network_name, connection_date, gateway_mac, "
              "is_hidden) VALUES (?, ?, ?, ?, ?, ?, ?, '0')", rows)
    got = [e for e in _of(_run(artifacts_dir), "network_changed") if e["details"].get("network") == "CafeNet"]
    assert len(got) == 1, [(e["ts_start"], e["description"]) for e in got]
    assert got[0]["ts_start"] == "2026-06-12 11:51:38", got[0]["ts_start"]
    assert got[0]["details"].get("gateway_mac") == "aa:bb:cc:00:00:09", got[0]["details"]
    assert got[0]["details"].get("profile_guid") == GUID


def test_d152_1_with_no_zone_the_sentence_says_at_or_before(artifacts_dir):
    db = Path(artifacts_dir) / "registry_data.db"
    _exec(db, "DELETE FROM TimeZoneInfo")
    _exec(db, PROFILES_SQL)
    _exec(db, "INSERT INTO NetworkProfiles VALUES (%s)" % ",".join("?" * 20),
          [_profile("0101030000AA", "aa:bb:cc:00:00:01")])
    got = [e for e in _of(_run(artifacts_dir), "network_changed") if e["details"].get("network") == "HomeNet"]
    assert len(got) == 1 and got[0]["ts_start"] == "2026-06-12 11:52:00", got
    assert "at or before 2026-06-12 11:52:00" in got[0]["description"], got[0]["description"]


# ------------------------------------------------------------------- #5 --
def _rel(path):
    """A Windows path below its volume's root, '/'-separated."""
    return os.path.splitdrive(str(path))[1].replace("\\", "/").strip("/")


def test_d152_5_crow_eye_s_own_case_folder_is_not_the_person_s_files(artifacts_dir, tmp_path):
    """A live collection writes its case folder (here kept in Alice's
    Downloads) onto the volume it reads: its copies and temporary files are
    the parse's work. Alice's own download stays hers."""
    case = tmp_path / "Users" / "Alice" / "Downloads" / "Case1"
    shutil.copytree(str(artifacts_dir), str(case / "Target_Artifacts"))
    d = case / "Target_Artifacts"
    own = "./" + _rel(case) + "/Target_Artifacts/browser_extracted/"
    _exec(d / "mft_usn_correlated_analysis.db",
          "INSERT INTO mft_usn_correlated (mft_record_number, fn_filename, reconstructed_path, is_deleted, "
          "usn_reason, usn_timestamp, si_creation_time, si_modification_time) VALUES (?, ?, ?, 0, '', '', ?, ?)",
          [(900 + i, "Login Data %d" % i, own + "Login Data %d" % i, DAY + " 14:00:00", "2026-05-01 08:00:00")
           for i in range(3)]
          + [(990, "tmpfile", "./" + _rel(case) + "/tmp/tmpfile", "", "")])
    # 150 of the parse's temporary files deleted in the case folder's tmp
    _exec(d / "USN_journal.db",
          "INSERT INTO journal_events (volume_letter, filename, usn, major_version, frn, parent_frn, timestamp, "
          "reason, source_info, security_id, file_attributes, record_length, parsed_at) "
          "VALUES ('C', ?, ?, 2, '990', '990', ?, 'FILE_DELETE | CLOSE', '', '', '', 0, '')",
          [("f_%03d" % i, 10000 + i, DAY + " 16:00:%02d" % (i % 60)) for i in range(150)])
    events = _run(d)
    copies = _of(events, "file_copy_inferred")
    names = [n for e in copies for n in e["details"].get("sample_files") or []]
    assert not any(n.startswith("Login Data") for n in names), names
    assert "movie.mp4" in names, "Alice's own download is still hers"
    deleted = [e for e in _of(events, "file_deleted") if (e["ts_start"] or "").startswith(DAY + " 16:00")]
    assert deleted == [], [e["description"] for e in deleted]


def _own_ctx(tmp_path, live, volumes=None, modes=None):
    from uba.engine.extractors.context import ExtractorContext
    case = tmp_path / "Users" / "Alice" / "Downloads" / "Case1"
    (case / "Target_Artifacts").mkdir(parents=True)
    modes = modes if modes is not None else (["live"] if live else [])
    if modes:
        (case / "logs").mkdir()
        (case / "logs" / "parse_status.json").write_text(json.dumps({"runs": [{"mode": m} for m in modes]}))

    class Pool(object):
        artifacts_dir = str(case / "Target_Artifacts")

    ctx = ExtractorContext(Pool(), None, None)
    ctx.system_drive = "c:"
    ctx.volumes = volumes or {}
    return ctx, case


def test_d152_5_a_temp_folder_is_crow_eye_s_only_live_and_in_tempfile_s_shape(tmp_path):
    temp = "Users/Alice/AppData/Local/Temp/"
    ctx, _case = _own_ctx(tmp_path / "a", live=False)
    # an imported (not live) case: nothing in a Temp folder is Crow-Eye's
    assert not ctx.is_own_output(temp + "crow_browser_ab12cd34/Login Data", "C")
    ctx, case = _own_ctx(tmp_path / "b", live=True)
    assert ctx.is_own_output(temp + "crow_browser_ab12cd34/Login Data", "C")
    # not tempfile's shape (8 random characters), not directly in a user's
    # Temp, or on another volume: the person's
    assert not ctx.is_own_output(temp + "crow_stuff/x.exe", "C")
    assert not ctx.is_own_output(temp + "crow_browser_ab12cd34evil/x.exe", "C")
    assert not ctx.is_own_output("Users/Alice/Documents/Temp/crow_browser_ab12cd34/x.exe", "C")
    assert not ctx.is_own_output("Temp/crow_browser_ab12cd34/x.exe", "C")
    assert not ctx.is_own_output(temp + "crow_browser_ab12cd34/x.exe", "E")
    # the case folder on a volume named by its device: the case's drive only
    rel = _rel(case) + "/Target_Artifacts/x.db"
    drive = os.path.splitdrive(str(case))[0].lower()
    assert ctx.is_own_output(rel, drive[:1])
    assert not ctx.is_own_output(rel, "\\Device\\HarddiskVolume9")
    ctx2, case2 = _own_ctx(tmp_path / "c", live=True, volumes={"harddiskvolume9": "q:"})
    assert not ctx2.is_own_output(_rel(case2) + "/Target_Artifacts/x.db", "\\Device\\HarddiskVolume9")
    ctx3, case3 = _own_ctx(tmp_path / "d", live=True, volumes={"harddiskvolume9": drive})
    assert ctx3.is_own_output(_rel(case3) + "/Target_Artifacts/x.db", "\\Device\\HarddiskVolume9")
    # a case parsed live AND offline (or from an image) is not known to be
    # live (Crow-Eye's own rule, ParseStatusStore.modes()): Temp is the person's
    for mixed in (["live", "offline"], ["image", "live"]):
        ctx4, _c = _own_ctx(tmp_path / ("m" + mixed[0]), live=False, modes=mixed)
        assert not ctx4.is_live_case(), mixed
        assert not ctx4.is_own_output(temp + "crow_browser_ab12cd34/Login Data", "C"), mixed


# ------------------------------------------------------------------- #8 --
def test_d152_8_clock_changes_are_merged_rated_and_a_sleep_is_no_change(artifacts_dir):
    _system(artifacts_dir, [
        # Windows Time sets the clock in three steps in one second: -0.5 s .. -2.4 s
        _kernel(DAY + " 06:00:00", "S-1-5-19", DAY + "T06:00:00.0000000Z", DAY + "T06:00:00.5000000Z", -500, 1,
                SVCHOST),
        _kernel(DAY + " 06:00:00", "S-1-5-19", DAY + "T06:00:00.6000000Z", DAY + "T06:00:01.8000000Z", -1200, 1,
                SVCHOST),
        _kernel(DAY + " 06:00:00", "S-1-5-19", DAY + "T06:00:00.7000000Z", DAY + "T06:00:03.1000000Z", -2400, 1,
                SVCHOST),
        (37, W32TIME, DAY + " 06:00:10", "S-1-5-19", "time.windows.com,0x9", "The time provider is now valid."),
        # a sleep at 05:01:49 and a resume: the hardware clock catches up 7 h 15 min
        (42, POWER, "2026-06-11 22:01:49", "N/A", "", "The system is entering sleep."),
        _kernel("2026-06-12 05:16:58", "N/A", "2026-06-12T05:16:58.0000000Z", "2026-06-11T22:01:54.2720000Z",
                26103728, 2),
        (107, POWER, "2026-06-12 05:16:58", "N/A", "", "The system has resumed from sleep."),
        # a real change: two hours forward by the Settings app, kernel and 4616 both
        _kernel(DAY + " 15:00:00", "N/A", DAY + "T17:00:00.0000000Z", DAY + "T15:00:00.0000000Z", 7200000, 1,
                "C:\\Windows\\ImmersiveControlPanel\\SystemSettings.exe"),
    ])
    _security(artifacts_dir, [
        (4616, DAY + " 15:00:00", "Alice",
         ALICE + ",Alice,PC,0x9a01," + DAY + "T15:00:00.0000000Z," + DAY + "T17:00:00.0000000Z,0x4b8,"
         "C:\\Windows\\ImmersiveControlPanel\\SystemSettings.exe")])
    got = _of(_run(artifacts_dir), "time_changed")
    sync = [e for e in got if e["ts_start"] == DAY + " 06:00:00"]
    assert len(sync) == 1 and sync[0]["severity"] == "routine" and sync[0]["aggregate_count"] == 3, \
        [(e["severity"], e["description"]) for e in sync]
    gap = [e for e in got if e["ts_start"] == DAY + " 05:16:58"]
    assert len(gap) == 1 and gap[0]["severity"] == "routine" and gap[0]["details"].get("power_gap"), gap
    assert "not a clock change" in gap[0]["description"] and "jumped" not in gap[0]["description"]
    real = [e for e in got if e["ts_start"] == DAY + " 15:00:00"]
    assert len(real) == 1, [e["description"] for e in real]
    assert real[0]["severity"] != "routine"
    assert {r["table"] for r in real[0]["evidence"]} >= {"SystemLogs", "SecurityLogs"}, real[0]["evidence"]


def test_d152_8_a_clock_set_forward_then_a_shutdown_is_no_sleep(artifacts_dir):
    """Alice sets the clock 2 h forward with PowerShell and shuts down 3
    minutes later: the shutdown is near the NEW time, and the 4616 names
    PowerShell and Alice - never "off or asleep"."""
    ps = "D:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    _system(artifacts_dir, [
        (1, KERNEL, DAY + " 10:00:00", "N/A",
         DAY + "T12:00:00.0000000Z," + DAY + "T10:00:00.0000000Z,7200000", "The system time was changed."),
        (13, KERNEL, DAY + " 12:03:00", "N/A", "", "The operating system is shutting down."),
        # the same with no 4616: a stop near the new time explains nothing
        (1, KERNEL, DAY + " 16:00:00", "N/A",
         DAY + "T18:00:00.0000000Z," + DAY + "T16:00:00.0000000Z,7200000", "The system time was changed."),
        (6006, "EventLog", DAY + " 18:03:00", "N/A", "", "The Event log service was stopped."),
    ])
    _security(artifacts_dir, [
        (4616, DAY + " 10:00:00", "Alice",
         ALICE + ",Alice,PC,0x9a01," + DAY + "T10:00:00.0000000Z," + DAY + "T12:00:00.0000000Z,0x4b8," + ps)])
    got = {e["ts_start"]: e for e in _of(_run(artifacts_dir), "time_changed")}
    for ts in (DAY + " 10:00:00", DAY + " 16:00:00"):
        e = got[ts]
        assert e["severity"] != "routine" and not e["details"].get("power_gap"), (ts, e["description"])
        assert "off or asleep" not in e["description"], e["description"]


def test_d152_8_a_start_minutes_after_a_jump_is_no_power_gap(artifacts_dir):
    """The clock jumps forward to 19:00 and the computer starts at 19:02: a
    start that late is a restart after the change, not the start the clock
    caught up at (the re-review: a start counts only up to ~10 s after)."""
    _system(artifacts_dir, [
        (1, KERNEL, DAY + " 19:00:00", "N/A",
         DAY + "T19:00:00.0000000Z," + DAY + "T17:00:00.0000000Z,7200000", "The system time was changed."),
        (12, KERNEL, DAY + " 19:02:00", "N/A", "", "The operating system started."),
    ])
    (e,) = [e for e in _of(_run(artifacts_dir), "time_changed") if e["ts_start"] == DAY + " 19:00:00"]
    assert e["severity"] != "routine" and not e["details"].get("power_gap"), e["description"]


def test_d152_8_a_small_change_by_another_program_or_account_stays_notable(artifacts_dir):
    """Only Windows Time (svchost.exe in the case's System32, as SYSTEM or
    LOCAL SERVICE) or the hardware clock's read makes a routine correction."""
    tool = "D:\\Users\\Alice\\Tools\\settime.exe"
    _system(artifacts_dir, [
        _kernel(DAY + " 07:00:00", "N/A", DAY + "T06:59:00.0000000Z", DAY + "T07:00:00.0000000Z", -60000, 1, tool),
        _kernel(DAY + " 07:10:00", "N/A", DAY + "T07:09:30.0000000Z", DAY + "T07:10:00.0000000Z", -30000, 1,
                "E:\\Windows\\System32\\svchost.exe"),
        _kernel(DAY + " 07:20:00", "N/A", DAY + "T07:19:30.0000000Z", DAY + "T07:20:00.0000000Z", -30000, 1,
                SVCHOST),
    ])
    _security(artifacts_dir, [
        (4616, DAY + " 07:20:00", "Alice",
         ALICE + ",Alice,PC,0x9a01," + DAY + "T07:20:00.0000000Z," + DAY + "T07:19:30.0000000Z,0x4b8," + SVCHOST),
        (4616, DAY + " 07:30:00", "Alice",
         ALICE + ",Alice,PC,0x9a01," + DAY + "T07:30:00.0000000Z," + DAY + "T07:29:40.0000000Z,0x4b8," + tool),
    ])
    got = {e["ts_start"]: e for e in _of(_run(artifacts_dir), "time_changed")}
    for hm in ("07:00", "07:10", "07:20", "07:30"):
        e = got[DAY + " " + hm + ":00"]
        assert e["severity"] != "routine" and not e["details"].get("correction"), (hm, e["description"])


# ------------------------------------------------------------------- #9 --
ENUM = "Administrators,Builtin,S-1-5-32-544,{sid},{name},PC,0x9a01,{pid},{proc}"


def test_d152_9_account_lookups_name_the_program_and_rate_by_it(artifacts_dir):
    bash = "D:\\Program Files\\Git\\usr\\bin\\bash.exe"
    unknown = "C:\\Users\\Alice\\AppData\\Local\\Temp\\enum.exe"
    rows = [(4799, DAY + " 13:05:%02d" % i, "Alice", ENUM.format(sid=ALICE, name="Alice", pid="0x10", proc=bash))
            for i in range(30)]
    rows += [(4798, DAY + " 14:05:%02d" % i, "Alice",
              ENUM.format(sid=ALICE, name="Alice", pid="0x11", proc="C:\\Windows\\System32\\net1.exe"))
             for i in range(2)]
    rows += [(4799, DAY + " 15:05:%02d" % i, "Alice", ENUM.format(sid=ALICE, name="Alice", pid="0x12", proc=unknown))
             for i in range(25)]
    _security(artifacts_dir, rows)
    got = {e["details"].get("process_path"): e for e in _of(_run(artifacts_dir), "account_enumeration")}
    git = got[bash]
    assert git["severity"] == "routine", git["description"]
    assert git["description"].startswith("'bash.exe' looked up"), git["description"]
    assert got["C:\\Windows\\System32\\net1.exe"]["severity"] == "notable"
    assert got[unknown]["severity"] == "notable"
    assert got[unknown]["description"].startswith("'enum.exe' looked up")


def test_d152_9_no_look_alike_passes_as_a_known_program(artifacts_dir):
    """The benign list is anchored to the case's system drive (D:) and names
    programs, never a folder's every program: each of these stays notable."""
    callers = {
        "08": "D:\\Users\\Alice\\AppData\\Local\\Temp\\git\\usr\\bin\\scan.exe",   # a Git look-alike
        "09": "D:\\Program Files\\Git\\usr\\bin\\getent.exe",                       # Git's, but an enumerator
        "10": "D:\\Program Files\\Git\\usr\\bin\\id.exe",
        "11": "D:\\Windows\\System32\\lsass.exe",                                    # SAMR runs through it
        "12": "D:\\Windows\\System32\\wbem\\WmiPrvSE.exe",                           # WMI runs through it
        "13": "D:\\Users\\Alice\\Downloads\\Application\\chrome.exe",                # not a browser's install
        "14": "C:\\Windows\\System32\\svchost.exe",                                  # not the system drive
    }
    rows = []
    for hour, proc in callers.items():
        rows += [(4799, DAY + " %s:05:%02d" % (hour, i), "Alice",
                  ENUM.format(sid=ALICE, name="Alice", pid="0x2" + hour, proc=proc)) for i in range(25)]
    # the real Git bash, however many lookups: its own work, and it never
    # counts towards the subject's hour
    bash = "D:\\Program Files\\Git\\usr\\bin\\bash.exe"
    rows += [(4799, DAY + " 16:%02d:%02d" % (i // 60, i % 60), "Alice",
              ENUM.format(sid=ALICE, name="Alice", pid="0x30", proc=bash)) for i in range(120)]
    # in that hour, the real Chrome's own lookups stay its own work too
    chrome = "D:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
    rows += [(4799, DAY + " 16:30:%02d" % i, "Alice",
              ENUM.format(sid=ALICE, name="Alice", pid="0x31", proc=chrome)) for i in range(10)]
    _security(artifacts_dir, rows)
    got = {e["details"].get("process_path"): e for e in _of(_run(artifacts_dir), "account_enumeration")}
    for hour, proc in callers.items():
        assert got[proc]["severity"] == "notable", (proc, got[proc]["severity"], got[proc]["description"])
    assert got[bash]["severity"] == "routine" and got[bash]["aggregate_count"] == 120, got[bash]
    assert got[chrome]["severity"] == "routine", got[chrome]["description"]


def test_d152_9_a_folder_a_user_can_write_to_is_never_a_known_program_s(artifacts_dir):
    """A renamed tool saved as bash.exe in a per-user Git folder or under
    Users\\Public is no known program: past the threshold it is notable."""
    callers = {
        "08": "D:\\Users\\Alice\\AppData\\Local\\Programs\\Git\\bin\\bash.exe",
        "09": "D:\\Users\\Public\\Git\\usr\\bin\\bash.exe",
        "10": "D:\\Users\\Alice\\AppData\\Local\\Google\\Chrome\\Application\\chrome.exe",
        "11": "D:\\Program Files\\Git\\usr\\bin\\..\\..\\..\\Users\\Public\\bash.exe",
        "12": "\\Device\\HarddiskVolume7\\Windows\\System32\\svchost.exe",   # a volume the case cannot place
    }
    rows = []
    for hour, proc in callers.items():
        rows += [(4799, DAY + " %s:%02d:%02d" % (hour, i // 60, i % 60), "Alice",
                  ENUM.format(sid=ALICE, name="Alice", pid="0x4" + hour, proc=proc)) for i in range(500)]
    _security(artifacts_dir, rows)
    got = {e["details"].get("process_path"): e for e in _of(_run(artifacts_dir), "account_enumeration")}
    for hour, proc in callers.items():
        assert got[proc]["severity"] == "notable", (proc, got[proc]["description"])
        assert got[proc]["details"].get("caller_kind") != "benign", proc


def test_d152_9_placing_a_path_never_guesses_a_volume_or_walks_up():
    from uba.engine.extractors import logs

    class Ctx(object):
        system_drive = "d:"
        volumes = {}

    ctx = Ctx()
    dev = "\\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe"
    assert logs._placed(ctx, dev) == "", "an unmapped device is never placed"
    assert not logs._in_system32(ctx, dev)
    ctx.volumes = {"harddiskvolume3": "d:"}
    assert logs._placed(ctx, dev) == "d:\\windows\\system32\\svchost.exe"
    assert logs._in_system32(ctx, dev)
    assert logs._placed(ctx, "D:\\Windows\\System32\\..\\..\\Users\\Public\\svchost.exe") == ""
    assert logs._placed(ctx, "D:\\Windows\\.\\System32\\svchost.exe") == ""
    rx = logs._caller_pattern(ctx, "{sysdrive}\\program files\\*\\bash.exe")
    assert rx.match("d:\\program files\\git\\bash.exe")
    assert not rx.match("d:\\program files\\..\\bash.exe") and not rx.match("d:\\program files\\.\\bash.exe")
    assert logs._caller_pattern(ctx, "{profile}\\bash.exe") is None, "no placeholder for a user's profile"


# ------------------------------------------------------------------ #10 --
PARTITION_SQL = """
    CREATE TABLE partition_diagnostic (EventTimestampUTC TEXT, BusType TEXT, Manufacturer TEXT, Model TEXT,
        SerialNumber TEXT, Capacity TEXT, PartitionCount TEXT, DiskId TEXT);
"""


def test_d152_10_usb_records_of_a_start_up_are_no_plug_in_and_one_device(artifacts_dir):
    _system(artifacts_dir, [(12, KERNEL, DAY + " 08:00:00", "N/A", "", "The operating system started.")])
    _exec(Path(artifacts_dir) / "registry_data.db",
          "INSERT INTO USBDevices (device_id, description, manufacturer, friendly_name, last_connected) "
          "VALUES (?, ?, '', '', ?)",
          [("VID_046D&PID_C52B\\5&1", "USB Receiver", DAY + " 08:00:20"),
           ("VID_2109&PID_0715\\MSFT30ABCDEFA81064",
            "@uaspstor.inf,%generic.devicedesc%;USB Attached SCSI (UAS) Mass Storage Device", DAY + " 08:00:12")])
    _exec(Path(artifacts_dir) / "Log_Claw.db", PARTITION_SQL)
    _exec(Path(artifacts_dir) / "Log_Claw.db",
          "INSERT INTO partition_diagnostic VALUES (?, '7', 'HKVSN', 'ESSD-T200N', 'ABCDEFA81064', ?, '1', "
          "'{disk-1}')",
          [("2026-06-10 15:00:00", "512110190592"), ("2026-06-10 18:00:00", "0"),
           (DAY + " 08:00:13", "512110190592")])
    events = _run(artifacts_dir)
    usb = _of(events, "usb_connected")
    receiver = [e for e in usb if e["details"].get("device") == "USB Receiver"]
    assert len(receiver) == 1 and receiver[0]["severity"] == "routine", receiver
    assert "plugged in" not in receiver[0]["description"].replace("not plugged in", "")
    assert not [e for e in usb if "2109" in str(e["details"].get("device_id"))], "the adapter is told with its disk"
    disk = sorted(_of(events, "usb_storage_connection"), key=lambda e: e["ts_start"])
    assert [e["severity"] for e in disk] == ["notable", "routine"], [(e["ts_start"], e["severity"]) for e in disk]
    assert disk[1]["details"].get("present_at_start") and "UAS" in disk[1]["details"].get("adapter", "")


def test_d152_10_a_new_drive_at_a_boot_or_a_resume_stays_a_connection(artifacts_dir):
    """A drive never seen before, recorded at a boot, is a connection; so is a
    drive seen before that arrives at a RESUME (a resume re-detects no
    device): neither is "attached at start"."""
    _system(artifacts_dir, [(12, KERNEL, DAY + " 08:00:00", "N/A", "", "The operating system started."),
                            (107, POWER, DAY + " 09:00:00", "N/A", "", "The system has resumed from sleep.")])
    _exec(Path(artifacts_dir) / "registry_data.db",
          "INSERT INTO USBDevices (device_id, description, manufacturer, friendly_name, last_connected) "
          "VALUES (?, ?, '', '', ?)",
          [("VID_0951&PID_1666\\0011AABBCCDD99",
            "@usbstor.inf,%usbstor.devicedesc%;USB Mass Storage Device", DAY + " 08:00:20")])
    _exec(Path(artifacts_dir) / "Log_Claw.db", PARTITION_SQL)
    _exec(Path(artifacts_dir) / "Log_Claw.db",
          "INSERT INTO partition_diagnostic VALUES (?, '7', 'Kingston', ?, ?, ?, '1', ?)",
          [(DAY + " 08:00:21", "DataTraveler", "60A44C413B9AF0B1E9A10039", "31000000000", "{disk-new}"),
           ("2026-06-10 15:00:00", "Old Stick", "112233445566", "16000000000", "{disk-old}"),
           ("2026-06-10 18:00:00", "Old Stick", "112233445566", "0", "{disk-old}"),
           (DAY + " 09:00:03", "Old Stick", "112233445566", "16000000000", "{disk-old}")])
    events = _run(artifacts_dir)
    new = [e for e in _of(events, "usb_connected") if "0951" in str(e["details"].get("device_id"))]
    assert len(new) == 1 and new[0]["severity"] != "routine", [(e["severity"], e["description"]) for e in new]
    assert not new[0]["details"].get("present_at_start"), new[0]["details"]
    disks = _of(events, "usb_storage_connection")
    for e in disks:
        if e["ts_start"] in (DAY + " 08:00:21", DAY + " 09:00:03"):
            assert e["severity"] != "routine" and not e["details"].get("present_at_start"), \
                (e["ts_start"], e["description"])
    assert {e["ts_start"] for e in disks} >= {DAY + " 08:00:21", DAY + " 09:00:03"}, [e["ts_start"] for e in disks]


# ------------------------------------------------------------------ #11 --
def test_d152_11_a_defender_exclusion_is_one_event_set_at_or_before(artifacts_dir):
    db = Path(artifacts_dir) / "registry_data.db"
    conn = sqlite3.connect(str(db))
    row = conn.execute("SELECT exclusion_type, value, key_path, last_written, time_basis "
                       "FROM DefenderExclusions LIMIT 1").fetchone()
    conn.execute("INSERT INTO DefenderExclusions (exclusion_type, value, source, key_path, last_written, "
                 "time_basis, parsed_at) VALUES (?, ?, 'policy', ?, ?, ?, '')", row)
    conn.commit()
    conn.close()
    got = _of(_run(artifacts_dir), "defender_exclusion")
    assert len(got) == 1, [e["description"] for e in got]
    assert "(set at or before %s)" % row[3] in got[0]["description"], got[0]["description"]
    assert sum(r.get("count", 0) for r in got[0]["evidence"]) == 2
    assert got[0]["severity"] == _rules()["defender_exclusion"]["severity"]


# ------------------------------------------------------------------ #12 --
def test_d152_12_a_prefetch_birth_is_never_a_replacement_and_start_up_files_no_birth():
    from uba.engine.extractors import signals
    from uba.engine.models import EvidenceRef

    class Ctx(object):
        case_rules = None

        def boot_before(self, ts, window_s=120.0, lead_s=5.0):
            return 1.0 if str(ts).startswith(DAY + " 08:00") else None

    ctx = Ctx()
    case = signals._Case(ctx, DAY + " 20:00:00")
    item = signals._Item("c:\\tools\\app.exe", "C:\\Tools\\app.exe")
    ref = EvidenceRef(db="prefetch", table="prefetch_data", rowids=[1], count=1)
    bound = (DAY + " 07:00:00", "srum_edge", None)
    image_dt = datetime(2026, 6, 12, 20, 0, 0)
    rule = dict(_rules()["program_first_seen"])
    for source in ("prefetch_run", "prefetch_file"):
        row = signals._replaced_row(ctx, rule, item, bound, [(DAY + " 08:00:30", source, ref)],
                                    DAY + " 20:00:00", image_dt, case)
        assert row is None, (source, row and row.description)
    # the MFT's own birth still shows a new file at the path
    row = signals._replaced_row(ctx, rule, item, bound, [(DAY + " 08:00:30", "mft_fn", ref)],
                                DAY + " 20:00:00", image_dt, case)
    assert row is not None and row.details["kind"] == "replaced"


def test_d152_12_a_prefetch_file_made_at_start_up_is_no_birth():
    """Windows recreates Prefetch files at start-up: a file made 20 s after
    the computer started is no birth of the program; its first kept run, and
    a file made outside a start-up, still are."""
    from uba.engine.extractors import signals

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE prefetch_data (executable_name TEXT, run_count INTEGER, last_executed TEXT, "
                 "run_times TEXT, resources TEXT, created_on TEXT)")
    for exe, made in (("APP.EXE", DAY + " 08:00:20"), ("TOOL.EXE", DAY + " 07:30:00")):
        conn.execute("INSERT INTO prefetch_data VALUES (?, 2, ?, ?, ?, ?)",
                     (exe, DAY + " 09:00:00", json.dumps([DAY + " 08:01:30", DAY + " 09:00:00"]),
                      json.dumps([{"path": "C:\\Tools\\" + exe}]), made))

    class Pool(object):
        def get(self, db):
            return conn if db == "prefetch" else None

        def has_table(self, db, table):
            return db == "prefetch"

        def has_column(self, db, table, column):
            return db == "prefetch"

    class Ctx(object):
        case_rules = None
        pool = Pool()

        def boot_before(self, ts, window_s=120.0, lead_s=5.0):
            return 1.0 if str(ts).startswith(DAY + " 08:00") else None

    case = signals._Case(Ctx(), DAY + " 20:00:00")
    signals._prefetch(case)
    births = {}
    for key, item in case.programs.items():
        births[item.path.rsplit("\\", 1)[-1].upper()] = sorted(
            (b[1], b[0]) for b in item.births + case.file(key).births)
    assert births["APP.EXE"] == [("prefetch_run", DAY + " 08:01:30")], births
    assert ("prefetch_file", DAY + " 07:30:00") in births["TOOL.EXE"], births


def test_d152_12_with_no_file_records_the_other_births_stand_in_but_never_at_a_boot():
    from uba.engine.extractors import signals
    from uba.engine.models import EvidenceRef

    class Ctx(object):
        case_rules = None

        def boot_before(self, ts, window_s=120.0, lead_s=5.0):
            return 1.0 if str(ts).startswith(DAY + " 08:00") else None

    ctx = Ctx()
    item = signals._Item("c:\\tools\\app.exe", "C:\\Tools\\app.exe")
    ref = EvidenceRef(db="logs", table="SystemLogs", rowids=[1], count=1)
    bound = (DAY + " 07:00:00", "srum_edge", None)
    image_dt = datetime(2026, 6, 12, 20, 0, 0)
    rule = dict(_rules()["program_first_seen"])
    case = signals._Case(ctx, DAY + " 20:00:00")     # no MFT/USN parse read
    row = signals._replaced_row(ctx, rule, item, bound, [(DAY + " 10:00:00", "service_install", ref)],
                                DAY + " 20:00:00", image_dt, case)
    assert row is not None and row.details["kind"] == "replaced"
    row = signals._replaced_row(ctx, rule, item, bound, [(DAY + " 08:00:30", "service_install", ref)],
                                DAY + " 20:00:00", image_dt, case)
    assert row is None, "a birth inside a boot window is Windows rewriting its records"
    case.file_births = True                           # the MFT/USN parse was read
    row = signals._replaced_row(ctx, rule, item, bound, [(DAY + " 10:00:00", "service_install", ref)],
                                DAY + " 20:00:00", image_dt, case)
    assert row is None


# ------------------------------------------------------------------ #13 --
RUNAS = ("{sid},{name},PC,0x3e7,{{00000000-0000-0000-0000-000000000000}},{target},{domain},"
         "{{00000000-0000-0000-0000-000000000000}},localhost,localhost,0x2a4,{proc},127.0.0.1,0")
LOGON = ("S-1-5-18,PC$,WG,0x3e7,{sid},{user},PC,{lid},{lt},User32,Negotiate,-,-,-,-,0,0x0,"
         "C:\\Windows\\System32\\winlogon.exe,-,-")


def test_d152_13_a_virtual_machine_s_account_and_the_sign_in_chain_are_routine(artifacts_dir):
    vm = "2D7B6C2E-1A3B-4C5D-8E9F-0A1B2C3D4E5F"
    _security(artifacts_dir, [
        (4648, DAY + " 13:20:00", "SYSTEM", RUNAS.format(sid="S-1-5-18", name="PC$", target=vm,
                                                          domain="NT VIRTUAL MACHINE",
                                                          proc="D:\\Windows\\System32\\vmcompute.exe")),
        (4648, DAY + " 13:30:00", "SYSTEM", RUNAS.format(sid="S-1-5-18", name="PC$", target="Alice", domain="PC",
                                                          proc=D_WINLOGON)),
        (4624, DAY + " 13:30:04", "Alice", LOGON.format(sid=ALICE, user="Alice", lid="0x9a77", lt="2")),
        (4648, DAY + " 13:40:00", "Alice", RUNAS.format(sid=ALICE, name="Alice", target="admin", domain="PC",
                                                         proc="C:\\Windows\\System32\\consent.exe")),
    ])
    got = {e["ts_start"][11:16]: e for e in _of(_run(artifacts_dir), "explicit_credentials")}
    assert got["13:20"]["severity"] == "routine", got["13:20"]["description"]
    assert "virtual machine" in got["13:20"]["description"]
    assert got["13:30"]["severity"] == "routine", got["13:30"]["description"]
    assert got["13:40"]["severity"] == "notable", "a person's own run-as stays notable"


def test_d152_13_a_look_alike_of_a_virtual_machine_s_account_stays_notable(artifacts_dir):
    vm = "2D7B6C2E-1A3B-4C5D-8E9F-0A1B2C3D4E5F"
    host = "D:\\Windows\\System32\\vmcompute.exe"
    _security(artifacts_dir, [
        # the domain, but a person's name
        (4648, DAY + " 14:10:00", "SYSTEM", RUNAS.format(sid="S-1-5-18", name="PC$", target="admin",
                                                          domain="NT VIRTUAL MACHINE", proc=host)),
        # a GUID name, but a program of the person's
        (4648, DAY + " 14:20:00", "SYSTEM", RUNAS.format(sid="S-1-5-18", name="PC$", target=vm,
                                                          domain="NT VIRTUAL MACHINE",
                                                          proc="D:\\Users\\Alice\\vmcompute.exe")),
        # the person asking, not SYSTEM
        (4648, DAY + " 14:30:00", "Alice", RUNAS.format(sid=ALICE, name="Alice", target=vm,
                                                         domain="NT VIRTUAL MACHINE", proc=host)),
    ])
    got = {e["ts_start"][11:16]: e for e in _of(_run(artifacts_dir), "explicit_credentials")}
    for hm in ("14:10", "14:20", "14:30"):
        assert got[hm]["severity"] == "notable", (hm, got[hm]["description"])
        assert not got[hm]["details"].get("virtual_machine_account"), got[hm]["details"]


# ------------------------------------------------------------------ #16 --
def test_d152_16_a_custom_jump_list_item_has_no_open_time(artifacts_dir):
    chrome = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
    _exec(Path(artifacts_dir) / "LnkDB.db",
          "INSERT INTO Custom_JumpLists (entry_id, Source_Name, Source_Path, AppDesc, Local_Path, Time_Access) "
          "VALUES (?, ?, ?, 'Unknown', ?, ?)",
          [(10 + i, "c%d.customDestinations-ms" % i,
            "C:\\Users\\Alice\\AppData\\Roaming\\Microsoft\\Windows\\Recent\\CustomDestinations\\c%d."
            "customDestinations-ms" % i, chrome, DAY + " 0%d:00:00" % i) for i in range(3)])
    got = [e for e in _of(_run(artifacts_dir), "file_opened")
           if any(r.get("table") == "Custom_JumpLists" for r in e["evidence"])]
    assert got and all(not e["ts_start"] for e in got), [(e["ts_start"], e["description"]) for e in got]
    browser = [e for e in got if "chrome" in str(e["details"].get("path") or "").lower()]
    assert len(browser) == 1 and browser[0]["aggregate_count"] == 3, [e["description"] for e in browser]
    notes = [e for e in got if "notes.txt" in str(e["details"].get("path") or "")]
    assert len(notes) == 1 and "opened" not in notes[0]["description"].replace("when the item was opened", "")


# ------------------------------------------------------------------ #19 --
def test_d152_19_a_date_only_install_is_its_local_day(artifacts_dir):
    _exec(Path(artifacts_dir) / "amcache.db",
          "INSERT INTO InventoryApplication (name, publisher, install_date) VALUES (?, ?, ?)",
          [("Contoso Viewer", "Contoso", "06/02/2026 00:00:00"),
           ("Fabrikam Notes", "Fabrikam", "2026-06-03T00:00:00Z")])
    got = {e["details"].get("name"): e for e in _of(_run(artifacts_dir), "app_installed")}
    zip7 = got["7-Zip"]
    assert zip7["details"].get("time_basis") == "date_only" and zip7["details"].get("day") == "2026-06-01", \
        zip7["details"]
    # the machine's day (Egypt, +2 h) starts at 22:00 UTC the day before
    assert zip7["ts_start"] == "2026-05-31 22:00:00", zip7["ts_start"]
    assert zip7["ts_end"] == "2026-06-01 21:59:59", zip7["ts_end"]
    assert "on 2026-06-01" in zip7["description"]
    viewer = got["Contoso Viewer"]
    assert viewer["details"].get("day") == "2026-06-02" and viewer["ts_start"] == "2026-06-01 22:00:00"
    # a value that says it is UTC is that UTC day, never shifted
    notes = got["Fabrikam Notes"]
    assert notes["details"].get("day") == "2026-06-03", notes["details"]
    assert (notes["ts_start"], notes["ts_end"]) == ("2026-06-03 00:00:00", "2026-06-03 23:59:59"), notes
