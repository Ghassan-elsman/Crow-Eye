"""D152-FLICKER: how the Timeline and the seven chart windows open.

- The web view is painted the page's own background before anything loads
  (it painted white until the page's first frame).
- The window is built, styled and filled before it is shown, and is not
  shown by its constructor: the caller's single show() opens it maximized.
- A lower minimum size, so the window fits a 1366x768 screen.
- The page's console and a render-process crash go to Crow-Eye's log.
- The Timeline has one loading screen (the page's); nothing is left covering
  the window when the page fails to load.
- CROW_EYE_WEB_SOFTWARE=1 adds software-rendering flags, keeping the flags
  already set; off by default.

No real web view is built: QtWebEngine cannot create a page under the
offscreen platform on Windows. web_host's view and page classes are replaced
by recording fakes, so make_web_view and every dialog run their real code.
"""
import importlib
import inspect
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PyQt5 import QtWidgets  # noqa: E402
from PyQt5.QtCore import QObject, Qt, pyqtSignal  # noqa: E402
import PyQt5.QtWebEngineWidgets  # noqa: F401,E402  (before the QApplication)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

from visualizations import web_host  # noqa: E402
from utils import web_rendering  # noqa: E402

EVENTS = []


class FakePage(QObject):
    def __init__(self, name, parent=None):
        super().__init__(parent)
        self.name = name

    def setBackgroundColor(self, colour):
        EVENTS.append(("background", colour.name()))

    def setWebChannel(self, channel):
        EVENTS.append(("channel", None))

    def runJavaScript(self, *args):
        pass


class FakeView(QtWidgets.QWidget):
    loadFinished = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page = None

    def setPage(self, page):
        self._page = page

    def page(self):
        return self._page

    def load(self, url):
        EVENTS.append(("load", url.toString()))

    def setHtml(self, html, *args):
        EVENTS.append(("load", "html"))


DASHBOARDS = [
    ("aiagents_dialog", "AiAgentsDialog"),
    ("browser_dialog", "BrowserVizDialog"),
    ("lnkjl_dialog", "LnkJlDialog"),
    ("mftusn_dialog", "MftUsnDialog"),
    ("prefetch_dialog", "PrefetchDialog"),
    ("shellitems_dialog", "ShellItemsDialog"),
    ("viz_dialog", "VizDialog"),
]


class _Main(QtWidgets.QWidget):
    """Crow-Eye's main window as far as the dialogs look at it."""

    def __init__(self, artifacts):
        super().__init__()
        self.ui = type("UI", (), {"case_paths": {"artifacts_dir": artifacts}})()


