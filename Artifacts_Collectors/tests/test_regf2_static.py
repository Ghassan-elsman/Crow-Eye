"""Round LIC registry part 2: python-registry leaves the engine.

Static checks, no hive read:

* no module of the engine (everything under Crow-Eye/, tests included) imports
  python-registry - `import Registry`, `from Registry import ...`,
  `importlib.import_module("Registry...")`, `__import__("Registry...")` -
  read with ast. Left out: virtual environments, site-packages, node_modules,
  scratch/, engine-src* snapshots, backups, caches, and the two oracle files
  that import it on purpose to say what it reads (regf_capture.py,
  regf2_capture.py) with the runner they drive (regf2_runner.py, golden mode);
* the engine's install lists name no python-registry: every requirements*.txt
  under Crow-Eye/, crow_claw/setup.py, utils/forensic_deps_installer.py, and the
  library list a custody record reports versions of (utils/custody.py);
* the EXE build lists (crow_eye.spec, build_exe.py) do not hidden-import
  'Registry' and do hidden-import 'Artifacts_Collectors.crow_regf' and every
  module of it;
* the live path keeps winreg where it uses it today (Regclaw.py,
  app_acquisition/registry.py): only the reading of hive FILES moves.

Run from Crow-Eye/: python -m pytest Artifacts_Collectors/tests/test_regf2_static.py
"""
import ast
import glob
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(HERE))
ROOT = os.path.dirname(CROW_EYE)

SKIP_DIRS = {"crow_eye_venv", "venv", ".venv", "env", "site-packages", "node_modules", "scratch",
             "__pycache__", ".git", "build", "dist"}
ORACLES = {os.path.join(HERE, n) for n in ("regf_capture.py", "regf2_capture.py", "regf2_runner.py")}


def _skip_dir(name):
    low = name.lower()
    return low in SKIP_DIRS or low.startswith("engine-src") or "backup" in low


def engine_files():
    for dirpath, dirs, names in os.walk(CROW_EYE):
        dirs[:] = [d for d in dirs if not _skip_dir(d)]
        for name in names:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                if path not in ORACLES:
                    yield path


def _is_registry(module):
    return module == "Registry" or (module or "").startswith("Registry.")


