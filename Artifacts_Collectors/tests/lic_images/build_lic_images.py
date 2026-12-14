"""The Windows-written disk images of round LIC.

    python build_lic_images.py WORK_DIR        (elevated, Windows 10/11)

Writes windows-images.tar.gz beside this script, and windows-images.json:
what Windows itself said of each disk while it was attached (Get-Partition:
every partition's offset, size and type) and each file's SHA-1. Run once; the archive is
committed and the tests never run this. Rebuild only when the content below
changes, and re-capture the golden (lic_capture_golden.py) after it.

Each disk is partitioned and formatted by Windows itself (diskpart), its NTFS
and FAT volumes are written through Windows' own file system drivers, and the
ext4 partition is made by e2fsprogs (mke2fs -d, in the WSL distribution
docker-desktop, where it is already present) and copied into the partition's
byte range of the fixed VHD. So no image here is written by a reader under test
(dissect or libyal), and a reader that agrees with itself and not with Windows
fails the golden.

    win-gpt.vhd   fixed VHD, 96 MiB, GPT (its protective MBR at sector 0):
                  1 ESP, FAT32 (type set to the EFI System GUID)
                  2 NTFS "LICNTFS", 4 KiB clusters, the content below,
                    USN journal on
                  3 Linux filesystem data GUID, ext4 "LICEXT"
    win-mbr.vhd   fixed VHD, 80 MiB, MBR:
                  1 primary NTFS "LICMBR", active, the content below
                  2 extended, holding the logical chain:
                    logical FAT16 "LICFAT", logical NTFS "LICDATA" (no Windows
                    folder), logical type 0x83 ext4 "LICEXT2"
    win-dyn.vhdx  dynamic VHDX, 64 MiB, GPT, one NTFS "LICDYN" with the
                  content below: a VHDX written by Windows, beside the qemu one

The NTFS content (ntfs_content): Sentinel's synthetic hives and Prefetch
(make_content.py, every byte synthetic), plus the shapes a reader can get
wrong - resident and non-resident files, named streams (alternate data
streams) on a file and on a folder, resident and non-resident streams, an
NTFS-compressed file, a sparse file, an empty file, a hard link, relative
symbolic links, a non-ASCII name and a deep path. Times are set to fixed values
where Windows lets a program set them (created, modified, accessed); the MFT
change time is the build's.

Nothing here names the machine or a person: links are relative, so no absolute
path of the build machine is stored in a reparse point.
"""
import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_content  # noqa: E402  Sentinel's synthetic hives and Prefetch

MANIFEST = {}
EFI_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
LINUX_GUID = "0fc63daf-8483-4772-8e79-3d69d8477de4"

# 2026-02-01 09:00:00, 2026-02-02 10:30:00, 2026-02-03 11:45:30.1234567 UTC
T_BORN = 1769936400
T_MOD = 1770028200
T_ACC = 1770119130


def filetime(seconds, hundreds=0):
    return int((seconds + 11644473600) * 10000000) + hundreds


def blob(n, seed):
    """n deterministic bytes."""
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(b"%s:%d" % (seed.encode(), counter)).digest()
        counter += 1
    return bytes(out[:n])


def run(cmd, **kw):
    print("[run] " + (cmd if isinstance(cmd, str) else " ".join(cmd))[:160])
    got = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         **kw)
    text = got.stdout.decode("utf-8", "replace")
    if got.returncode:
        print(text.encode("ascii", "replace").decode())
        raise SystemExit("[FAIL] %s" % (cmd if isinstance(cmd, str) else cmd[0]))
    return text


def detach(vhd):
    """Leave nothing attached: drop the mount folders, then detach."""
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "$d = Get-DiskImage -ImagePath '%s'; if ($d.Attached) { "
                    "$d | Get-Disk | Get-Partition | ForEach-Object { "
                    r"foreach ($p in $_.AccessPaths) { if ($p -notlike '\\?\*') { "
                    "mountvol $p /D } } }; Dismount-DiskImage -ImagePath '%s' | Out-Null }"
                    % (vhd, vhd)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def diskpart(work, lines):
    script = os.path.join(work, "diskpart.txt")
    with open(script, "w", encoding="ascii") as handle:
        handle.write("\n".join(lines) + "\n")
    return run(["diskpart", "/s", script])


def ps(command):
    return run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                command])


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = wintypes.HANDLE