class _Patched(unittest.TestCase):
    def setUp(self):
        EVENTS.clear()
        self.artifacts = tempfile.mkdtemp(prefix="d152flicker_")
        patches = [
            mock.patch.object(web_host, "QWebEngineView", FakeView),
            mock.patch.object(web_host, "LoggingWebEnginePage", FakePage),
            mock.patch.object(QtWidgets.QMessageBox, "critical", staticmethod(lambda *a, **k: None)),
            mock.patch.object(QtWidgets.QMessageBox, "warning", staticmethod(lambda *a, **k: None)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.main = _Main(self.artifacts)

    def check_window(self, dlg, background):
        self.assertIsInstance(dlg.web_view, FakeView, "built by web_host.make_web_view")
        kinds = [k for k, _ in EVENTS]
        self.assertIn("background", kinds)
        self.assertIn("load", kinds)
        self.assertLess(kinds.index("background"), kinds.index("load"),
                        "background colour set before anything loads")
        self.assertEqual(dict(EVENTS)["background"], background)
        # Not shown by its constructor; the caller's show() opens it maximized.
        self.assertFalse(dlg.isVisible())
        self.assertTrue(dlg.windowState() & Qt.WindowMaximized)
        self.assertLessEqual(dlg.minimumWidth(), 900)
        self.assertLessEqual(dlg.minimumHeight(), 600)
        self.assertGreaterEqual(dlg.minimumWidth(), 800)
        self.assertGreaterEqual(dlg.minimumHeight(), 500)
        self.assertFalse(dlg.web_view.isHidden(), "the view is never hidden behind an overlay")


class DashboardWindows(_Patched):
    def test_each_dashboard(self):
        for module, cls in DASHBOARDS:
            with self.subTest(module):
                EVENTS.clear()
                mod = importlib.import_module("visualizations." + module)
                dlg = getattr(mod, cls)(self.main)
                try:
                    self.check_window(dlg, web_host.DASHBOARD_BACKGROUND)
                finally:
                    dlg.deleteLater()

    def test_no_dialog_builds_its_own_view_or_shows_itself(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for module, _ in DASHBOARDS:
            with self.subTest(module):
                src = open(os.path.join(here, module + ".py"), encoding="utf-8").read()
                self.assertNotIn("QWebEngineView(", src)
                self.assertNotIn("showMaximized()", src)
                self.assertIn("web_host.make_web_view(", src)


class TimelineWindow(_Patched):
    def setUp(self):
        super().setUp()
        from timeline import timeline_dialog
        self.td = timeline_dialog
        # The page's build (timeline/react-timeline/dist/index.html) is not
        # tracked by git, so a fresh worktree has none: the dialog then shows
        # its "build missing" page and never loads. These tests are about the
        # window, not the build, so the build reads as present (D152-PERF).
        real_exists = os.path.exists

        def exists(path):
            p = str(path).replace("\\", "/")
            return True if p.endswith("react-timeline/dist/index.html") else real_exists(path)
        p = mock.patch.object(timeline_dialog.os.path, "exists", side_effect=exists)
        p.start()
        self.addCleanup(p.stop)

    def test_opens_like_the_dashboards(self):
        dlg = self.td.TimelineDialog(self.main)
        try:
            self.check_window(dlg, web_host.TIMELINE_BACKGROUND)
        finally:
            dlg.deleteLater()

    def test_one_loading_screen_only(self):
        dlg = self.td.TimelineDialog(self.main)
        try:
            from timeline.utils.loading_indicator import LoadingOverlay
            self.assertEqual(dlg.findChildren(LoadingOverlay), [])
            self.assertFalse(hasattr(dlg, "loading_overlay"))
        finally:
            dlg.deleteLater()

    def test_a_failed_load_leaves_nothing_covering_the_window(self):
        dlg = self.td.TimelineDialog(self.main)
        try:
            with mock.patch.object(dlg.error_handler, "handle_error") as handled, \
                    self.assertLogs(self.td.logger, logging.ERROR):
                dlg.web_view.loadFinished.emit(False)
            handled.assert_called_once()
            self.assertFalse(dlg.web_view.isHidden())
            self.assertEqual([w for w in dlg.findChildren(QtWidgets.QWidget)
                              if w is not dlg.web_view and w.parent() is dlg and not w.isHidden()], [])
        finally:
            dlg.deleteLater()

    def test_a_good_load_changes_nothing(self):
        dlg = self.td.TimelineDialog(self.main)
        try:
            with mock.patch.object(dlg.error_handler, "handle_error") as handled:
                dlg.web_view.loadFinished.emit(True)
            handled.assert_not_called()
            self.assertFalse(dlg.web_view.isHidden())
        finally:
            dlg.deleteLater()

    def test_no_instance_assigned_console_hook(self):
        src = inspect.getsource(self.td)
        self.assertNotIn("javaScriptConsoleMessage =", src)


class MakeWebView(unittest.TestCase):
    def test_page_set_then_background(self):
        calls = []

        class View(FakeView):
            def setPage(self, page):
                calls.append("setPage")
                super().setPage(page)

            def setContextMenuPolicy(self, policy):
                calls.append(("menu", policy))

        class Page(FakePage):
            def setBackgroundColor(self, colour):
                calls.append(("background", colour.name()))

        with mock.patch.object(web_host, "QWebEngineView", View), \
                mock.patch.object(web_host, "LoggingWebEnginePage", Page):
            view = web_host.make_web_view(None, "viz", "#0a1028")
        self.assertEqual(calls, ["setPage", ("background", "#0a1028"), ("menu", Qt.NoContextMenu)])
        self.assertEqual(view.page().name, "viz")

    def test_backgrounds_match_the_pages(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        css = open(os.path.join(root, "timeline", "react-timeline", "src", "styles", "timeline.css"),
                   encoding="utf-8").read().lower()
        self.assertIn(web_host.TIMELINE_BACKGROUND, css)
        for name in ("viz", "prefetch"):
            html = open(os.path.join(root, "visualizations", "react-" + name, "index.html"),
                        encoding="utf-8").read().lower()
            self.assertIn(web_host.DASHBOARD_BACKGROUND, html)


class ConsolePage(unittest.TestCase):
    """LoggingWebEnginePage's handlers, called on a stand-in (a real page
    needs a web engine profile the offscreen platform cannot give)."""

    def setUp(self):
        self.page = type("P", (), {"_name": "timeline"})()

    def test_is_a_web_engine_page_overriding_the_virtual(self):
        cls = web_host.LoggingWebEnginePage
        self.assertTrue(issubclass(cls, PyQt5.QtWebEngineWidgets.QWebEnginePage))
        self.assertIn("javaScriptConsoleMessage", cls.__dict__)
        self.assertIn("renderProcessTerminated.connect", inspect.getsource(cls.__init__))

    def test_console_levels_map_to_log_levels(self):
        fn = web_host.LoggingWebEnginePage.javaScriptConsoleMessage
        with self.assertLogs(web_host.logger, logging.DEBUG) as got:
            fn(self.page, 2, "TypeError: x is undefined", 12, "file:///C:/app/dist/index.html")
            fn(self.page, 1, "slow", 3, "")
            fn(self.page, 0, "hello", 1, "")
        self.assertEqual([r.levelno for r in got.records], [logging.ERROR, logging.WARNING, logging.DEBUG])
        self.assertIn("[timeline page] TypeError: x is undefined (index.html:12)", got.output[0])

    def test_a_huge_message_is_cut(self):
        with self.assertLogs(web_host.logger, logging.ERROR) as got:
            web_host.LoggingWebEnginePage.javaScriptConsoleMessage(self.page, 2, "x" * 50000, 1, "")
        self.assertLess(len(got.records[0].getMessage()), 2300)
        self.assertIn("(50000 characters)", got.records[0].getMessage())

    def test_render_process_end_is_logged_with_status_and_exit_code(self):
        fn = web_host.LoggingWebEnginePage._on_render_process_terminated
        with self.assertLogs(web_host.logger, logging.INFO) as got:
            fn(self.page, PyQt5.QtWebEngineWidgets.QWebEnginePage.CrashedTerminationStatus, -1073741819)
            fn(self.page, 0, 0)
        self.assertEqual(got.records[0].levelno, logging.ERROR)
        self.assertIn("crashed (status 2), exit code -1073741819", got.output[0])
        self.assertEqual(got.records[1].levelno, logging.INFO)
        self.assertIn("normal (status 0), exit code 0", got.output[1])


class AsyncRunning(unittest.TestCase):
    """The page asks asyncRunning(id) before it gives a slow call up."""

    def test_true_while_running_false_once_answered_or_unknown(self):
        import json
        import time
        from PyQt5.QtCore import QEventLoop, QTimer, pyqtSlot
        from visualizations.async_bridge import AsyncBridge

        class Slow(AsyncBridge):
            @pyqtSlot(str, result=str)
            def getSlow(self, args_json):
                time.sleep(0.4)
                return json.dumps({"ok": 1})

        bridge = Slow()
        answers = []
        bridge.asyncResult.connect(lambda rid, payload: answers.append(rid))
        self.assertFalse(bridge.asyncRunning("never-sent"))
        bridge.callAsync("getSlow", "r1", "[]")
        self.assertTrue(bridge.asyncRunning("r1"))
        deadline = time.time() + 10
        while not answers and time.time() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec_()
        self.assertEqual(answers, ["r1"])
        self.assertFalse(bridge.asyncRunning("r1"))
        # a refused call (not a getter) is answered at once and never "running"
        bridge.callAsync("openSomething", "r2", "[]")
        self.assertFalse(bridge.asyncRunning("r2"))


class SoftwareRendering(unittest.TestCase):
    def test_off_by_default_changes_nothing(self):
        env = {"QTWEBENGINE_CHROMIUM_FLAGS": "--no-sandbox"}
        self.assertFalse(web_rendering.apply_software_rendering(env, setting=False))
        self.assertEqual(env, {"QTWEBENGINE_CHROMIUM_FLAGS": "--no-sandbox"})
        env = {}
        self.assertFalse(web_rendering.apply_software_rendering(env, setting=False))
        self.assertEqual(env, {})
        for off in ("0", "", "no", "false", "off"):
            env = {"CROW_EYE_WEB_SOFTWARE": off}
            self.assertFalse(web_rendering.apply_software_rendering(env, setting=False), off)
            self.assertNotIn("QTWEBENGINE_CHROMIUM_FLAGS", env)

    def test_on_appends_keeping_existing_flags(self):
        for on in ("1", "true", "YES", " on "):
            env = {"CROW_EYE_WEB_SOFTWARE": on, "QTWEBENGINE_CHROMIUM_FLAGS": "--no-sandbox --lang=en"}
            self.assertTrue(web_rendering.apply_software_rendering(env, setting=False), on)
            self.assertEqual(env["QTWEBENGINE_CHROMIUM_FLAGS"],
                             "--no-sandbox --lang=en --disable-gpu --disable-gpu-compositing")

    def test_on_without_flags_and_never_twice(self):
        env = {"CROW_EYE_WEB_SOFTWARE": "1"}
        web_rendering.apply_software_rendering(env, setting=False)
        self.assertEqual(env["QTWEBENGINE_CHROMIUM_FLAGS"], "--disable-gpu --disable-gpu-compositing")
        web_rendering.apply_software_rendering(env, setting=False)
        self.assertEqual(env["QTWEBENGINE_CHROMIUM_FLAGS"], "--disable-gpu --disable-gpu-compositing")
        env = {"CROW_EYE_WEB_SOFTWARE": "1", "QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu"}
        web_rendering.apply_software_rendering(env, setting=False)
        self.assertEqual(env["QTWEBENGINE_CHROMIUM_FLAGS"], "--disable-gpu --disable-gpu-compositing")

    def test_crow_eye_applies_it_before_the_qapplication(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        src = open(os.path.join(root, "Crow Eye.py"), encoding="utf-8").read()
        main = src[src.index("    _prepare_linux_webengine()\n"):]
        applied = main.index("apply_software_rendering")
        self.assertLess(applied, main.index("QtWidgets.QApplication(_app_argv)"))
        self.assertIn("_web_software(argv=sys.argv)", main)

    def test_the_elevated_relaunch_carries_the_switch(self):
        """ShellExecuteW runas starts the elevated copy without this process's
        environment: CROW_EYE_WEB_SOFTWARE goes over as an argument."""
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        src = open(os.path.join(root, "Crow Eye.py"), encoding="utf-8").read()
        elevate = src[src.index("if not ctypes.windll.shell32.IsUserAnAdmin():"):src.index('"runas"')]
        self.assertIn("relaunch_args", elevate)
        self.assertIn("sys.argv[1:] + _relaunch_extra", elevate)
        self.assertEqual(web_rendering.relaunch_args({"CROW_EYE_WEB_SOFTWARE": "1"}),
                         ["--crow-eye-web-software"])
        self.assertEqual(web_rendering.relaunch_args({}), [])
        self.assertEqual(web_rendering.relaunch_args({"CROW_EYE_WEB_SOFTWARE": "0"}), [])

    def test_the_argument_turns_it_on(self):
        env = {}
        self.assertTrue(web_rendering.apply_software_rendering(
            env, argv=["Crow Eye.exe", "--crow-eye-web-software"], setting=False))
        self.assertEqual(env["QTWEBENGINE_CHROMIUM_FLAGS"], "--disable-gpu --disable-gpu-compositing")
        env = {}
        self.assertFalse(web_rendering.apply_software_rendering(env, argv=["Crow Eye.exe"], setting=False))
        self.assertEqual(env, {})

    def test_the_setting_value_turns_it_on(self):
        for on in (True, "true", "1"):
            env = {}
            self.assertTrue(web_rendering.apply_software_rendering(env, setting=on), on)
            self.assertIn("--disable-gpu", env["QTWEBENGINE_CHROMIUM_FLAGS"])
        for off in (False, None, "", "0", "false"):
            env = {}
            self.assertFalse(web_rendering.apply_software_rendering(env, argv=[], setting=off or False), off)
            self.assertEqual(env, {})

    def test_the_setting_is_read_from_the_per_user_global_config(self):
        """read_setting() reads "web_software_rendering" from global_config.json
        in default_config_dir() - %APPDATA%\\CrowEye\\config - never a folder
        in the working directory."""
        import json
        appdata = tempfile.mkdtemp(prefix="d152flicker_appdata_")
        with mock.patch.dict(os.environ, {"APPDATA": appdata}):
            from config.case_history_manager import default_config_dir
            cfg = default_config_dir()
            self.assertTrue(os.path.normcase(os.path.abspath(cfg)).startswith(
                os.path.normcase(os.path.abspath(appdata))), cfg)
            self.assertFalse(web_rendering.read_setting())          # no file: off
            os.makedirs(cfg, exist_ok=True)
            path = os.path.join(cfg, "global_config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"web_software_rendering": True, "other": 1}, fh)
            self.assertTrue(web_rendering.read_setting())
            env = {}
            self.assertTrue(web_rendering.apply_software_rendering(env, argv=[]))
            self.assertEqual(env["QTWEBENGINE_CHROMIUM_FLAGS"], "--disable-gpu --disable-gpu-compositing")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"web_software_rendering": False}, fh)
            self.assertFalse(web_rendering.read_setting())
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertFalse(web_rendering.read_setting())        # unreadable: off


if __name__ == "__main__":
    unittest.main()
