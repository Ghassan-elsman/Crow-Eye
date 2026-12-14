"""Round LIC registry part 2: the child that runs one caller family over one case.

    python regf2_runner.py MODE FAMILY CASE OUT.json [ARGS.json]

MODE
    golden     python-registry, as the engine reads hives today (the capture only)
    simulated  today's callers with crow_regf's adapter standing in for the
               python-registry package (the capture only: what the move should
               give where nothing but the reader changes)
    moved      python-registry REFUSED (regf_fixture.RegistryRefused): the
               shipped condition; every refused import is reported with the file
               that asked
CASE       an acquisition: live_acquisition/Registry_Hives/{SYSTEM,SOFTWARE,SAM,
           SECURITY,NTUSER*.DAT,UsrClass*.dat} (+ logs), live_acquisition/AmCache/
           Amcache.hve. The family works on a private copy and never writes CASE.
OUT        {"tables": {table: [canonical row, ...]}, "error": ..., "registry_attempts": [...]}

Each family goes through Crow-Eye's own code, the way the engine calls it:
    regclaw         offline_RegClaw.reg_Claw(case, offline_mode=True) -> registry_data.db
                    (security_hive, user_identity, registry_hive_cache, registry_hive_walk inside)
    shimcache       offline_ShimCacheClaw.run_offline_shimcache(case) -> shimcache.db
    amcache         offline_AmCacheClaw.run_offline_amcache(case) -> amcache.db (the offline chain's entry)
    srum_sids       offline_SRUM_Claw.IDResolver({}, registry_hives=[SOFTWARE]).registry_sid_map
    zone            offline_WinLog_Claw.image_zone_converter(case, [hive folder]): basis + sample times
    system_values   utils.parse_status._offline_system_values(SYSTEM)
    validates       live_hive_access._validates(hive, components) over fixed probes
    devprop_time    Regclaw._live_device_property_time(SYSTEM, ...) over ARGS
    image_view      app_acquisition.registry.RegistryView over the hive files (an image source)

A row is canonical JSON (sorted keys): parsed_at left out, bytes as "b:<hex>",
the case folder and temporary replay folders replaced by placeholders.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(HERE))

VOLATILE_COLUMNS = {"parsed_at"}


def _bootstrap(mode):
    """The Artifacts_Collectors package without its __init__ (which imports offline_RegClaw,
    and so python-registry, before anything else can be arranged), then the mode."""
    import types
    sys.path.insert(0, HERE)
    if CROW_EYE not in sys.path:
        sys.path.insert(0, CROW_EYE)
    sys.dont_write_bytecode = True
    import regf_fixture as fx
    refused = None
    if mode == "moved":
        refused = fx.RegistryRefused().install()
    pkg = types.ModuleType("Artifacts_Collectors")
    pkg.__path__ = [os.path.join(CROW_EYE, "Artifacts_Collectors")]
    sys.modules["Artifacts_Collectors"] = pkg
    if mode == "simulated":
        from Artifacts_Collectors.crow_regf import Registry as adapter
        from Artifacts_Collectors.crow_regf import RegistryParse
        shim = types.ModuleType("Registry")
        shim.__path__ = []
        shim.Registry = adapter
        shim.RegistryParse = RegistryParse
        sys.modules["Registry"] = shim
        sys.modules["Registry.Registry"] = adapter
        sys.modules["Registry.RegistryParse"] = RegistryParse
    elif mode == "golden":
        from Registry import Registry  # noqa: F401  the oracle (capture only)
    return fx, refused


def _canon(value, case):
    import re
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "b:" + bytes(value).hex()
    if isinstance(value, str):
        import tempfile
        for root, mark in ((case, "<case>"), (tempfile.gettempdir(), "<temp>"),
                           (os.path.expanduser("~"), "<home>")):
            for form in (root, root.replace("\\", "/"), root.lower()):
                value = value.replace(form, mark)
        value = re.sub(r"crow_eye_replay_[A-Za-z0-9_]+", "crow_eye_replay_<tmp>", value)
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (list, tuple)):
        return [_canon(v, case) for v in value]
    if isinstance(value, dict):
        return {str(k): _canon(v, case) for k, v in value.items()}
    if value is None or isinstance(value, (int, bool)):
        return value
    return str(value)


def _row(rec, case):
    import json
    return json.dumps(_canon(rec, case), sort_keys=True, ensure_ascii=True)


def _db_tables(path, case):
    import sqlite3
    out = {}
    if not os.path.isfile(path):
        return out
    db = sqlite3.connect(path)
    try:
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            cols = [r[1] for r in db.execute("PRAGMA table_info('%s')" % table.replace("'", "''"))]
            rows = []
            for row in db.execute("SELECT * FROM '%s'" % table.replace("'", "''")):
                rows.append(_row({c: v for c, v in zip(cols, row) if c not in VOLATILE_COLUMNS}, case))
            out[table] = sorted(rows)
    finally:
        db.close()
    return out


def _quiet(fn, *a, **k):
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _hives(case):
    return os.path.join(case, "live_acquisition", "Registry_Hives")


def family_regclaw(case, args):
    from Artifacts_Collectors.offline_parsers import offline_RegClaw as orc
    _quiet(orc.reg_Claw, case_root=case, offline_mode=True)
    return _db_tables(os.path.join(case, "Target_Artifacts", "registry_data.db"), case)


def family_shimcache(case, args):
    from Artifacts_Collectors.offline_parsers import offline_ShimCacheClaw as osc
    _quiet(osc.run_offline_shimcache, case)
    return _db_tables(os.path.join(case, "Target_Artifacts", "shimcache.db"), case)


def family_amcache(case, args):
    # The offline chain's own entry (Offline_Importer.parser_invoker -> offline_AmCacheClaw).
    from Artifacts_Collectors.offline_parsers import offline_AmCacheClaw as oac
    result = _quiet(oac.run_offline_amcache, case_path=case)
    tables = _db_tables(os.path.join(case, "Target_Artifacts", "amcache.db"), case)
    tables["_result"] = [_row({"success": bool((result or {}).get("success")),
                               "records": (result or {}).get("records")}, case)]
    return tables


def family_srum_sids(case, args):
    from Artifacts_Collectors.offline_parsers import offline_SRUM_Claw as srum
    resolver = _quiet(srum.IDResolver, {}, registry_hives=[os.path.join(_hives(case), "SOFTWARE")])
    rows = [_row({"sid": sid, "user": name}, case) for sid, name in resolver.registry_sid_map.items()]
    return {"registry_sid_map": sorted(rows)}


def family_zone(case, args):
    import datetime
    from Artifacts_Collectors.offline_parsers import offline_WinLog_Claw as wl
    convert, basis = _quiet(wl.image_zone_converter, case, _hives(case))
    rows = [_row({"basis": basis, "converter": convert is not None}, case)]
    if convert is not None:
        for local in (datetime.datetime(2024, 1, 15, 12, 0, 0), datetime.datetime(2024, 7, 15, 12, 0, 0),
                      datetime.datetime(2023, 10, 29, 1, 30, 0)):
            try:
                got = convert(local)
                got = got.isoformat() if got is not None else None
            except Exception as exc:                     # noqa: BLE001
                got = "raises %s" % type(exc).__name__
            rows.append(_row({"local": local.isoformat(), "utc": got}, case))
    return {"zone": sorted(rows)}


def family_system_values(case, args):
    from utils import parse_status as ps
    got = ps._offline_system_values(os.path.join(_hives(case), "SYSTEM"))
    return {"system_values": sorted(_row({"name": k, "value": v}, case) for k, v in got.items())}


PROBES = {
    "SYSTEM": [["Select"], ["ControlSet001", "Control"], ["controlset001", "CONTROL", "timezoneinformation"],
               ["Nope"], ["Select", "Nope"]],
    "SOFTWARE": [["Microsoft"], ["microsoft", "windows nt", "currentversion"], ["Nope"]],
    "NTUSER.DAT": [["Software"], ["SOFTWARE", "microsoft"], ["Nope"]],
    "SAM": [["SAM", "Domains"], ["Nope"]],
    "SECURITY": [["Policy"], ["Nope"]],
    "UsrClass.dat": [["Local Settings"], ["Nope"]],
}


def family_validates(case, args):
    from Artifacts_Collectors import live_hive_access as lha
    rows = []
    folder = _hives(case)
    for name in sorted(os.listdir(folder)):
        kind = next((k for k in PROBES if name.upper().startswith(k.split(".")[0].upper())
                     and not name.upper().endswith((".LOG1", ".LOG2"))), None)
        if kind is None:
            continue
        for components in PROBES[kind] + [[]]:
            rows.append(_row({"hive": name, "components": components,
                              "valid": bool(lha._validates(os.path.join(folder, name), components))}, case))
    junk = os.path.join(case, "not-a-hive.bin")
    with open(junk, "wb") as handle:
        handle.write(b"MZ" + b"\x00" * 8190)
    rows.append(_row({"hive": "not-a-hive.bin", "components": [],
                      "valid": bool(lha._validates(junk, []))}, case))
    return {"validates": sorted(rows)}


def family_devprop_time(case, args):
    from Artifacts_Collectors import Regclaw
    system = os.path.join(_hives(case), "SYSTEM")
    rows = []
    for enum_path, device, instance, pid in args or []:
        got = Regclaw._live_device_property_time(system, enum_path, device, instance, pid)
        rows.append(_row({"enum": enum_path, "device": device, "instance": instance, "pid": pid,
                          "time": got}, case))
    return {"devprop_time": sorted(rows)}


class _ImageSource(object):
    """An image source as RegistryView sees one: kind, user profiles, hive files."""
    kind = "image"

    def __init__(self, folder):
        self.folder = folder

    def user_profiles(self):
        users = sorted(n for n in os.listdir(self.folder)
                       if n.upper().startswith("NTUSER") and not n.upper().endswith((".LOG1", ".LOG2")))
        return [("user%d" % i, "Users\\user%d" % i) for i, _n in enumerate(users)]

    def hive_file(self, rel):
        if rel.endswith("config\\SOFTWARE"):
            path = os.path.join(self.folder, "SOFTWARE")
            return path if os.path.isfile(path) else None
        users = sorted(n for n in os.listdir(self.folder)
                       if n.upper().startswith("NTUSER") and not n.upper().endswith((".LOG1", ".LOG2")))
        index = int(rel.split("\\")[1][len("user"):])
        return os.path.join(self.folder, users[index]) if index < len(users) else None


IMAGE_PATHS = [
    ("SOFTWARE", "Microsoft\\Windows\\CurrentVersion\\Run"),
    ("SOFTWARE", "microsoft\\windows\\currentversion\\RUN"),
    ("SOFTWARE", "Microsoft\\Windows NT\\CurrentVersion\\Winlogon"),
    ("SOFTWARE", "Microsoft\\Windows\\CurrentVersion\\App Paths"),
    ("SOFTWARE", "Microsoft\\Windows\\CurrentVersion\\Uninstall"),
    ("SOFTWARE", "Nope\\Nothing"),
    ("USER:user0", "Software\\Microsoft\\Windows\\CurrentVersion\\Run"),
    ("USER:user0", "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\TypedPaths"),
    ("USER:user0", "Environment"),
]


def family_image_view(case, args):
    from Artifacts_Collectors.app_acquisition.registry import RegistryView
    view = RegistryView(_ImageSource(_hives(case)))
    rows = []
    for hive, path in IMAGE_PATHS:
        rows.append(_row({"hive": hive, "path": path, "exists": view.exists(hive, path),
                          "last_written": view.last_written(hive, path),
                          "subkeys": sorted(view.subkeys(hive, path)),
                          "values": {k: (repr(v) if not isinstance(v, (str, int, type(None))) else v)
                                     for k, v in view.values(hive, path).items()}}, case))
    export = view.export("SOFTWARE", "Microsoft\\Windows\\CurrentVersion\\Uninstall")
    rows.append(_row({"export": export}, case))
    rows.append(_row({"unavailable": view.unavailable}, case))
    return {"image_view": sorted(rows)}


def family_devprop_args(case, args):
    """The capture's list of devices to ask about (golden mode: python-registry lists them)."""
    from Registry import Registry
    reg = Registry.Registry(os.path.join(_hives(case), "SYSTEM"))
    out = []
    for enum_path in ("Enum\\USB", "Enum\\USBSTOR"):
        try:
            enum = reg.open("ControlSet001\\" + enum_path)
        except Exception:
            continue
        for device in enum.subkeys():
            for instance in device.subkeys():
                for pid in ("0064", "0065", "0066", "0067"):
                    out.append([enum_path, device.name(), instance.name(), pid])
    return {"args": sorted(out)}


