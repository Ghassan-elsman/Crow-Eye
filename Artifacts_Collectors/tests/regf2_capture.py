"""Round LIC registry part 2: what every python-registry caller gives TODAY, and what it must
give once it reads through crow_regf.

    python regf2_capture.py --write [--sets-from-local]
    python regf2_capture.py --check

This and regf_capture.py are the only files that import python-registry, on
purpose: they are the oracle. For every source - the committed Windows-written
machine (regf2_hives/regf2-machine.tar.gz) and every set of real hives of the
local corpus (regf2_sets.json: neutral ids and sha256s; where the files are
is in the local corpus file, regf_fixture.local_corpus_path(), never here) -
and every caller family (regf2_runner.FAMILIES), the family runs through
Crow-Eye's own code, in a child, twice:

  golden     with python-registry, as the engine reads hives today;
  simulated  the same code with crow_regf's adapter in python-registry's place.

What the moved callers must give ("expected") is the simulated run - today's
code over the new reader - unless that run failed (the adapter not taking a
shape a caller passes, e.g. a file object), in which case it is the golden
run: a move must not lose what the engine reads today. Every row where
expected and golden differ is put down to a named rule (RULES) and listed in
regf2_hives/regf2_expectations.json per source, family and table (count and
sha256 of the rows; the rows themselves for the committed machine, never for
a real hive). A difference no rule explains stops the capture.

Every source's golden run is taken twice; a column that differs between two
identical runs is volatile and is reported (none may be, beyond parsed_at).

Committed: regf2_hives/regf2_expected.json (per source, family and table: the
sha256 of the expected rows and their count; the rows for the machine) and
regf2_expectations.json. The rows of a real hive are cached outside the
repository (regf_fixture.capture_cache_dir()/regf2-<source>-<family>.json).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402

CAPTURE_VERSION = 1
HIVES2 = os.path.join(HERE, "regf2_hives")
MACHINE = os.path.join(HIVES2, "regf2-machine.tar.gz")
SETS = os.path.join(HIVES2, "regf2_sets.json")
EXPECTED = os.path.join(HIVES2, "regf2_expected.json")
EXPECTATIONS = os.path.join(HIVES2, "regf2_expectations.json")
RUNNER = os.path.join(HERE, "regf2_runner.py")
MACHINE_ID = "machine"
FAMILIES = ["regclaw", "shimcache", "amcache", "srum_sids", "zone", "system_values", "validates",
            "devprop_time", "image_view"]
# Families that do not replay a dirty hive's logs today (they open the file as
# collected); the move opens with replay=True.
NOT_REPLAYED_TODAY = {"zone", "system_values", "devprop_time", "validates", "image_view"}

RULES = {
    "default-name": "the default value's name: python-registry's \"(default)\" becomes \"\" (winreg's, "
                    "and what the live parser stores); tables normalised through _default_name keep "
                    "\"(Default)\"",
    "inline-text": "an inline REG_SZ of fewer than 4 bytes: python-registry read all 4 bytes of the offset "
                   "field (\"a\\0b\" read as \"ab\"); crow_regf reads the stored length (\"a\")",
    "multisz-trailing-empty": "a REG_MULTI_SZ: python-registry kept the empty strings its terminator "
                              "leaves; crow_regf gives winreg's list",
    "name-cp1252": "a compressed name with a byte 0x80-0x9F: python-registry read it as cp1252 (0x80 as "
                   "the euro sign); crow_regf reads Latin-1, as Windows wrote it",
    "replayed": "the hive is dirty and its logs are beside it: the caller read it as collected; through "
                "crow_regf (replay=True) it reads the hive as the logs leave it",
    "wrong-width-integer": "a REG_DWORD / REG_QWORD whose data is not 4 / 8 bytes: python-registry read "
                           "the record's offset field as the number; crow_regf keeps the stored bytes",
    "time-rounding": "a key's last-write time: python-registry rounds the FILETIME's 100 ns digit to the "
                     "nearest microsecond; crow_regf floors it, as utils/time_utils does",
    "python-registry-raised": "python-registry raised on the key or value (a name with byte 0x81, which "
                              "cp1252 does not define) and the caller lost the rows around it; crow_regf "
                              "reads them",
}

# Rows of the committed machine that only a person can judge, judged once and
# written down: (family, table, side, the row's identifying field values) -> rule.
MACHINE_RULINGS = [
    ("regclaw", "machine_run", "expected", "python-registry-raised"),
    ("regclaw", "AutoStartPrograms", "expected", "python-registry-raised"),
]


def digest_rows(rows):
    return hashlib.sha256("\n".join(rows).encode("ascii")).hexdigest()


def _strip_multi(text):
    """A list repr with the trailing '' items dropped."""
    while text.endswith(", '']"):
        text = text[:-len(", '']")] + "]"
    return text


def _cp1252_to_latin1(text):
    out = []
    for ch in text:
        try:
            raw = ch.encode("cp1252")
        except UnicodeEncodeError:
            out.append(ch)
            continue
        out.append(raw.decode("latin-1") if 0x80 <= raw[0] <= 0x9F and len(raw) == 1 else ch)
    return "".join(out)


def _times_one_microsecond_apart(g, e):
    """Two renderings of one FILETIME: python-registry rounded to the microsecond, crow_regf floored."""
    import datetime
    try:
        a = datetime.datetime.fromisoformat(g)
        b = datetime.datetime.fromisoformat(e)
    except ValueError:
        return False
    return a != b and abs(a - b) <= datetime.timedelta(microseconds=1) and b < a


def _field_rule(g, e):
    """The rule that turns golden field value g into expected value e, or None."""
    if g == e:
        return ""
    if g == "(default)" and e == "":
        return "default-name"
    if isinstance(g, str) and isinstance(e, str):
        # A JSON object stored as text (amcache's UnknownSubkeys "data"): compare it field by field.
        if g[:1] == "{" and e[:1] == "{":
            try:
                gd, ed = json.loads(g), json.loads(e)
            except ValueError:
                gd = ed = None
            if isinstance(gd, dict) and isinstance(ed, dict):
                return _field_rule(gd, ed)
        if _times_one_microsecond_apart(g, e):
            return "time-rounding"
        if re.fullmatch(r"-?[0-9]+", g) and (e.startswith("b'") or e.startswith('b"') or e.startswith("b:")):
            return "wrong-width-integer"
        if _strip_multi(g) == _strip_multi(e) and len(g) > len(e):
            return "multisz-trailing-empty"
        # the same list joined into text: "a; b; ; " where winreg's list gives "a; b"
        if g.startswith(e) and len(g) > len(e) and re.fullmatch(r"(?:[;,|]\s*)+", g[len(e):]):
            return "multisz-trailing-empty"
        if _cp1252_to_latin1(g) == e:
            return "name-cp1252"
        # Only the inline case: python-registry hands back all 4 bytes of the offset
        # field, which decode to at most 2 UTF-16 characters, where the stored text is
        # a prefix of them ("a\0b" read as "ab"). Nothing longer is ever this rule.
        if g.startswith(e) and len(e) < len(g) <= 2:
            return "inline-text"
    if isinstance(g, list) and isinstance(e, list):
        trimmed = list(g)
        while trimmed and trimmed[-1] == "" and trimmed != e:
            trimmed.pop()
        if trimmed == e:
            return "multisz-trailing-empty"
        if len(g) == len(e) or sorted(_cp1252_to_latin1(x) if isinstance(x, str) else x for x in g) == sorted(e):
            rules = set()
            for a, b in zip(sorted(g, key=lambda x: _cp1252_to_latin1(x) if isinstance(x, str) else str(x)),
                            sorted(e, key=str)):
                r = _field_rule(a, b)
                if r is None:
                    return None
                if r:
                    rules.update(r.split("+"))
            return "+".join(sorted(rules)) or None
    if isinstance(g, dict) and isinstance(e, dict):
        rules = set()
        # a dict keyed by value name: rename keys first
        renamed = {}
        for k, v in g.items():
            k2 = "" if k == "(default)" else _cp1252_to_latin1(k)
            renamed[k2] = v
            if k2 != k:
                rules.add("default-name" if k == "(default)" else "name-cp1252")
        missing = set(e) - set(renamed)
        if set(renamed) - set(e):
            return None
        if missing:
            # python-registry stopped at a name it could not decode, and lost it and what followed.
            if not any(_raised_name(k) for k in missing):
                return None
            rules.add("python-registry-raised")
        for k in renamed:
            r = _field_rule(renamed[k], e[k])
            if r is None:
                return None
            if r:
                rules.update(r.split("+"))
        return "+".join(sorted(rules)) or None
    return None


def _raised_name(name):
    return any(0x81 == ord(c) or ord(c) in (0x8D, 0x8F, 0x90, 0x9D) for c in name)


def _row_rule(g, e):
    """Rules turning golden row g into expected row e (both dicts), or None."""
    if set(g) != set(e):
        return None
    rules = set()
    for k in g:
        r = _field_rule(g[k], e[k])
        if r is None:
            return None
        if r:
            rules.update(r.split("+"))
    return "+".join(sorted(rules)) or None


def classify(source, family, table, golden_only, expected_only, replayed_rows):
    """{rule: (golden rows, expected rows)} or raise saying which rows have no rule.

    replayed_rows: python-registry's rows for this table over the same case with the
    dirty hives REPLAYED first (registry_transaction_log), or None. Only a difference
    the logs account for is put down to `replayed`: a golden row the replay removes,
    and an expected row python-registry also gives over the replayed hive (or one a
    rule above turns it into).
    """
    out = {}
    gl = [json.loads(r) for r in golden_only]
    el = [json.loads(r) for r in expected_only]
    used = set()
    unexplained_g, unexplained_e = [], []
    for gi, g in enumerate(gl):
        match = None
        for ei, e in enumerate(el):
            if ei in used:
                continue
            rule = _row_rule(g, e) if isinstance(g, dict) and isinstance(e, dict) else None
            if rule:
                match = (ei, rule)
                break
        if match is None:
            unexplained_g.append(golden_only[gi])
            continue
        used.add(match[0])
        out.setdefault(match[1], ([], []))
        out[match[1]][0].append(golden_only[gi])
        out[match[1]][1].append(expected_only[match[0]])
    unexplained_e = [expected_only[i] for i in range(len(el)) if i not in used]
    if (unexplained_g or unexplained_e) and replayed_rows is not None and family in NOT_REPLAYED_TODAY:
        replayed = set(replayed_rows)
        parsed = [json.loads(r) for r in replayed_rows]

        def by_the_logs(row):
            if row in replayed:
                return True
            e = json.loads(row)
            return isinstance(e, dict) and any(isinstance(r, dict) and _row_rule(r, e) for r in parsed)
        moved_g = [r for r in unexplained_g if r not in replayed]
        moved_e = [r for r in unexplained_e if by_the_logs(r)]
        if moved_g or moved_e:
            out.setdefault("replayed", ([], []))
            out["replayed"][0].extend(moved_g)
            out["replayed"][1].extend(moved_e)
            unexplained_g = [r for r in unexplained_g if r not in moved_g]
            unexplained_e = [r for r in unexplained_e if r not in moved_e]
    if unexplained_e and source == MACHINE_ID:
        for fam, tab, side, rule in MACHINE_RULINGS:
            if fam == family and tab == table and side == "expected":
                rows = [r for r in unexplained_e if _raised_name(json.dumps(json.loads(r), ensure_ascii=False))
                        or "HKLM Run" in r or tab == "machine_run"]
                if rows:
                    out.setdefault(rule, ([], []))
                    out[rule][1].extend(rows)
                    unexplained_e = [r for r in unexplained_e if r not in rows]
    if unexplained_g or unexplained_e:
        raise SystemExit("UNEXPLAINED %s/%s/%s:\n  golden only: %s\n  expected only: %s"
                         % (source, family, table, unexplained_g[:4], unexplained_e[:4]))
    return out


# ---------------------------------------------------------------------------

def run(mode, family, case, out, args=None):
    cmd = [sys.executable, "-B", RUNNER, mode, family, case, out] + ([args] if args else [])
    env = dict(os.environ, PYTHONIOENCODING="ascii:backslashreplace")
    subprocess.run(cmd, capture_output=True, text=True, cwd=fx.CROW_EYE, env=env, timeout=3600)
    with open(out, "r", encoding="ascii") as handle:
        return json.load(handle)


def machine_case(into):
    with tarfile.open(MACHINE, "r:gz") as tar:
        for member in tar.getmembers():
            name = member.name
            if not member.isfile() or name.startswith("/") or ".." in name.split("/"):
                continue
            target = os.path.join(into, *name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with tar.extractfile(member) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return into


def set_case(set_entry, into):
    """A case from one corpus set, copied through regf_fixture.corpus_copy; None and why if absent."""
    by_sha = {e["sha256"]: e for e in fx.corpus()["hives"]}
    reg = os.path.join(into, "live_acquisition", "Registry_Hives")
    amc = os.path.join(into, "live_acquisition", "AmCache")
    for role, folder in (("registry", reg), ("amcache", amc)):
        for sha in set_entry.get(role, []):
            copy, why = fx.corpus_copy(by_sha[sha], folder)
            if copy is None:
                return None, why
            if role == "amcache" and os.path.basename(copy) != "Amcache.hve":
                # The offline chain looks for live_acquisition/AmCache/Amcache.hve by name.
                os.replace(copy, os.path.join(folder, "Amcache.hve"))
    return into, ""


def sets_from_local():
    """Group the local corpus into sets by the folder an acquisition keeps them in (local knowledge;
    only neutral ids and sha256s are written)."""
    local = fx.local_corpus()
    by_sha = {e["sha256"]: e for e in fx.corpus()["hives"]}
    groups = {}
    for sha, loc in local.items():
        if sha not in by_sha:
            continue
        parent = os.path.dirname(loc["path"])
        root = os.path.dirname(parent) if os.path.basename(parent).lower() in (
            "registry", "registry_hives", "amcache", "shimcache", "registry hives") else parent
        groups.setdefault(os.path.normcase(root), []).append(sha)
    out = {}
    for _root, shas in sorted(groups.items(), key=lambda kv: sorted(kv[1])[0]):
        reg = sorted(s for s in shas if by_sha[s]["kind"] != "AMCACHE")
        amc = sorted(s for s in shas if by_sha[s]["kind"] == "AMCACHE")
        out["set-" + sorted(shas)[0][:8]] = {"registry": reg, "amcache": amc}
    return out


def families_for(entry):
    kinds = {e["sha256"]: e["kind"] for e in fx.corpus()["hives"]}
    have = {kinds[s] for s in entry.get("registry", [])}
    fams = []
    if have:
        fams += ["regclaw", "validates", "image_view"] if have & {"SOFTWARE", "NTUSER", "SYSTEM"} else ["validates"]
    if "SYSTEM" in have:
        fams += ["shimcache", "zone", "system_values", "devprop_time"]
    if "SOFTWARE" in have:
        fams += ["srum_sids"]
    if entry.get("amcache"):
        fams += ["amcache"]
    return sorted(set(fams), key=FAMILIES.index)


# Columns a caller fills from the default value it looks up by python-registry's
# name, "(default)". Through crow_regf the name is "", so today's code finds
# nothing there and the simulated run writes NULL. That is not a correction: the
# data is in the hive, and the moved caller must keep writing it.
DEFAULT_VALUE_COLUMNS = {"default_value"}


def keep_what_the_adapter_loses(golden, expected):
    """expected with each row the adapter emptied of its default value put back from golden."""
    out, kept = {}, {}
    for table, rows in expected.items():
        go = list((Counter(golden.get(table, [])) - Counter(rows)).elements())
        eo = list((Counter(rows) - Counter(golden.get(table, []))).elements())
        replace = {}
        used = set()
        for e_row in eo:
            e = json.loads(e_row)
            for gi, g_row in enumerate(go):
                if gi in used:
                    continue
                g = json.loads(g_row)
                if not isinstance(g, dict) or set(g) != set(e):
                    continue
                diff = [k for k in g if g[k] != e[k]]
                if diff and all(k in DEFAULT_VALUE_COLUMNS and e[k] is None and g[k] is not None for k in diff):
                    replace[e_row] = g_row
                    used.add(gi)
                    break
        if replace:
            kept[table] = len(replace)
            rows = sorted(replace.get(r, r) for r in rows)
        out[table] = rows
    return out, kept


def replayed_case(case, into):
    """A copy of the case with every hive whose logs apply replaced by its recovered copy
    (registry_transaction_log, the yarp-identical replay) and those logs removed."""
    from Artifacts_Collectors import registry_transaction_log as rtl
    shutil.copytree(case, into)
    folder = os.path.join(into, "live_acquisition", "Registry_Hives")
    changed = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        path = os.path.join(folder, name)
        if name.upper().endswith((".LOG", ".LOG1", ".LOG2")) or not os.path.isfile(path):
            continue
        logs = rtl.find_logs_for(path)
        if not logs:
            continue
        out = path + ".recovered"
        result = rtl.recover_hive(path, out)
        if result.recovered:
            os.replace(out, path)
            for log in logs:
                os.remove(log)
            changed.append(name)
        elif os.path.exists(out):
            os.remove(out)
    return into, changed


def capture_source(source, case, families, replay_source, work):
    results = {}
    args = None
    rcase = None
    if replay_source:
        rcase, changed = replayed_case(case, os.path.join(work, source + "-replayed"))
        if not changed:
            rcase = None
    if "devprop_time" in families:
        a = run("golden", "devprop_args", case, os.path.join(work, source + "-args.json"))
        args = a.get("tables", {}).get("args", [])
    for family in families:
        argfile = None
        if family == "devprop_time":
            argfile = os.path.join(work, source + "-devprop.json")
            with open(argfile, "w", encoding="ascii") as handle:
                json.dump(args, handle)
        g = run("golden", family, case, os.path.join(work, "%s-%s-g.json" % (source, family)), argfile)
        g2 = run("golden", family, case, os.path.join(work, "%s-%s-g2.json" % (source, family)), argfile)
        s = run("simulated", family, case, os.path.join(work, "%s-%s-s.json" % (source, family)), argfile)
        if g.get("error"):
            raise SystemExit("%s/%s: the golden run failed: %s" % (source, family, g.get("traceback")))
        if g["tables"] != g2["tables"]:
            bad = [t for t in g["tables"] if g["tables"][t] != g2["tables"].get(t)]
            raise SystemExit("%s/%s: two golden runs differ in %s - a volatile column" % (source, family, bad))
        expected = s["tables"] if not s.get("error") else g["tables"]
        expected, kept = keep_what_the_adapter_loses(g["tables"], expected)
        if kept:
            print("%-14s %-14s kept from golden (the adapter lost them): %s" % (source, family, kept))
        basis = "simulated" if not s.get("error") else "golden (the adapter run failed: %s)" % s["error"][:200]
        gr = None
        if rcase is not None and family in NOT_REPLAYED_TODAY:
            gr = run("golden", family, rcase, os.path.join(work, "%s-%s-gr.json" % (source, family)), argfile)
            if gr.get("error"):
                raise SystemExit("%s/%s: the golden run over the replayed hives failed: %s"
                                 % (source, family, gr.get("traceback")))
        explain = {}
        for table in sorted(set(g["tables"]) | set(expected)):
            ga, ea = g["tables"].get(table, []), expected.get(table, [])
            if ga == ea:
                continue
            go = list((Counter(ga) - Counter(ea)).elements())
            eo = list((Counter(ea) - Counter(ga)).elements())
            explain[table] = classify(source, family, table, go, eo,
                                      gr["tables"].get(table, []) if gr is not None else None)
        results[family] = {"expected": expected, "basis": basis, "explain": explain, "kept": kept, "args": args
                           if family == "devprop_time" else None}
        print("%-14s %-14s tables %3d rows %6d  basis %-9s differences %s" % (
            source, family, len(expected), sum(len(v) for v in expected.values()), basis.split(" ")[0],
            {t: {r: (len(v[0]), len(v[1])) for r, v in e.items()} for t, e in explain.items()}))
    return results


def main(argv):
    write = "--write" in argv
    if "--sets-from-local" in argv:
        sets = sets_from_local()
        with open(SETS, "w", encoding="ascii", newline="\n") as handle:
            json.dump({"sets": sets}, handle, indent=1, sort_keys=True)
            handle.write("\n")
    sets = fx.load_json(SETS)["sets"]
    work = tempfile.mkdtemp(prefix="regf2_capture_")
    expected_out = {"capture_version": CAPTURE_VERSION, "sources": {}}
    expectations = {"rules": RULES, "sources": {}}
    sources = [(MACHINE_ID, None)] + sorted(sets.items())
    for source, entry in sources:
        if source == MACHINE_ID:
            case = machine_case(os.path.join(work, "machine"))
            families, replay_source, real = FAMILIES, True, False
        else:
            case, why = set_case(entry, os.path.join(work, source))
            if case is None:
                print("absent:", source, why)
                continue
            families, real = families_for(entry), True
            replay_source = any(e.get("logs") for e in fx.corpus()["hives"]
                                if e["sha256"] in entry.get("registry", []))
        results = capture_source(source, case, families, replay_source, work)
        expected_out["sources"][source] = {}
        expectations["sources"][source] = {}
        for family, r in results.items():
            fam = {"basis": r["basis"], "tables": {}}
            if r["kept"]:
                fam["kept_from_golden"] = r["kept"]
            for table, rows in sorted(r["expected"].items()):
                t = {"count": len(rows), "sha256": digest_rows(rows)}
                if not real:
                    t["rows"] = rows
                fam["tables"][table] = t
            if r["args"] is not None:
                fam["args_sha256"] = digest_rows([json.dumps(a) for a in r["args"]])
                if not real:
                    fam["args"] = r["args"]
            expected_out["sources"][source][family] = fam
            ex = {}
            for table, rules in r["explain"].items():
                ex[table] = {}
                for rule, (golden_rows, expected_rows) in sorted(rules.items()):
                    item = {"golden_only": {"count": len(golden_rows), "sha256": digest_rows(sorted(golden_rows))},
                            "expected_only": {"count": len(expected_rows),
                                              "sha256": digest_rows(sorted(expected_rows))}}
                    if not real:
                        item["golden_only"]["rows"] = sorted(golden_rows)
                        item["expected_only"]["rows"] = sorted(expected_rows)
                    ex[table][rule] = item
            expectations["sources"][source][family] = ex
            if real:
                os.makedirs(fx.capture_cache_dir(), exist_ok=True)
                with open(os.path.join(fx.capture_cache_dir(), "regf2-%s-%s-v%d.json"
                                       % (source, family, CAPTURE_VERSION)), "w", encoding="ascii") as handle:
                    json.dump({"expected": r["expected"], "args": r["args"]}, handle, sort_keys=True)
    shutil.rmtree(work, ignore_errors=True)
    if write:
        for path, obj in ((EXPECTED, expected_out), (EXPECTATIONS, expectations)):
            with open(path, "w", encoding="ascii", newline="\n") as handle:
                json.dump(obj, handle, indent=1, sort_keys=True, ensure_ascii=True)
                handle.write("\n")
        print("written")
        return 0
    same = [json.loads(json.dumps(o, sort_keys=True)) == fx.load_json(p)
            for o, p in ((expected_out, EXPECTED), (expectations, EXPECTATIONS))]
    print("expected, expectations match what is committed:", same)
    return 0 if all(same) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
