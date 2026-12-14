"""D152-POLISH2, the app's part: the app starts anywhere and keeps every file.

1. Startup must not crash when the per-user folder cannot be made.
   utils/path_utils.get_user_data_dir calls os.makedirs with no fallback, and
   Crow Eye.py calls get_data_path() at import (DATA_PATH). Simulated frozen
   app, with APPDATA under a path whose parent is a file:
   - the app module's import-time code runs;
   - the data folder falls back in order: LOCALAPPDATA, then ~/.crow-eye,
     then the temp folder;
   - get_user_data_dir never raises;
   - one WARNING names the folder it fell back to.
2. Migration retry. migrate_legacy_user_data writes its mark even when a copy
   failed. A file whose copy failed is copied on the next start. A file
   already copied is not copied again (the user's edit stays), and a
   per-user file the user deleted is never brought back.
4. The disabled OK button looked enabled. POPUP_STYLESHEET in styles.py has a
   `QInputDialog QPushButton:disabled` rule with a muted text colour.
5. (source-tree mode) Case configs that earlier source runs left in
   <cwd>/cases are no longer read, because the case services now use the
   manager's configs/cases. When configs/cases lacks a case config that
   <cwd>/cases has, it is copied once and never moved.
6. The root build tests that fail since the slim rounds. The intended
   behaviour of the strip step:
   - it stages a tree when `uba` is not importable (the tree being staged
     has no uba/ folder, and the Crow-Eye folder is not on sys.path);
   - a read error on uba/PRIVATE_MODULES.txt fails closed:
     create_spec_file returns False, writes no spec, and says which file it
     could not read.

Synthetic data only. APPDATA, LOCALAPPDATA, USERPROFILE/HOME, TEMP/TMP and
the working folder point into a temporary folder for each test's span.
"""
import ast
import gc
import importlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

REPO = os.path.dirname(ROOT)
MAIN = os.path.join(ROOT, "Crow Eye.py")


def _remove(folder):
    """Remove a temporary folder, read-only files included (git's objects)."""
    gc.collect()

    def writable(func, path, _exc):
        try:
            os.chmod(path, 0o666)
            func(path)
        except OSError:
            pass
    shutil.rmtree(folder, onerror=writable)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _under(path, folder):
    path = os.path.normcase(os.path.abspath(str(path)))
    folder = os.path.normcase(os.path.abspath(str(folder)))
    return path == folder or path.startswith(folder + os.sep)


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class _FrozenApp(unittest.TestCase):
    """A simulated installed app: sys.frozen, sys.executable in an install
    folder, sys._MEIPASS its _internal, and every per-user location in a
    temporary folder. utils.path_utils is reloaded before and after, as a
    new process would load it."""

    def setUp(self):
        import config.case_history_manager  # noqa: F401
        import utils.path_utils  # noqa: F401
        self.tmp = tempfile.mkdtemp(prefix="d152pol2_")
        self.addCleanup(_remove, self.tmp)
        self.install = os.path.join(self.tmp, "Program Files", "CrowEye")
        self.bundle = os.path.join(self.install, "_internal")
        os.makedirs(self.bundle)
        _write(os.path.join(self.install, "CrowEye.exe"), "")
        self.roaming = os.path.join(self.tmp, "User", "AppData", "Roaming")
        self.local = os.path.join(self.tmp, "User", "AppData", "Local")
        self.home = os.path.join(self.tmp, "User", "home")
        self.temp = os.path.join(self.tmp, "User", "Temp")
        for d in (self.roaming, self.local, self.home, self.temp):
            os.makedirs(d)

        names = ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP", "TMP",
                 "CROWEYE_NO_BOOTSTRAP", "CROWEYE_NO_SELF_ELEVATE")
        saved_env = {k: os.environ.get(k) for k in names}
        saved_sys = {k: getattr(sys, k) for k in ("frozen", "_MEIPASS")
                     if hasattr(sys, k)}
        saved_exe, saved_cwd = sys.executable, os.getcwd()
        saved_tempdir = tempfile.tempdir

        def restore():
            os.chdir(saved_cwd)
            sys.executable = saved_exe
            tempfile.tempdir = saved_tempdir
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
            importlib.reload(sys.modules["utils.path_utils"])
        self.addCleanup(restore)

        os.environ.update({"APPDATA": self.roaming, "LOCALAPPDATA": self.local,
                           "USERPROFILE": self.home, "HOME": self.home,
                           "TEMP": self.temp, "TMP": self.temp,
                           "CROWEYE_NO_BOOTSTRAP": "1",
                           "CROWEYE_NO_SELF_ELEVATE": "1"})
        tempfile.tempdir = self.temp
        sys.frozen = True
        sys._MEIPASS = self.bundle
        sys.executable = os.path.join(self.install, "CrowEye.exe")
        os.chdir(self.install)
        self.pu = importlib.reload(sys.modules["utils.path_utils"])

    def block(self, name):
        """A path whose parent is a file: nothing can be made under it."""
        blocker = os.path.join(self.tmp, "blocker_" + name)
        _write(blocker, "a file, not a folder")
        return os.path.join(blocker, name)

    def records(self):
        handler = _Records()
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, level)
        return handler.records


