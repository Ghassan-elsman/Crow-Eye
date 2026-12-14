"""Shell Items ("user navigation & MRU") visualization window.

Hosts the react-shellitems SPA in a QWebEngineView over a QWebChannel - same
shape as visualizations/prefetch_dialog.py.
"""

import os
import logging

from PyQt5.QtCore import Qt, QUrl
from PyQt5.QtWidgets import QDialog, QVBoxLayout, QMessageBox
from PyQt5.QtWebChannel import QWebChannel

from visualizations.shellitems_bridge import ShellItemsBridge
from visualizations import web_host

logger = logging.getLogger(__name__)


class ShellItemsDialog(QDialog):
    """A maximised window that renders the Shell Items React chart app."""

    def __init__(self, parent=None, focus_source=""):
        super().__init__(parent)
        self.main_window = parent
        # The source whose table's Charts button opened this (pre-selected).
        self.focus_source = focus_source or ""
        self.web_view = None
        self.web_channel = None
        self.bridge = None
        try:
            self.case_directory = self._get_case_directory()
            self._init_ui()
            self._setup_bridge()
            self._load_react_app()
        except Exception as e:
            logger.error(f"Failed to open Shell Items visualization: {e}")
            QMessageBox.critical(self, "Visualization", f"Could not open the chart:\n{e}")

    def _get_case_directory(self) -> str:
        ui = getattr(self.main_window, "ui", None)
        for holder in (ui, self.main_window):
            paths = getattr(holder, "case_paths", None)
            if isinstance(paths, dict):
                art = paths.get("artifacts_dir")
                if art and os.path.exists(art):
                    return art
        return ""

    def _init_ui(self):
        self.setWindowTitle("User Activity - Shell Items & Registry")
        # Fits a 1366x768 screen's work area; 1100x720 plus the title bar
        # did not.
        self.setMinimumSize(900, 600)
        self.setWindowFlags(
            Qt.Window | Qt.WindowMinimizeButtonHint
            | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint)
        # Owned windows get no taskbar button on Windows, whatever their title
        # says - so a minimized Crow-Eye window had nowhere to show its name.
        # See CrowEyeStyles.give_window_a_taskbar_button for the measurements.
        try:
            from styles import CrowEyeStyles as _CES
            _CES.give_window_a_taskbar_button(self)
        except Exception:
            pass
        self.setStyleSheet("QDialog { background-color: #0a1028; }")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # Painted the page's own navy before anything loads (a view paints
        # white until the page's first frame), with the page's console and a
        # render-process crash written to the log (web_host.make_web_view).
        self.web_view = web_host.make_web_view(self, "shellitems", web_host.DASHBOARD_BACKGROUND)
        layout.addWidget(self.web_view)
        # Built and styled before it is shown: it opens maximized on the
        # caller's single show(). It used to be shown first and then styled
        # and filled, so it appeared empty and repainted as each part came.
        self.setWindowState(self.windowState() | Qt.WindowMaximized)

    def set_focus(self, source: str):
        """Re-focus this window on another source (a second Charts click).

        The dashboard is one window: every user-activity source on one
        timeline, the clicked one highlighted. Clicking another table's Charts
        button used to open a second window filtered to that table alone.
        """
        import json as _json
        self.focus_source = source or ""
        if self.bridge is not None:
            from visualizations.shellitems_bridge import SOURCES
            self.bridge.focus_source = self.focus_source if self.focus_source in SOURCES else ""
        if self.web_view is not None:
            self.web_view.page().runJavaScript(
                "window.__crowFocus && window.__crowFocus(%s)" % _json.dumps(self.focus_source))
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _setup_bridge(self):
        self.web_channel = QWebChannel(self.web_view.page())
        self.bridge = ShellItemsBridge(self.case_directory, parent=self,
                                       focus_source=self.focus_source)
        self.web_channel.registerObject("bridge", self.bridge)
        self.web_view.page().setWebChannel(self.web_channel)

    def _load_react_app(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        build = os.path.join(base_dir, "react-shellitems", "dist", "index.html")
        if not os.path.exists(build):
            self.web_view.setHtml(_missing_build_html(build))
            return
        url = QUrl.fromLocalFile(build)
        logger.info(f"Loading react-shellitems: {url.toString()}")
        self.web_view.load(url)


def _missing_build_html(path: str) -> str:
    return f"""
    <html><body style="background:#0a1028;color:#f8fafc;font-family:'Barlow Semi Condensed','Bahnschrift','Segoe UI',sans-serif;
        display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;">
      <div>
        <h2 style="color:#f43f5e;">Visualization build missing</h2>
        <p>The Shell Items chart's React build was not found.</p>
        <code style="background:#0f172a;padding:4px 8px;border-radius:4px;font-size:12px;">{path}</code>
        <p style="color:#94a3b8;margin-top:18px;">Ensure Node.js is installed and restart Crow-Eye,
        or run <code>npm install &amp;&amp; npm run build</code> in visualizations/react-shellitems/.</p>
      </div>
    </body></html>
    """
