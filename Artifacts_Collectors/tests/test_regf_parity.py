"""Round LIC registry part (0.2.47): crow_regf against python-registry, by content.

Never by counts (CLAUDE.md: Shellbags once showed 802 rows on both sides and not
one row matched). For every hive - the committed fixture hives and every real
hive of the corpus on this PC (regf_hives/regf_corpus.json: copies already on
disk, by path and sha256) - every key and every value crow_regf reaches is
compared, keyed on the key's path, with what regf_capture.py recorded walking
the same hive with python-registry:

    the key's path, name, last-write FILETIME (raw), class name, subkey names
    in order; per value in order: name, full type, length and sha1 of the raw
    data; nothing marked damaged; Value.data == the contract's decoding of raw

The capture holds python-registry's reading where python-registry is right and
the contract's where it is not; every place it is not is listed, rule by rule,
in regf_hives/regf_parity_expectations.json (python-registry's known losses:
"(default)" for "", cp1252 names, the masked type, inline data read as 4
bytes, REG_DWORD / REG_QWORD / big-endian read through the offset field,
REG_MULTI_SZ's trailing empty strings, decoders that raise, and a dirty hive's
logs never applied). A difference with no rule stopped the capture; nothing is
skipped silently. A hive whose logs replay is compared both ways: replay=True
against python-registry over the recovered copy, replay=False against the file.

The capture is read from its cache (regf_fixture.capture_cache_dir) when its
sha256 is the committed one, else taken again with python-registry (which must
then give the committed digest and the committed expectations). A corpus hive
that is not on this machine, or has changed, is skipped saying which and why.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_parity.py
(about 5 minutes with the whole corpus present).
"""
import hashlib
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402
import regf_capture as cap  # noqa: E402

CORPUS = fx.corpus()
EXPECTATIONS = fx.load_json(fx.EXPECTATIONS)
FIELDS = ("n", "t", "c", "k", "v")
_WORK = None
_FIXTURES = None


def setUpModule():
    global _WORK, _FIXTURES
    _WORK = tempfile.mkdtemp(prefix="regf_parity_")
    _FIXTURES = fx.materialise(os.path.join(_WORK, "fixtures"))


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def python_registry_available():
    try:
        cap._registry()
        return True
    except ImportError:
        return False


def capture_for(test, entry, path, replayed=False):
    """The capture records for this hive, checked against the committed digest."""
    want = entry["replayed"]["capture_sha256"] if replayed else entry["capture_sha256"]
    cached = cap.read_capture(entry["sha256"], replayed)
    if cached is not None and cached[1] == want:
        return cached[0]
    if not python_registry_available():
        test.skipTest("no cached capture for %s and python-registry is not installed to take one" % entry["id"])
    if replayed:
        from Artifacts_Collectors import registry_transaction_log as rtl
        work = tempfile.mkdtemp(prefix="regf_parity_replay_", dir=_WORK)
        copy = os.path.join(work, os.path.basename(path))
        shutil.copyfile(path, copy)
        for log in rtl.find_logs_for(path):
            shutil.copyfile(log, os.path.join(work, os.path.basename(log)))
        rec = rtl.recover_hive(copy, os.path.join(work, "recovered.hve"))
        test.assertTrue(rec.recovered, rec.reason)
        facts, rules = cap.capture_to_cache(os.path.join(work, "recovered.hve"), entry["sha256"], replayed=True)
        rules_key = entry["id"] + "+replay"
    else:
        facts, rules = cap.capture_to_cache(path, entry["sha256"])
        rules_key = entry["id"]
    test.assertEqual(facts["capture_sha256"], want,
                     "%s: python-registry no longer reads what the committed capture says" % entry["id"])
    committed = {r: v for r, v in EXPECTATIONS["hives"][rules_key].items() if r != "not-replayed"}
    test.assertEqual(cap.rules_summary(rules), committed,
                     "%s: python-registry's differences are not the committed expectations" % entry["id"])
    return cap.read_capture(entry["sha256"], replayed)[0]


def source_for(test, entry):
    if "member" in entry:
        member = entry["member"]
        folder = os.path.join(_WORK, "src-" + re.sub(r"[^A-Za-z0-9]+", "_", entry["id"]))
        os.makedirs(folder)
        dst = os.path.join(folder, os.path.basename(_FIXTURES[member]))
        shutil.copyfile(_FIXTURES[member], dst)
        for log in (member + ".LOG1", member + ".LOG2"):
            if log in _FIXTURES:
                shutil.copyfile(_FIXTURES[log], os.path.join(folder, os.path.basename(_FIXTURES[log])))
        return dst
    copy, why = fx.corpus_copy(entry, os.path.join(_WORK, "src-" + entry["id"]))
    if copy is None:
        test.skipTest("%s: %s" % (entry["id"], why))
    return copy


