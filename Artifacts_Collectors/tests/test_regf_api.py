"""Round LIC registry part (0.2.47): crow_regf's API, held to Windows.

Every expected value here is what WINDOWS read from the hive (windows-hives.json:
RegLoadAppKey + winreg, RegQueryInfoKeyW, RegEnumValueW), never what a library
read: keys, their stored-case names and paths, last-write FILETIMEs, class
names, subkey order, value names, full 32-bit types and raw bytes, and the
case-insensitive lookups winreg answers (including the upcase table beyond
ASCII: CAF\u00c9 finds Caf\u00e9, Cyrillic folds).

    open_hive(path, replay=True) -> Hive
    Hive.key(path)       case-insensitive; "" (and "\\") is the root; a trailing
                         backslash is tolerated; a miss raises KeyNotFound (a KeyError)
    Hive.root, Hive.walk() (every reachable key once, pre-order, subkeys in list order)
    Key.name, Key.path (from the root, stored case; the root's path is ""),
    Key.timestamp (aware UTC, utils/time_utils.filetime_to_datetime; None for 0),
    Key.timestamp_raw, Key.class_name (None when there is none),
    Key.subkeys(), Key.values(), Key.value(name)
    Value.name ("" for the default value), Value.type (full 32 bits), Value.raw,
    Value.data (regf_fixture.contract_data)
    Key.value(""): the default value; "(default)" is an alias for it, unless a
    value is literally named "(default)", which then wins (as winreg finds it)

The adapter (crow_regf.Registry) keeps python-registry's method shapes and
differs where it must: the default value is named "", open() is case-
insensitive, value_type() is the full type, timestamp() is naive UTC floored.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf_api.py
"""
import ast
import datetime
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import regf_fixture as fx  # noqa: E402

TRUTH = fx.load_truth()
WINDOWS_HIVES = ["types16.hve", "types.hve", "big16.hve", "big.hve", "lists.hve", "v13.hve",
                 "dirty-after.hve"]
_WORK = None
_FILES = None


def setUpModule():
    global _WORK, _FILES
    _WORK = tempfile.mkdtemp(prefix="regf_api_")
    _FILES = fx.materialise(_WORK)


def tearDownModule():
    shutil.rmtree(_WORK, ignore_errors=True)


def hive_file(name):
    return _FILES[name]


def preorder(keys):
    """The truth's keys in pre-order, subkeys in Windows' enumeration order."""
    by_path = {k["path"]: k for k in keys}
    out, stack = [], [""]
    while stack:
        p = stack.pop()
        out.append(p)
        for s in reversed(by_path[p]["subkeys"]):
            stack.append(s if not p else p + "\\" + s)
    return out


