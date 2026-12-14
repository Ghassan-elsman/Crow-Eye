"""The child process the crow_regf tests run the reader in.

    python regf_runner.py observe HIVE OUT.jsonl.gz [--no-replay] [--with-data]
    python regf_runner.py fuzz CASES.json OUT.json
    python regf_runner.py perf HIVE KEY OUT.json [--replay]
    python regf_runner.py walk HIVE OUT.json.gz (--full-index | --key-times)
    python regf_runner.py seams HIVE OUT.json [--no-replay]

python-registry is refused (regf_fixture.RegistryRefused) before anything is
imported, so the run is the shipped condition: a reader that still leans on
python-registry, or a registry_hive_walk that still does, fails here. Every
refused import is reported in the output ("registry_attempts").

A child, so a reader that hangs is killed at the parent's time bound and one
that crashes the interpreter cannot take the test run with it.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv):
    sys.path.insert(0, HERE)
    sys.dont_write_bytecode = True
    import regf_fixture as fx                       # standard library only
    refused = fx.RegistryRefused().install()
    import json
    import time
    import traceback

    what = argv[0]
    # observe and walk write their data to OUT and their status beside it;
    # the others write everything to OUT.
    out_arg = argv[3] if what == "perf" else argv[2]
    status_path = out_arg + ".status.json" if what in ("observe", "walk") else out_arg
    result = {"registry_attempts": refused.attempts}
    try:
        if what == "observe":
            fx.observe(argv[1], replay="--no-replay" not in argv, out_path=out_arg,
                       with_data="--with-data" in argv)
            result["ok"] = True
        elif what == "fuzz":
            result["cases"] = fuzz(fx, argv[1], out_arg, result)
        elif what == "perf":
            result.update(perf(fx, argv[1], argv[2], "--replay" in argv))
        elif what == "walk":
            result.update(walk(fx, argv[1], out_arg, full="--full-index" in argv))
        elif what == "seams":
            result.update(seams(fx, argv[1], replay="--no-replay" not in argv))
        else:
            raise SystemExit("unknown command %r" % what)
    except Exception as exc:
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        try:
            result["hive_error"] = isinstance(exc, fx.crow_regf().HiveError)
        except AssertionError:
            result["hive_error"] = None
        result["traceback"] = traceback.format_exc()[-4000:]
    result["registry_attempts"] = refused.attempts
    with open(status_path, "w", encoding="ascii") as handle:
        json.dump(result, handle, ensure_ascii=True, sort_keys=True)
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, ensure_ascii=True)[:4000])
    return 0


# ---------------------------------------------------------------------------

def _full_walk(fx, rg, path):
    """Open and read everything; returns a summary. Raises what the reader raises."""
    hive = rg.open_hive(path, replay=False)
    try:
        offsets, keys, values, damaged = set(), 0, 0, 0
        for key in hive.walk():
            keys += 1
            offsets.add(key.cell_offset)
            _ = (key.name, key.path, key.timestamp, key.timestamp_raw, key.class_name)
            damaged += bool(key.damaged)
            subs = key.subkeys()
            for s in subs:
                _ = s.name
            for v in key.values():
                values += 1
                raw = bytes(v.raw)
                if len(raw) > os.path.getsize(path):
                    raise AssertionError("a value longer than the file: %r" % v.name)
                want = fx.contract_data(v.type & 0xFFFFFFFF, raw)
                if fx.encode_data(v.data) != fx.encode_data(want):
                    raise AssertionError("data not per the contract: %r" % v.name)
                damaged += bool(v.damaged)
        return {"keys": keys, "distinct_key_cells": len(offsets), "values": values, "damaged": damaged}
    finally:
        hive.close()


def fuzz(fx, cases_path, out_path, result):
    import json
    import time
    rg = fx.crow_regf()
    with open(cases_path, "r", encoding="ascii") as handle:
        cases = json.load(handle)
    out = []
    for case in cases:
        # Written before each case, so a hang names the case it hung in.
        with open(out_path + ".current", "w", encoding="ascii") as handle:
            handle.write(case["name"])
        t0 = time.time()
        rec = {"name": case["name"]}
        try:
            rec.update(_full_walk(fx, rg, case["path"]))
            rec["outcome"] = "read"
        except rg.HiveError as exc:
            rec["outcome"] = "HiveError"
            rec["message"] = str(exc)[:300]
        except Exception as exc:
            rec["outcome"] = "crash"
            rec["message"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
        rec["seconds"] = time.time() - t0
        out.append(rec)
    return out


def perf(fx, hive_path, key_path, replay):
    """Open a big hive and read one deep key, recording how the file is read."""
    import builtins
    import io
    import mmap
    import time
    import tracemalloc

    target = os.path.normcase(os.path.abspath(hive_path))
    size = os.path.getsize(hive_path)
    seen = {"mmap_calls": 0, "mmap_on_hive": 0, "big_reads": [], "opens": []}
    fds = set()
    real_open, real_io_open, real_os_open = builtins.open, io.open, os.open
    real_read, real_mmap = os.read, mmap.mmap

    class Watch(object):
        def __init__(self, handle):
            self._h = handle

        def read(self, n=-1, *a):
            if n is None or n < 0 or n >= 1 << 20:
                seen["big_reads"].append(n if n is not None else -1)
            return self._h.read(n, *a)

        def readinto(self, b):
            if len(b) >= 1 << 20:
                seen["big_reads"].append(len(b))
            return self._h.readinto(b)

        def __getattr__(self, name):
            return getattr(self._h, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self._h.__exit__(*exc)

        def __iter__(self):
            return iter(self._h)

    def is_hive(path):
        try:
            return os.path.normcase(os.path.abspath(os.fspath(path))) == target
        except Exception:
            return False

    def w_open(file, *a, **k):
        handle = real_open(file, *a, **k)
        if is_hive(file):
            seen["opens"].append(str(a[0] if a else k.get("mode", "r")))
            fds.add(handle.fileno())
            return Watch(handle)
        return handle

    def w_os_open(path, flags, *a, **k):
        fd = real_os_open(path, flags, *a, **k)
        if is_hive(path):
            seen["opens"].append("os.open:%d" % flags)
            fds.add(fd)
        return fd

    def w_read(fd, n):
        if fd in fds and n >= 1 << 20:
            seen["big_reads"].append(n)
        return real_read(fd, n)

    class WMmap(real_mmap):
        def __new__(cls, fileno, *a, **k):
            seen["mmap_calls"] += 1
            if fileno in fds:
                seen["mmap_on_hive"] += 1
            return real_mmap.__new__(cls, fileno, *a, **k)

    builtins.open = w_open
    io.open = w_open
    os.open = w_os_open
    os.read = w_read
    mmap.mmap = WMmap
    rg = fx.crow_regf()
    tracemalloc.start()
    t0 = time.time()
    hive = rg.open_hive(hive_path, replay=replay)
    opened = time.time() - t0
    key = hive.key(key_path)
    values = [(v.name, v.type, len(bytes(v.raw))) for v in key.values()]
    found = {"path": key.path, "timestamp_raw": key.timestamp_raw, "values": len(values),
             "subkeys": len(key.subkeys())}
    seconds = time.time() - t0
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    hive.close()
    builtins.open, io.open, os.open, os.read, mmap.mmap = real_open, real_io_open, real_os_open, real_read, real_mmap
    return {"size": size, "open_seconds": opened, "seconds": seconds, "peak_python_bytes": peak,
            "found": found, "mmap_calls": seen["mmap_calls"], "mmap_on_hive": seen["mmap_on_hive"],
            "big_reads": seen["big_reads"], "opens": seen["opens"]}


def walk(fx, hive_path, out_path, full):
    """registry_hive_walk on this hive with python-registry refused; canonical JSON to out_path."""
    import gzip
    import json
    import regf_capture as cap                    # canonical_* only: no python-registry import
    from Artifacts_Collectors import registry_hive_walk as rhw
    rhw.reset_index_cache()
    with open(hive_path, "rb") as handle:
        raw = handle.read()
    result = rhw.walk_hive(hive_path)
    out = {"walk": cap.canonical_walk(result, raw)}
    rhw.reset_index_cache()
    if full:
        out["value_index"] = cap.canonical_index(*rhw.value_index(hive_path))
    else:
        out["key_times"] = sorted([[k["cell_offset"], k["key_path"], k["timestamp_raw"]]
                                   for k in rhw.iter_key_times(hive_path)])
    rhw.reset_index_cache()
    with gzip.open(out_path, "wt", encoding="ascii") as handle:
        json.dump(out, handle, sort_keys=True, ensure_ascii=True)
    return {"sha256": cap.digest_json(out), "walk_error": result.error}


def seams(fx, hive_path, replay):
    """crow_regf's cell-level interface, checked against the fixture's own cell walk."""
    rg = fx.crow_regf()
    hive = rg.open_hive(hive_path, replay=replay)
    try:
        buf = bytes(hive.buffer[:len(hive.buffer)])
        cells = fx.enumerate_cells(buf)
        theirs = [(c.offset, c.size, bool(c.allocated)) for c in hive.cells()]
        hbins = [(h.offset, h.size) for h in hive.hbins()]
        by_offset = {}
        for key in hive.walk():
            by_offset[key.cell_offset] = {"name": key.name, "path": key.path, "t": key.timestamp_raw,
                                          "c": key.class_name, "sk": key.security_offset,
                                          "values": [v.cell_offset for v in key.values()]}
        nk_cells = [c[0] for c in cells if c[2] and c[3] == b"nk"]
        key_at = {}
        for off in nk_cells:
            k = hive.key_at(off)
            key_at[off] = None if k is None else {"name": k.name, "path": k.path, "t": k.timestamp_raw,
                                                  "c": k.class_name, "sk": k.security_offset,
                                                  "cell_offset": k.cell_offset}
        not_nk = [c[0] for c in cells if c[2] and c[3] != b"nk"][:50]
        key_at_other = [hive.key_at(off) is None for off in not_nk]
        return {"buffer_len": len(buf), "buffer_sha1": fx.sha1(buf),
                "cells": [(c[0], c[1], c[2]) for c in cells], "theirs": theirs, "hbins": hbins,
                "walked": {str(k): v for k, v in by_offset.items()},
                "key_at": {str(k): v for k, v in key_at.items()}, "key_at_other_is_none": key_at_other,
                "sk_cells": [c[0] for c in cells if c[2] and c[3] == b"sk"],
                "vk_cells": [c[0] for c in cells if c[2] and c[3] == b"vk"]}
    finally:
        hive.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
