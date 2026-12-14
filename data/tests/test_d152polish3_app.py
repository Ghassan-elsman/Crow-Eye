"""D152-POLISH3: one manifest list, one user folder.

1. (medium) The strip uses the union of the manifests. build_exe's strip
   (stage_source -> uba/private_modules.kept_files) reads only the SOURCE
   tree's uba/PRIVATE_MODULES.txt. A tree with no uba/ folder can be staged
   since POLISH2, and then every private file outside uba/ is copied (the
   correlation engine's fleet modules, for one). The spec
   guard stops it before the EXE, but the stage itself leaks. stage_source
   strips by the union of the source tree's manifest and the full tree's
   manifest beside build_exe.py (build_exe._BUILD_DIR/Crow-Eye), the union
   private_entries() builds. With no manifest anywhere it fails closed.
2. (low) config/case_history_manager.default_config_dir() still returns
   %APPDATA%\\CrowEye\\config. With APPDATA broken, case history and
   global settings were silently not kept. It follows the same fallback
   chain as PathUtils.get_user_data_dir(). Under each scenario A/B/C, the
   following work: CaseHistoryManager, global_config.json through
   write_global_setting/read_global_setting, and the Eye's user_config_dir.
3. (low) The temp last resort was a fixed shared name (<temp>\\CrowEye,
   C:\\Windows\\Temp\\CrowEye for a system temp). It is per-user: its path
   holds the user's name (getpass.getuser()), unless the temp folder is
   inside the user's own profile.

Synthetic data only. APPDATA, LOCALAPPDATA, USERPROFILE/HOME, TEMP/TMP, the
user name and the working folder point into a temporary folder for each
test's span.
"""
import gc
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

REPO = os.path.dirname(ROOT)
USER_NAMES = ("USERNAME", "USER", "LOGNAME", "LNAME")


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


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _under(path, folder):
    path = os.path.normcase(os.path.abspath(str(path)))
    folder = os.path.normcase(os.path.abspath(str(folder)))
    return path == folder or path.startswith(folder + os.sep)


def _files(folder):
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.relpath(os.path.join(b, f), folder).replace(os.sep, "/")
                  for b, _d, fs in os.walk(folder) for f in fs)


# ----------------------------------------------------------------------------
# 1. The strip uses the union of the manifests
# ----------------------------------------------------------------------------

