"""The web view every chart window shows its page in.

The Timeline and the seven chart dashboards each host a React page in a
QWebEngineView. They build that view here, so all eight get the same three
things:

* The page's own background colour before anything loads. A QWebEngineView
  paints white until the page draws its first frame, so every window opened
  on a white flash before its dark page appeared.
* A page that forwards the page's console to Crow-Eye's log. The Timeline
  assigned ``page().javaScriptConsoleMessage = ...`` on the instance, which Qt
  never calls (it is a C++ virtual), and the dashboards had nothing: a page
  error left no trace anywhere.
* A log line when the page's render process ends, with how and its exit code.
  A render process that crashes (a GPU driver fault, out of memory) leaves the
  window blank or flickering with nothing to say why.
"""

import logging

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWebEngineWidgets import QWebEnginePage, QWebEngineView

logger = logging.getLogger("crow_eye.visualizations.page")

# The background of each page's <body>, so the view and the page agree from
# the first frame (timeline.css --bg-primary; the dashboards' --bg).
TIMELINE_BACKGROUND = "#0a0e1a"
DASHBOARD_BACKGROUND = "#0a1028"

# A page message longer than this is cut in the log (a page can log a whole
# payload).
_MAX_MESSAGE = 2000

_STATUS_NAMES = {
    0: "normal",       # QWebEnginePage.NormalTerminationStatus
    1: "abnormal",     # AbnormalTerminationStatus
    2: "crashed",      # CrashedTerminationStatus
    3: "killed",       # KilledTerminationStatus
}


def _log_level(js_level):
    """Python log level for a page console level (0 info, 1 warning, 2 error).
    Info goes to DEBUG: the Timeline logs a great deal while it works."""
    try:
        js_level = int(js_level)
    except (TypeError, ValueError):
        return logging.INFO
    return {0: logging.DEBUG, 1: logging.WARNING, 2: logging.ERROR}.get(js_level, logging.INFO)


def _short_source(source):
    """The file name of a script URL, not the whole path."""
    text = str(source or "")
    return text.rsplit("/", 1)[-1] or text


class LoggingWebEnginePage(QWebEnginePage):
    """A QWebEnginePage that writes the page's console and the end of its
    render process to the ``crow_eye.visualizations.page`` log."""

    def __init__(self, name, parent=None):
        super().__init__(parent)
        self._name = name
        self.renderProcessTerminated.connect(self._on_render_process_terminated)

    def javaScriptConsoleMessage(self, level, message, line, source):
        text = str(message)
        if len(text) > _MAX_MESSAGE:
            text = text[:_MAX_MESSAGE] + "... (%d characters)" % len(text)
        logger.log(_log_level(level), "[%s page] %s (%s:%s)",
                   getattr(self, "_name", "web"), text, _short_source(source), line)

    def _on_render_process_terminated(self, status, exit_code):
        try:
            code = int(status)
        except (TypeError, ValueError):
            code = -1
        name = _STATUS_NAMES.get(code, str(status))
        log = logger.info if code == 0 else logger.error
        log("[%s page] render process ended: %s (status %s), exit code %s",
            getattr(self, "_name", "web"), name, code, exit_code)


def make_web_view(parent, name, background):
    """A QWebEngineView for chart window `name`, painted `background` from the
    start. Call it before anything is loaded into the view."""
    view = QWebEngineView(parent)
    page = LoggingWebEnginePage(name, view)
    view.setPage(page)
    page.setBackgroundColor(QColor(background))
    # Qt's own menu ("View page source", "Reload", ...) does nothing useful in
    # these windows; the pages' own context menus are unaffected.
    view.setContextMenuPolicy(Qt.NoContextMenu)
    return view