# ----------------------------------------------------------------------------
# 1. Startup does not crash when the per-user folder cannot be made
# ----------------------------------------------------------------------------

class StartupSurvivesAnUnwritableUserFolder(_FrozenApp):

    def fall_back(self, where):
        records = self.records()
        try:
            got = self.pu.get_user_data_dir()
        except OSError as exc:
            self.fail("get_user_data_dir raised %s: %s" % (type(exc).__name__, exc))
        self.assertTrue(_under(got, where), "the data folder fell back to %s, "
                        "not under %s" % (got, where))
        self.assertTrue(os.path.isdir(got), "the fallback folder was not made")
        warned = [r.getMessage() for r in records if r.levelno == logging.WARNING]
        naming = [m for m in warned if os.path.normcase(str(got)) in os.path.normcase(m)]
        self.assertEqual(1, len(naming), "one WARNING names the fallback %s; "
                         "the warnings were: %s" % (got, warned))
        self.assertEqual([], [r.getMessage()[:90] for r in records
                              if r.levelno >= logging.ERROR])

    def test_appdata_blocked_falls_back_to_localappdata(self):
        os.environ["APPDATA"] = self.block("Roaming")
        self.fall_back(self.local)

    def test_then_to_the_home_folder(self):
        os.environ["APPDATA"] = self.block("Roaming")
        os.environ["LOCALAPPDATA"] = self.block("Local")
        self.fall_back(os.path.join(self.home, ".crow-eye"))

    def test_then_to_the_temp_folder(self):
        os.environ["APPDATA"] = self.block("Roaming")
        os.environ["LOCALAPPDATA"] = self.block("Local")
        home = self.block("home")
        os.environ["USERPROFILE"] = os.environ["HOME"] = home
        self.fall_back(self.temp)

    def test_the_app_modules_import_time_code_runs(self):
        """Crow Eye.py from its first line to `DATA_PATH = ...`, run as the
        import runs it (the window itself is not built)."""
        os.environ["APPDATA"] = self.block("Roaming")
        tree = ast.parse(_read(MAIN))
        body = []
        for node in tree.body:
            body.append(node)
            if (isinstance(node, ast.Assign) and any(
                    getattr(t, "id", None) == "DATA_PATH" for t in node.targets)):
                break
        else:
            self.fail("control: Crow Eye.py sets no module-level DATA_PATH - "
                      "the test author re-takes this")
        space = {"__name__": "crow_eye_import_check", "__file__": MAIN}
        saved_path = list(sys.path)
        try:
            exec(compile(ast.Module(body=body, type_ignores=[]), MAIN, "exec"), space)
        except OSError as exc:
            self.fail("importing the app raised %s: %s" % (type(exc).__name__, exc))
        finally:
            sys.path[:] = saved_path
        self.assertTrue(_under(space["DATA_PATH"], self.local),
                        "DATA_PATH is %s" % space["DATA_PATH"])

    def test_control_a_writable_appdata_is_used(self):
        got = self.pu.get_user_data_dir()
        self.assertTrue(_under(got, self.roaming), got)