class TheModule(unittest.TestCase):

    def test_the_package_is_standard_library_only(self):
        """crow_regf/ imports the standard library, itself, registry_transaction_log and
        utils.time_utils - nothing else (no python-registry, no dissect, no yarp)."""
        fx.crow_regf()
        root = os.path.join(fx.CROW_EYE, "Artifacts_Collectors", "crow_regf")
        allowed_local = ("Artifacts_Collectors.crow_regf", "Artifacts_Collectors.registry_transaction_log",
                         "Artifacts_Collectors", "utils.time_utils", "utils", ".")
        stdlib = set(sys.stdlib_module_names)
        bad = []
        files = 0
        for dirpath, _dirs, names in os.walk(root):
            for name in names:
                if not name.endswith(".py"):
                    continue
                files += 1
                path = os.path.join(dirpath, name)
                with open(path, "r", encoding="utf-8") as handle:
                    tree = ast.parse(handle.read(), path)
                for node in ast.walk(tree):
                    mods = []
                    if isinstance(node, ast.Import):
                        mods = [a.name for a in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        if node.level:
                            continue
                        mods = [node.module or ""]
                    for mod in mods:
                        top = mod.split(".")[0]
                        if top in stdlib or mod.startswith(allowed_local):
                            continue
                        bad.append("%s: %s" % (os.path.relpath(path, root), mod))
        self.assertTrue(files, "no .py files under crow_regf/")
        self.assertEqual(bad, [], "crow_regf imports outside the standard library")

    def test_it_runs_with_python_registry_refused(self):
        """A full read in a child where `import Registry` raises: the reader never asks for it."""
        out = os.path.join(_WORK, "refused.jsonl.gz")
        code, text, _s = fx.run_child(["observe", hive_file("types16.hve"), out], timeout=120)
        self.assertEqual(code, 0, text)
        self.assertIn('"ok": true', text, text)
        status = fx.load_json(out + ".status.json")
        self.assertEqual(fx.reader_attempts(status["registry_attempts"]), [], "crow_regf asked for python-registry")


class KeysAsWindowsReadsThem(unittest.TestCase):
    """Every key and value of every committed hive, field by field, against Windows."""

    def check_hive(self, name):
        rg = fx.crow_regf()
        truth = TRUTH["hives"][name]
        problems = []
        with rg.open_hive(hive_file(name), replay=False) as hive:
            self.assertEqual(hive.root.name, truth["root_name"])
            self.assertEqual(hive.root.path, "")
            for want in truth["keys"]:
                p = want["path"]
                key = hive.key(p)
                got = {"path": key.path, "name": key.name if p else None,
                       "timestamp_raw": key.timestamp_raw, "class_name": key.class_name,
                       "subkeys": [s.name for s in key.subkeys()],
                       "values": [[v.name, v.type & 0xFFFFFFFF, len(bytes(v.raw)), fx.sha1(bytes(v.raw)),
                                   fx.encode_data(v.data), bool(v.damaged)] for v in key.values()],
                       "damaged": bool(key.damaged)}
                exp = {"path": p, "name": want["name"], "timestamp_raw": want["timestamp_raw"],
                       "class_name": want["class_name"], "subkeys": want["subkeys"],
                       "values": [[v["name"], v["type"], v["len"], v["sha1"], v["contract"], False]
                                  for v in want["values"]],
                       "damaged": False}
                if got != exp:
                    diff = {f: (got[f], exp[f]) for f in exp if got[f] != exp[f]}
                    problems.append("%r: %r" % (p, diff))
                    if len(problems) >= 10:
                        break
        self.assertEqual(problems, [], "%s: keys that are not what Windows reads" % name)

    def test_types16(self):
        self.check_hive("types16.hve")

    def test_types_v13(self):
        self.check_hive("types.hve")

    def test_big16(self):
        self.check_hive("big16.hve")

    def test_big_v13(self):
        self.check_hive("big.hve")

    def test_lists(self):
        self.check_hive("lists.hve")

    def test_v13_builder(self):
        self.check_hive("v13.hve")

    def test_dirty_after(self):
        self.check_hive("dirty-after.hve")

    def test_walk_reaches_every_key_once_in_order(self):
        rg = fx.crow_regf()
        for name in WINDOWS_HIVES:
            with rg.open_hive(hive_file(name), replay=False) as hive:
                walked = [k.path for k in hive.walk()]
            self.assertEqual(walked, preorder(TRUTH["hives"][name]["keys"]),
                             "%s: walk() is not every key once, pre-order, in list order" % name)


class Lookups(unittest.TestCase):

    def test_keys_case_insensitively_as_winreg(self):
        rg = fx.crow_regf()
        for name in ("types16.hve", "types.hve"):
            look = TRUTH["lookups"][name]
            with rg.open_hive(hive_file(name), replay=False) as hive:
                for query, stored in look["keys"]:
                    self.assertEqual(hive.key(query).path, stored, "%s: key(%r)" % (name, query))
                for query in look["key_misses"]:
                    with self.assertRaises(rg.KeyNotFound, msg="%s: key(%r)" % (name, query)):
                        hive.key(query)
                    self.assertTrue(issubclass(rg.KeyNotFound, KeyError))

    def test_the_root(self):
        rg = fx.crow_regf()
        with rg.open_hive(hive_file("types16.hve"), replay=False) as hive:
            for query in ("", "\\"):
                key = hive.key(query)
                self.assertEqual((key.path, key.name), ("", TRUTH["hives"]["types16.hve"]["root_name"]))
            self.assertEqual(hive.root.path, "")
            self.assertEqual([v.name for v in hive.root.values()], ["rootval"])

    def test_values_case_insensitively_and_the_default(self):
        rg = fx.crow_regf()
        for name in ("types16.hve", "types.hve"):
            look = TRUTH["lookups"][name]
            with rg.open_hive(hive_file(name), replay=False) as hive:
                for key, query, stored in look["values"]:
                    self.assertEqual(hive.key(key).value(query).name, stored,
                                     "%s: %s value(%r)" % (name, key, query))
                for key, query in look["value_misses"]:
                    with self.assertRaises(rg.ValueNotFound, msg="%s: %s value(%r)" % (name, key, query)):
                        hive.key(key).value(query)
                self.assertTrue(issubclass(rg.ValueNotFound, KeyError))
                types = hive.key("Types")
                self.assertIn("", [v.name for v in types.values()])
                self.assertNotIn("(default)", [v.name for v in types.values()])
                self.assertEqual(types.value("").data, "default text")
                self.assertEqual(types.value("(default)").name, "", "(default) is an alias of the default value")
                self.assertEqual(types.value("(Default)").data, "default text")
                aliased = hive.key("Aliased")
                self.assertEqual(aliased.value("(default)").name, "(default)",
                                 "a value literally named (default) wins over the alias")
                self.assertEqual(aliased.value("").data, "the default")
                with self.assertRaises(rg.ValueNotFound):
                    hive.key("NoDefault").value("(default)")


class Timestamps(unittest.TestCase):

    def test_aware_utc_floored_as_time_utils(self):
        from utils.time_utils import filetime_to_datetime
        rg = fx.crow_regf()
        checked = sub_us = 0
        for name in ("types16.hve", "lists.hve"):
            with rg.open_hive(hive_file(name), replay=False) as hive:
                for want in TRUTH["hives"][name]["keys"]:
                    key = hive.key(want["path"])
                    raw = want["timestamp_raw"]
                    if raw == 0:
                        self.assertIsNone(key.timestamp, "a zero FILETIME is no time (%s)" % want["path"])
                        continue
                    self.assertEqual(key.timestamp, filetime_to_datetime(raw), want["path"])
                    self.assertEqual(key.timestamp.utcoffset(), datetime.timedelta(0))
                    checked += 1
                    sub_us += raw % 10 >= 5
        self.assertGreater(checked, 50)
        self.assertGreater(sub_us, 0, "no key with a 100 ns digit >= 5: the floor is not exercised")

    def test_a_zero_time_is_none(self):
        rg = fx.crow_regf()
        with rg.open_hive(hive_file("lists.hve"), replay=False) as hive:
            key = hive.key("ZeroTime")
            self.assertEqual(key.timestamp_raw, 0)
            self.assertIsNone(key.timestamp)


class TheAdapter(unittest.TestCase):
    """crow_regf.Registry: python-registry's method shapes over crow_regf."""

    def test_shapes_and_the_deliberate_differences(self):
        rg, Registry = fx.adapter()
        root_name = TRUTH["hives"]["types16.hve"]["root_name"]
        reg = Registry.Registry(hive_file("types16.hve"))
        self.assertEqual(reg.root().name(), root_name)
        self.assertEqual(reg.root().path(), root_name)
        types = reg.open("tYpEs")
        self.assertEqual(types.path(), root_name + "\\Types")
        self.assertEqual(types.name(), "Types")
        with rg.open_hive(hive_file("types16.hve"), replay=False) as hive:
            core = hive.key("Types")
            self.assertEqual(types.timestamp(), core.timestamp.replace(tzinfo=None))
            self.assertIsNone(types.timestamp().tzinfo)
            self.assertEqual([v.name() for v in types.values()], [v.name for v in core.values()])
            for v, c in zip(types.values(), core.values()):
                self.assertEqual(v.value_type(), c.type & 0xFFFFFFFF, c.name)
                self.assertEqual(bytes(v.raw_data()), bytes(c.raw), c.name)
                self.assertEqual(fx.encode_data(v.value()), fx.encode_data(c.data), c.name)
        self.assertEqual(types.value("(default)").name(), "")
        self.assertEqual(types.value("").value(), "default text")
        self.assertEqual(types.value("MIXED_case").name(), "MiXeD_CaSe")
        self.assertEqual(types.value("devprop_type").value_type(), 0xFFFF0012)
        self.assertEqual(types.values_number(), len(types.values()))
        names = reg.open("Names")
        self.assertEqual(names.subkeys_number(), len(names.subkeys()))
        self.assertEqual(names.subkey("mixedcase").name(), "MixedCase")
        self.assertEqual(reg.open("names\\MIXEDCASE\\deeper\\").path(), root_name + "\\Names\\MixedCase\\Deeper")
        self.assertEqual(reg.open("").name(), root_name)
        with self.assertRaises(Registry.RegistryKeyNotFoundException):
            reg.open("Types\\Nope")
        with self.assertRaises(Registry.RegistryKeyNotFoundException):
            names.subkey("nope")
        with self.assertRaises(Registry.RegistryValueNotFoundException):
            reg.open("NoDefault").value("(default)")
        self.assertTrue(issubclass(Registry.RegistryKeyNotFoundException, rg.KeyNotFound))
        self.assertTrue(issubclass(Registry.RegistryValueNotFoundException, rg.ValueNotFound))
        for const, value in (("RegNone", 0), ("RegSZ", 1), ("RegExpandSZ", 2), ("RegBin", 3),
                             ("RegDWord", 4), ("RegBigEndian", 5), ("RegLink", 6), ("RegMultiSZ", 7),
                             ("RegResourceList", 8), ("RegFullResourceDescriptor", 9),
                             ("RegResourceRequirementsList", 10), ("RegQWord", 11)):
            self.assertEqual(getattr(Registry, const), value, const)
        self.assertTrue(isinstance(types, Registry.RegistryKey))

    def test_a_file_that_is_not_a_hive(self):
        rg, Registry = fx.adapter()
        bogus = os.path.join(_WORK, "not-a-hive.bin")
        with open(bogus, "wb") as handle:
            handle.write(b"MZ" + b"\x00" * 9000)
        with self.assertRaises(Registry.RegistryParse.ParseException) as ctx:
            Registry.Registry(bogus)
        self.assertIsInstance(ctx.exception, rg.HiveError)
        with self.assertRaises(rg.HiveError):
            rg.open_hive(bogus)

    def test_every_key_through_the_adapter(self):
        """The adapter over big16 (ri over lh, db values): the same keys and values as the core."""
        rg, Registry = fx.adapter()
        reg = Registry.Registry(hive_file("big16.hve"))
        truth = fx.truth_keys(TRUTH, "big16.hve")
        for path in ("Many", "Many5000", "Big"):
            key = reg.open(path)
            self.assertEqual([s.name() for s in key.subkeys()], truth[path]["subkeys"], path)
            self.assertEqual([(v.name(), v.value_type(), fx.sha1(bytes(v.raw_data()))) for v in key.values()],
                             [(v["name"], v["type"], v["sha1"]) for v in truth[path]["values"]], path)


if __name__ == "__main__":
    unittest.main()
