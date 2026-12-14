"""D152-POLISH6: case configs live in the per-user folder, never the working
folder.

The EXE tester found cases/templates/templates.json and cases/archive beside
CrowEye.exe. The MSI shortcut's working folder is the install folder and the
app runs elevated, so the case services' relative "cases" default
(CaseConfigurationManager() at startup, and the file, case-specific and
integration services under it) landed in Program Files.

The default is now config_manager.resolve_cases_directory(): the configs
folder's cases/, the folder IntegratedConfigurationManager.case_configs_dir
and path_utils.migrate_legacy_user_data (<exe>\\cases -> configs\\cases)
already use. Installed, that is %APPDATA%\\CrowEye\\configs\\cases.

The frozen app is simulated as in D152-POLISH item 7: sys.frozen,
sys.executable in <tmp>/Program Files/CrowEye, sys._MEIPASS at its
_internal, APPDATA/LOCALAPPDATA in a temporary user folder, and the working
folder set to the install folder. Synthetic data only.
"""
import gc
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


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


def _same(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == \
        os.path.normcase(os.path.abspath(str(b)))


class CaseConfigsArePerUserInTheInstalledApp(unittest.TestCase):

    def setUp(self):
        # Imported before sys.frozen is set, so no import runs "frozen".
        import utils.path_utils  # noqa: F401
        import correlation_engine.config.config_manager  # noqa: F401
        import correlation_engine.config.integrated_configuration_manager  # noqa: F401
        import correlation_engine.config._case_coordinator_service  # noqa: F401
        import correlation_engine.integration.weighted_scoring_integration  # noqa: F401
        import correlation_engine.config.semantic_mapping  # noqa: F401
        import correlation_engine.gui.pipeline_builder  # noqa: F401
        import correlation_engine.gui.execution_control  # noqa: F401
        import config.case_history_manager  # noqa: F401
        import eye.services.config_manager  # noqa: F401
        import eye.services.report_engine  # noqa: F401
        import eye.bridge.eye_bridge  # noqa: F401
        import eye.ui.hitl_dialogs  # noqa: F401

        self.tmp = tempfile.mkdtemp(prefix="d152pol6_")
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
        # The MSI shortcut's working folder is the install folder.
        os.chdir(self.install)
        self.expected = os.path.join(self.roaming, "CrowEye", "configs", "cases")

    def written_in_install(self):
        return sorted(_tree(self.install) - self.before)

    def test_startup_case_configuration_manager_is_per_user(self):
        from correlation_engine.config._case_coordinator_service import (
            CaseConfigurationManager)
        manager = CaseConfigurationManager()  # as Crow Eye.py's startup does
        self.assertEqual([], self.written_in_install(), "the startup case "
                         "configuration manager wrote into the install folder")
        self.assertTrue(manager.cases_dir.is_absolute())
        self.assertTrue(_same(manager.cases_dir, self.expected),
                        "case configs live in %s"
                        % os.path.relpath(str(manager.cases_dir), self.tmp))
        for sub in (manager.case_manager, manager.file_manager,
                    manager.integration, manager.integration.case_config_manager,
                    manager.integration.file_manager):
            self.assertTrue(_same(sub.cases_dir, self.expected),
                            "%s uses %s" % (type(sub).__name__, sub.cases_dir))
        # What the EXE tester found beside CrowEye.exe now lands per-user.
        self.assertTrue(os.path.isfile(os.path.join(
            self.expected, "templates", "templates.json")))
        self.assertTrue(os.path.isdir(os.path.join(self.expected, "archive")))

    def test_opening_a_case_writes_per_user(self):
        from correlation_engine.config._case_coordinator_service import (
            CaseConfigurationManager)
        manager = CaseConfigurationManager()
        manager.switch_to_case("POL6-CASE", auto_create=True)
        live = manager.create_live_acquisition_directory("POL6-CASE")
        self.assertTrue(live and _under(live, self.expected),
                        "the live_acquisition folder is %s" % live)
        self.assertEqual(live, manager.get_live_acquisition_path("POL6-CASE"))
        self.assertTrue(os.path.isdir(os.path.join(self.expected, "POL6-CASE")))
        self.assertEqual([], self.written_in_install(), "opening a case wrote "
                         "into the install folder")

    def test_each_service_alone_is_per_user(self):
        from correlation_engine.config._case_config_file_service import (
            CaseConfigurationFileManager)
        from correlation_engine.config._case_specific_config_service import (
            CaseSpecificConfigurationManager)
        from correlation_engine.integration.case_specific_configuration_integration import (
            CaseSpecificConfigurationIntegration)
        for cls in (CaseConfigurationFileManager, CaseSpecificConfigurationManager,
                    CaseSpecificConfigurationIntegration):
            svc = cls()
            self.assertTrue(_same(svc.cases_dir, self.expected),
                            "%s() uses %s" % (cls.__name__, svc.cases_dir))
        self.assertEqual([], self.written_in_install())

    def test_one_place_with_the_integrated_manager_and_the_migration(self):
        from correlation_engine.config._case_coordinator_service import (
            CaseConfigurationManager)
        from correlation_engine.config.integrated_configuration_manager import (
            IntegratedConfigurationManager)
        from utils.path_utils import _LEGACY_USER_DATA
        coordinator = CaseConfigurationManager()
        integrated = IntegratedConfigurationManager()
        self.assertTrue(_same(coordinator.cases_dir, integrated.case_configs_dir),
                        "the coordinator and the integrated manager disagree: "
                        "%s vs %s" % (coordinator.cases_dir,
                                      integrated.case_configs_dir))
        # path_utils copies an earlier <exe>\cases to the same folder.
        target = [new for where, old, new in _LEGACY_USER_DATA
                  if where == "exe" and old == "cases"]
        self.assertEqual(1, len(target))
        self.assertTrue(_same(os.path.join(self.roaming, "CrowEye", target[0]),
                              coordinator.cases_dir))
        self.assertEqual([], self.written_in_install())

    def test_case_specific_scoring_weights_are_saved_per_user(self):
        from correlation_engine.config.config_manager import ConfigManager
        from correlation_engine.integration.weighted_scoring_integration import (
            WeightedScoringIntegration, ScoringConfiguration)
        integration = WeightedScoringIntegration(config_manager=ConfigManager())
        integration.case_specific_enabled = True
        self.assertTrue(integration.save_case_specific_scoring_weights(
            "POL6-W", ScoringConfiguration()))
        self.assertTrue(os.path.isfile(os.path.join(
            self.expected, "POL6-W", "scoring_weights.json")))
        self.assertTrue(integration.load_case_specific_scoring_weights("POL6-W"),
                        "the saved weights are read back from the same place")
        self.assertEqual([], self.written_in_install())

    def test_an_explicit_folder_is_used_as_given(self):
        from correlation_engine.config._case_coordinator_service import (
            CaseConfigurationManager)
        own = os.path.join(self.tmp, "own_cases")
        manager = CaseConfigurationManager(cases_directory=own)
        self.assertTrue(_same(manager.cases_dir, own))
        self.assertTrue(os.path.isfile(os.path.join(own, "templates",
                                                    "templates.json")))
        self.assertFalse(os.path.exists(self.expected))
        self.assertEqual([], self.written_in_install())

    # -- D152-POLISH6b: the rest of the same class of bug ----------------------

    def per_user(self, path):
        return _under(path, self.roaming) or _under(path, self.local)

    def test_correlation_output_default_is_per_user(self):
        """No case loaded: the pipeline builder's and the execution panel's
        output folder (and the configs/ Create Feather/Wing make under it)."""
        from correlation_engine.config.config_manager import (
            ConfigManager, resolve_output_directory)
        from correlation_engine.gui.pipeline_builder import PipelineBuilderWidget
        from correlation_engine.gui.execution_control import ExecutionControlWidget
        configs = os.path.join(self.roaming, "CrowEye", "configs")
        default = resolve_output_directory()
        self.assertTrue(_same(default, os.path.join(configs, "output")),
                        "the default output folder is %s" % default)
        for given in (None, "", "  ", "output"):
            self.assertTrue(_same(resolve_output_directory(given), default), repr(given))
        self.assertTrue(_same(resolve_output_directory("runs/one"),
                              os.path.join(configs, "runs", "one")))
        own = os.path.join(self.tmp, "Case", "Correlation", "output")
        self.assertTrue(_same(resolve_output_directory(own), own))

        # The widgets' own helpers, without building a widget.
        self.assertTrue(_same(PipelineBuilderWidget._default_output_dir_text(), default))
        for text in ("output", ""):
            fake = SimpleNamespace(output_dir_input=_Field(text))
            self.assertTrue(_same(PipelineBuilderWidget._output_dir_text(fake), default),
                            "pipeline builder, %r" % text)
        self.assertTrue(_same(ExecutionControlWidget._output_dir_text(
            SimpleNamespace(output_dir_input=_Field("output"))), default))
        self.assertEqual("", ExecutionControlWidget._output_dir_text(
            SimpleNamespace(output_dir_input=_Field("  "))))

        # What Create Feather/Wing does with it.
        configs_dir = Path(PipelineBuilderWidget._default_output_dir_text()) / "configs"
        ConfigManager(str(configs_dir))
        self.assertTrue(os.path.isdir(os.path.join(default, "configs", "feathers")))
        self.assertEqual([], self.written_in_install(), "the correlation output "
                         "went into the install folder")

    def test_eye_report_without_a_case_is_per_user_and_made_on_approval(self):
        import json
        from unittest.mock import patch
        from eye.bridge.eye_bridge import EYEBridge, default_reports_dir
        from eye.services.report_engine import ReportEngine
        reports = default_reports_dir()
        self.assertTrue(self.per_user(reports), "reports go to %s" % reports)
        self.assertTrue(os.path.isabs(reports))

        bridge = EYEBridge(report_engine=ReportEngine(None))
        _ApprovalDialog.approve = False
        _ApprovalDialog.shown = []
        with patch("eye.ui.hitl_dialogs.ReportExportApprovalDialog", _ApprovalDialog):
            out = json.loads(bridge.export_report("markdown"))
        self.assertFalse(out["data"]["approved"])
        self.assertTrue(_under(_ApprovalDialog.shown[0], reports))
        self.assertFalse(os.path.exists(reports), "the reports folder was made "
                         "before the investigator approved")

        _ApprovalDialog.approve = True
        with patch("eye.ui.hitl_dialogs.ReportExportApprovalDialog", _ApprovalDialog):
            out = json.loads(bridge.export_report("markdown"))
        path = out["data"]["file_path"]
        self.assertTrue(path and _under(path, reports) and os.path.isfile(path),
                        "the report was written to %s" % path)
        self.assertEqual([], self.written_in_install())

    def test_semantic_mapping_fallback_is_per_user(self):
        from unittest.mock import patch
        from utils.path_utils import PathUtils
        from correlation_engine.config.semantic_mapping import (
            SemanticMappingManager, _fallback_config_dir)
        configs = os.path.join(self.roaming, "CrowEye", "configs")
        self.assertTrue(_same(_fallback_config_dir(), configs))
        # PathUtils failing sends the manager down its fallback branch.
        with patch.object(PathUtils, "get_app_root", side_effect=RuntimeError("x")):
            manager = SemanticMappingManager()
        self.assertTrue(_same(manager.config_dir, configs),
                        "the fallback is %s" % manager.config_dir)
        # Proof the fallback branch ran: there the defaults are read from the
        # same folder (the normal branch reads them from _MEIPASS).
        self.assertTrue(_same(manager.default_rules_path,
                              os.path.join(configs, "semantic_rules_default.json")))
        self.assertFalse(_under(manager.custom_rules_path, self.bundle))
        self.assertEqual([], self.written_in_install())

    def test_eye_save_config_never_makes_the_shipped_folder(self):
        """save_config made config_dir, which _default_config_dir can give as a
        relative "configs" (no configs folder found): the working folder."""
        from unittest.mock import patch
        import eye.services.config_manager as eye_cfg
        with patch.object(eye_cfg, "_default_config_dir", return_value=Path("configs")), \
                patch.object(eye_cfg.ConfigManager, "validate_config", return_value=None):
            manager = eye_cfg.ConfigManager()
            manager.save_config({"integration_type": "local_server",
                                 "backend": "ollama", "model_name": "pol6"})
        self.assertFalse(os.path.exists(os.path.join(self.install, "configs")),
                         "save_config made a configs folder in the working folder")
        self.assertTrue(self.per_user(manager.config_path))
        self.assertTrue(os.path.isfile(manager.config_path))
        self.assertEqual([], self.written_in_install())


class _Field:
    """Stands in for a QLineEdit: text() only."""

    def __init__(self, text):
        self._text = text

    def text(self):
        return self._text


class _ApprovalDialog:
    """Stands in for ReportExportApprovalDialog: records the path it shows."""
    approve = False
    shown = []

    def __init__(self, parent=None, format_type="html", file_size=0, destination_path=""):
        _ApprovalDialog.shown.append(destination_path)

    def exec_(self):
        return 1 if _ApprovalDialog.approve else 0

    def was_approved(self):
        return _ApprovalDialog.approve


class CaseConfigsFromSourceIgnoreTheWorkingFolder(unittest.TestCase):
    """Run from source, the default is the checkout's configs/cases (the
    accepted source-tree decision), never the working folder. Only the path
    is checked, so the checkout is never written."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="d152pol6_src_")
        self.addCleanup(_remove, self.tmp)
        here = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, here)
        self.assertFalse(getattr(sys, "frozen", False))

    def test_the_default_is_the_configs_folders_cases(self):
        from correlation_engine.config.config_manager import (
            resolve_cases_directory, resolve_config_directory)
        for given in (None, "cases"):
            got = resolve_cases_directory(given)
            self.assertTrue(got.is_absolute(), "%r gives %s" % (given, got))
            self.assertFalse(_under(got, self.tmp), "%r gives the working "
                             "folder's %s" % (given, got))
            self.assertEqual(resolve_config_directory("configs") / "cases", got)
        own = os.path.join(self.tmp, "mine")
        self.assertEqual(Path(own), resolve_cases_directory(own))
        self.assertEqual([], sorted(_tree(self.tmp)))

    def test_a_relative_storage_path_is_under_the_configs_folder(self):
        from correlation_engine.config.config_manager import (
            resolve_case_storage_path, resolve_config_directory)
        rel = os.path.join("cases", "X", "scoring_weights.json")
        got = resolve_case_storage_path(rel)
        self.assertEqual(resolve_config_directory("configs") / rel, got)
        mine = os.path.join(self.tmp, "cfg")
        self.assertEqual(Path(mine) / rel, resolve_case_storage_path(rel, mine))
        absolute = os.path.join(self.tmp, "abs.json")
        self.assertEqual(Path(absolute), resolve_case_storage_path(absolute, mine))
        # A test double's config_dir is not taken for a folder.
        self.assertEqual(got, resolve_case_storage_path(rel, object()))
        # A relative config_dir is anchored in the configs folder, never cwd.
        configs = resolve_config_directory("configs")
        self.assertEqual(configs / rel, resolve_case_storage_path(rel, "configs"))
        self.assertEqual(configs / "cfg" / rel, resolve_case_storage_path(rel, "cfg"))
        self.assertEqual(configs / "cfg" / rel, resolve_case_storage_path(rel, Path("cfg")))
        for config_dir in ("configs", "cfg"):
            self.assertFalse(_under(resolve_case_storage_path(rel, config_dir), self.tmp))
        self.assertEqual([], sorted(_tree(self.tmp)))

    def test_a_relative_output_folder_is_under_the_configs_folder(self):
        from correlation_engine.config.config_manager import (
            resolve_config_directory, resolve_output_directory)
        configs = resolve_config_directory("configs")
        self.assertEqual(configs / "output", resolve_output_directory())
        self.assertEqual(configs / "output", resolve_output_directory("output"))
        self.assertFalse(_under(resolve_output_directory("output"), self.tmp))
        self.assertEqual([], sorted(_tree(self.tmp)))


if __name__ == "__main__":
    unittest.main()