# ----------------------------------------------------------------------------
# 2. A copy that failed is tried again on the next start
# ----------------------------------------------------------------------------

class AFailedCopyIsRetried(_FrozenApp):

    def test_retry_without_recopying_or_restoring(self):
        legacy = os.path.join(self.install, "config")
        for name in ("A.json", "B.json", "C.json"):
            _write(os.path.join(legacy, name), '{"case": "%s"}' % name)

        def failing(real):
            def copy(src, dst, *a, **k):
                if os.path.basename(str(src)) == "C.json":
                    raise PermissionError(13, "synthetic: the file is in use", str(src))
                return real(src, dst, *a, **k)
            return copy

        # First start: C.json cannot be read.
        with mock.patch.object(shutil, "copy2", failing(shutil.copy2)), \
                mock.patch.object(shutil, "copyfile", failing(shutil.copyfile)), \
                mock.patch.object(shutil, "copy", failing(shutil.copy)):
            user = self.pu.get_user_data_dir()
        mine = os.path.join(user, "config")
        self.assertTrue(os.path.isfile(os.path.join(mine, "A.json")), "control")
        self.assertTrue(os.path.isfile(os.path.join(mine, "B.json")), "control")
        self.assertFalse(os.path.exists(os.path.join(mine, "C.json")),
                         "control: the first copy of C.json failed")

        # The user edits A.json and deletes B.json.
        _write(os.path.join(mine, "A.json"), '{"case": "edited by the user"}')
        os.remove(os.path.join(mine, "B.json"))

        # Next start: a new process.
        self.pu = importlib.reload(sys.modules["utils.path_utils"])
        self.assertEqual(os.path.normcase(user),
                         os.path.normcase(self.pu.get_user_data_dir()))
        self.assertTrue(os.path.isfile(os.path.join(mine, "C.json")),
                        "a file whose copy failed is never copied again")
        self.assertEqual('{"case": "edited by the user"}',
                         _read(os.path.join(mine, "A.json")),
                         "a copied file was copied again over the user's edit")
        self.assertFalse(os.path.exists(os.path.join(mine, "B.json")),
                         "a per-user file the user deleted was brought back")
        self.assertTrue(os.path.isfile(os.path.join(legacy, "C.json")),
                        "the original was moved")


# ----------------------------------------------------------------------------
# 4. A disabled OK button looks disabled
# ----------------------------------------------------------------------------

def _luminance(hex_colour):
    h = hex_colour.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


class ADisabledOkLooksDisabled(unittest.TestCase):

    def test_the_popup_style_mutes_a_disabled_input_dialog_button(self):
        import re
        from styles import Colors, CrowEyeStyles
        sheet = CrowEyeStyles.POPUP_STYLESHEET
        rules = re.findall(r"([^{}]+)\{([^{}]*)\}", sheet)
        found = [body for sel, body in rules
                 if "QInputDialog QPushButton:disabled" in
                 [s.strip() for s in sel.split(",")]]
        self.assertTrue(found, "POPUP_STYLESHEET has no "
                        "`QInputDialog QPushButton:disabled` rule, so a "
                        "disabled OK keeps the enabled text colour")
        colours = re.findall(r"(?<![-\w])color\s*:\s*(#[0-9a-fA-F]{3,6})", found[-1])
        self.assertTrue(colours, "the disabled rule sets no text colour as "
                        "#hex: %r" % found[-1])
        colour = colours[-1]
        self.assertNotEqual(colour.lower(), Colors.TEXT_PRIMARY.lower())
        self.assertLessEqual(_luminance(colour), _luminance(Colors.TEXT_SECONDARY),
                             "the disabled colour %s is not muted (brighter "
                             "than TEXT_SECONDARY %s)"
                             % (colour, Colors.TEXT_SECONDARY))


# ----------------------------------------------------------------------------
# 5. Source-tree mode: case configs in <cwd>/cases are copied once
# ----------------------------------------------------------------------------