def registry_imports(path):
    with open(path, "rb") as handle:
        source = handle.read()
    try:
        tree = ast.parse(source, path)
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name) for a in node.names if _is_registry(a.name)]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and _is_registry(node.module):
                out.append((node.lineno, node.module))
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name in ("import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str) and _is_registry(node.args[0].value):
                out.append((node.lineno, node.args[0].value))
    return out


def hiddenimports(path):
    """Every string put into `hiddenimports` in a spec / build script (list, +=, append, extend).

    build_exe.py writes the spec it builds with from a string (`spec_content = r'''...'''`):
    that text is parsed as Python too, and its hiddenimports counted.
    """
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    return _hiddenimports_in(source, path)


def _filled(template):
    """spec_content is a template since round D152-SLIM (crow_eye_dir = @CROW_EYE_DIR@, filled
    by build_exe with repr(...)): fill it the way build_exe does before it is parsed - the
    folder with repr('Crow-Eye'), any other @NAME@ placeholder with a repr'd string."""
    text = template.replace("@CROW_EYE_DIR@", repr("Crow-Eye"))
    return re.sub(r"@([A-Z][A-Z0-9_]*)@", lambda m: repr(m.group(1).lower()), text)


def _hiddenimports_in(source, path):
    tree = ast.parse(source, path)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "spec_content" for t in node.targets) \
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            found += _hiddenimports_in(_filled(node.value.value), path + ":spec_content")

    def strings(node):
        return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "hiddenimports" for t in node.targets):
            found += strings(node.value)
        elif isinstance(node, ast.AugAssign) and getattr(node.target, "id", None) == "hiddenimports":
            found += strings(node.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and getattr(node.func.value, "id", None) == "hiddenimports" and node.func.attr in ("append", "extend"):
            for arg in node.args:
                found += strings(arg)
        elif isinstance(node, ast.keyword) and node.arg == "hiddenimports" and not isinstance(node.value, ast.Name):
            found += strings(node.value)
    return found


class NoPythonRegistry(unittest.TestCase):

    def test_the_scan_sees_what_it_must(self):
        files = list(engine_files())
        names = {os.path.relpath(p, CROW_EYE).replace(os.sep, "/") for p in files}
        musts = ["Artifacts_Collectors/offline_parsers/offline_RegClaw.py", "Artifacts_Collectors/Regclaw.py",
                 "utils/parse_status.py", "Artifacts_Collectors/crow_regf/hive.py"]
        # the engine's own tests are scanned too, where the tree holds this one (a public
        # clone keeps the folder for its shared fixtures, but not this test)
        if os.path.isfile(os.path.join(CROW_EYE, "correlation_engine", "tests", "test_parse_status_classify.py")):
            musts.append("correlation_engine/tests/test_parse_status_classify.py")
        for must in musts:
            self.assertIn(must, names)
        self.assertFalse(any("/crow_eye_venv/" in "/" + n for n in names))
        probe = os.path.join(HERE, "regf_capture.py")
        self.assertTrue(registry_imports(probe), "the scan does not see the oracle's own import")

    def test_no_engine_module_imports_python_registry(self):
        found = []
        for path in engine_files():
            for line, module in registry_imports(path):
                found.append("%s:%d %s" % (os.path.relpath(path, CROW_EYE).replace(os.sep, "/"), line, module))
        self.assertEqual(found, [], "python-registry is still imported")


class InstallAndBuildLists(unittest.TestCase):

    PATTERN = re.compile(r"python[-_.]?registry", re.I)

    def test_the_install_lists_do_not_name_python_registry(self):
        lists = sorted(set(glob.glob(os.path.join(CROW_EYE, "**", "requirements*.txt"), recursive=True)))
        lists = [p for p in lists if not any(_skip_dir(part) for part in os.path.relpath(p, CROW_EYE).split(os.sep))]
        lists += [os.path.join(CROW_EYE, "Artifacts_Collectors", "crow_claw", "setup.py"),
                  os.path.join(CROW_EYE, "utils", "forensic_deps_installer.py"),
                  os.path.join(CROW_EYE, "utils", "custody.py")]
        self.assertIn(os.path.join(CROW_EYE, "requirements.txt"), lists)
        found = []
        for path in lists:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, 1):
                    if self.PATTERN.search(line):
                        found.append("%s:%d" % (os.path.relpath(path, ROOT).replace(os.sep, "/"), number))
        self.assertEqual(found, [], "python-registry is still named")

    def test_the_exe_build_lists(self):
        package = os.path.join(CROW_EYE, "Artifacts_Collectors", "crow_regf")
        modules = ["Artifacts_Collectors.crow_regf"] + sorted(
            "Artifacts_Collectors.crow_regf." + os.path.splitext(n)[0]
            for n in os.listdir(package) if n.endswith(".py") and n != "__init__.py")
        self.assertGreater(len(modules), 1)
        if not any(os.path.isfile(os.path.join(ROOT, n)) for n in ("crow_eye.spec", "build_exe.py")):
            self.skipTest("neither crow_eye.spec nor build_exe.py is beside Crow-Eye: "
                          "a public clone has no EXE build")
        for name in ("crow_eye.spec", "build_exe.py"):
            got = hiddenimports(os.path.join(ROOT, name))
            self.assertIn("PyQt5", got, "%s: the hiddenimports scan found nothing" % name)
            self.assertNotIn("Registry", got, "%s still hidden-imports python-registry" % name)
            missing = [m for m in modules if m not in got]
            self.assertEqual(missing, [], "%s does not hidden-import crow_regf" % name)


class TheLivePathKeepsWinreg(unittest.TestCase):

    def test_winreg_where_it_is_used_today(self):
        for rel in ("Artifacts_Collectors/Regclaw.py", "Artifacts_Collectors/app_acquisition/registry.py"):
            path = os.path.join(CROW_EYE, *rel.split("/"))
            with open(path, "rb") as handle:
                tree = ast.parse(handle.read(), path)
            uses = [n for n in ast.walk(tree)
                    if isinstance(n, ast.Import) and any(a.name == "winreg" for a in n.names)
                    or isinstance(n, ast.ImportFrom) and n.module == "winreg"]
            self.assertTrue(uses, "%s no longer reads the live registry through winreg" % rel)


if __name__ == "__main__":
    unittest.main()
