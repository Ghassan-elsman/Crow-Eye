"""D152-POLISH, the app's part: what the frozen-EXE test of 0.15.2 found.

4. With no amcache.db, opening the Amcache tab logged ERROR "Data loading
   failed for amcache" with a full FileNotFoundError traceback, and printed
   "[Amcache Error]". A missing optional database is one INFO/DEBUG line.
   A real database fault still logs ERROR with its traceback.
6. The new-case name prompt. The EXE test typed after the default "New_Case"
   and got "New_CaseNewCaseFlow0152". This is a guard: Qt's getText selects
   its default text, so typing replaces it. That held at 9e6f39a; the append
   came from clicking into the field first. The guard keeps it that way (the
   default stays selected, or becomes a placeholder).
7. Writes next to the EXE. The installer is per-machine under Program Files
   (installer/Crow-Eye.wxs), and the app runs elevated. Even so, the frozen
   app wrote config/, configs/ and cases/ next to CrowEye.exe:
   - utils.path_utils.get_data_path uses the EXE folder whenever
     os.access(W_OK) says yes. On Windows that only reads the read-only
     attribute, so it says yes for Program Files, and an elevated process can
     write there anyway. Crow Eye.py's get_app_config_dir (config/,
     last_case.json, case_<name>.json) and DATA_PATH go through it.
   - correlation_engine's IntegratedConfigurationManager writes
     integrated_config.json and cases/ into the bundle's configs
     (_internal/configs), and its case_files/case_specific services make a
     relative "cases" in the working folder (the EXE folder from a shortcut).
   - SemanticMappingManager keeps its user rules in <exe dir>/configs.
   The intended place is per-user, as config/case_history_manager already
   does for global_config.json: %APPDATA%\\CrowEye (LOCALAPPDATA also
   passes). Nothing is created under the install folder.
8. Dead modules. data/database_initializer.py and ui/data_settings_dialog.py
   import config.data_config, which does not exist, yet both are pinned as
   hiddenimports. correlation_engine/engine/ui/__init__.py imports
   .engine_window, which does not exist. eye.__version__ is "0.12.6". No
   shipped module imports a missing internal module, every internal
   hiddenimport imports cleanly, and eye.__version__ follows the app version
   or is removed.

Synthetic data only. The frozen app is simulated: sys.frozen, sys.executable,
sys._MEIPASS, APPDATA, LOCALAPPDATA and the working folder all point into a
temporary folder for the test's span.
"""
import ast
import gc
import importlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

REPO = os.path.dirname(ROOT)
MAIN = os.path.join(ROOT, "Crow Eye.py")
PATHEX = [ROOT, os.path.join(ROOT, "config"),
          os.path.join(ROOT, "Artifacts_Collectors"),
          os.path.join(ROOT, "Artifacts_Collectors", "MFT and USN journal")]


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _main_function(name):
    """A method of Crow Eye.py as a plain function (the module is not
    imported: it builds the whole window)."""
    tree = ast.parse(_read(MAIN))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError("control: %s not found in Crow Eye.py" % name)


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _capture(test):
    handler = _Records()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    test.addCleanup(root.removeHandler, handler)
    test.addCleanup(root.setLevel, level)
    return handler


_APP = []


def _qt_app():
    """One QApplication, kept alive for the module (a dropped one is
    collected at once, and the next widget crashes the process)."""
    from PyQt5 import QtWidgets
    if not _APP:
        _APP.append(QtWidgets.QApplication.instance()
                    or QtWidgets.QApplication([]))
    return _APP[0]


# ----------------------------------------------------------------------------
# 4. A missing optional database is one quiet line
# ----------------------------------------------------------------------------

