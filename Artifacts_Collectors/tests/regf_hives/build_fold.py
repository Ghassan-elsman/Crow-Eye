"""Revision 2 (H1): how WINDOWS folds names, recorded once on Windows, committed as data.

    python build_fold.py            (Windows only)

Writes, beside this script:
    windows-upcase.json   RtlUpcaseUnicodeChar (ntdll) for every UTF-16 code unit
                          0x0000-0xFFFF: the code units it changes, [unit, upcased],
                          and the sha256 of the whole 65,536-entry table (little-
                          endian u16 per unit). Nothing else: no host identifier.
    regf-fold.tar.gz      fold.hve (written by Windows: RegLoadAppKey on a new file
                          in a temporary folder, never the machine's registry) and
                          fold16.hve (Windows' latest-format copy, RegSaveKeyEx)
    windows-fold.json     what winreg answers on those hives: every key and value as
                          Windows reads them (build_regf_hives.read_windows) and the
                          lookups below, each answered by winreg.OpenKey /
                          QueryValueEx on a loaded copy

The hives hold names where Windows' upcase table and Python's str.upper()
disagree, side by side with the names they would be confused with:
  * Winlogon: the value `User\u0131nit` (U+0131, dotless i; a decoy) written BEFORE
    `Userinit` (the real one). winreg's answer to "Userinit" is the real one.
  * sibling keys `ix` and `\u0131x`: two keys to Windows, one to str.upper().
  * Pairs\\p<c> for a sample of code units where the two disagree (U+00B5 micro,
    U+017F long s, U+03C2 final sigma, Georgian, Greek with ypogegrammeni, ...)
    and agree (a, e-acute, Cyrillic), each beside p<str.upper(c)> when Windows
    keeps the two apart; and s<U+10428> beside s<U+10400> (outside the BMP:
    Windows leaves surrogate halves alone, so they are two keys).
  * Values\\ holds the same names as values.
Every key carries a value "id" holding its own name, and every value its own
name, so an answer is identified by content.
"""
import ctypes
import datetime
import hashlib
import io
import json
import os
import random
import shutil
import struct
import sys
import tarfile
import tempfile
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import build_regf_hives as b  # noqa: E402
import regf_fixture as fx  # noqa: E402

NTDLL = ctypes.WinDLL("ntdll")
NTDLL.RtlUpcaseUnicodeChar.argtypes = [ctypes.c_uint16]
NTDLL.RtlUpcaseUnicodeChar.restype = ctypes.c_uint16

NAMED = [0x0131, 0x00B5, 0x017F, 0x03C2, 0x10D0, 0x10D5, 0x1F80, 0x1F88, 0x1FA5, 0x0069, 0x0061,
         0x00E9, 0x0436, 0x00DF, 0x01C5, 0x0345]
SEED = 20261128


def upcase_table():
    return [NTDLL.RtlUpcaseUnicodeChar(u) for u in range(0x10000)]


def py_upper(ch):
    up = ch.upper()
    return up if len(up) == 1 else None


def sample(table):
    differ = [u for u in range(0x10000) if not 0xD800 <= u <= 0xDFFF
              and py_upper(chr(u)) is not None and ord(py_upper(chr(u))) != table[u]]
    rng = random.Random(SEED)
    picks = list(NAMED) + rng.sample(differ, 24)
    out = []
    for u in picks:
        if u not in out:
            out.append(u)
    return out, len(differ)