def compare(test, label, observed, expected):
    head, keys, end = observed
    test.assertIsNotNone(end, "%s: the walk did not finish" % label)
    got = {}
    for rec in keys:
        test.assertNotIn(rec["p"], got, "%s: %r reported twice" % (label, rec["p"]))
        got[rec["p"]] = rec
    want = {rec["p"]: rec for rec in expected}
    problems = []
    for p in sorted(set(want) - set(got))[:5]:
        problems.append("missing %r" % p)
    for p in sorted(set(got) - set(want))[:5]:
        problems.append("not in python-registry's reading: %r" % p)
    for p in want:
        if p not in got or len(problems) >= 15:
            continue
        g, w = got[p], want[p]
        diff = {f: (g.get(f), w.get(f)) for f in FIELDS if g.get(f) != w.get(f)}
        if g.get("d"):
            diff["damaged"] = True
        if g.get("x"):
            diff["data not per the contract"] = g["x"]
        if diff:
            problems.append("%r: %s" % (p, {k: (str(v)[:300]) for k, v in diff.items()}))
    test.assertEqual(problems, [], "%s: crow_regf does not read what the capture says (%d keys read, %d expected)"
                     % (label, len(got), len(want)))
    return head


def check(test, entry):
    fx.crow_regf()
    path = source_for(test, entry)
    before = fx.sha256_file(path)
    expected = capture_for(test, entry, path)
    out = os.path.join(_WORK, "obs-%s.jsonl.gz" % re.sub(r"[^A-Za-z0-9]+", "_", entry["id"]))
    if "replayed" in entry:
        code, text, status = fx.observe_in_child(path, out + ".noreplay", replay=False, timeout=900)
        test.assertEqual(code, 0, text[-2000:])
        test.assertTrue(status.get("ok"), status.get("traceback") or status)
        head = compare(test, entry["id"] + " replay=False", fx.read_observation(out + ".noreplay"), expected)
        test.assertFalse(head["replayed"])
        expected = capture_for(test, entry, path, replayed=True)
    code, text, status = fx.observe_in_child(path, out, replay=True, timeout=900)
    test.assertNotEqual(code, "timeout", "%s: the read took over 900 s" % entry["id"])
    test.assertEqual(code, 0, text[-2000:])
    test.assertTrue(status.get("ok"), status.get("traceback") or status)
    test.assertEqual(fx.reader_attempts(status.get("registry_attempts", [])), [])
    head = compare(test, entry["id"], fx.read_observation(out), expected)
    test.assertEqual(head["dirty"], entry["dirty"], entry["id"])
    test.assertEqual(head["replayed"], "replayed" in entry, entry["id"])
    if "root_name" in entry:
        test.assertEqual(head["root_name"], entry["root_name"], entry["id"])
    else:
        test.assertEqual(hashlib.sha256(head["root_name"].encode("utf-8")).hexdigest(),
                         entry["root_name_sha256"], "%s: root name" % entry["id"])
    test.assertEqual(fx.sha256_file(path), before, "%s: the hive was written to" % entry["id"])


class Parity(unittest.TestCase):
    pass


def _add(entry):
    name = "test_" + re.sub(r"[^A-Za-z0-9]+", "_", entry["id"]).strip("_")

    def test(self):
        check(self, entry)
    test.__doc__ = "%s (%s)" % (entry["id"], entry.get("member") or "corpus hive, sha256 " + entry["sha256"])
    setattr(Parity, name, test)


for _entry in CORPUS["fixtures"] + CORPUS["hives"]:
    _add(_entry)


class TheExpectations(unittest.TestCase):

    def test_every_hive_has_its_explanations(self):
        ids = [e["id"] for e in CORPUS["fixtures"] + CORPUS["hives"]]
        ids += [e["id"] + "+replay" for e in CORPUS["fixtures"] + CORPUS["hives"] if "replayed" in e]
        self.assertEqual(sorted(EXPECTATIONS["hives"]), sorted(ids))
        self.assertEqual(EXPECTATIONS["rules"], cap.RULES)
        for hive_id, rules in EXPECTATIONS["hives"].items():
            for rule, summary in rules.items():
                self.assertIn(rule, cap.RULES, "%s uses an undocumented rule %r" % (hive_id, rule))
                self.assertEqual(summary["count"] > 0, True)
        self.assertGreaterEqual(len(CORPUS["hives"]), 20)
        kinds = {e["kind"] for e in CORPUS["hives"]}
        self.assertTrue({"SOFTWARE", "SYSTEM", "NTUSER", "USRCLASS", "SAM", "SECURITY", "AMCACHE"} <= kinds)

    def test_the_fixture_capture_runs_today(self):
        """regf_capture over the committed fixture hives gives the committed digests and rules."""
        if not python_registry_available():
            self.skipTest("python-registry is not installed")
        for entry in CORPUS["fixtures"]:
            facts, rules = cap.capture(_FIXTURES[entry["member"]])
            self.assertEqual(facts["capture_sha256"], entry["capture_sha256"], entry["id"])
            committed = {r: v for r, v in EXPECTATIONS["hives"][entry["id"]].items() if r != "not-replayed"}
            self.assertEqual(cap.rules_summary(rules), committed, entry["id"])


if __name__ == "__main__":
    unittest.main()
