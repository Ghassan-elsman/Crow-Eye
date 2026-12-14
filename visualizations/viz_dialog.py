"""Visualization window.

Hosts the react-viz Single-Page App inside a QWebEngineView and exposes the
Python VizBridge over a QWebChannel - the same shape as
`timeline/timeline_dialog.py`. The first visualization is the SRUM activity
contribution chart.
"""

import os
import logging

from PyQt5.QtCore import Qt, QUrl
from PyQt5.QtWidgets import QDialog, QVBoxLayout, QMessageBox
from PyQt5.QtWebChannel import QWebChannel

from visualizations.viz_bridge import VizBridge
from visualizations import web_host

logger = logging.getLogger(__name__)

# The provider a SRUM tab maps to, translated into the metric the chart opens on.
PROVIDER_METRIC = {
    "application_usage": "execution",
    "network_data": "network",
    "network_connectivity": "network",
    "energy": "execution",
    "app_timeline": "presence",
}


class VizDialog(QDialog):
    """A maximised window that renders the React chart app for the current case."""

    def __init__(self, parent=None, focus_provider=None):
        super().__init__(parent)
        self.main_window = parent
        self.focus_provider = focus_provider
        self.web_view = None
        self.web_channel = None
        self.bridge = None
        try:
            self.case_directory = self._get_case_directory()
            self._init_ui()
            self._setup_bridge()
            self._load_react_app()
        except Exception as e:
            logger.error(f"Failed to open visualization: {e}")
            QMessageBox.critical(self, "Visualization", f"Could not open the chart:\n{e}")

    # ---- case directory (same lookup as TimelineDialog) -------------------
    def _get_case_directory(self) -> str:
        ui = getattr(self.main_window, "ui", None)
        for holder in (ui, self.main_window):
            paths = getattr(holder, "case_paths", None)
            if isinstance(paths, dict):
                art = paths.get("artifacts_dir")
                if art and os.path.exists(art):
                    return art
        # Fall back gracefully: the bridge shows an empty-state if there is no db.
        return ""

    def _init_ui(self):
        self.setWindowTitle("SRUM Activity - Visualization")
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
        self.web_view = web_host.make_web_view(self, "viz", web_host.DASHBOARD_BACKGROUND)
        layout.addWidget(self.web_view)
        # Built and styled before it is shown: it opens maximized on the
        # caller's single show(). It used to be shown first and then styled
        # and filled, so it appeared empty and repainted as each part came.
        self.setWindowState(self.windowState() | Qt.WindowMaximized)

    def _setup_bridge(self):
        self.web_channel = QWebChannel(self.web_view.page())
        self.bridge = VizBridge(self.case_directory, parent=self)
        self.web_channel.registerObject("bridge", self.bridge)
        self.web_view.page().setWebChannel(self.web_channel)

    def _load_react_app(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        build = os.path.join(base_dir, "react-viz", "dist", "index.html")
        if not os.path.exists(build):
            self.web_view.setHtml(_missing_build_html(build))
            return
        url = QUrl.fromLocalFile(build)
        metric = PROVIDER_METRIC.get(self.focus_provider or "", "execution")
        url.setFragment(f"metric={metric}")
        logger.info(f"Loading react-viz: {url.toString()}")
        self.web_view.load(url)


def _missing_build_html(path: str) -> str:
    return f"""
    <html><body style="background:#020617;color:#f8fafc;font-family:'Barlow Semi Condensed','Bahnschrift','Segoe UI',sans-serif;
        display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;">
      <div>
        <h2 style="color:#f43f5e;">Visualization build missing</h2>
        <p>The chart's React build was not found.</p>
        <code style="background:#0f172a;padding:4px 8px;border-radius:4px;font-size:12px;">{path}</code>
        <p style="color:#94a3b8;margin-top:18px;">Ensure Node.js is installed and restart Crow-Eye,
        or run <code>npm install &amp;&amp; npm run build</code> in visualizations/react-viz/.</p>
      </div>
    </body></html>
    """