class OldCaseConfigsAreCopiedOnce(unittest.TestCase):
    """From source (not frozen). The manager is given its configs folder
    explicitly, so the checkout's own configs/ is never written; the working
    folder holds the cases/ an earlier source run left there."""

    def setUp(self):
        self.assertFalse(getattr(sys, "frozen", False), "control: from source")
        self.tmp = tempfile.mkdtemp(prefix="d152pol2_")
        self.addCleanup(_remove, self.tmp)
        self.configs = os.path.join(self.tmp, "checkout", "configs")
        self.work = os.path.join(self.tmp, "work")
        old = os.path.join(self.work, "cases")
        _write(os.path.join(old, "old_case", "case_metadata.json"),
               json.dumps({"case_id": "old_case"}))
        _write(os.path.join(old, "old_case", "scoring_weights.json"),
               json.dumps({"case_id": "old_case", "weights": {}}))
        _write(os.path.join(old, "kept_case", "case_metadata.json"),
               json.dumps({"case_id": "kept_case", "from": "cwd"}))
        _write(os.path.join(self.configs, "cases", "kept_case", "case_metadata.json"),
               json.dumps({"case_id": "kept_case", "from": "configs"}))
        saved = os.getcwd()
        self.addCleanup(os.chdir, saved)
        os.chdir(self.work)

    def manager(self):
        from correlation_engine.config.integrated_configuration_manager import (
            IntegratedConfigurationManager)
        m = IntegratedConfigurationManager(config_directory=self.configs)
        m.case_files
        m.case_specific
        return m

    def test_copied_once_never_moved(self):
        m = self.manager()
        mine = os.path.join(self.configs, "cases")
        old = os.path.join(self.work, "cases")
        self.assertTrue(os.path.isfile(os.path.join(mine, "old_case", "case_metadata.json")),
                        "a case config left in <cwd>/cases is not copied "
                        "into configs/cases, so it is no longer read")
        self.assertIn("old_case", m.case_specific.list_cases())
        self.assertTrue(os.path.isfile(os.path.join(old, "old_case", "case_metadata.json")),
                        "the original in <cwd>/cases was moved")
        self.assertEqual("configs", json.loads(_read(os.path.join(
            mine, "kept_case", "case_metadata.json")))["from"],
            "a case config configs/cases already has was overwritten")

        # The user deletes one copied file; the next start does not restore it.
        os.remove(os.path.join(mine, "old_case", "scoring_weights.json"))
        self.manager()
        self.assertFalse(os.path.exists(os.path.join(mine, "old_case", "scoring_weights.json")),
                         "a copied case config the user deleted was copied again")


# ----------------------------------------------------------------------------
# 6. The strip step and the private-module manifest
# ----------------------------------------------------------------------------

