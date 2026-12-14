"""D152-POLISH4: old settings stay, the temp folder is yours.

1. Keep an existing settings folder. With no APPDATA,
   config/case_history_manager.default_config_dir() keeps an earlier
   settings folder (XDG ~/.config/crow-eye; the source tree's config_data on
   Windows without APPDATA) only while it holds global_config.json. A folder
   holding case_history.json, eye_config.json or uba_user_rules.json but no
   global_config.json was abandoned: the case history came back empty, the
   Eye went back to first-run setup, and the UBA rules went unread. (886c4ed
   used config_data unconditionally.) An earlier folder that exists and holds
   ANY of the four files is kept, and all three are read from it.
2. The temp fallback checks its owner. In a shared temp folder another local
   user could create CrowEye-<victim> first, and os.makedirs(exist_ok=True)
   never asks who owns it. When that folder exists and is not owned by the
   current user, a fresh, unpredictable per-user folder is made instead (for
   example tempfile.mkdtemp(prefix=...)), with one WARNING.

   A second Windows account cannot be made in a test, so the owner check
   has a seam: utils.path_utils._owned_by_current_user(path) -> bool.
   - The real seam is checked on real folders: True for a folder this
     process just made, False for %SystemRoot% (owned by TrustedInstaller).
   - The fallback is checked with the seam patched to say "not yours" for
     the pre-made folder.

Synthetic data only. APPDATA, LOCALAPPDATA, XDG_CONFIG_HOME,
USERPROFILE/HOME, TEMP/TMP and the user name point into a temporary folder
for each test's span. The source tree's config_data is never written: the
earlier folder under test is the XDG one, and config_data follows the same
rule.
"""
import gc
import importlib
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

USER_NAMES = ("USERNAME", "USER", "LOGNAME", "LNAME")
EARLIER_FILES = ("global_config.json", "case_history.json", "eye_config.json",
                 "uba_user_rules.json")


def _remove(folder):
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


def _same(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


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


class _Env(unittest.TestCase):
    """Per-user locations in a temporary folder; utils.path_utils and
    config.case_history_manager reloaded before and after, as a new process
    would load them."""

    NAMES = ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "USERPROFILE",
             "HOME", "TEMP", "TMP") + USER_NAMES

    def setUp(self):
        import config.case_history_manager  # noqa: F401
        import utils.path_utils  # noqa: F401
        self.tmp = tempfile.mkdtemp(prefix="d152pol4_")
        self.addCleanup(_remove, self.tmp)
        self.roaming = os.path.join(self.tmp, "User", "AppData", "Roaming")
        self.local = os.path.join(self.tmp, "User", "AppData", "Local")
        self.home = os.path.join(self.tmp, "User", "home")
        self.xdg = os.path.join(self.tmp, "User", "xdg")
        self.temp = os.path.join(self.tmp, "Windows", "Temp")
        for d in (self.roaming, self.local, self.home, self.xdg, self.temp):
            os.makedirs(d)
        saved_env = {k: os.environ.get(k) for k in self.NAMES}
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
                           "XDG_CONFIG_HOME": self.xdg, "USERPROFILE": self.home,
                           "HOME": self.home, "TEMP": self.temp, "TMP": self.temp})
        for k in USER_NAMES:
            os.environ[k] = "pol4-victim"
        tempfile.tempdir = self.temp
        self.reload()

    def reload(self):
        self.chm = importlib.reload(sys.modules["config.case_history_manager"])
        self.pu = importlib.reload(sys.modules["utils.path_utils"])

    def block(self, name):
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
# 1. An earlier settings folder is kept when it holds any settings file
# ----------------------------------------------------------------------------

