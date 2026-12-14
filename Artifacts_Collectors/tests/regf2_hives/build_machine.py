"""Round LIC registry part 2: a small Windows-written "machine" for the caller parity tests.

    python build_machine.py            (Windows only)

Writes regf2-machine.tar.gz beside this script: the hives of one synthetic
machine, written by WINDOWS (RegLoadAppKey on new files in a temporary
folder, then winreg; never the machine's own registry), laid out as an
acquisition is:

    live_acquisition/Registry_Hives/SYSTEM          + SYSTEM.LOG1 / SYSTEM.LOG2
    live_acquisition/Registry_Hives/SOFTWARE
    live_acquisition/Registry_Hives/NTUSER.DAT
    live_acquisition/AmCache/Amcache.hve

SYSTEM is dirty the way a crash leaves a hive: its first session's state, with
the sequence numbers set one apart, beside the logs Windows wrote during a
second session (time zone changed, Prefetch turned off, the DPS service
stopped, a USB device removed, a service added). Replaying the logs gives the
second session's state byte for byte (checked here, or nothing is written).
SOFTWARE, NTUSER.DAT and Amcache.hve are Windows' latest-format copies
(RegSaveKeyEx). Everything named here is made up: no person, machine or case.

The shapes are the ones the readers disagree on: a default value, a value named
with byte 0x80 (cp1252 reads a euro sign) and 0x81 (cp1252 raises), a key named
with 0x80, an inline REG_SZ of 3 bytes, REG_MULTI_SZ with the terminator's
empty strings and an empty string inside, device-property FILETIMEs
(0xFFFF0010), a Winlogon decoy (Userinit with a dotless i, written first).
"""
import io
import os
import shutil
import struct
import sys
import tarfile
import tempfile
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
sys.path.insert(0, TESTS)
sys.path.insert(0, os.path.join(TESTS, "regf_hives"))
import regf_fixture as fx  # noqa: E402
import build_regf_hives as b  # noqa: E402
from Artifacts_Collectors import registry_transaction_log as rtl  # noqa: E402

SZ, EXPAND, BIN, DWORD, MULTI, QWORD = fx.REG_SZ, fx.REG_EXPAND_SZ, fx.REG_BINARY, fx.REG_DWORD, fx.REG_MULTI_SZ, fx.REG_QWORD
DEVPROP_FILETIME = 0xFFFF0010
T1 = 0x01DA4B1C2D3E4F51       # 2024-01-xx, 100 ns digit 1
T2 = 0x01DA6C7D8E9FA0B7       # later, 100 ns digit 7
SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
USER = "fixtureuser"


def sz(text):
    return (text + "\x00").encode("utf-16-le")


def multi(*parts):
    return ("\x00".join(parts) + "\x00\x00").encode("utf-16-le")


def dword(n):
    return struct.pack("<I", n & 0xFFFFFFFF)


def put(root, path, values=(), cls=None):
    """Create path (each level) under root and set values: [(name, type, raw)]."""
    handles = []
    h = root
    for part in path.split("\\"):
        h = b.create(h, part, cls if part == path.split("\\")[-1] else None)
        handles.append(h)
    for name, vtype, raw in values:
        b.set_raw(h, name, vtype, raw)
    for h in reversed(handles):
        b.close(h)


SYSTEMTIME_MARCH = struct.pack("<8H", 0, 3, 0, 5, 1, 0, 0, 0)
SYSTEMTIME_OCT = struct.pack("<8H", 0, 10, 0, 5, 2, 0, 0, 0)
DEVPROPS = "{83da6326-97a6-4088-9453-a1923f573b29}"


