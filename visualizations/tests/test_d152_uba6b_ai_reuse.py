"""Round D152-UBA6B: the AI Agents window, closed, is shown again while the
case is the one it was built for and none of its databases changed; any
other window is retired (hidden and deleted) before a new one is built, so
closed windows no longer stay alive hidden, one per open. Closing it makes
the main window active again.

No real web view is built (QtWebEngine cannot make a page under the
offscreen platform): web_host's view and page are recording fakes, as in
test_d152_flicker."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PyQt5 import QtWidgets  # noqa: E402
from PyQt5.QtCore import QEvent, QObject, Qt, pyqtSignal  # noqa: E402
import PyQt5.QtWebEngineWidgets  # noqa: F401,E402  (before the QApplication)

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)

from visualizations import web_host  # noqa: E402
from visualizations import aiagents_dialog  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakePage(QObject):
    def __init__(self, name, parent=None):
        super().__init__(parent)

    def setBackgroundColor(self, colour):
        pass

    def setWebChannel(self, channel):
        pass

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
        pass

    def setHtml(self, html, *args):
        pass


class _Main(QtWidgets.QWidget):
    def __init__(self, artifacts):
        super().__init__()
        self.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.ui = type("UI", (), {"case_paths": {"artifacts_dir": artifacts}})()


def _db(folder, name="ai_agents.db", table="t"):
    conn = sqlite3.connect(os.path.join(folder, name))
    conn.execute("CREATE TABLE IF NOT EXISTS %s (x)" % table)
    conn.commit()
    conn.close()


def _deleted(obj):
    try:
        obj.objectName()
        return False
    except RuntimeError:
        return True


class AiWindowReuse(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(web_host, "QWebEngineView", FakeView),
                  mock.patch.object(web_host, "LoggingWebEnginePage", FakePage),
                  mock.patch.object(QtWidgets.QMessageBox, "critical", staticmethod(lambda *a, **k: None))):
            p.start()
            self.addCleanup(p.stop)
        self.case = tempfile.mkdtemp(prefix="d152uba6b_")
        self.addCleanup(shutil.rmtree, self.case, True)
        _db(self.case)
        self.main = _Main(self.case)
        self.addCleanup(self.main.deleteLater)

    def window(self):
        dlg = aiagents_dialog.AiAgentsDialog(self.main)
        dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
        return dlg

    def flush_deletes(self):
        APP.sendPostedEvents(None, QEvent.DeferredDelete)
        APP.processEvents()

    def test_shown_again_while_the_case_and_its_databases_are_unchanged(self):
        dlg = self.window()
        self.assertTrue(dlg.can_show_again())
        dlg.show()
        dlg.close()
        self.assertTrue(dlg.can_show_again(), "closed is hidden, not gone")
        dlg.setWindowState(Qt.WindowMinimized)
        dlg.show_again()
        self.assertTrue(dlg.isVisible())
        self.assertFalse(dlg.windowState() & Qt.WindowMinimized)
        dlg.retire()

    def test_not_shown_again_once_a_database_of_the_case_changed(self):
        dlg = self.window()
        _db(self.case, table="more")
        self.assertFalse(dlg.can_show_again())
        dlg.retire()

    def test_not_shown_again_once_a_database_is_added(self):
        dlg = self.window()
        _db(self.case, name="prefetch_data.db")
        self.assertFalse(dlg.can_show_again())
        dlg.retire()

    def test_not_shown_again_for_another_case_or_none(self):
        dlg = self.window()
        other = tempfile.mkdtemp(prefix="d152uba6b_other_")
        self.addCleanup(shutil.rmtree, other, True)
        _db(other)
        self.main.ui.case_paths = {"artifacts_dir": other}
        self.assertFalse(dlg.can_show_again())
        self.main.ui.case_paths = {}
        self.assertFalse(dlg.can_show_again())
        dlg.retire()

    def test_a_window_that_did_not_build_is_never_shown_again(self):
        dlg = self.window()
        dlg._state = None
        self.assertFalse(dlg.can_show_again())
        dlg.retire()

    def test_retire_hides_and_deletes_and_a_deleted_window_is_not_shown_again(self):
        dlg = self.window()
        dlg.show()
        dlg.retire()
        self.assertFalse(dlg.isVisible())
        self.flush_deletes()
        self.assertTrue(_deleted(dlg))
        self.assertFalse(dlg.can_show_again())
        dlg.retire()  # a second retire of a deleted window is harmless

    def test_closing_it_makes_the_main_window_active_again(self):
        self.main.show()
        dlg = self.window()
        dlg.show()
        with mock.patch.object(self.main, "activateWindow") as activate:
            dlg.close()
        activate.assert_called_once_with()
        dlg.retire()

    def test_the_opener_shows_the_kept_window_or_retires_it_first(self):
        src = open(os.path.join(ROOT, "Crow Eye.py"), encoding="utf-8").read()
        start = src.index("    def open_aiagents_dialog(self):")
        body = src[start:src.index("\n    def ", start + 10)]
        kept, again, retire, new = (body.index(s) for s in (
            "kept.can_show_again()", "kept.show_again()", "kept.retire()",
            "self._aiagents_dialog = AiAgentsDialog(self.main_window)"))
        self.assertLess(kept, again)
        self.assertLess(again, retire)
        self.assertLess(retire, new)


if __name__ == "__main__":
    unittest.main()