class TheStripStepWorksAnywhere(unittest.TestCase):

    def setUp(self):
        if not os.path.isfile(os.path.join(REPO, "build_exe.py")):
            self.skipTest("build_exe.py is not beside Crow-Eye: a public clone has no EXE build")
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        self.tmp = tempfile.mkdtemp(prefix="d152pol2_")
        self.addCleanup(_remove, self.tmp)

    def test_a_tree_is_staged_without_uba_importable(self):
        """A git-tracked tree with no uba/ folder, staged by build_exe in a
        child process whose sys.path holds the repository root only (as the
        root build tests run it), with build_exe.__file__ pointed into the
        temporary folder (as test_integration_build_process does)."""
        repo = os.path.join(self.tmp, "repo")
        tree = os.path.join(repo, "Crow-Eye")
        _write(os.path.join(tree, "Crow Eye.py"), '__version__ = "9.8.7"\n')
        _write(os.path.join(tree, "ui", "panel.py"), "# synthetic\n")
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", "-C", repo] + args, check=True,
                           capture_output=True)
        stage = os.path.join(self.tmp, "build_stage")
        child = os.path.join(self.tmp, "child", "stage_child.py")
        _write(child, textwrap.dedent("""
            import importlib.util, json, os, sys
            repo_root, tree, stage, fake = sys.argv[1:5]
            sys.path.insert(0, repo_root)
            out = {"uba_importable": importlib.util.find_spec("uba") is not None}
            import build_exe
            build_exe.__file__ = fake
            try:
                staged = build_exe.stage_source(tree, stage)
                out["staged"] = sorted(
                    os.path.relpath(os.path.join(b, f), staged).replace(os.sep, "/")
                    for b, _d, fs in os.walk(staged) for f in fs)
            except BaseException as exc:
                out["error"] = "%s: %s" % (type(exc).__name__, exc)
            print("RESULT " + json.dumps(out))
            """))
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        proc = subprocess.run(
            [sys.executable, child, REPO, tree, stage,
             os.path.join(self.tmp, "build_exe.py")],
            capture_output=True, text=True, cwd=self.tmp, env=env, timeout=120)
        line = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
        self.assertTrue(line, "control: the child ran: %s" % proc.stderr[-600:])
        got = json.loads(line[-1][len("RESULT "):])
        self.assertFalse(got["uba_importable"], "control: uba is not importable")
        self.assertNotIn("error", got, "the strip step needs `uba` importable "
                         "from the tree it stages: %s" % got.get("error"))
        self.assertEqual(["Crow Eye.py", "ui/panel.py"], got["staged"])

    def test_an_untracked_tree_fails_closed_naming_it(self):
        """Ruling of 2026-12-12: the strip copies only what git tracks, so a
        tree git does not track is never staged, silently or empty. Staging
        raises with a message naming the tree, and nothing is staged. Two
        trees: one outside any repository, one untracked inside a repository.
        Run in this process, where `uba` is importable, so only the
        tracked-files rule is under test."""
        sys.path.insert(0, REPO)
        self.addCleanup(sys.path.remove, REPO)
        import build_exe
        outside = os.path.join(self.tmp, "loose", "Crow-Eye")
        repo = os.path.join(self.tmp, "repo")
        inside = os.path.join(repo, "Crow-Eye")
        for tree in (outside, inside):
            _write(os.path.join(tree, "Crow Eye.py"), '__version__ = "9.8.7"\n')
            _write(os.path.join(tree, "Target_Artifacts", "case.db"), "synthetic")
        subprocess.run(["git", "-C", repo, "init", "-q"], check=True,
                       capture_output=True)
        for n, tree in enumerate((outside, inside)):
            stage = os.path.join(self.tmp, "stage%d" % n)
            with self.subTest(tree=os.path.relpath(tree, self.tmp)):
                try:
                    staged = build_exe.stage_source(tree, stage)
                except Exception as exc:
                    message = str(exc)
                else:
                    self.fail("an untracked tree was staged at %s" % staged)
                self.assertIn(os.path.normcase(os.path.abspath(tree)),
                              os.path.normcase(message),
                              "the message does not name the tree: %r" % message)
                staged = os.path.join(stage, "Crow-Eye")
                left = [f for _b, _d, fs in os.walk(staged) for f in fs] \
                    if os.path.isdir(staged) else []
                self.assertEqual([], left, "files were staged from an "
                                 "untracked tree")

    def test_a_manifest_read_error_fails_closed(self):
        sys.path.insert(0, REPO)
        self.addCleanup(sys.path.remove, REPO)
        import build_exe
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        saved = os.getcwd()
        self.addCleanup(os.chdir, saved)
        os.chdir(work)
        real_open = open

        def guarded_open(file, *a, **k):
            if os.path.basename(str(file)) == "PRIVATE_MODULES.txt":
                raise PermissionError(13, "Permission denied", str(file))
            return real_open(file, *a, **k)

        said = []
        with mock.patch("builtins.open", guarded_open), \
                mock.patch("builtins.print", lambda *a, **k: said.append(" ".join(map(str, a)))), \
                mock.patch.object(build_exe, "read_app_version", return_value="9.8.7"), \
                mock.patch.object(build_exe, "write_version_info", return_value="9.8.7.0"):
            try:
                result = build_exe.create_spec_file()
            except PermissionError as exc:
                self.fail("a manifest read error escapes create_spec_file: %s" % exc)
        self.assertIs(False, result, "a manifest read error must fail closed")
        self.assertFalse(os.path.exists(os.path.join(work, "crow_eye.spec")),
                         "a spec was written without the private-module list")
        self.assertTrue([s for s in said if "PRIVATE_MODULES.txt" in s],
                        "the message does not name the manifest: %s" % said[-3:])


if __name__ == "__main__":
    unittest.main()
