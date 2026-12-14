"""The files the synthetic disk images hold.

    python make_content.py OUT_DIR

Writes, under OUT_DIR, the folder tree build_images.sh copies onto the NTFS
volume of every test image:

    Windows/System32/config/SYSTEM     registry hives, built here cell by
    Windows/System32/config/SOFTWARE   cell: Select, ComputerName and the
    Users/tester/NTUSER.DAT            time zone; the product name; a
                                       user's Environment
    Windows/Prefetch/<EXE>-<HASH>.pf   two Prefetch files, version 23
                                       (uncompressed), with known run counts
                                       and last-run times

SYNTHETIC, EVERY BYTE. Nothing here is taken from a machine, so the images
are nobody's evidence and the numbers the tests check are the numbers
written below (EXPECTED), not numbers read back from an earlier parse.
Version 23 Prefetch and a hand-built hive, because both are formats the
engine's own parsers read with no Windows API: a version-30 file is
compressed with Xpress Huffman, which nothing here could write.

Standard library only, so the build container needs nothing installed for
it.
"""

import os
import struct
import sys

# 2026-03-01 12:00:00 UTC and 2026-03-02 08:30:00 UTC as FILETIMEs.
EPOCH_DELTA = 11644473600


def filetime(unix_seconds):
    return int((unix_seconds + EPOCH_DELTA) * 10000000)


PREFETCH = (
    # exe name, hash, run count, last run (unix seconds)
    ("NOTEPAD.EXE", 0xD8414F97, 7, 1772366400),
    ("CALC.EXE", 0x77EF9DB4, 3, 1772440200),
)
COMPUTER_NAME = "IMGTEST-PC"
TIME_ZONE = "UTC"

# What a parse of the images must hold: the tests read these.
EXPECTED = {
    "prefetch_rows": len(PREFETCH),
    "prefetch_executables": sorted(name for name, _h, _c, _t in PREFETCH),
    "prefetch_run_counts": dict((name, count)
                                for name, _h, count, _t in PREFETCH),
    "computer_name": COMPUTER_NAME,
}


# --- Prefetch, version 23 -------------------------------------------------

def prefetch_v23(exe, hash_value, run_count, last_run):
    """One version-23 Prefetch file: the header, the file information, one
    file metric, its file name string and one volume with its device
    path, laid out the way Prefetch_claw._parse_version23 reads them."""
    volume_path = "\\VOLUME{01dc0000aaaa0000-1a2b3c4d}"
    loaded = (volume_path + "\\WINDOWS\\SYSTEM32\\" + exe).encode(
        "utf-16-le") + b"\0\0"
    metrics_offset = 240
    metric = struct.pack("<IIIIIIQ", 0, 0, 0, 0, len(loaded) // 2 - 1,
                         0, (5 << 48) | 0x1234)
    names_offset = metrics_offset + len(metric)
    volumes_offset = names_offset + len(loaded)
    volumes_offset += (-volumes_offset) % 8
    device = volume_path.encode("utf-16-le") + b"\0\0"
    vol_entry_size = 104
    device_offset = vol_entry_size
    refs = struct.pack("<II", 3, 0)
    refs_offset = device_offset + len(device)
    dirs = struct.pack("<H", 7) + "WINDOWS".encode("utf-16-le") + b"\0\0"
    dirs_offset = refs_offset + len(refs)
    volume = struct.pack("<IIQIIIII", device_offset, len(device) // 2 - 1,
                         filetime(1700000000), 0x1A2B3C4D, refs_offset,
                         len(refs), dirs_offset, 1)
    volume += b"\0" * (vol_entry_size - len(volume))
    volumes = volume + device + refs + dirs
    total = volumes_offset + len(volumes)

    header = struct.pack("<I4sII", 23, b"SCCA", 0x11, total)
    header += exe.encode("utf-16-le").ljust(60, b"\0")[:60]
    header += struct.pack("<II", hash_value, 0)
    info = bytearray(156)
    struct.pack_into("<IIIIIIIII", info, 0, metrics_offset, 1, 0, 0,
                     names_offset, len(loaded), volumes_offset, 1,
                     len(volumes))
    struct.pack_into("<Q", info, 44, filetime(last_run))
    struct.pack_into("<I", info, 68, run_count)
    body = bytearray(header + bytes(info))
    body += metric
    body += loaded
    body += b"\0" * (volumes_offset - len(body))
    body += volumes
    assert len(body) == total
    return bytes(body)


# --- a registry hive, cell by cell ----------------------------------------

