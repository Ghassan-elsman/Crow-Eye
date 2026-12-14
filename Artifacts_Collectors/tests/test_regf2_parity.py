"""Round LIC registry part 2: every python-registry caller, moved onto crow_regf,
gives the same rows - by content, table by table, never by counts.

For each source - the committed Windows-written machine (regf2_hives/
regf2-machine.tar.gz: a dirty SYSTEM with its logs, SOFTWARE, NTUSER.DAT,
Amcache.hve) and every set of real hives in the local corpus (regf2_sets.json;
skipped, saying why, where the local corpus file does not have them) - and
each caller family (regf2_runner.py: offline_RegClaw with security_hive,
user_identity, registry_hive_cache and registry_hive_walk inside it;
offline_ShimCacheClaw; the offline AmCache chain; offline_SRUM_Claw's SID
resolution; offline_WinLog_Claw's image time zone; parse_status's SYSTEM
values; live_hive_access's hive check; Regclaw's device-property times from a
hive file; app_acquisition's image registry view), the family runs through
Crow-Eye's own code in a child with python-registry REFUSED, and every table
it writes must hold exactly the expected rows (regf2_hives/regf2_expected.json:
sha256 of the sorted canonical rows per table, and the rows themselves for the
machine; for a real hive the rows are in the local capture cache).

The expected rows are what TODAY's callers give over crow_regf's reading
(regf2_capture.py), and every row where that differs from what they give over
python-registry is explained by a named rule in regf2_expectations.json:
the default value's name ("(default)" becomes winreg's ""), inline text read
past its length, REG_MULTI_SZ's trailing empty strings, cp1252 names, rows
python-registry lost by raising on a name, a key time rounded instead of
floored, and a dirty hive's logs now replayed by callers that read it as
collected. A move must change nothing else.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf2_parity.py
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402
import regf2_capture as cap  # noqa: E402

EXPECTED = fx.load_json(cap.EXPECTED)
EXPECTATIONS = fx.load_json(cap.EXPECTATIONS)
SETS = fx.load_json(cap.SETS)["sets"]
_WORK = None
_CASES = {}


def setUpModule():
    global _WORK
    _WORK = tempfile.mkdtemp(prefix="regf2_parity_")


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def case_for(test, source):
    if source in _CASES:
        return _CASES[source]
    if source == cap.MACHINE_ID:
        case = cap.machine_case(os.path.join(_WORK, "machine"))
    else:
        case, why = cap.set_case(SETS[source], os.path.join(_WORK, source))
        if case is None:
            test.skipTest("%s: %s" % (source, why))
    _CASES[source] = case
    return case


def moved_run(test, source, family):
    case = case_for(test, source)
    want = EXPECTED["sources"][source][family]
    argfile = None
    if family == "devprop_time":
        if "args" in want:
            args = want["args"]
        else:
            cached = os.path.join(fx.capture_cache_dir(), "regf2-%s-%s-v%d.json" % (source, family, cap.CAPTURE_VERSION))
            if not os.path.isfile(cached):
                test.skipTest("%s: the device list is not in the local capture cache" % source)
            args = fx.load_json(cached)["args"]
        argfile = os.path.join(_WORK, "%s-args.json" % source)
        with open(argfile, "w", encoding="ascii") as handle:
            json.dump(args, handle)
    out = os.path.join(_WORK, "%s-%s.json" % (source, family))
    result = cap.run("moved", family, case, out, argfile)
    return result, want


def expected_rows(source, family, table):
    want = EXPECTED["sources"][source][family]["tables"].get(table, {})
    if "rows" in want:
        return want["rows"]
    cached = os.path.join(fx.capture_cache_dir(), "regf2-%s-%s-v%d.json" % (source, family, cap.CAPTURE_VERSION))
    if os.path.isfile(cached):
        return fx.load_json(cached)["expected"].get(table)
    return None


def check(test, source, family):
    fx.crow_regf()
    result, want = moved_run(test, source, family)
    test.assertEqual(result.get("registry_attempts"), [],
                     "%s/%s: the engine still asks for python-registry: %s"
                     % (source, family, result.get("registry_attempts", [])[:5]))
    test.assertNotIn("error", result, "%s/%s: %s" % (source, family, result.get("traceback")))
    got = result["tables"]
    problems = []
    for table in sorted(set(got) | set(want["tables"])):
        rows = got.get(table)
        if rows is None:
            problems.append("%s: not written" % table)
            continue
        if table not in want["tables"]:
            problems.append("%s: a table that was not written before (%d rows)" % (table, len(rows)))
            continue
        if cap.digest_rows(rows) == want["tables"][table]["sha256"]:
            continue
        exp = expected_rows(source, family, table)
        if exp is None:
            problems.append("%s: %d rows, expected %d (rows differ; no local cache to show them)"
                            % (table, len(rows), want["tables"][table]["count"]))
            continue
        lost = list((Counter(exp) - Counter(rows)).elements())
        new = list((Counter(rows) - Counter(exp)).elements())
        problems.append("%s: %d expected rows missing, %d rows not expected; e.g. missing %s / not expected %s"
                        % (table, len(lost), len(new), [r[:300] for r in lost[:2]], [r[:300] for r in new[:2]]))
    test.assertEqual(problems[:12], [], "%s/%s: the moved caller does not give the expected rows" % (source, family))


class Parity(unittest.TestCase):
    pass


def _add(source, family):
    name = "test_%s_%s" % (re.sub(r"[^A-Za-z0-9]+", "_", source), family)

    def test(self):
        check(self, source, family)
    test.__doc__ = "%s / %s" % (source, family)
    setattr(Parity, name, test)


for _source, _families in sorted(EXPECTED["sources"].items()):
    for _family in sorted(_families):
        _add(_source, _family)


class TheExpectations(unittest.TestCase):

    def test_every_difference_is_explained_and_documented(self):
        self.assertEqual(EXPECTATIONS["rules"], cap.RULES)
        for source, families in EXPECTATIONS["sources"].items():
            for family, tables in families.items():
                for table, rules in tables.items():
                    for rule in rules:
                        for part in rule.split("+"):
                            self.assertIn(part, cap.RULES, "%s/%s/%s: rule %r" % (source, family, table, rule))
        self.assertIn(cap.MACHINE_ID, EXPECTED["sources"])
        self.assertEqual(sorted(EXPECTED["sources"][cap.MACHINE_ID]), sorted(cap.FAMILIES))
        machine = EXPECTATIONS["sources"][cap.MACHINE_ID]
        seen = {rule for tables in machine.values() for rules in tables.values() for r in rules for rule in r.split("+")}
        for rule in ("default-name", "inline-text", "multisz-trailing-empty", "name-cp1252", "replayed",
                     "python-registry-raised", "time-rounding"):
            self.assertIn(rule, seen, "the committed machine no longer shows %r" % rule)

    def test_the_corpus_sets_are_neutral(self):
        shas = {e["sha256"] for e in fx.corpus()["hives"]}
        for set_id, entry in SETS.items():
            self.assertRegex(set_id, r"^set-[0-9a-f]{8}$")
            for role in entry.values():
                for sha in role:
                    self.assertIn(sha, shas)
        self.assertGreaterEqual(len(SETS), 4)


if __name__ == "__main__":
    unittest.main()