class AMissingAmcacheIsOneQuietLine(unittest.TestCase):
    """The real Crow Eye.py loader, run in the real DataLoadingWorker, on a
    case whose configuration names an amcache.db that is not there."""

    def setUp(self):
        _qt_app()
        self.tmp = tempfile.mkdtemp(prefix="d152pol_")
        self.addCleanup(_remove, self.tmp)
        self.case = os.path.join(self.tmp, "SyntheticCase")
        self.config = os.path.join(self.tmp, "config")
        os.makedirs(self.case)
        os.makedirs(self.config)
        self.missing = os.path.join(self.case, "Target_Artifacts", "amcache.db")
        with open(os.path.join(self.config, "case_SyntheticCase.json"), "w") as fh:
            json.dump({"databases": {"amcache": self.missing}}, fh)

        node = _main_function("_load_amcache_data_worker")
        module = ast.Module(body=[node], type_ignores=[])
        space = {"os": os, "json": json, "sqlite3": sqlite3, "logging": logging,
                 "logger": logging.getLogger("CrowEye")}
        exec(compile(module, MAIN, "exec"), space)
        loader = space["_load_amcache_data_worker"]
        config = self.config

        class Window:
            case_paths = {"case_root": self.case}

            def get_app_config_dir(self_):
                return config, self.tmp

        self.loader = lambda **kw: loader(Window(), **kw)

    def run_worker(self, loader):
        from ui.gui_workers import DataLoadingWorker
        records = _capture(self)
        out = io.StringIO()
        with redirect_stdout(out):
            DataLoadingWorker(data_type="amcache", loading_function=loader).run()
        return records.records, out.getvalue()

    def test_a_missing_amcache_db_is_one_info_line(self):
        records, printed = self.run_worker(self.loader)
        about = [r for r in records
                 if self.missing in r.getMessage()
                 or "not found" in r.getMessage().lower()]
        loud = [(logging.getLevelName(r.levelno), r.getMessage()[:100])
                for r in about if r.levelno >= logging.WARNING]
        traced = [r.getMessage()[:100] for r in records if r.exc_info]
        errors_printed = [l for l in printed.splitlines() if "error" in l.lower()]
        self.assertEqual([], loud, "a missing amcache.db is logged at "
                         "WARNING or above: %s" % loud)
        self.assertEqual([], traced, "a missing amcache.db logs a traceback: "
                         "%s" % traced)
        self.assertEqual([], errors_printed, "a missing amcache.db is printed "
                         "as an error: %s" % errors_printed)
        self.assertLessEqual(len(about), 1, "a missing amcache.db is reported "
                             "%d times" % len(about))

    def test_control_a_real_database_fault_is_still_an_error(self):
        def broken(**_kw):
            raise sqlite3.DatabaseError("file is not a database")
        records, _printed = self.run_worker(broken)
        self.assertTrue([r for r in records
                         if r.levelno >= logging.ERROR and r.exc_info],
                        "a corrupt database must stay an ERROR with its "
                        "traceback")


# ----------------------------------------------------------------------------
# 6. Typing a case name replaces the default
# ----------------------------------------------------------------------------