def system_session1(root):
    put(root, "Select", [("Current", DWORD, dword(1)), ("Default", DWORD, dword(1)),
                         ("LastKnownGood", DWORD, dword(1)), ("Failed", DWORD, dword(0))])
    cs = "ControlSet001"
    put(root, cs + "\\Control\\ComputerName\\ComputerName", [("ComputerName", SZ, sz("FIXTURE-HOST"))])
    put(root, cs + "\\Control\\TimeZoneInformation", [
        ("Bias", DWORD, dword(0)), ("StandardBias", DWORD, dword(0)), ("DaylightBias", DWORD, dword(-60)),
        ("StandardName", SZ, sz("@tzres.dll,-112")), ("DaylightName", SZ, sz("@tzres.dll,-111")),
        ("StandardStart", BIN, SYSTEMTIME_OCT), ("DaylightStart", BIN, SYSTEMTIME_MARCH),
        ("TimeZoneKeyName", SZ, sz("GMT Standard Time")), ("DynamicDaylightTimeDisabled", DWORD, dword(0)),
        ("ActiveTimeBias", DWORD, dword(0))])
    put(root, cs + "\\Control\\Session Manager\\Memory Management\\PrefetchParameters",
        [("EnablePrefetcher", DWORD, dword(3))])
    put(root, cs + "\\Control\\Session Manager\\Environment",
        [("Path", EXPAND, sz("%SystemRoot%\\system32;%SystemRoot%")), ("OS", SZ, sz("Windows_NT"))])
    put(root, cs + "\\Services\\DPS", [("Start", DWORD, dword(2)), ("Type", DWORD, dword(32)),
                                       ("ImagePath", EXPAND, sz("%SystemRoot%\\System32\\svchost.exe -k LocalServiceNoNetwork"))])
    put(root, cs + "\\Services\\FixtureSvc", [
        ("ImagePath", EXPAND, sz("C:\\Program Files\\Fixture\\svc.exe")), ("Start", DWORD, dword(2)),
        ("Type", DWORD, dword(16)), ("DisplayName", SZ, sz("Fixture Service")),
        ("DependOnService", MULTI, multi("RpcSs", "", "Tcpip") + "\x00\x00".encode("utf-16-le")),
        ("ObjectName", SZ, sz("LocalSystem")), ("Description", SZ, b"a\x00b")])
    usb = "Disk&Ven_Fixture&Prod_Stick&Rev_1.00"
    for enum, device, instance in (("Enum\\USBSTOR", usb, "0123456789ABCDEF&0"),
                                   ("Enum\\USB", "VID_1234&PID_5678", "0123456789ABCDEF")):
        base = "%s\\%s\\%s\\%s" % (cs, enum, device, instance)
        put(root, base, [("FriendlyName", SZ, sz("Fixture Stick USB Device")),
                         ("HardwareID", MULTI, multi("USBSTOR\\DiskFixture_Stick", "GenDisk") + b"\x00\x00\x00\x00"),
                         ("Service", SZ, sz("disk")), ("Class", SZ, sz("DiskDrive"))])
        for pid, when in (("0064", T1), ("0065", T1 + 3), ("0066", T2)):
            put(root, base + "\\Properties\\" + DEVPROPS + "\\" + pid,
                [("", DEVPROP_FILETIME, struct.pack("<Q", when))])
    put(root, cs + "\\Control\\Session Manager\\AppCompatCache", [("AppCompatCache", BIN, b"\x34\x00\x00\x00" + b"\x00" * 48)])
    put(root, "MountedDevices", [("\\DosDevices\\E:", BIN, b"_??_USBSTOR#Disk&Ven_Fixture".ljust(48, b"\x00"))])


def system_session2(root):
    cs = "ControlSet001"
    put(root, cs + "\\Control\\TimeZoneInformation", [
        ("Bias", DWORD, dword(-60)), ("StandardName", SZ, sz("@tzres.dll,-322")),
        ("TimeZoneKeyName", SZ, sz("W. Europe Standard Time"))])
    put(root, cs + "\\Control\\Session Manager\\Memory Management\\PrefetchParameters",
        [("EnablePrefetcher", DWORD, dword(0))])
    put(root, cs + "\\Services\\DPS", [("Start", DWORD, dword(4))])
    put(root, cs + "\\Services\\Session2Svc", [("ImagePath", EXPAND, sz("C:\\Fixture\\second.exe")),
                                               ("Start", DWORD, dword(3)), ("Type", DWORD, dword(16))])
    usb = "Disk&Ven_Fixture&Prod_Stick&Rev_1.00"
    put(root, "%s\\Enum\\USBSTOR\\%s\\0123456789ABCDEF&0\\Properties\\%s\\0067" % (cs, usb, DEVPROPS),
        [("", DEVPROP_FILETIME, struct.pack("<Q", T2 + 9))])