def wfold(table, text):
    """A name folded as the recorded table says: one UTF-16 code unit at a time."""
    raw = text.encode("utf-16-le", "surrogatepass")
    return tuple(table[x] for x in struct.unpack("<%dH" % (len(raw) // 2), raw))


def names_for(table, units):
    """The key/value names written: p<c>, and p<str.upper(c)> where Windows keeps it
    apart; a name Windows folds onto one already written is not written again."""
    candidates = []
    for u in units:
        c = chr(u)
        candidates.append("p" + c)
        up = py_upper(c)
        if up and up != c:
            candidates.append("p" + up)
    candidates += ["s\U00010428", "s\U00010400"]
    names, seen = [], set()
    for name in candidates:
        if wfold(table, name) not in seen:
            seen.add(wfold(table, name))
            names.append(name)
    return names


def queries_for(table, units):
    out = []
    for u in units:
        c = chr(u)
        for q in (c, py_upper(c), chr(table[u]), c.lower() if len(c.lower()) == 1 else None):
            if q is not None and "p" + q not in out:
                out.append("p" + q)
    for q in ("s\U00010428", "s\U00010400", "S\U00010428"):
        out.append(q)
    return out


def u16z(text):
    return text.encode("utf-16-le", "surrogatepass") + b"\x00\x00"


def build(path, table, units):
    root = b.load_app_hive(path)
    try:
        k = b.create(root, "Winlogon")
        b.set_raw(k, "User\u0131nit", fx.REG_SZ, u16z("decoy"))
        b.set_raw(k, "Userinit", fx.REG_SZ, u16z("real"))
        b.close(k)
        for name in ("ix", "\u0131x"):
            k = b.create(root, name)
            b.set_raw(k, "id", fx.REG_SZ, u16z(name))
            b.close(k)
        pairs = b.create(root, "Pairs")
        values = b.create(root, "Values")
        for name in names_for(table, units):
            k = b.create(pairs, name)
            b.set_raw(k, "id", fx.REG_SZ, u16z(name))
            b.close(k)
            b.set_raw(values, name, fx.REG_SZ, u16z(name))
        b.close(pairs)
        b.close(values)
    finally:
        b.close(root)


def answers(path, table, units):
    """winreg's answer to every lookup the tests make, on a loaded copy of `path`."""
    work = tempfile.mkdtemp(prefix="regf_fold_lookup_")
    copy = os.path.join(work, "lookup.hve")
    shutil.copyfile(path, copy)
    root = b.load_app_hive(copy, winreg.KEY_READ)
    keys, values = [], []

    def key_id(query):
        try:
            h = winreg.OpenKey(root, query, 0, winreg.KEY_READ)
        except OSError:
            return None
        try:
            return winreg.QueryValueEx(h, "id")[0]
        finally:
            b.close(h)

    def value(key, query):
        h = winreg.OpenKey(root, key, 0, winreg.KEY_READ)
        try:
            return winreg.QueryValueEx(h, query)[0]
        except OSError:
            return None
        finally:
            b.close(h)

    try:
        for q in ("ix", "IX", "\u0131x", "\u0131X", "Ix"):
            keys.append([q, key_id(q)])
        for q in queries_for(table, units):
            keys.append(["Pairs\\" + q, key_id("Pairs\\" + q)])
            values.append(["Values", q, value("Values", q)])
        for q in ("Userinit", "USERINIT", "userinit", "User\u0131nit", "USER\u0131NIT"):
            values.append(["Winlogon", q, value("Winlogon", q)])
    finally:
        b.close(root)
    shutil.rmtree(work, ignore_errors=True)
    return keys, values


def main():
    table = upcase_table()
    blob = b"".join(struct.pack("<H", t) for t in table)
    changes = [[u, t] for u, t in enumerate(table) if u != t]
    units, differ = sample(table)
    with open(os.path.join(HERE, "windows-upcase.json"), "w", encoding="ascii", newline="\n") as handle:
        json.dump({"source": "ntdll RtlUpcaseUnicodeChar, every UTF-16 code unit 0x0000-0xFFFF",
                   "windows": "%s.%s" % (sys.getwindowsversion().major, sys.getwindowsversion().build),
                   "table_sha256": hashlib.sha256(blob).hexdigest(),
                   "changes": changes,
                   "differs_from_python_upper": differ}, handle, sort_keys=True)
        handle.write("\n")

    work = tempfile.mkdtemp(prefix="regf_fold_build_")
    fold = os.path.join(work, "fold.hve")
    build(fold, table, units)
    fold16 = os.path.join(work, "fold16.hve")
    b.save_latest(fold, fold16)
    members = {"fold.hve": fold, "fold16.hve": fold16}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(members):
            info = tar.gettarinfo(members[name], arcname=name)
            info.mtime, info.uid, info.gid, info.uname, info.gname, info.mode = 0, 0, 0, "", "", 0o644
            with open(members[name], "rb") as handle:
                tar.addfile(info, handle)
    with open(os.path.join(HERE, "regf-fold.tar.gz"), "wb") as handle:
        handle.write(buf.getvalue())

    truth = {"read": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "files": {n: fx.sha256_file(p) for n, p in members.items()},
             "units": units, "hives": {}}
    created = names_for(table, units)
    for name, path in members.items():
        keys, values = answers(path, table, units)
        # Windows' lookups must be what the recorded table predicts, or nothing is written.
        for query, got in keys:
            if not query.startswith("Pairs\\"):
                continue
            want = [n for n in created if wfold(table, n) == wfold(table, query[len("Pairs\\"):])]
            if (want[0] if want else None) != got:
                raise AssertionError("winreg answered %r with %r, the table predicts %r" % (query, got, want))
        for key, query, got in values:
            if key != "Values":
                continue
            want = [n for n in created if wfold(table, n) == wfold(table, query)]
            if (want[0] if want else None) != got:
                raise AssertionError("winreg value %r gave %r, the table predicts %r" % (query, got, want))
        truth["hives"][name] = {"root_name": b.root_name(path), "keys": b.read_windows(path),
                                "key_lookups": keys, "value_lookups": values}
    with open(os.path.join(HERE, "windows-fold.json"), "w", encoding="ascii", newline="\n") as handle:
        json.dump(truth, handle, sort_keys=True, ensure_ascii=True)
        handle.write("\n")
    shutil.rmtree(work, ignore_errors=True)
    print("table: %d units changed, %d differ from str.upper; sample %d; keys %d"
          % (len(changes), differ, len(units), len(truth["hives"]["fold.hve"]["keys"])))


if __name__ == "__main__":
    main()