def set_times(path, born, modified, accessed):
    handle = _k32.CreateFileW(path, 0x0100, 7, None, 3, 0x02000000, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), path)

    def ft(value):
        return ctypes.byref(wintypes.FILETIME(value & 0xFFFFFFFF, value >> 32))
    try:
        if not _k32.SetFileTime(handle, ft(born), ft(accessed), ft(modified)):
            raise OSError(ctypes.get_last_error(), path)
    finally:
        _k32.CloseHandle(handle)


def write(path, data, stamp=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def ntfs_content(root, volume, data_only=False):
    """The NTFS tree. `volume` is the mount folder (for fsutil)."""
    stamped = []
    if not data_only:
        make_content.write_tree(root)
        for top, _dirs, names in os.walk(os.path.join(root, "Windows")):
            stamped += [os.path.join(top, n) for n in names]
        stamped.append(os.path.join(root, "Users", "tester", "NTUSER.DAT"))
        docs = os.path.join(root, "Users", "tester", "Documents")
        notes = write(os.path.join(docs, "notes.txt"),
                      b"Round LIC notes: a small resident file.\r\n" * 2)
        with open(notes + ":hidden", "wb") as handle:
            handle.write(b"a resident named stream on notes.txt")
        with open(notes + ":Zone.Identifier", "wb") as handle:
            handle.write(b"[ZoneTransfer]\r\nZoneId=3\r\n"
                         b"HostUrl=https://example.com/notes.txt\r\n")
        big = write(os.path.join(docs, "big.bin"), blob(300 * 1024, "big"))
        with open(big + ":payload", "wb") as handle:
            handle.write(blob(64 * 1024, "payload"))
        stamped += [notes, big]
        stamped.append(write(os.path.join(docs, "empty.txt"), b""))
        comp = write(os.path.join(docs, "compressed.txt"),
                     b"".join(b"line %06d of a compressible text file\r\n" % i
                              for i in range(6000)))
        run(["compact", "/c", comp])
        stamped.append(comp)
        sparse = os.path.join(docs, "sparse.dat")
        with open(sparse, "wb") as handle:
            handle.truncate(2 * 1024 * 1024)
        run(["fsutil", "sparse", "setflag", sparse])
        run(["fsutil", "sparse", "setrange", sparse, "0", str(2 * 1024 * 1024)])
        with open(sparse, "r+b") as handle:
            handle.seek(1024 * 1024)
            handle.write(blob(4096, "sparse"))
        stamped.append(sparse)
        uni = write(os.path.join(docs, "r\u00e9sum\u00e9 \u03a9 \u6587\u4ef6.txt"),
                    "non-ASCII name \u00e9\u03a9\u6587\r\n".encode("utf-8"))
        stamped.append(uni)
        os.link(notes, os.path.join(docs, "notes-hardlink.txt"))
        desktop = os.path.join(root, "Users", "tester", "Desktop")
        os.makedirs(desktop, exist_ok=True)
        with open(desktop + ":folderstream", "wb") as handle:
            handle.write(b"a named stream on a folder")
        stamped.append(write(os.path.join(desktop, "todo.txt"), b"todo\r\n"))
        deep = write(os.path.join(root, "Users", "tester", "AppData", "Local",
                                  "Deep", "a", "b", "c", "d", "deep.txt"),
                     blob(5000, "deep"))
        stamped.append(deep)
        os.symlink("Documents", os.path.join(root, "Users", "tester",
                                             "DocsLink"),
                   target_is_directory=True)
        os.symlink("notes.txt", os.path.join(docs, "notes-link.txt"))
    else:
        data = os.path.join(root, "Data")
        rep = write(os.path.join(data, "report.bin"), blob(40000, "report"))
        with open(rep + ":meta", "wb") as handle:
            handle.write(b"report metadata stream")
        stamped += [rep, write(os.path.join(data, "readme.txt"),
                               b"a second NTFS volume, no Windows folder\r\n")]
    for i, path in enumerate(sorted(stamped)):
        set_times(path, filetime(T_BORN + i, 1234567), filetime(T_MOD + i, 7654321),
                  filetime(T_ACC + i, 1111111))


def fat_content(root, esp):
    stamped = []
    if esp:
        stamped += [
            write(os.path.join(root, "EFI", "BOOT", "BOOTX64.EFI"),
                  b"MZ" + blob(20 * 1024 - 2, "bootx64")),
            write(os.path.join(root, "EFI", "Microsoft", "Boot", "BCD"),
                  blob(8192, "bcd")),
            write(os.path.join(root, "Long File Name Test.txt"),
                  b"a FAT long file name\r\n"),
        ]
    else:
        stamped += [
            write(os.path.join(root, "README.TXT"), b"FAT16 logical partition\r\n"),
            write(os.path.join(root, "photos", "Holiday Photo 01.jpg"),
                  b"\xff\xd8\xff\xe0" + blob(12000, "photo")),
        ]
    for i, path in enumerate(sorted(stamped)):
        set_times(path, filetime(T_BORN + 100 + i * 2), filetime(T_MOD + 100 + i * 2),
                  filetime(T_ACC + 100 + i * 2))


def ext_image(work, name, label, size_mb):
    """An ext4 file system image made by mke2fs -d in WSL docker-desktop."""
    src = os.path.join(work, name + "_root")
    shutil.rmtree(src, ignore_errors=True)
    write(os.path.join(src, "etc", "hostname"), b"lic-ext\n")
    write(os.path.join(src, "home", "user", "notes.txt"),
          b"ext4 notes, round LIC\n" * 3)
    write(os.path.join(src, "home", "user", "data.bin"), blob(70000, name))
    write(os.path.join(src, "var", "log", "syslog"),
          b"".join(b"Feb  1 09:00:%02d lic-ext kernel: line %d\n" % (i % 60, i)
                   for i in range(400)))
    out = os.path.join(work, name + ".ext4")
    if os.path.exists(out):
        os.remove(out)

    def wsl_path(p):
        p = os.path.abspath(p).replace("\\", "/")
        return "/mnt/host/" + p[0].lower() + p[2:]
    script = ("set -e; S=%s; find $S -exec touch -d '2026-02-04 08:00:00' {} +; "
              "E2FSPROGS_FAKE_TIME=1770192000 mke2fs -q -t ext4 -b 1024 -L %s "
              "-U 1c1c1c1c-2d2d-3e3e-4f4f-505050505050 -E root_owner=0:0 "
              "-d $S %s %dM" % (wsl_path(src), label, wsl_path(out), size_mb))
    run(["wsl.exe", "-d", "docker-desktop", "-e", "sh", "-c", script])
    with open(out, "rb") as handle:
        return handle.read()


def partitions(vhd):
    """The disk's partitions as Windows lists them (Get-Partition), while it
    is attached: the manifest the tests take partition places from."""
    text = ps("Get-DiskImage -ImagePath '%s' | Get-Disk | Get-Partition | "
              "ForEach-Object { '{0}|{1}|{2}|{3}|{4}|{5}|{6}' -f $_.PartitionNumber, "
              "$_.Offset, $_.Size, $_.Type, $_.GptType, $_.MbrType, $_.IsActive }" % vhd)
    rows = []
    for line in text.splitlines():
        if line.count("|") != 6:
            continue
        number, offset, size, kind, gpt, mbr, active = line.strip().split("|")
        rows.append({"number": int(number), "offset": int(offset), "size": int(size),
                     "type": kind, "gpt_type": gpt.strip("{}").lower() or None,
                     "mbr_type": int(mbr) if mbr else None,
                     "active": active == "True", "extended": kind == "Extended"})
    return sorted(rows, key=lambda r: r["offset"])


def mount_dir(work, name):
    path = os.path.join(work, "mnt_" + name)
    if os.path.isdir(path):
        os.rmdir(path)                  # must be empty: it is a mount point
    os.makedirs(path)
    return path


def splice(vhd, offset, data, size):
    if len(data) > size:
        raise SystemExit("[FAIL] ext image larger than its partition")
    with open(vhd, "r+b") as handle:
        handle.seek(offset)
        handle.write(data)


def build_gpt(work):
    vhd = os.path.join(work, "win-gpt.vhd")
    esp, ntfs = mount_dir(work, "gpt_esp"), mount_dir(work, "gpt_ntfs")
    try:
        diskpart(work, [
            'create vdisk file="%s" maximum=96 type=fixed' % vhd,
            'select vdisk file="%s"' % vhd, "attach vdisk", "convert gpt",
            "create partition primary size=40", "format quick fs=fat32 label=LICESP",
            'assign mount="%s"' % esp,
            "create partition primary size=32",
            "format quick fs=ntfs label=LICNTFS unit=4096",
            'assign mount="%s"' % ntfs,
            "create partition primary size=8 id=%s" % LINUX_GUID])
        guid = run(["mountvol", ntfs.rstrip("\\") + "\\", "/L"]).strip()
        run(["fsutil", "usn", "createjournal", "m=1048576", "a=131072", guid])
        ntfs_content(ntfs, ntfs)
        fat_content(esp, esp=True)
        diskpart(work, ['select vdisk file="%s"' % vhd, "select partition 1",
                        'remove mount="%s"' % esp, "set id=%s" % EFI_GUID])
        parts = partitions(vhd)
    finally:
        detach(vhd)
    print("[ok] gpt partitions %s" % parts)
    last = parts[-1]
    splice(vhd, last["offset"], ext_image(work, "gpt", "LICEXT", 8), last["size"])
    MANIFEST["win-gpt.vhd"] = {"partitions": parts, "style": "GPT"}
    return vhd


def build_mbr(work):
    vhd = os.path.join(work, "win-mbr.vhd")
    ntfs, fat, data = (mount_dir(work, "mbr_ntfs"), mount_dir(work, "mbr_fat"),
                       mount_dir(work, "mbr_data"))
    try:
        diskpart(work, [
            'create vdisk file="%s" maximum=80 type=fixed' % vhd,
            'select vdisk file="%s"' % vhd, "attach vdisk", "convert mbr",
            "create partition primary size=24", "active",
            "format quick fs=ntfs label=LICMBR unit=4096",
            'assign mount="%s"' % ntfs,
            "create partition extended",
            "create partition logical size=16", "format quick fs=fat label=LICFAT",
            'assign mount="%s"' % fat,
            "create partition logical size=16",
            "format quick fs=ntfs label=LICDATA unit=4096",
            'assign mount="%s"' % data,
            "create partition logical size=8", "set id=83 override"])
        ntfs_content(ntfs, ntfs)
        fat_content(fat, esp=False)
        ntfs_content(data, data, data_only=True)
        parts = partitions(vhd)
    finally:
        detach(vhd)
    print("[ok] mbr partitions %s" % parts)
    last = parts[-1]
    splice(vhd, last["offset"], ext_image(work, "mbr", "LICEXT2", 7), last["size"])
    MANIFEST["win-mbr.vhd"] = {"partitions": parts, "style": "MBR"}
    return vhd


def build_dyn(work):
    vhd = os.path.join(work, "win-dyn.vhdx")
    ntfs = mount_dir(work, "dyn_ntfs")
    try:
        diskpart(work, [
            'create vdisk file="%s" maximum=64 type=expandable' % vhd,
            'select vdisk file="%s"' % vhd, "attach vdisk", "convert gpt",
            "create partition primary", "format quick fs=ntfs label=LICDYN unit=4096",
            'assign mount="%s"' % ntfs])
        ntfs_content(ntfs, ntfs)
        parts = partitions(vhd)
    finally:
        detach(vhd)
    MANIFEST["win-dyn.vhdx"] = {"partitions": parts, "style": "GPT"}
    return vhd


def main(work):
    work = os.path.abspath(work)
    os.makedirs(work, exist_ok=True)
    for name in ("win-gpt.vhd", "win-mbr.vhd", "win-dyn.vhdx"):
        if os.path.exists(os.path.join(work, name)):
            raise SystemExit("[FAIL] %s exists in %s: use an empty folder" % (name, work))
    built = [build_gpt(work), build_mbr(work), build_dyn(work)]
    for vhd in built[:2]:
        with open(vhd, "rb") as handle:
            handle.seek(-512, 2)
            if handle.read(8) != b"conectix":
                raise SystemExit("[FAIL] %s has no fixed VHD footer" % vhd)
    import json
    for name, entry in MANIFEST.items():
        with open(os.path.join(work, name), "rb") as handle:
            h = hashlib.sha1()
            for block in iter(lambda: handle.read(1 << 20), b""):
                h.update(block)
        entry["sha1"] = h.hexdigest()
    with open(os.path.join(HERE, "windows-images.json"), "w", encoding="ascii") as handle:
        json.dump(MANIFEST, handle, indent=1, sort_keys=True)
    target = os.path.join(HERE, "windows-images.tar.gz")
    with tarfile.open(target, "w:gz", compresslevel=9) as archive:
        for path in built:
            info = archive.gettarinfo(path, os.path.basename(path))
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(path, "rb") as handle:
                archive.addfile(info, handle)
    print("[ok] %s, %d bytes" % (target, os.path.getsize(target)))


if __name__ == "__main__":
    main(sys.argv[1])