def software(root):
    put(root, "Microsoft\\Windows\\CurrentVersion\\Run", [
        ("", SZ, sz("C:\\Fixture\\default.exe")),
        ("FixtureApp", SZ, sz("C:\\Program Files\\Fixture\\app.exe")),
        ("Caf\u0080", SZ, sz("C:\\Fixture\\euro.exe")),
        ("x\u0081y", SZ, sz("C:\\Fixture\\undefined.exe")),
        ("short", SZ, b"a\x00b")])
    put(root, "Microsoft\\Windows\\CurrentVersion\\RunOnce", [("Once", SZ, sz("C:\\Fixture\\once.exe"))])
    for key, name in (("FixtureApp", "Fixture App"), ("Caf\u0080App", "Cafe App")):
        put(root, "Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + key, [
            ("DisplayName", SZ, sz(name)), ("DisplayVersion", SZ, sz("1.2.3")), ("Publisher", SZ, sz("Fixture Ltd")),
            ("InstallDate", SZ, sz("20240115")), ("InstallLocation", SZ, sz("C:\\Program Files\\Fixture"))])
    put(root, "Microsoft\\Windows NT\\CurrentVersion", [
        ("ProductName", SZ, sz("Windows 10 Pro")), ("CurrentBuild", SZ, sz("19045")),
        ("InstallDate", DWORD, dword(1705312800)), ("RegisteredOwner", SZ, sz("fixture owner")),
        ("EditionID", SZ, sz("Professional")), ("DisplayVersion", SZ, sz("22H2"))])
    put(root, "Microsoft\\Windows NT\\CurrentVersion\\ProfileList\\" + SID, [
        ("ProfileImagePath", EXPAND, sz("C:\\Users\\" + USER)), ("State", DWORD, dword(0))])
    put(root, "Microsoft\\Windows NT\\CurrentVersion\\ProfileList\\S-1-5-18", [
        ("ProfileImagePath", EXPAND, sz("%systemroot%\\system32\\config\\systemprofile"))])
    put(root, "Microsoft\\Windows NT\\CurrentVersion\\Winlogon", [
        ("User\u0131nit", SZ, sz("C:\\Fixture\\decoy.exe,")),
        ("Userinit", SZ, sz("C:\\Windows\\system32\\userinit.exe,")),
        ("Shell", SZ, sz("explorer.exe"))])
    put(root, "Microsoft\\Windows\\CurrentVersion\\App Paths\\fixture.exe", [
        ("", SZ, sz("C:\\Program Files\\Fixture\\fixture.exe")), ("Path", SZ, sz("C:\\Program Files\\Fixture"))])
    put(root, "Microsoft\\Windows NT\\CurrentVersion\\Windows", [
        ("AppInit_DLLs", SZ, sz("")), ("LoadAppInit_DLLs", DWORD, dword(0))])
    put(root, "Microsoft\\Cryptography", [("MachineGuid", SZ, sz("00000000-1111-2222-3333-444444444444"))])


def ntuser(root):
    base = "Software\\Microsoft\\Windows\\CurrentVersion"
    put(root, base + "\\Run", [("UserApp", SZ, sz("C:\\Users\\" + USER + "\\app.exe")), ("", SZ, sz("C:\\u.exe"))])
    put(root, base + "\\Explorer\\TypedPaths", [("url1", SZ, sz("C:\\Fixture")), ("url2", SZ, b"a\x00b")])
    put(root, base + "\\Explorer\\RunMRU", [("a", SZ, sz("cmd\\1")), ("b", SZ, sz("notepad\\1")),
                                            ("MRUList", SZ, sz("ba"))])
    put(root, base + "\\Explorer\\WordWheelQuery", [("0", BIN, sz("fixture")), ("MRUListEx", BIN, dword(0) + dword(-1))])
    ua = bytearray(72)
    struct.pack_into("<I", ua, 4, 5)
    struct.pack_into("<I", ua, 12, 7)
    struct.pack_into("<Q", ua, 60, T1)
    put(root, base + "\\Explorer\\UserAssist\\{CEBFF5CD-ACE2-4F4F-9178-9926F41749EA}\\Count",
        [("P:\\Svkgher\\ncc.rkr", BIN, bytes(ua))])
    put(root, base + "\\Explorer\\RecentDocs", [("0", BIN, sz("fixture.txt") + b"\x00" * 6),
                                                ("MRUListEx", BIN, dword(0) + dword(-1))])
    put(root, base + "\\Explorer\\Shell Folders", [("Desktop", SZ, sz("C:\\Users\\" + USER + "\\Desktop"))])
    put(root, "Volatile Environment", [("USERNAME", SZ, sz(USER)), ("USERPROFILE", SZ, sz("C:\\Users\\" + USER))])
    put(root, "Environment", [("TEMP", EXPAND, sz("%USERPROFILE%\\AppData\\Local\\Temp"))])