class TypingACaseNameReplacesTheDefault(unittest.TestCase):
    """Guard. The prompt's arguments are read from Crow Eye.py and shown the
    way QInputDialog.getText shows them, and then a name is typed."""

    def prompt_call(self):
        tree = ast.parse(_read(MAIN))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "getText"
                    and any(isinstance(a, ast.Constant)
                            and "name for new case" in str(a.value)
                            for a in node.args)):
                return node
        return None

    def test_a_typed_name_replaces_the_default(self):
        call = self.prompt_call()
        if call is None:
            self.fail("control: the new-case name prompt is no longer "
                      "QInputDialog.getText - the test author re-takes this")
        owner = getattr(call.func.value, "id", None)
        if owner not in (None, "QInputDialog", "QtWidgets"):
            # Re-taken 2026-12-12 (D152-POLISH2): Crow Eye.py's own
            # QInputDialog subclass (_PlaceholderInputDialog) is run the way
            # the prompt calls it.
            return self.check_own_dialog(owner, call)
        default = ""
        if len(call.args) >= 5 and isinstance(call.args[4], ast.Constant):
            default = call.args[4].value or ""
        for kw in call.keywords:
            if kw.arg == "text" and isinstance(kw.value, ast.Constant):
                default = kw.value.value or ""
        if not default:
            return  # no default text, nothing to append to
        from PyQt5 import QtWidgets
        from PyQt5.QtTest import QTest
        _qt_app()
        dialog = QtWidgets.QInputDialog()
        dialog.setInputMode(QtWidgets.QInputDialog.TextInput)
        dialog.setTextEchoMode(QtWidgets.QLineEdit.Normal)
        dialog.setTextValue(default)
        dialog.show()
        dialog.activateWindow()
        QtWidgets.QApplication.processEvents()
        try:
            edit = dialog.findChild(QtWidgets.QLineEdit)
            QTest.keyClicks(edit, "NewCaseFlow0152")
            self.assertEqual("NewCaseFlow0152", edit.text(),
                             "typing a case name appends to the default %r"
                             % default)
        finally:
            dialog.close()

    def check_own_dialog(self, owner, call):
        """The subclass, run with the prompt's arguments. Its exec_ is
        replaced by: show, click into the field, type a name, accept. The
        name read back is exactly what was typed."""
        from PyQt5 import QtCore, QtWidgets
        from PyQt5.QtTest import QTest
        _qt_app()
        tree = ast.parse(_read(MAIN))
        node = next((n for n in tree.body if isinstance(n, ast.ClassDef)
                     and n.name == owner), None)
        if node is None:
            self.fail("control: %s is not a top-level class of Crow Eye.py "
                      "- the test author re-takes this" % owner)
        space = {"QInputDialog": QtWidgets.QInputDialog,
                 "QLineEdit": QtWidgets.QLineEdit, "QtWidgets": QtWidgets,
                 "QtCore": QtCore}
        exec(compile(ast.Module(body=[node], type_ignores=[]), MAIN, "exec"), space)
        cls = space[owner]
        seen = {}

        def run(dialog):
            dialog.show()
            dialog.activateWindow()
            QtWidgets.QApplication.processEvents()
            edit = dialog.findChild(QtWidgets.QLineEdit)
            seen["placeholder"] = edit.placeholderText()
            QTest.mouseClick(edit, QtCore.Qt.LeftButton,
                             pos=QtCore.QPoint(edit.width() - 4, edit.height() // 2))
            QTest.keyClicks(edit, "NewCaseFlow0152")
            dialog.close()
            return QtWidgets.QDialog.Accepted

        args = [None] + [a.value for a in call.args[1:]
                         if isinstance(a, ast.Constant)]
        kwargs = {k.arg: k.value.value for k in call.keywords
                  if isinstance(k.value, ast.Constant)}
        saved = cls.exec_
        cls.exec_ = run
        try:
            text, ok = cls.getText(*args, **kwargs)
        finally:
            cls.exec_ = saved
        self.assertTrue(ok, "control: the dialog was accepted")
        self.assertEqual("NewCaseFlow0152", text, "clicking into the field "
                         "and typing a case name keeps other text")
        self.assertNotIn("NewCaseFlow0152", seen.get("placeholder", ""))


# ----------------------------------------------------------------------------
# 7. The frozen app writes per-user, never into its install folder
# ----------------------------------------------------------------------------

def _tree(folder):
    out = set()
    for base, dirs, files in os.walk(folder):
        for n in dirs + files:
            out.add(os.path.relpath(os.path.join(base, n), folder))
    return out


def _under(path, folder):
    path = os.path.normcase(os.path.abspath(str(path)))
    folder = os.path.normcase(os.path.abspath(str(folder)))
    return path == folder or path.startswith(folder + os.sep)


class TheFrozenAppWritesPerUser(unittest.TestCase):

    def setUp(self):
        # Imported before sys.frozen is set, so no import runs "frozen".
        import utils.path_utils  # noqa: F401
        import correlation_engine.config.config_manager  # noqa: F401
        import correlation_engine.config.integrated_configuration_manager  # noqa: F401
        import correlation_engine.config.semantic_mapping  # noqa: F401
        import config.case_history_manager  # noqa: F401

        self.tmp = tempfile.mkdtemp(prefix="d152pol_")
        self.addCleanup(_remove, self.tmp)
        self.install = os.path.join(self.tmp, "Program Files", "CrowEye")
        self.bundle = os.path.join(self.install, "_internal")
        os.makedirs(os.path.join(self.bundle, "configs"))
        with open(os.path.join(self.install, "CrowEye.exe"), "wb"):
            pass
        self.roaming = os.path.join(self.tmp, "User", "AppData", "Roaming")
        self.local = os.path.join(self.tmp, "User", "AppData", "Local")
        os.makedirs(self.roaming)
        os.makedirs(self.local)
        self.before = _tree(self.install)

        saved_sys = {k: getattr(sys, k) for k in ("frozen", "_MEIPASS")
                     if hasattr(sys, k)}
        saved_exe = sys.executable
        saved_env = {k: os.environ.get(k) for k in ("APPDATA", "LOCALAPPDATA")}
        saved_cwd = os.getcwd()

        def restore():
            os.chdir(saved_cwd)
            sys.executable = saved_exe
            for k in ("frozen", "_MEIPASS"):
                if k in saved_sys:
                    setattr(sys, k, saved_sys[k])
                elif hasattr(sys, k):
                    delattr(sys, k)
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

        sys.frozen = True
        sys._MEIPASS = self.bundle
        sys.executable = os.path.join(self.install, "CrowEye.exe")
        os.environ["APPDATA"] = self.roaming
        os.environ["LOCALAPPDATA"] = self.local
        os.chdir(self.install)

    def per_user(self, path):
        return _under(path, self.roaming) or _under(path, self.local)

    def written_in_install(self):
        return sorted(_tree(self.install) - self.before)

    def test_the_data_path_is_per_user(self):
        from utils.path_utils import get_data_path
        got = get_data_path("config")
        self.assertTrue(self.per_user(got), "the frozen app's data path is %s, "
                        "beside the EXE" % os.path.relpath(got, self.tmp))
        self.assertEqual([], self.written_in_install())

    def test_the_correlation_configuration_is_per_user(self):
        from correlation_engine.config.integrated_configuration_manager import (
            IntegratedConfigurationManager)
        manager = IntegratedConfigurationManager()
        manager.case_files
        manager.case_specific
        self.assertEqual([], self.written_in_install(), "the correlation "
                         "engine's configuration writes into the install "
                         "folder")
        self.assertTrue(self.per_user(manager.config_dir),
                        "integrated_config.json lives in %s"
                        % os.path.relpath(str(manager.config_dir), self.tmp))

    def test_custom_semantic_rules_are_per_user(self):
        from correlation_engine.config.semantic_mapping import (
            SemanticMappingManager)
        manager = SemanticMappingManager()
        where = getattr(manager, "custom_rules_path", None) or manager.config_dir
        self.assertTrue(self.per_user(where), "custom semantic rules are "
                        "saved to %s" % os.path.relpath(str(where), self.tmp))
        self.assertEqual([], self.written_in_install())

    def test_control_global_config_is_already_per_user(self):
        from config.case_history_manager import default_config_dir
        self.assertTrue(self.per_user(default_config_dir()))


# ----------------------------------------------------------------------------
# 8. No dead modules are shipped or pinned
# ----------------------------------------------------------------------------

def _shipped_py():
    skip = {"tests", "scratch", "node_modules", "__pycache__", "scripts", "docs"}
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        for f in files:
            if f.endswith(".py") and not f.startswith("test_") and f != "conftest.py":
                yield os.path.join(base, f)


def _resolves(dotted):
    parts = dotted.split(".")
    for root in PATHEX:
        p = os.path.join(root, *parts)
        if os.path.isfile(p + ".py") or os.path.isfile(os.path.join(p, "__init__.py")):
            return True
        if any(os.path.isfile(p + ext) for ext in (".pyd", ".so")):
            return True
        # A folder of modules with no __init__.py imports as a namespace
        # package (correlation_engine.services, eye.cli_agents).
        if os.path.isdir(p) and any(f.endswith(".py") for f in os.listdir(p)):
            return True
    return False


def _internal(dotted):
    return _resolves(dotted.split(".")[0])


def _guarded(node, parents):
    p = parents.get(node)
    while p is not None:
        if isinstance(p, ast.Try):
            for h in p.handlers:
                names = []
                if h.type is None:
                    return True
                for t in (h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]):
                    names.append(getattr(t, "id", getattr(t, "attr", "")))
                if {"ImportError", "ModuleNotFoundError", "Exception",
                        "BaseException"} & set(names):
                    return True
        p = parents.get(p)
    return False


def _dead_imports(path):
    """(line, module) for each unguarded import of an internal module that
    does not exist."""
    try:
        tree = ast.parse(_read(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    rel = os.path.relpath(path, ROOT)
    pkg = os.path.dirname(rel).replace(os.sep, ".")
    out = []
    for node in ast.walk(tree):
        wanted = []
        if isinstance(node, ast.Import):
            wanted = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg.split(".") if pkg else []
                base = base[:len(base) - (node.level - 1)] if node.level > 1 else base
                mod = ".".join(base + ([node.module] if node.module else []))
                if node.module:
                    wanted = [mod]
                else:
                    wanted = [mod + "." + a.name for a in node.names
                              if not _name_in_init(mod, a.name)]
            elif node.module:
                wanted = [node.module]
        for mod in wanted:
            if mod and _internal(mod) and not _resolves(mod) \
                    and not _guarded(node, parents):
                out.append((node.lineno, mod))
    return out


def _name_in_init(pkg, name):
    init = os.path.join(ROOT, *pkg.split("."), "__init__.py")
    return os.path.isfile(init) and re.search(r"\b%s\b" % re.escape(name), _read(init))


def _hiddenimports(path):
    text = _read(path)
    start = text.index("hiddenimports = [")
    block = text[start:text.index("\n]", start)]
    return sorted(set(re.findall(r"'([A-Za-z_][\w.]*)'", block)))


class NoDeadModulesAreShipped(unittest.TestCase):
    maxDiff = None

    def test_no_shipped_module_imports_a_missing_module(self):
        dead = []
        for path in _shipped_py():
            for line, mod in _dead_imports(path):
                dead.append("%s:%d %s" % (os.path.relpath(path, ROOT)
                                          .replace(os.sep, "/"), line, mod))
        self.assertEqual([], sorted(dead), "shipped modules import modules "
                         "that do not exist")

    def test_every_internal_hiddenimport_exists_and_its_imports_resolve(self):
        if not any(os.path.isfile(os.path.join(REPO, n)) for n in ("crow_eye.spec", "build_exe.py")):
            self.skipTest("neither crow_eye.spec nor build_exe.py is beside Crow-Eye: "
                          "a public clone has no EXE build")
        bad = []
        for spec in ("crow_eye.spec", "build_exe.py"):
            for mod in _hiddenimports(os.path.join(REPO, spec)):
                if not _internal(mod):
                    continue
                if not _resolves(mod):
                    bad.append("%s: %s does not exist" % (spec, mod))
                    continue
                parts = mod.split(".")
                f = None
                for root in PATHEX:
                    p = os.path.join(root, *parts)
                    for c in (p + ".py", os.path.join(p, "__init__.py")):
                        if f is None and os.path.isfile(c):
                            f = c
                if f is None:
                    continue  # a namespace package or an extension module
                for line, dead in _dead_imports(f):
                    bad.append("%s: %s imports missing %s (line %d)"
                               % (spec, mod, dead, line))
        self.assertEqual([], sorted(set(bad)), "hiddenimports pin modules "
                         "that cannot import")

    def test_the_three_named_modules_import(self):
        failed = []
        for mod in ("data.database_initializer", "ui.data_settings_dialog",
                    "correlation_engine.engine.ui"):
            if not _resolves(mod):
                continue  # removed; the hiddenimports test catches a stale pin
            try:
                importlib.import_module(mod)
            except ImportError as exc:
                failed.append("%s: %s" % (mod, exc))
        self.assertEqual([], failed)

    def test_the_eye_version_follows_the_app(self):
        app = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"', _read(MAIN)).group(1)
        import eye
        got = getattr(eye, "__version__", None)
        self.assertIn(got, (None, app), "eye.__version__ is %r and the app "
                      "is %s" % (got, app))


if __name__ == "__main__":
    unittest.main()