class TheStripUsesEveryManifest(unittest.TestCase):
    """The reviewer's tree, its private files taken at run time: two private
    files outside uba/ read from the full tree's manifest (plain files, not
    patterns or folders, outside any tests folder), one public file beside
    the first and one in timeline/, git-tracked, with no uba/ folder. No
    private file is named here: a public file never names one (SLIM2 M6)."""

    def setUp(self):
        if not os.path.isfile(os.path.join(ROOT, "uba", "PRIVATE_MODULES.txt")):
            self.skipTest("uba/PRIVATE_MODULES.txt is not in this tree: a public clone has no "
                          "private files to strip")
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        self.tmp = tempfile.mkdtemp(prefix="d152pol3_")
        self.addCleanup(_remove, self.tmp)
        with open(os.path.join(ROOT, "uba", "PRIVATE_MODULES.txt"), encoding="utf-8") as fh:
            entries = [ln.strip() for ln in fh]
        plain = [e for e in entries
                 if e and not e.startswith("#") and not e.startswith("uba/")
                 and not e.endswith("/") and not any(c in e for c in "*?[")
                 and "/tests/" not in "/" + e and "/" in e]
        self.assertGreaterEqual(len(plain), 2, "control: the full tree's "
                                "manifest lists at least two plain private "
                                "files outside uba/ - the test author re-takes "
                                "this")
        self.PRIVATE = tuple(plain[:2])
        folder = self.PRIVATE[0].rsplit("/", 1)[0]
        public = "%s/d152pol3_public.py" % folder
        from uba import private_modules
        listed = private_modules.load_manifest(ROOT)
        for rel in self.PRIVATE:
            self.assertTrue(private_modules.is_private(rel, listed), "control")
        self.assertFalse(private_modules.is_private(public, listed), "control")
        self.PUBLIC = (public, "timeline/x.py")
        repo = os.path.join(self.tmp, "repo")
        self.tree = os.path.join(repo, "Crow-Eye")
        for rel in self.PRIVATE + self.PUBLIC:
            _write(os.path.join(self.tree, *rel.split("/")), "# synthetic\n")
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", "-C", repo] + args, check=True,
                           capture_output=True)
        self.stage = os.path.join(self.tmp, "build_stage")

    def build_exe(self):
        sys.path.insert(0, REPO)
        self.addCleanup(sys.path.remove, REPO)
        import build_exe
        return build_exe

    def test_a_tree_without_uba_is_stripped_by_the_full_trees_manifest(self):
        build_exe = self.build_exe()
        staged = build_exe.stage_source(self.tree, self.stage)
        got = _files(staged)
        self.assertEqual([], [p for p in self.PRIVATE if p in got],
                         "private files were staged from a tree with no uba/")
        self.assertEqual(sorted(self.PUBLIC), got)

    def test_the_same_when_uba_is_not_importable(self):
        """The POLISH2 fallback path: build_exe in a child process whose
        sys.path holds the repository root only."""
        child = os.path.join(self.tmp, "child", "stage_child.py")
        _write(child, textwrap.dedent("""
            import importlib.util, json, os, sys
            repo_root, tree, stage = sys.argv[1:4]
            sys.path.insert(0, repo_root)
            out = {"uba_importable": importlib.util.find_spec("uba") is not None}
            import build_exe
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
        proc = subprocess.run([sys.executable, child, REPO, self.tree, self.stage],
                              capture_output=True, text=True, cwd=self.tmp,
                              env=env, timeout=120)
        line = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
        self.assertTrue(line, "control: the child ran: %s" % proc.stderr[-600:])
        got = json.loads(line[-1][len("RESULT "):])
        self.assertFalse(got["uba_importable"], "control")
        self.assertNotIn("error", got)
        self.assertEqual([], [p for p in self.PRIVATE if p in got["staged"]],
                         "private files were staged through the fallback")
        self.assertEqual(sorted(self.PUBLIC), got["staged"])

    def test_no_manifest_anywhere_fails_closed(self):
        """The tree has no uba/, and build_exe is pointed (its _BUILD_DIR
        and __file__) at a folder whose Crow-Eye has no manifest either."""
        build_exe = self.build_exe()
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(os.path.join(elsewhere, "Crow-Eye"))
        with mock.patch.object(build_exe, "_BUILD_DIR", elsewhere), \
                mock.patch.object(build_exe, "__file__",
                                  os.path.join(elsewhere, "build_exe.py")):
            try:
                staged = build_exe.stage_source(self.tree, self.stage)
            except Exception as exc:
                message = str(exc)
            else:
                self.fail("a tree was staged with no manifest anywhere: %s"
                          % _files(staged))
        self.assertIn("PRIVATE_MODULES.txt", message,
                      "the message does not name the manifest: %r" % message)
        self.assertEqual([], _files(os.path.join(self.stage, "Crow-Eye")))

    def test_control_private_entries_already_unions_them(self):
        build_exe = self.build_exe()
        entries = build_exe.private_entries(self.tree)
        for rel in self.PRIVATE:
            self.assertIn(rel, entries)


# ----------------------------------------------------------------------------
# 2 and 3. One user folder, under every fallback
# ----------------------------------------------------------------------------

class _UserFolders(unittest.TestCase):
    """Every per-user location in a temporary folder, utils.path_utils
    reloaded before and after, as a new process would load it. The temp
    folder is a shared one (<tmp>/Windows/Temp), outside the profile."""

    def setUp(self):
        import config.case_history_manager  # noqa: F401
        import utils.path_utils  # noqa: F401
        self.tmp = tempfile.mkdtemp(prefix="d152pol3_")
        self.addCleanup(_remove, self.tmp)
        self.roaming = os.path.join(self.tmp, "User", "AppData", "Roaming")
        self.local = os.path.join(self.tmp, "User", "AppData", "Local")
        self.home = os.path.join(self.tmp, "User", "home")
        self.temp = os.path.join(self.tmp, "Windows", "Temp")
        for d in (self.roaming, self.local, self.home, self.temp):
            os.makedirs(d)

        names = ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP",
                 "TMP") + USER_NAMES
        saved_env = {k: os.environ.get(k) for k in names}
        saved_tempdir = tempfile.tempdir

        def restore():
            tempfile.tempdir = saved_tempdir
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            importlib.reload(sys.modules["utils.path_utils"])
            importlib.reload(sys.modules["config.case_history_manager"])
        self.addCleanup(restore)

        os.environ.update({"APPDATA": self.roaming, "LOCALAPPDATA": self.local,
                           "USERPROFILE": self.home, "HOME": self.home,
                           "TEMP": self.temp, "TMP": self.temp})
        self.user("pol3-alice")
        tempfile.tempdir = self.temp
        self.reload()

    def user(self, name):
        for k in USER_NAMES:
            os.environ[k] = name

    def reload(self):
        self.chm = importlib.reload(sys.modules["config.case_history_manager"])
        self.pu = importlib.reload(sys.modules["utils.path_utils"])

    def block(self, name):
        blocker = os.path.join(self.tmp, "blocker_" + name)
        _write(blocker, "a file, not a folder")
        return os.path.join(blocker, name)

    def scenario(self, which):
        """A: APPDATA broken. B: and LOCALAPPDATA. C: and the home folder."""
        os.environ["APPDATA"] = self.block("Roaming")
        if which in "BC":
            os.environ["LOCALAPPDATA"] = self.block("Local")
        if which == "C":
            os.environ["USERPROFILE"] = os.environ["HOME"] = self.block("home")
        self.reload()


class OneUserFolderUnderEveryFallback(_UserFolders):

    def check(self, which, where):
        self.scenario(which)
        user_dir = self.pu.get_user_data_dir()
        self.assertTrue(_under(user_dir, where), "control: scenario %s falls "
                        "back to %s, got %s" % (which, where, user_dir))
        config_dir = self.chm.default_config_dir()
        self.assertTrue(_under(config_dir, user_dir), "scenario %s: "
                        "default_config_dir() is %s, not in the user folder %s"
                        % (which, config_dir, user_dir))

        case = os.path.join(self.tmp, "cases", "SyntheticCase")
        os.makedirs(case, exist_ok=True)
        try:
            self.chm.CaseHistoryManager().add_case(
                {"name": "SyntheticCase", "path": case})
            again = self.chm.CaseHistoryManager()
        except OSError as exc:
            self.fail("scenario %s: CaseHistoryManager raised %s" % (which, exc))
        self.assertIsNotNone(again.get_case_by_path(case), "scenario %s: the "
                             "case history was not kept" % which)

        self.assertTrue(self.chm.write_global_setting("d152pol3_probe", 7),
                        "scenario %s: global_config.json was not written" % which)
        self.assertEqual(7, self.chm.read_global_setting("d152pol3_probe"),
                         "scenario %s: the global setting was not kept" % which)

        from eye.services import config_manager as eye_config
        eye_dir = eye_config.user_config_dir()
        self.assertTrue(os.path.isdir(eye_dir) and _under(eye_dir, user_dir),
                        "scenario %s: the Eye's user_config_dir is %s"
                        % (which, eye_dir))

    def test_scenario_a_localappdata(self):
        self.check("A", self.local)

    def test_scenario_b_home(self):
        self.check("B", os.path.join(self.home, ".crow-eye"))

    def test_scenario_c_temp(self):
        self.check("C", self.temp)

    def test_control_a_working_appdata(self):
        self.assertTrue(_under(self.chm.default_config_dir(), self.roaming))
        self.assertTrue(_under(self.pu.get_user_data_dir(), self.roaming))


class TheTempLastResortIsPerUser(_UserFolders):

    def test_two_users_never_share_the_temp_folder(self):
        self.scenario("C")
        alice = self.pu.get_user_data_dir()
        self.user("pol3-bob")
        self.reload()
        bob = self.pu.get_user_data_dir()
        for name, got in (("pol3-alice", alice), ("pol3-bob", bob)):
            self.assertTrue(_under(got, self.temp), "control: %s" % got)
            self.assertIn(name, os.path.relpath(got, self.temp),
                          "the temp fallback %s is a shared name, not %s's own"
                          % (got, name))
        self.assertNotEqual(os.path.normcase(alice), os.path.normcase(bob))


if __name__ == "__main__":
    unittest.main()
