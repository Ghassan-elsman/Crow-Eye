"""AI Agents visualization window: what the agents ran and changed.

Hosts the react-aiagents SPA in a QWebEngineView over a QWebChannel - same shape as
visualizations/mftusn_dialog.py.

Closing the window hides it, and the next open shows the same window again
while the case is the one it was built for and no database of it has changed
(round D152-UBA6B): a new window built a new web view and loaded the page
again, 1.5-3 s of loading screen for an answer the bridge had in 0.14 s. The
opener (Crow Eye.py open_aiagents_dialog) asks ``can_show_again`` and calls
``show_again``; a window that cannot be shown again is ``retire``d - closed
and deleted - before a new one is built, so closed windows and their web
views no longer pile up hidden for the rest of the session.
"""

import os
import logging

from PyQt5.QtCore import Qt, QUrl
from PyQt5.QtWidgets import QDialog, QVBoxLayout, QMessageBox
from PyQt5.QtWebChannel import QWebChannel

from visualizations.aiagents_bridge import AiAgentsBridge
from visualizations import web_host

logger = logging.getLogger(__name__)


class AiAgentsDialog(QDialog):
    """A maximised window that renders the AI Agents React chart app."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.main_window = parent
        self.web_view = None
        self.web_channel = None
        self.bridge = None
        self._state = None
        try:
            self.case_directory = self._get_case_directory()
            self._init_ui()
            self._setup_bridge()
            self._load_react_app()
            # what the page was built from: the case and its databases
            self._state = self._data_state()
        except Exception as e:
            logger.error(f"Failed to open AI Agents visualization: {e}")
            QMessageBox.critical(self, "Visualization", f"Could not open the chart:\n{e}")

    # ------------------------------------------------------------ reuse
    def _data_state(self):
        """(the case folder, every database's signature): the window shows
        this; any parse, import or re-parse changes it. None when unknown."""
        if not self.case_directory:
            return None
        try:
            from utils import case_cache
            return (os.path.normcase(os.path.abspath(self.case_directory)),
                    repr(sorted(case_cache.signature(self.case_directory).items())))
        except Exception:
            return None

    def can_show_again(self) -> bool:
        """Whether this window, closed, may be shown again as it is: it is
        still there, its page was built, the case loaded now is the one it
        shows, and no database of that case has changed since."""
        try:
            self.objectName()
        except RuntimeError:                # its C++ side was deleted
            return False
        if self.web_view is None or self.bridge is None or self._state is None:
            return False
        try:
            here = self._get_case_directory()
        except Exception:
            return False
        if not here or os.path.normcase(os.path.abspath(here)) != self._state[0]:
            return False
        return self._data_state() == self._state

    def show_again(self):
        """Bring the kept window back as it was left, never minimized."""
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def retire(self):
        """Close and delete a window that will not be shown again: its web
        view, page and bridge go with it (the bridge's queued calls are
        dropped, async_bridge._retire)."""
        try:
            self.hide()
            self.deleteLater()
        except RuntimeError:
            pass

    def closeEvent(self, event):
        """Hidden, kept for the next open. The main window is made the
        active window again, so the next click on it is a click on the
        active window (round D152-UBA6B)."""
        super().closeEvent(event)
        main = self.main_window
        if main is not None:
            try:
                if main.isVisible() and not main.isMinimized():
                    main.activateWindow()
            except RuntimeError:
                pass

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
        self.setWindowTitle("AI Agents - What They Ran and Changed")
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
        self.web_view = web_host.make_web_view(self, "aiagents", web_host.DASHBOARD_BACKGROUND)
        layout.addWidget(self.web_view)
        # Built and styled before it is shown: it opens maximized on the
        # caller's single show(). It used to be shown first and then styled
        # and filled, so it appeared empty and repainted as each part came.
        self.setWindowState(self.windowState() | Qt.WindowMaximized)

    def _setup_bridge(self):
        self.web_channel = QWebChannel(self.web_view.page())
        self.bridge = AiAgentsBridge(self.case_directory, parent=self)
        self.web_channel.registerObject("bridge", self.bridge)
        self.web_view.page().setWebChannel(self.web_channel)

    def _load_react_app(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        build = os.path.join(base_dir, "react-aiagents", "dist", "index.html")
        if not os.path.exists(build):
            self.web_view.setHtml(_missing_build_html(build))
            return
        url = QUrl.fromLocalFile(build)
        logger.info(f"Loading react-aiagents: {url.toString()}")
        self.web_view.load(url)


def _missing_build_html(path: str) -> str:
    return f"""
    <html><body style="background:#0a1028;color:#f8fafc;font-family:'Barlow Semi Condensed','Bahnschrift','Segoe UI',sans-serif;
        display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center;">
      <div>
        <h2 style="color:#f43f5e;">Visualization build missing</h2>
        <p>The AI Agents chart's React build was not found.</p>
        <code style="background:#0f172a;padding:4px 8px;border-radius:4px;font-size:12px;">{path}</code>
        <p style="color:#94a3b8;margin-top:18px;">Ensure Node.js is installed and restart Crow-Eye,
        or run <code>npm install &amp;&amp; npm run build</code> in visualizations/react-aiagents/.</p>
      </div>
    </body></html>
    """