FAMILIES = {
    "devprop_args": family_devprop_args,
    "regclaw": family_regclaw, "shimcache": family_shimcache, "amcache": family_amcache,
    "srum_sids": family_srum_sids, "zone": family_zone, "system_values": family_system_values,
    "validates": family_validates, "devprop_time": family_devprop_time, "image_view": family_image_view,
}


def _no_temp_folder():
    """Every way to make a temporary file or folder fails, as on a full or read-only disk."""
    import tempfile

    def refuse(*_a, **_k):
        raise OSError(28, "No space left on device (regf2_runner --no-temp)")
    for name in ("mkdtemp", "mkstemp", "TemporaryDirectory", "NamedTemporaryFile", "TemporaryFile",
                 "SpooledTemporaryFile"):
        setattr(tempfile, name, refuse)


class _Records(object):
    """WARNING and above, as (level, logger, message), for the never-silent checks."""

    def __init__(self):
        import logging

        class Keep(logging.Handler):
            def emit(handler, record):
                try:
                    self.records.append([record.levelname, record.name, record.getMessage()[:600]])
                except Exception:
                    pass
        self.records = []
        logging.getLogger().addHandler(Keep(level=logging.WARNING))
        if logging.getLogger().level > logging.WARNING or logging.getLogger().level == logging.NOTSET:
            logging.getLogger().setLevel(logging.WARNING)