class AnEarlierSettingsFolderIsKept(_Env):

    def setUp(self):
        super().setUp()
        if os.path.exists(os.path.join(ROOT, "config_data")):
            self.skipTest("the checkout has a config_data folder, which "
                          "default_config_dir prefers")
        os.environ.pop("APPDATA")
        self.reload()
        self.earlier = os.path.join(self.xdg, "crow-eye")
        self.case = os.path.join(self.tmp, "cases", "SyntheticCase")
        os.makedirs(self.case)

    def keep_only(self, name):
        """The earlier folder holds `name` and nothing else."""
        if name == "global_config.json":
            _write(os.path.join(self.earlier, name), json.dumps({}))
        elif name == "case_history.json":
            maker = os.path.join(self.tmp, "maker")
            self.chm.CaseHistoryManager(config_dir=maker).add_case(
                {"name": "SyntheticCase", "path": self.case})
            os.makedirs(self.earlier, exist_ok=True)
            shutil.copy2(os.path.join(maker, name), os.path.join(self.earlier, name))
        elif name == "eye_config.json":
            _write(os.path.join(self.earlier, name), json.dumps(
                {"integration_type": "local_server", "backend": "ollama",
                 "model_name": "synthetic-pol4", "api_endpoint": "http://127.0.0.1:9"}))
        elif name == "uba_user_rules.json":
            _write(os.path.join(self.earlier, name), json.dumps(
                {"version": 1, "rules": [{"id": "pol4_synthetic_rule",
                                          "title": "Synthetic"}]}))
        self.assertEqual([name], os.listdir(self.earlier), "control")

    def kept(self, name):
        self.keep_only(name)
        got = self.chm.default_config_dir()
        self.assertTrue(_same(got, self.earlier), "an earlier settings folder "
                        "holding only %s is abandoned for %s" % (name, got))

    def test_case_history_alone_keeps_the_folder_and_is_read(self):
        self.kept("case_history.json")
        found = self.chm.CaseHistoryManager().get_case_by_path(self.case)
        self.assertIsNotNone(found, "the case history was not read")

    def test_eye_config_alone_keeps_the_folder_and_is_read(self):
        self.kept("eye_config.json")
        from eye.services import config_manager as eye_config
        self.assertTrue(_same(eye_config.user_config_path(),
                              os.path.join(self.earlier, "eye_config.json")))
        self.assertTrue(eye_config.ConfigManager().is_configured(),
                        "the Eye went back to first-run setup")
        self.assertEqual("synthetic-pol4",
                         eye_config.ConfigManager().load_config().get("model_name"))

    def test_uba_rules_alone_keep_the_folder_and_are_read(self):
        self.kept("uba_user_rules.json")
        from uba.engine import user_rules
        ids = [r.get("id") for r in user_rules.read_file().get("rules", [])]
        self.assertIn("pol4_synthetic_rule", ids, "the UBA rules were not read")

    def test_control_global_config_alone_keeps_the_folder(self):
        self.kept("global_config.json")

    def test_control_no_earlier_folder_means_the_user_folder(self):
        self.assertFalse(os.path.exists(self.earlier), "control")
        got = self.chm.default_config_dir()
        self.assertTrue(_under(got, self.pu.get_user_data_dir()), got)
        self.assertTrue(_under(got, self.local), got)


# ----------------------------------------------------------------------------
# 2. The temp fallback is never a folder someone else made
# ----------------------------------------------------------------------------

class TheTempFolderIsYours(_Env):

    def scenario_c(self):
        os.environ["APPDATA"] = self.block("Roaming")
        os.environ["LOCALAPPDATA"] = self.block("Local")
        os.environ["USERPROFILE"] = os.environ["HOME"] = self.block("home")
        self.reload()

    def seam(self):
        if not hasattr(self.pu, "_owned_by_current_user"):
            self.fail("utils.path_utils has no owner check "
                      "(_owned_by_current_user): a folder another user made "
                      "first is used as the user's own")
        return self.pu._owned_by_current_user

    @unittest.skipUnless(os.name == "nt", "a Windows owner check")
    def test_the_real_owner_check(self):
        check = self.seam()
        mine = os.path.join(self.tmp, "made_by_me")
        os.makedirs(mine)
        self.assertTrue(check(mine), "a folder this process made is not "
                        "seen as the user's own")
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        self.assertFalse(check(system_root), "%s (TrustedInstaller's) is seen "
                         "as the user's own" % system_root)

    def test_a_folder_made_first_by_someone_else_is_not_used(self):
        self.scenario_c()
        stable = self.pu.get_user_data_dir()
        self.assertTrue(_under(stable, self.temp) and "pol4-victim" in
                        os.path.basename(stable), "control: %s" % stable)
        self.assertTrue(os.path.isdir(stable), "control")
        self.seam()

        squatted = os.path.normcase(os.path.abspath(stable))

        def owned(path):
            return os.path.normcase(os.path.abspath(str(path))) != squatted

        picks = []
        for _start in range(2):
            self.reload()
            records = self.records()
            with mock.patch.object(self.pu, "_owned_by_current_user", owned):
                got = self.pu.get_user_data_dir()
            picks.append(got)
            self.assertFalse(_same(got, stable), "the folder someone else "
                             "made first is used: %s" % got)
            self.assertTrue(_under(got, self.temp) and os.path.isdir(got),
                            "the fresh folder is %s" % got)
            self.assertIn("pol4-victim", os.path.basename(got),
                          "the fresh folder is not per-user: %s" % got)
            about = [r for r in records if r.levelno == logging.WARNING
                     and os.path.normcase(stable) in os.path.normcase(r.getMessage())]
            self.assertEqual(1, len(about), "one WARNING names the folder "
                             "it would not use; got %d" % len(about))
        self.assertFalse(_same(picks[0], picks[1]), "the fresh folder's name "
                         "is predictable: %s twice" % picks[0])

    def test_control_your_own_folder_is_used(self):
        self.scenario_c()
        got = self.pu.get_user_data_dir()
        self.assertTrue(_under(got, self.temp) and "pol4-victim" in os.path.basename(got))


if __name__ == "__main__":
    unittest.main()
