"""Round D152-UBA6D (desktop 0.15.2, before build #7): red is for urgent
things only. Synthetic data; the vendors and programs are made up.

  #1  a mass delete or rename is red only for a person's own files, a mass
      delete of programs' binaries in the system's folders, or a
      ransomware-style rename (many of a person's files given a new or an
      added extension); a file saved under a temporary name and renamed to
      its own is one write, never part of a mass rename; programs' working
      files (temporary, cache, log, lock, journal files, Temp and cache
      folders, application data, an update's or servicing's leftovers) are
      worth a look at most
  #2  an install record of the bare vendor folder vouches for no folder
      below it: a parent match only strictly inside the vendor folder
  #3  DOCUME~1 at a drive's root is Documents and Settings, APPLIC~1 is
      Application Data; the profiles' old folder names are user-writable
  #4  a '..' in a program's path counts as inside Windows (no log exemption)
  #5  a demoted start-up row says which install record earned it

The review's gaps: A and B, a person's data by its extension wherever it
lies but Windows', programs' and the system's own folders and AppData's
Temp and caches; C, junk files never dilute a person's files in a mass
operation (the count across bursts within an hour is not in this round).
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from uba.engine.extractors import artifacts, files

_FMT = "%Y-%m-%d %H:%M:%S"
_START = datetime(2026, 6, 12, 10, 0, 0)
RED = ("suspicious", "critical")


# ----------------------------------------------------------------- helpers --
def _slim_events(d):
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


def _journal(d, rows):
    con = sqlite3.connect(os.path.join(str(d), "USN_journal.db"))
    for k, (name, frn, ts, reason) in enumerate(rows):
        con.execute("INSERT INTO journal_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ["C", name, 500000 + k, 2, str(frn), "777", ts, reason, "", "", "", 0, ""])
    con.commit()
    con.close()


def _renames(pairs, frn0=60000):
    rows = []
    for i, (old, new) in enumerate(pairs):
        ts = (_START + timedelta(seconds=i)).strftime(_FMT)
        rows.append((old, frn0 + i, ts, "RENAME_OLD_NAME"))
        rows.append((new, frn0 + i, ts, "RENAME_NEW_NAME | CLOSE"))
    return rows


def _deletes(names, frn0=80000):
    return [(name, frn0 + i, (_START + timedelta(seconds=i)).strftime(_FMT), "FILE_DELETE | CLOSE")
            for i, name in enumerate(names)]


def _mass(events, rule):
    return [e for e in events if e["rule_id"] == rule and (e.get("aggregate_count") or 0) >= 100]


# ------------------------------------------------------------------- #1a ---
@pytest.mark.parametrize("old, new", [
    (".f_0001a2.tool-4242-ab12cd.partial", "f_0001a2"),
    ("module.cpython-312.pyc.2210", "module.cpython-312.pyc"),
    ("settings.json.tmp", "settings.json"),
    ("report.docx~", "report.docx"),
    ("state.db.new", "state.db"),
    ("index.html.3f9a1c2e", "index.html"),
])
def test_uba6d_1a_a_file_saved_under_a_temporary_name_is_one_write(old, new):
    assert files._atomic_rename(old, new)


@pytest.mark.parametrize("old, new", [
    ("report.docx", "report.docx.locked"),          # an added extension
    ("photo.jpg", "photo.encrypted"),               # a new extension
    ("a.tmp", "b.tmp"),                             # another name
    ("x.tmp", "x.tmp"),
    ("notes.txt", "notes.old"),
    ("report.docx", "report"),                      # an extension taken off is no temporary suffix
])
def test_uba6d_1a_a_real_rename_is_not_an_atomic_write(old, new):
    assert not files._atomic_rename(old, new)


def test_uba6d_1a_atomic_writes_make_no_mass_rename(artifacts_dir):
    pairs = [(".f_%06x.tool-77-z9y8x7.partial" % i, "f_%06x" % i) for i in range(300)]
    pairs += [("m%d.pyc.%d" % (i, 4000 + i), "m%d.pyc" % i) for i in range(150)]
    _journal(artifacts_dir, _renames(pairs))
    rows = [e for e in _slim_events(artifacts_dir) if e["rule_id"] == "file_renamed"]
    assert rows, "the writes are still shown"
    assert not [e for e in rows if e["severity"] in RED], [(e["severity"], e["description"]) for e in rows]
    assert all(e["details"].get("atomic_writes") for e in _mass(rows, "file_renamed"))


# ------------------------------------------------------------------- #1d ---
def test_uba6d_1d_a_ransomware_rename_stays_red(artifacts_dir):
    # a person's documents each given one added extension
    pairs = [("contract_%d.docx" % i, "contract_%d.docx.k3yl0ck" % i) for i in range(150)]
    _journal(artifacts_dir, _renames(pairs))
    rows = _mass(_slim_events(artifacts_dir), "file_renamed")
    assert len(rows) == 1 and rows[0]["severity"] == "suspicious", [(e["severity"], e["description"]) for e in rows]
    assert "extension" in rows[0]["description"]
    kinds = rows[0]["details"]["mass_operation_files"]
    assert kinds["added_extension"] == 150 and kinds["personal"] == 150


def test_uba6d_1d_a_ransomware_rename_to_a_new_extension_stays_red(artifacts_dir):
    pairs = [("IMG_%04d.jpg" % i, "%08x.crypt" % (i * 7919)) for i in range(150)]
    _journal(artifacts_dir, _renames(pairs))
    rows = _mass(_slim_events(artifacts_dir), "file_renamed")
    assert len(rows) == 1 and rows[0]["severity"] == "suspicious", [(e["severity"], e["description"]) for e in rows]


def test_uba6d_1d_a_person_renaming_their_photos_is_worth_a_look_not_red(artifacts_dir):
    pairs = [("IMG_%04d.jpg" % i, "Holiday_%04d.jpg" % i) for i in range(150)]
    _journal(artifacts_dir, _renames(pairs))
    rows = _mass(_slim_events(artifacts_dir), "file_renamed")
    assert len(rows) == 1 and rows[0]["severity"] == "notable", [(e["severity"], e["description"]) for e in rows]


def test_uba6d_1d_a_mass_delete_of_a_person_s_documents_stays_red(artifacts_dir):
    _journal(artifacts_dir, _deletes(["Quarterly report %d.docx" % i for i in range(150)]))
    rows = _mass(_slim_events(artifacts_dir), "file_deleted")
    assert len(rows) == 1 and rows[0]["severity"] == "suspicious", [(e["severity"], e["description"]) for e in rows]
    assert "a person's files" in rows[0]["description"]


def test_uba6d_1b_a_mass_delete_of_working_files_is_worth_a_look_not_red(artifacts_dir):
    names = ["live.sqlite-%s" % ("shm" if i % 2 else "wal") for i in range(60)]
    names += ["chunk_%d.tmp" % i for i in range(60)] + ["trace_%d.etl" % i for i in range(30)]
    _journal(artifacts_dir, _deletes(names))
    rows = _mass(_slim_events(artifacts_dir), "file_deleted")
    assert len(rows) == 1 and rows[0]["severity"] == "notable", [(e["severity"], e["description"]) for e in rows]
    assert rows[0]["details"]["mass_operation_files"]["personal"] == 0


# where the files are: one (name, path) per file
DOCS = "./Users/alice/Documents/Projects/"
TEMP = "./Users/alice/AppData/Local/Temp/run-1234/"


@pytest.mark.parametrize("files_, personal, binaries", [
    # a person's documents, desktop and pictures, and a folder of their own
    ([("plan %d.docx" % i, DOCS + "plan %d.docx" % i) for i in range(100)], 100, 0),
    ([("x%d.py" % i, "./Users/alice/Desktop/code/x%d.py" % i) for i in range(10)], 10, 0),
    ([("p%d.raw" % i, "D:/Photos/2026/p%d.raw" % i) for i in range(10)], 10, 0),
    # Temp, a cache, an application's data, a hidden tool folder
    ([("p%d.docx" % i, TEMP + "p%d.docx" % i) for i in range(10)], 0, 0),
    ([("f_%06x" % i, "./Users/alice/AppData/Local/Vendor/User Data/Cache/f_%06x" % i) for i in range(10)], 0, 0),
    ([("h%d@v2" % i, "./Users/alice/.tooling/file-history/h%d@v2" % i) for i in range(10)], 0, 0),
    # working files in a person's folder
    ([("live.sqlite-wal", DOCS + "data/live.sqlite-wal")] * 10, 0, 0),
    # Windows servicing, an updater's leftovers
    ([("s%d.xml" % i, "./Windows/CbsTemp/1234/s%d.xml" % i) for i in range(10)], 0, 0),
    ([("old_browser.exe", "./Program Files/Vendor/Application/old_browser.exe")], 0, 0),
    ([("a.dll", "./Program Files (x86)/Vendor/Application/1.2.3.deleting/a.dll")], 0, 0),
    ([("b.dll", "./Program Files/Common Files/Vendor/backup/b.dll")], 0, 0),
    # Windows' own binaries deleted in bulk
    ([("c%d.dll" % i, "./Windows/System32/c%d.dll" % i) for i in range(10)], 0, 10),
])
def test_uba6d_1_what_a_mass_operation_deleted(files_, personal, binaries):
    kinds = files._mass_kinds(files_)
    assert (kinds["personal"], kinds["system_binaries"]) == (personal, binaries), kinds


def test_uba6d_1c_a_sweep_of_windows_binaries_stays_red():
    kinds = files._mass_kinds([("c%d.dll" % i, "./Windows/System32/c%d.dll" % i) for i in range(120)])
    assert files._urgent_share(kinds["system_binaries"], kinds["files"])


def test_uba6d_1c_a_servicing_sweep_is_not_urgent():
    sweep = [("s%d.xml" % i, "./Windows/CbsTemp/1234/s%d.xml" % i) for i in range(80)]
    sweep += [("x%d.lck" % i, "./Windows/System32/config/systemprofile/AppData/Local/x%d.lck" % i) for i in range(40)]
    sweep += [("old_browser.exe", "./Program Files/Vendor/Application/old_browser.exe")]
    kinds = files._mass_kinds(sweep)
    assert not files._urgent_share(kinds["personal"], kinds["files"])
    assert not files._urgent_share(kinds["system_binaries"], kinds["files"])


def test_uba6d_1_a_mass_rename_of_working_files_is_worth_a_look_not_red():
    chains = [SimpleNamespace(names=["blob%d" % i, "blob%d.old" % i],
                              path="./Users/alice/AppData/Local/Vendor/cache/blob%d.old" % i) for i in range(150)]
    kinds = files._ransom_kinds(chains)
    assert kinds["added_extension"] == 150 and kinds["personal"] == 0


# ------------------------------------------------------------------- #2 ----
LOCAL = "D:\\Users\\alice\\AppData\\Local\\"


def _ctx(roots):
    from uba.engine.extractors.context import ExtractorContext
    ctx = ExtractorContext.__new__(ExtractorContext)
    ctx.system_drive = "d:"
    ctx._uba6a_install_roots = {k.lower().rstrip("\\"): v for k, v in roots.items()}
    return ctx


def _judged(command, roots):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(artifacts, "_evidence_env", lambda c: {"localappdata": LOCAL.rstrip("\\"),
                                                          "appdata": "D:\\Users\\alice\\AppData\\Roaming"})
        return (artifacts._is_user_writable_path(command, _ctx(roots)),
                artifacts._profile_app_install(_ctx(roots), command))


ROAMING = "D:\\Users\\alice\\AppData\\Roaming\\"


@pytest.mark.parametrize("command, roots", [
    # the bare vendor folder recorded: a program a folder below it
    (ROAMING + "Contoso\\evil\\x.exe", {ROAMING + "Contoso": {"source": "s"}}),
    # a shared vendor folder recorded, QakBot-style folders below it
    (ROAMING + "Microsoft\\Xyzq\\x.exe", {ROAMING + "Microsoft": {"source": "s"}}),
    (LOCAL + "Programs\\Contoso\\a\\x.exe", {LOCAL + "Programs\\Contoso": {"source": "s"}}),
])
def test_uba6d_2_a_bare_vendor_folder_vouches_for_no_folder_below_it(command, roots):
    assert _judged(command, roots) == (True, ("", None))


@pytest.mark.parametrize("command, roots, home", [
    # the program in the recorded folder itself
    (ROAMING + "Contoso\\Contoso.exe", {ROAMING + "Contoso": {"source": "s"}}, ROAMING + "Contoso"),
    (ROAMING + "Contoso\\bin\\Contoso.exe", {ROAMING + "Contoso\\bin": {"source": "s"}}, ROAMING + "Contoso"),
    # the parent strictly inside the vendor folder
    (LOCAL + "Contoso\\Suite\\12.1\\x.dll", {LOCAL + "Contoso\\Suite": {"source": "s"}}, LOCAL + "Contoso"),
])
def test_uba6d_2_an_install_record_inside_the_vendor_folder_still_counts(command, roots, home):
    assert _judged(command, roots) == (True, (home, {"source": "s"}))


# ------------------------------------------------------------------- #3 ----
@pytest.mark.parametrize("command, writable", [
    ("D:\\DOCUME~1\\alice\\APPLIC~1\\Contoso\\x.exe", True),
    ("D:\\DOCUME~1\\alice\\x.exe", True),
    ("D:\\Documents and Settings\\alice\\Local Settings\\Contoso\\x.exe", True),
    ("D:\\Documents and Settings\\alice\\Application Data\\Contoso\\x.exe", True),
    ("D:\\Users\\alice\\Application Data\\Contoso\\x.exe", True),
    # DOCUME~1 below the root is a Documents folder, PROGRA~1 still Program Files
    ("D:\\PROGRA~1\\Contoso\\DOCUME~1\\x.exe", False),
    ("D:\\PROGRA~1\\Contoso\\x.exe", False),
])
def test_uba6d_3_the_profiles_old_names_are_user_writable(command, writable):
    assert _judged(command, {})[0] is writable


def test_uba6d_3_docume_1_is_read_as_documents_and_settings_only_at_a_drive_s_root():
    assert artifacts._long_names("D:\\DOCUME~1\\alice\\APPLIC~1\\x") == \
        "D:\\documents and settings\\alice\\application data\\x"
    assert artifacts._long_names("D:\\Data\\DOCUME~1\\x") == "D:\\Data\\documents\\x"


# ------------------------------------------------------------------- #4 ----
@pytest.mark.parametrize("command", [
    "D:\\Program Files\\Contoso\\..\\..\\Windows\\System32\\netsh.exe -f D:\\Users\\alice\\AppData\\Roaming\\x.log",
    "..\\Windows\\System32\\netsh.exe -f D:\\Users\\alice\\AppData\\Roaming\\x.log",
    "D:\\Program Files\\Contoso\\..\\bin\\app.exe --log D:\\Users\\alice\\AppData\\Local\\Temp\\x.log",
])
def test_uba6d_4_a_climbing_program_path_earns_no_log_exemption(command):
    assert _judged(command, {})[0] is True


def test_uba6d_4_a_program_outside_windows_keeps_its_log_exemption():
    assert _judged("D:\\Program Files\\Contoso\\app.exe --log=D:\\ProgramData\\Contoso\\app.log", {})[0] is False


# ------------------------------------------------------------------- #5 ----
def _exec(path, sql, rows):
    conn = sqlite3.connect(str(path))
    conn.executemany(sql, rows)
    conn.commit()
    conn.close()


def test_uba6d_5_a_demoted_row_names_the_install_record_that_earned_it(artifacts_dir):
    command = "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin\\Contoso.exe"
    _exec(Path(artifacts_dir) / "amcache.db",
          "INSERT INTO InventoryApplication (id, name, publisher, install_date, root_dir_path, parsed_at) "
          "VALUES (?, ?, ?, '', ?, '')", [("0000c", "Contoso", "Contoso Ltd", "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin")])
    _exec(Path(artifacts_dir) / "registry_data.db",
          "INSERT INTO InstalledSoftware (display_name, display_version, publisher, install_date, "
          "install_location, uninstall_string, timestamp) VALUES (?, '1.0', ?, '', ?, '', '')",
          [("Fabrikam Suite", "Fabrikam Inc", "D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\")])
    _exec(Path(artifacts_dir) / "registry_data.db",
          "INSERT INTO AutoStartPrograms (location, program_name, command, startup_state, disabled_at, timestamp) "
          "VALUES (?, ?, ?, 'unknown', '', '')",
          [("HKU\\PC\\alice Run", "Contoso", '"' + command + '" --background'),
           ("HKU\\PC\\alice Run", "Fabrikam", "D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\bin\\fab.exe")])
    events = [e for e in _slim_events(artifacts_dir) if e["rule_id"] == "autostart_persistence"]
    contoso = [e for e in events if "Contoso" in e["description"]][0]
    assert contoso["severity"] == "notable", contoso["description"]
    assert contoso["details"]["install_record"] == {
        "source": "AmCache InventoryApplication (RootDirPath)",
        "path": "D:\\Users\\alice\\AppData\\Roaming\\Contoso\\bin", "name": "Contoso", "publisher": "Contoso Ltd"}
    fabrikam = [e for e in events if "Fabrikam" in e["description"]][0]
    assert fabrikam["severity"] == "notable", fabrikam["description"]
    assert fabrikam["details"]["install_record"] == {
        "source": "Uninstall entry (InstallLocation)", "path": "D:\\Users\\alice\\AppData\\Local\\Fabrikam\\Suite\\",
        "name": "Fabrikam Suite", "publisher": "Fabrikam Inc"}


# ------------------------------------------- the review's gaps A, B and C ---
def _files(folder, name, ext, n=300):
    return [("%s %d.%s" % (name, i, ext), "%s%s %d.%s" % (folder, name, i, ext)) for i in range(n)]


@pytest.mark.parametrize("files_", [
    # gap A: a folder's name never excuses a person's data
    _files("./Users/alice/Documents/Backup/", "contract", "docx"),
    _files("./Users/alice/Documents/Temp/", "contract", "docx"),
    _files("./Users/alice/Documents/Logs/", "contract", "docx"),
    _files("./Users/alice/Documents/Contemp/", "contract", "docx"),
    _files("./Users/alice/Pictures/.hidden/", "IMG", "jpg"),
    _files("./Users/alice/Pictures/Cache/", "IMG", "jpg"),
    _files("D:/Backup/", "ledger", "xlsx"),
    _files("D:/Backup/", "system image", "vhdx"),
    # gap B: a person's data under AppData
    _files("./Users/alice/AppData/Local/Microsoft/Outlook/", "mail", "pst"),
    _files("./Users/alice/AppData/Local/Microsoft/Outlook/", "mail", "ost"),
    _files("./Users/alice/AppData/Roaming/Vault/", "passwords", "kdbx"),
    _files("./Users/alice/AppData/Roaming/Microsoft/Word/", "AutoRecovery save of plan", "docx"),
])
def test_uba6d_gaps_a_b_a_person_s_data_is_theirs_wherever_it_lies(files_):
    kinds = files._mass_kinds(files_)
    assert kinds["personal"] == len(files_), kinds
    assert files._personal_urgent(kinds)


@pytest.mark.parametrize("files_", [
    # a program's temporary or cache copies under AppData, Windows' own
    # folders, a working name
    _files("./Users/alice/AppData/Local/Temp/run-1/", "contract", "docx"),
    _files("./Users/alice/AppData/Local/Vendor/User Data/Code Cache/", "IMG", "jpg"),
    _files("./Users/alice/AppData/Roaming/Vendor/GPUCache/", "IMG", "png"),
    _files("./Windows/Web/Wallpaper/", "img", "jpg"),
    _files("./ProgramData/Vendor/", "report", "pdf"),
    [("plan %d.docx.tmp" % i, DOCS + "plan %d.docx.tmp" % i) for i in range(300)],
    # files with no personal-data extension keep the folder rule
    _files("./Users/alice/Documents/Backup/", "chunk", "dat"),
    _files("./Users/alice/.tooling/history/", "h", "json"),
])
def test_uba6d_gaps_a_b_programs_own_copies_are_not_a_person_s_data(files_):
    assert files._mass_kinds(files_)["personal"] == 0


def test_uba6d_gap_a_a_ransomware_rename_inside_backup_stays_red():
    chains = [SimpleNamespace(names=["contract %d.docx" % i, "contract %d.docx.locked" % i], volume="C",
                              path="./Users/alice/Documents/Backup/contract %d.docx.locked" % i) for i in range(300)]
    kinds = files._ransom_kinds(chains)
    assert kinds["ransom"] == 300 and files._personal_urgent(
        {"personal": kinds["ransom"], "files": kinds["files"], "working": kinds["working"]})


def _deletes_at(names, start, frn0):
    return [(name, frn0 + i, (start + timedelta(seconds=i)).strftime(_FMT), "FILE_DELETE | CLOSE")
            for i, name in enumerate(names)]


def _deleted(events):
    return [e for e in events if e["rule_id"] == "file_deleted"]


def test_uba6d_gap_c_junk_never_dilutes_a_person_s_files(artifacts_dir):
    # 99 documents and 150 junk files in one burst
    names = ["contract %d.docx" % i for i in range(99)] + ["chunk_%d.tmp" % i for i in range(150)]
    _journal(artifacts_dir, _deletes_at(names, _START, 90000))
    rows = _deleted(_slim_events(artifacts_dir))
    assert any(e["severity"] == "suspicious" for e in rows), [(e["severity"], e["description"]) for e in rows]


def test_uba6d_gap_c_99_real_files_in_4901_junk_files_stay_red(artifacts_dir):
    names = ["chunk_%d.tmp" % i for i in range(2450)] + ["contract %d.docx" % i for i in range(99)]
    names += ["chunk_%d.tmp" % i for i in range(2450, 4901)]
    _journal(artifacts_dir, _deletes_at(names, _START, 100000))
    rows = _deleted(_slim_events(artifacts_dir))
    assert any(e["severity"] == "suspicious" for e in rows), [(e["severity"], e["description"]) for e in rows]


def test_uba6d_gap_c_99_of_a_person_s_files_in_an_hour_stay_not_red(artifacts_dir):
    # 99 documents, and 99 more two hours later: never 100 within an hour
    rows = _deletes_at(["contract %d.docx" % i for i in range(99)], _START, 120000)
    rows += _deletes_at(["later %d.docx" % i for i in range(99)], _START + timedelta(hours=2), 121000)
    _journal(artifacts_dir, rows)
    deleted = _deleted(_slim_events(artifacts_dir))
    assert deleted and not [e for e in deleted if e["severity"] in RED], \
        [(e["severity"], e["description"]) for e in deleted]


def test_uba6d_gap_b_only_a_cache_folder_excuses_not_a_file_s_name():
    assert files._personal_file("cache notes.docx", "users/alice/appdata/roaming/vendor/cache notes.docx")
    assert not files._personal_file("notes.docx", "users/alice/appdata/roaming/vendor/cache/notes.docx")


# ------------------------------------------------- the re-review 2 (#1-#3) ---
def _tree(folder, names):
    return [(n.rsplit("/", 1)[-1], folder + n) for n in names]


def _shipped(n):
    """What a program ships: notes, text, pictures, icons, settings."""
    kinds = ("README %d.md", "LICENSE %d.txt", "icon %d.png", "logo %d.svg", "data %d.csv", "anim %d.gif",
             "package %d.json", "manifest %d.xml", "app %d.ico", "shot %d.webp", "bitmap %d.bmp")
    return ["sub%d/%s" % (i % 7, kinds[i % len(kinds)] % i) for i in range(n)]


PROFILE = "./Users/alice/"


@pytest.mark.parametrize("files_", [
    # a user-install editor's update, its extensions, a package cache, a
    # tool's plugin backup, a model cache, a project's virtual environment
    _tree(PROFILE + "AppData/Local/Programs/Code Editor/resources/app/", _shipped(270)),
    _tree(PROFILE + ".editor/extensions/vendor.ext-1.2.3/", _shipped(70)),
    _tree(PROFILE + ".pkgs/packages/vendor.lib/1.0.0/", _shipped(150)),
    _tree(PROFILE + ".tooling/plugins/marketplaces/vendor.backup/", _shipped(190)),
    _tree(PROFILE + ".cache/models/hub/vendor--model/", _shipped(150)),
    _tree(PROFILE + "Projects/app/.venv/Lib/site-packages/vendor_lib-1.0.dist-info/", _shipped(150)),
    # a dependency tree, a build's output, version history (#2)
    _tree(PROFILE + "Projects/app/node_modules/", ["lib%d/index.js" % i for i in range(300)] + _shipped(100)
          + ["lib%d/docs/guide.pdf" % i for i in range(40)]),
    _tree(PROFILE + "Projects/app/build/", ["obj/unit%d.obj" % i for i in range(500)]
          + ["docs/manual%d.pdf" % i for i in range(15)] + ["img/fig%d.png" % i for i in range(15)]),
    _tree(PROFILE + "Projects/app/.git/objects/", ["%02x/%038x" % (i % 256, i) for i in range(400)]),
    _tree(PROFILE + "Projects/app/bin/Release/", ["app%d.dll" % i for i in range(200)] + _shipped(60)),
])
def test_uba6d_rr2_what_programs_ship_is_worth_a_look_not_red(files_):
    kinds = files._mass_kinds(files_)
    assert not files._personal_urgent(kinds), kinds
    assert not files._urgent_share(kinds["system_binaries"], kinds["files"]), kinds


@pytest.mark.parametrize("files_", [
    # a person's documents in a folder named like a build's output (#2)
    _tree(PROFILE + "Documents/build/", ["report %d.docx" % i for i in range(300)]),
    _tree(PROFILE + "Documents/dist/", ["handout %d.pdf" % i for i in range(300)]),
    # strong types still count in AppData and a hidden folder (#1)
    _tree(PROFILE + "AppData/Roaming/Vault/", ["vault %d.kdbx" % i for i in range(30)]),
    _tree(PROFILE + ".hidden/", ["IMG_%d.jpg" % i for i in range(30)]),
    _tree(PROFILE + "AppData/Local/Mail/", ["archive %d.pst" % i for i in range(30)]),
    # weak types in a person's own folders still count
    _tree(PROFILE + "Documents/notes/", ["note %d.md" % i for i in range(300)]),
    _tree(PROFILE + "Pictures/Screenshots/", ["shot %d.png" % i for i in range(300)]),
])
def test_uba6d_rr2_a_person_s_data_stays_theirs(files_):
    kinds = files._mass_kinds(files_)
    assert files._personal_urgent(kinds), kinds


def test_uba6d_rr2_same_added_extension_is_red_whatever_the_share(artifacts_dir):
    # 30 documents given one added extension among 300 scripts renamed
    # with their extension kept (#3)
    pairs = [("mod%d.js" % i, "chunk-%d.js" % i) for i in range(300)]
    pairs[::10] = [("contract %d.docx" % i, "contract %d.docx.locked" % i) for i in range(30)]
    _journal(artifacts_dir, _renames(pairs))
    rows = [e for e in _slim_events(artifacts_dir) if e["rule_id"] == "file_renamed"]
    red = [e for e in rows if e["severity"] in RED]
    assert len(red) == 1 and "same added extension" in red[0]["description"], \
        [(e["severity"], e["description"]) for e in rows]
    assert red[0]["details"]["mass_operation_files"]["same_added_extension"] == 30


def test_uba6d_rr2_a_small_burst_of_one_added_extension_is_red(artifacts_dir):
    _journal(artifacts_dir, _renames([("plan %d.xlsx" % i, "plan %d.xlsx.enc8" % i) for i in range(30)]))
    rows = [e for e in _slim_events(artifacts_dir) if e["rule_id"] == "file_renamed"]
    red = [e for e in rows if e["severity"] in RED]
    assert len(red) == 1 and red[0]["aggregate_count"] == 30, [(e["severity"], e["description"]) for e in rows]


def test_uba6d_rr2_fewer_than_25_added_extensions_stay_not_red(artifacts_dir):
    _journal(artifacts_dir, _renames([("plan %d.xlsx" % i, "plan %d.xlsx.enc8" % i) for i in range(24)]))
    rows = [e for e in _slim_events(artifacts_dir) if e["rule_id"] == "file_renamed"]
    assert rows and not [e for e in rows if e["severity"] in RED], [(e["severity"], e["description"]) for e in rows]


def test_uba6d_rr2_a_rename_that_keeps_the_extension_adds_none():
    chains = [SimpleNamespace(names=["a%d.js" % i, "a%d.min.js" % i], volume="C", path="") for i in range(40)]
    assert files._ransom_kinds(chains)["same_added_extension"] == 0


# ---------------------------------------------------- the re-review 3 -------
def _renamed_rows(artifacts_dir, pairs):
    _journal(artifacts_dir, _renames(pairs))
    return [e for e in _slim_events(artifacts_dir) if e["rule_id"] == "file_renamed"]


@pytest.mark.parametrize("pairs", [
    # a backup tool, 'sed -i.bak', '2to3 -w', a partial download (#1)
    [("bundle%d.tar.gz" % i, "bundle%d.tar.gz.part" % i) for i in range(300)],
    [("contract %d.docx" % i, "contract %d.docx.bak" % i) for i in range(60)],
    [("Program%d.cs" % i, "Program%d.cs.bak" % i) for i in range(30)],
    [("notes %d.md" % i, "notes %d.md.old" % i) for i in range(40)],
    [("shot %d.png" % i, "shot %d.png.part" % i) for i in range(50)],
    [("tool%d.py" % i, "tool%d.py.orig" % i) for i in range(99)],
    [("plan %d.xlsx" % i, "plan %d.xlsx.backup" % i) for i in range(25)],
])
def test_uba6d_rr3_a_backup_or_partial_suffix_is_no_ransom_extension(artifacts_dir, pairs):
    rows = _renamed_rows(artifacts_dir, pairs)
    mine = [e for e in rows if (e.get("aggregate_count") or 0) == len(pairs)]
    assert mine and not [e for e in mine if e["severity"] in RED], [(e["severity"], e["description"]) for e in mine]


def test_uba6d_rr3_twenty_five_locked_files_are_red(artifacts_dir):
    rows = _renamed_rows(artifacts_dir, [("plan %d.xlsx" % i, "plan %d.xlsx.locked" % i) for i in range(25)])
    red = [e for e in rows if e["severity"] in RED]
    assert len(red) == 1 and red[0]["aggregate_count"] == 25, [(e["severity"], e["description"]) for e in rows]


def test_uba6d_rr3_a_mass_rename_of_documents_to_tmp_stays_red(artifacts_dir):
    rows = _renamed_rows(artifacts_dir, [("contract %d.docx" % i, "contract %d.docx.tmp" % i) for i in range(300)])
    red = [e for e in rows if e["severity"] in RED]
    assert len(red) == 1 and red[0]["aggregate_count"] == 300, [(e["severity"], e["description"]) for e in rows]


@pytest.mark.parametrize("suffix, backup", [
    ("bak", True), ("orig", True), ("sav", True), ("prev", True), ("part", True), ("tmp", True), ("old", True),
    ("4711", True), ("locked", False), ("enc8", False), ("a1b2c3d4", False), ("id-1a2b3c4d", False),
])
def test_uba6d_rr3_which_added_suffixes_are_backups(suffix, backup):
    assert files._backup_suffix(suffix) is backup


def test_uba6d_rr3_drawings_are_a_person_s_in_a_build_named_folder():
    kinds = files._mass_kinds(_tree(PROFILE + "Documents/Build/", ["floor plan %d.dwg" % i for i in range(300)]))
    assert kinds["personal"] == 300 and files._personal_urgent(kinds)


def test_uba6d_rr3_a_hidden_folder_s_cache_is_a_program_s():
    kinds = files._mass_kinds(_tree(PROFILE + ".cache/thumbnails/large/", ["%032x.jpg" % i for i in range(200)]))
    assert kinds["personal"] == 0 and not files._personal_urgent(kinds)


def test_uba6d_rr3_an_application_installed_for_one_person_is_a_program_s_place():
    folder = PROFILE + "AppData/Local/Programs/Editor/resources/app/"
    files_ = _tree(folder, ["out/m%d.js" % i for i in range(1000)] + ["media/p%d.jpg" % i for i in range(100)]
                   + ["docs/d%d.pdf" % i for i in range(50)])
    kinds = files._mass_kinds(files_)
    assert kinds["personal"] == 0 and not files._personal_urgent(kinds), kinds
    # a person's photos elsewhere in AppData still count
    assert files._mass_kinds(_tree(PROFILE + "AppData/Roaming/Album/", ["p%d.jpg" % i for i in range(30)]))[
        "personal"] == 30