def main(argv):
    flags = [a for a in argv if a.startswith("--")]
    argv = [a for a in argv if not a.startswith("--")]
    mode, family, source, out_path = argv[:4]
    args_path = argv[4] if len(argv) > 4 else None
    fx, refused = _bootstrap(mode)
    import json
    import shutil
    import tempfile
    import traceback
    result = {"mode": mode, "family": family, "tables": {}, "flags": flags}
    case = tempfile.mkdtemp(prefix="regf2_case_")
    records = _Records()
    try:
        shutil.copytree(source, case, dirs_exist_ok=True)
        args = None
        if args_path:
            with open(args_path, "r", encoding="ascii") as handle:
                args = json.load(handle)
        if "--no-temp" in flags:
            _no_temp_folder()
        result["tables"] = FAMILIES[family](case, args)
    except BaseException as exc:                             # noqa: BLE001
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        result["traceback"] = traceback.format_exc()[-4000:]
    finally:
        result["registry_attempts"] = refused.attempts if refused else []
        result["log"] = [_canon(r, case) for r in records.records]
        try:
            import logging
            logging.shutdown()
        except Exception:
            pass
        shutil.rmtree(case, ignore_errors=True)
    with open(out_path, "w", encoding="ascii") as handle:
        json.dump(result, handle, ensure_ascii=True, sort_keys=True)
    print(json.dumps({k: v for k, v in result.items() if k != "tables"}, ensure_ascii=True)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