def amcache(root):
    base = "Root\\InventoryApplicationFile\\fixture.exe|0123456789abcdef"
    put(root, base, [("ProgramId", SZ, sz("0000fixture0000")), ("FileId", SZ, sz("0000" + "a" * 40)),
                     ("LowerCaseLongPath", SZ, sz("c:\\program files\\fixture\\fixture.exe")),
                     ("Name", SZ, sz("fixture.exe")), ("Publisher", SZ, sz("fixture ltd")),
                     ("Version", SZ, sz("1.2.3.0")), ("BinFileVersion", SZ, sz("1.2.3.0")),
                     ("Size", QWORD, struct.pack("<Q", 123456)), ("LinkDate", SZ, sz("01/15/2024 10:00:00")),
                     ("IsOsComponent", DWORD, dword(0))])
    put(root, "Root\\InventoryApplication\\0000fixture0000", [
        ("Name", SZ, sz("Fixture App")), ("Version", SZ, sz("1.2.3")), ("Publisher", SZ, sz("Fixture Ltd")),
        ("InstallDate", SZ, sz("01/15/2024 10:00:00")), ("Source", SZ, sz("AddRemoveProgram")),
        ("RootDirPath", SZ, sz("C:\\Program Files\\Fixture"))])


def written(build, path):
    root = b.load_app_hive(path)
    try:
        build(root)
    finally:
        b.close(root)


def main():
    work = tempfile.mkdtemp(prefix="regf2_machine_")
    out = os.path.join(work, "case")
    reg = os.path.join(out, "live_acquisition", "Registry_Hives")
    amc = os.path.join(out, "live_acquisition", "AmCache")
    os.makedirs(reg)
    os.makedirs(amc)

    # SYSTEM: two sessions, kept dirty with the second session's logs.
    live = os.path.join(work, "system_live")
    os.makedirs(live)
    system = os.path.join(live, "SYSTEM")
    written(system_session1, system)
    with open(system, "rb") as handle:
        first = handle.read()
    written(system_session2, system)
    seq2 = struct.unpack_from("<I", first, 8)[0]
    with open(os.path.join(reg, "SYSTEM"), "wb") as handle:
        handle.write(fx.set_sequences(first, seq2 + 1, seq2))
    for log in ("SYSTEM.LOG1", "SYSTEM.LOG2"):
        shutil.copyfile(os.path.join(live, log), os.path.join(reg, log))
    check = tempfile.mkdtemp(prefix="regf2_machine_check_")
    for name in ("SYSTEM", "SYSTEM.LOG1", "SYSTEM.LOG2"):
        shutil.copyfile(os.path.join(reg, name), os.path.join(check, name))
    res = rtl.recover_hive(os.path.join(check, "SYSTEM"), os.path.join(check, "recovered"))
    if not res.recovered:
        raise AssertionError("the SYSTEM logs do not replay: %s" % res.reason)
    with open(os.path.join(check, "recovered"), "rb") as handle:
        rec = handle.read()
    with open(system, "rb") as handle:
        after = handle.read()
    n = fx.PRIMARY_BASE_BLOCK_LEN + struct.unpack_from("<I", after, 0x28)[0]
    if rec[fx.PRIMARY_BASE_BLOCK_LEN:n] != after[fx.PRIMARY_BASE_BLOCK_LEN:n]:
        raise AssertionError("replaying the SYSTEM logs does not give the hive Windows left")
    shutil.rmtree(check, ignore_errors=True)

    for build, target in ((software, os.path.join(reg, "SOFTWARE")), (ntuser, os.path.join(reg, "NTUSER.DAT")),
                          (amcache, os.path.join(amc, "Amcache.hve"))):
        raw = os.path.join(work, os.path.basename(target) + ".app")
        written(build, raw)
        b.save_latest(raw, target)

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for dirpath, _dirs, names in os.walk(out):
            for name in sorted(names):
                full = os.path.join(dirpath, name)
                arc = os.path.relpath(full, out).replace(os.sep, "/")
                info = tar.gettarinfo(full, arcname=arc)
                info.mtime, info.uid, info.gid, info.uname, info.gname, info.mode = 0, 0, 0, "", "", 0o644
                with open(full, "rb") as handle:
                    tar.addfile(info, handle)
    with open(os.path.join(HERE, "regf2-machine.tar.gz"), "wb") as handle:
        handle.write(buf.getvalue())
    shutil.rmtree(work, ignore_errors=True)
    print("written regf2-machine.tar.gz; SYSTEM replays %d entries" % res.entries_applied)


if __name__ == "__main__":
    main()