class Hive(object):
    """A regf file of one hive bin: keys (nk), their subkey lists (lf),
    value lists and values (vk), in the layout python-registry reads."""

    def __init__(self):
        self.data = bytearray()

    def cell(self, payload):
        size = len(payload) + 4
        size += (-size) % 8
        offset = len(self.data) + 32           # past the hbin header
        self.data += struct.pack("<i", -size) + payload
        self.data += b"\0" * (size - 4 - len(payload))
        return offset

    def value(self, name, text):
        raw = text.encode("utf-16-le") + b"\0\0"
        data_offset = self.cell(raw)
        return self.cell(b"vk" + struct.pack("<HIIIHH", len(name), len(raw),
                                             data_offset, 1, 1, 0) +
                         name.encode("ascii"))

    def dword(self, name, number):
        return self.cell(b"vk" + struct.pack("<HIIIHH", len(name),
                                             0x80000004, number, 4, 1, 0) +
                         name.encode("ascii"))

    def key(self, name, children=(), values=(), root=False):
        """children: [(name, offset)] of nk cells already written. The
        parent offsets are patched by `link` once this key exists."""
        subkeys = 0xFFFFFFFF
        if children:
            entries = b"".join(struct.pack("<I", off) +
                               child.encode("ascii")[:4].ljust(4, b"\0")
                               for child, off in children)
            subkeys = self.cell(b"lf" + struct.pack("<H", len(children)) +
                                entries)
        value_list = 0xFFFFFFFF
        if values:
            value_list = self.cell(b"".join(struct.pack("<I", v)
                                            for v in values))
        flags = 0x2C if root else 0x20
        payload = b"nk" + struct.pack(
            "<HQIIIIIIIIIIIIIIIHH", flags, filetime(1772366400), 0,
            0, len(children), 0, subkeys, 0xFFFFFFFF, len(values),
            value_list, 0xFFFFFFFF, 0xFFFFFFFF,
            max([len(c) * 2 for c, _o in children] or [0]), 0, 32, 64, 0,
            len(name), 0) + name.encode("ascii")
        offset = self.cell(payload)
        for _child, child_offset in children:
            # parent offset at +16 of the nk payload, +4 for the cell size
            position = child_offset - 32 + 4 + 16
            struct.pack_into("<I", self.data, position, offset)
        return offset

    def write(self, root_offset, label):
        bins = bytearray(b"hbin" + struct.pack("<II", 0, 0) + b"\0" * 8 +
                         struct.pack("<QI", filetime(1772366400), 0))
        bins += self.data
        size = len(bins) + ((-len(bins)) % 4096)
        free = size - len(bins)
        if free:
            bins += struct.pack("<i", free) + b"\0" * (free - 4)
        struct.pack_into("<I", bins, 8, size)
        base = bytearray(4096)
        struct.pack_into("<4sIIQIIIIIII", base, 0, b"regf", 1, 1,
                         filetime(1772366400), 1, 5, 0, 1, root_offset,
                         size, 1)
        base[48:48 + 2 * len(label)] = label.encode("utf-16-le")
        checksum = 0
        for index in range(0, 508, 4):
            checksum ^= struct.unpack_from("<I", base, index)[0]
        struct.pack_into("<I", base, 508, checksum)
        return bytes(base + bins)


# Each hive as nested keys: {name: ({subkeys}, [(value name, str | int)])}.
# Offline RegClaw refuses a registry parse without SYSTEM, SOFTWARE and a
# user's NTUSER.DAT, so all three are here, each with the few values a
# report reads first.
SYSTEM = {"ControlSet001": ({"Control": ({
    "ComputerName": ({"ComputerName": ({}, [("ComputerName",
                                             COMPUTER_NAME)])}, []),
    "TimeZoneInformation": ({}, [("TimeZoneKeyName", TIME_ZONE),
                                 ("Bias", 0), ("ActiveTimeBias", 0)]),
}, [])}, []),
    "Select": ({}, [("Current", 1), ("Default", 1), ("LastKnownGood", 1)])}
SOFTWARE = {"Microsoft": ({"Windows NT": ({"CurrentVersion": ({}, [
    ("ProductName", "Windows 10 Pro"), ("CurrentBuild", "19045"),
    ("RegisteredOwner", "tests")])}, [])}, [])}
NTUSER = {"Software": ({"Microsoft": ({"Windows": ({"CurrentVersion": ({
    "Explorer": ({}, [("ShellState", 1)])}, [])}, [])}, [])}, []),
    "Environment": ({}, [("TEMP", "%USERPROFILE%\\AppData\\Local\\Temp")])}
USER = "tester"


def build_hive(tree, label):
    hive = Hive()

    def write(name, node, root=False):
        children, values = node
        child_cells = [(child, write(child, children[child]))
                       for child in sorted(children, key=str.upper)]
        value_cells = [hive.dword(v, d) if isinstance(d, int)
                       else hive.value(v, d) for v, d in values]
        return hive.key(name, children=child_cells, values=value_cells,
                        root=root)
    return hive.write(write("ROOT", (tree, []), root=True), label)


def write_tree(out):
    config = os.path.join(out, "Windows", "System32", "config")
    prefetch = os.path.join(out, "Windows", "Prefetch")
    os.makedirs(config, exist_ok=True)
    os.makedirs(prefetch, exist_ok=True)
    for name, tree in (("SYSTEM", SYSTEM), ("SOFTWARE", SOFTWARE)):
        with open(os.path.join(config, name), "wb") as handle:
            handle.write(build_hive(tree, name))
    profile = os.path.join(out, "Users", USER)
    os.makedirs(profile, exist_ok=True)
    with open(os.path.join(profile, "NTUSER.DAT"), "wb") as handle:
        handle.write(build_hive(NTUSER, "NTUSER.DAT"))
    for exe, hash_value, count, last in PREFETCH:
        name = "%s-%08X.pf" % (exe, hash_value)
        with open(os.path.join(prefetch, name), "wb") as handle:
            handle.write(prefetch_v23(exe, hash_value, count, last))


if __name__ == "__main__":
    write_tree(sys.argv[1])
