"""
File and program map (round CE48-ID): search a file and see
every program that read or changed it, or a program and its files, and the
Application story map of one of them in a window of its own.

A user searches for a file and sees every application that read or edited
it, and the map of one of them opens in a window of its own.

- ``FileAppSearchView``: a query box, the direction (file -> programs, or
  program -> files), a search button and the links table (SEARCH_COLUMNS,
  addressed by name). A row opens the map. The search runs on a worker
  thread (a newer search discards an older one's result) and the table is
  filled in steps, so the window never freezes; every cap the search hit
  (file_links.SEARCH_LIMIT, NEARBY_LIMIT, TOTAL_LINK_LIMIT) is said in the
  view. Past TOTAL_LINK_LIMIT a subject is listed with its links on demand:
  its map reads them.
- ``FileAppMapWindow``: its own OS window (Qt.Window, a taskbar button, one
  live window for the whole app, raised again - as the Narrative Map and GEP
  Compliance windows open), never a tab. A native QGraphicsView map: the
  subject at the centre, the programs (or files) around it - those whose
  first link is at or before the median first time on the left, the later
  ones on the right - and a time strip under it. PROVEN links are solid
  green; NEARBY links are dashed grey and labelled "changed while X ran" -
  never proof. At most MAP_NODE_CAP boxes: the satellites with proven links
  first, the rest gathered in one "+N programs" (or "+N files") node that
  holds their links. Each satellite's link labels sit in a label column at
  its own row; the curves start at that column's outer edge, so no curve
  crosses a label. A proven label says its source in a few words
  (SOURCE_LABEL_WORDS), a nearby one "changed while X ran" with only X ever
  elided; the full words are in the tooltips. A box's detail is one line,
  "N proven · N nearby · first MM-DD HH:MM". A map that fits whole at
  FIT_WHOLE_SCALE (0.6) or more opens fitted; a bigger one opens at
  MIN_SCALE (it scrolls), centred on the centre box; Fit all shows the whole
  scene, however small, until the user zooms (Ctrl and the wheel) or the
  time window changes. Clicking a node or a link lists its evidence
  rows (EVIDENCE_COLUMNS; filled in steps, EVIDENCE_ROW_CAP at most, a cap
  hit said) and shows the selected row's record. The start/end
  time-window control redraws the map with only the links inside the chosen
  window, [start, end) as the Time-Window engine's own windows are; with no
  window its pickers are off and read "every time".
- Every shown text is masked (behavioural_engine.mask_text: profile folders
  in any separator form and the case's names read <user>): labels,
  tooltips, the title, the notes, the record and the search cells. The typed
  query stays as typed. Red is never used: a program reading a file is no
  risk by itself. Nothing moves while idle; a window change fades in the
  links that arrive.

The links come from engine/file_links.py (built by the Identity engine into
correlation_results.db). Nothing here writes settings: the window control
remembers nothing.
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PyQt5.QtCore import (
    QDate, QDateTime, QPointF, QRectF, Qt, QThread, QTime, QTimer, QVariantAnimation, pyqtSignal,
)
from PyQt5.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateTimeEdit, QGraphicsEllipseItem, QGraphicsPathItem,
    QGraphicsPolygonItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..engine import file_links
from .crow_eye_icons import CrowEyeIcons
from ui import app_theme as _theme

logger = logging.getLogger(__name__)

DIRECTIONS = ("file", "program")
SEARCH_COLUMNS = ("Link", "File", "Program", "Source", "Time", "Evidence")
EVIDENCE_COLUMNS = ("Source", "Database", "Table", "Row", "Time", "Link")
RECORD_COLUMNS = ("Field", "Value")

DIRECTION_TEXT = {
    "file": "File: the programs that read or changed it",
    "program": "Program: the files it read or changed",
}

# The app-story design mock's palette:
# proven green, nearby grey, files violet, programs amber. No red: colour has
# meaning, and red is for real risk only.
PROVEN = "#2ECC8F"
NEARBY = "#93A0B8"
FILE = "#8B8FF0"
PROGRAM = "#D97A2B"
GROUND = "#0E1320"        # the map's own panel, a step up from the window's ground
PANEL = "#121826"
EDGE = "#2A3550"
FILE_FILL = "#14152B"
PROGRAM_FILL = "#1A1208"
TEXT = _theme.TEXT
MUTED = _theme.MUTED

MAP_NODE_CAP = 16         # boxes on the map at most, the centre and the "+N" node included (8 a side)
LINKS_PER_PAIR = 6        # curves drawn between one program and one file (the node lists them all)
LABELS_PER_PAIR = 2       # labelled links between one program and one file
ROWS_PER_STEP = 150       # table rows added per turn of the event loop (the GUI never waits on a fill)
EVIDENCE_ROW_CAP = 2000   # evidence rows one click lists at most (a cap hit is said)
MIN_SCALE = 0.8           # a map too big to fit whole is shown at this; the rest scrolls
FIT_WHOLE_SCALE = 0.6     # a map that fits whole at this or more opens fitted (V3)
ZOOM_MIN, ZOOM_MAX = 0.05, 4.0   # Ctrl and the wheel stop at these
# A results database another run holds locked (M2): never "not built"
BUSY_WORDS = "The case's results are busy (another run is writing them); search again in a moment."
_COL_W = 240.0            # a satellite box
_LABEL_W = 210.0          # a satellite's label column, between it and the curves
_LEAD = 22.0              # a curve's straight lead-in from the label column
_GAP = 170.0              # the curves' room between a label column and the centre
_ROW_H = 86.0
_TOP = 96.0
EVERY_TIME = "every time"


def _ts_short(ts: Optional[str]) -> str:
    """A time on the map, date and minute apart (two spaces: the condensed
    font at a small size ran one into the other)."""
    return "%s  %s" % (ts[:10], ts[11:16]) if ts and len(ts) >= 16 else (ts or "no time")


def _ts_label(ts: Optional[str]) -> str:
    """A link label's time: month-day and minute (the year is on the time strip)."""
    return "%s  %s" % (ts[5:10], ts[11:16]) if ts and len(ts) >= 16 else "no time"


def _ts_detail(ts: Optional[str]) -> str:
    """A box's first time: month-day and minute ("06-01 10:00")."""
    return "%s %s" % (ts[5:10], ts[11:16]) if ts and len(ts) >= 16 else "no time"


# A proven label's words (CE48-ID-2's (a)): the source in a few words, no
# program name - the satellite box beside it names the program. The full
# words stay in the tooltips, the evidence and map_model().
SOURCE_LABEL_WORDS = {
    "prefetch": "loaded when it ran (Prefetch)",
    "jumplist": "in its Jump List",
    "office_mru": "in its recent files",
    "office_trust": "trusted it",
    "lastvisited_mru": "its save dialog's folder",
}
_NEARBY_WORDS_RE = re.compile(r"^changed while (.+) ran$", re.S)


def _label_words(link: Dict[str, Any], fm: QFontMetricsF, room: float) -> str:
    """A link label's words: a proven link's source words, whole; a nearby
    link's "changed while X ran", where only X, the program's name, is ever
    elided to fit `room`. Anything else keeps its full words, elided in the
    middle."""
    words = str(link.get("words") or "")
    if link.get("link_kind") == "proven" and link.get("source") in SOURCE_LABEL_WORDS:
        return SOURCE_LABEL_WORDS[link["source"]]
    m = _NEARBY_WORDS_RE.match(words)
    if m:
        name = m.group(1)
        left = room - fm.width("changed while  ran")
        if fm.width(name) > left:
            name = fm.elidedText(name, Qt.ElideMiddle, max(24.0, left))
        return "changed while %s ran" % name
    return fm.elidedText(words, Qt.ElideMiddle, room) if fm.width(words) > room else words


def _trailing_tip(path: str) -> str:
    """A search row's file tooltip: a path ending in a dot or a space is
    another file than the one without it (CE48-ID-2's F1: both are listed,
    this one first), said so."""
    path = str(path or "")
    if path.rstrip("\\/").endswith((".", " ")) and path.strip(". \\/"):
        return ("%s\nIt ends in a dot or a space: another file than the one without it (Prefetch, SRUM and the "
                "MFT keep it; Windows Explorer and Office drop it)" % path)
    return path


def _qdt(dt: datetime) -> QDateTime:
    """A naive UTC time as a QDateTime in UTC (never local: no DST gap)."""
    return QDateTime(QDate(dt.year, dt.month, dt.day), QTime(dt.hour, dt.minute, dt.second), Qt.UTC)


def _py(qdt: QDateTime) -> datetime:
    d, t = qdt.date(), qdt.time()
    return datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second())


def _as_datetime(value) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else datetime.strptime(
            file_links.naive_utc(value), "%Y-%m-%d %H:%M:%S")
    text = file_links.naive_utc(value)
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S") if text else None


def _read_names(database_path: str, mask_names: Sequence[str]) -> Tuple[List[str], bool]:
    """The names to mask: the caller's, and the case's own stored at build;
    and whether the stored ones were left unread because the results were
    busy (then they are read again before anything is shown: the final
    re-check of 4484b2f29, L1 and B1)."""
    names = [str(n) for n in mask_names or () if str(n or "").strip()]
    try:
        names += [n for n in file_links.stored_mask_names(database_path) if n not in names]
    except Exception as e:
        if file_links.is_busy_error(e):
            logger.info("File and program links: the case's names are unread (the results are busy: %s)", e)
            return names, True
    return names, False


def _names(database_path: str, mask_names: Sequence[str]) -> List[str]:
    """The names to mask: the caller's, and the case's own stored at build."""
    return _read_names(database_path, mask_names)[0]


def _mask(text, names) -> str:
    from ..engine.behavioural_engine import mask_text
    return mask_text(str(text if text is not None else ""), names)


def _ref_text(ref: Dict[str, Any]) -> str:
    return "%s: %s row %s" % (ref.get("db"), ref.get("table"), ref.get("rowid"))


def _ref_source(ref: Dict[str, Any], link: Dict[str, Any]) -> str:
    table = str(ref.get("table") or "")
    if table == "mft_usn_correlated":
        return link.get("source") or "usn"
    if table == "OfficeDocuments":
        return link.get("source") if link.get("source", "").startswith("office") else "office_mru"
    return file_links.SOURCE_OF_TABLE.get(table, table)


def _item(text, tip: str = "") -> QTableWidgetItem:
    it = QTableWidgetItem(str(text if text is not None else ""))
    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    if tip:
        it.setToolTip(tip)
    return it


def _table(columns: Sequence[str]) -> QTableWidget:
    t = QTableWidget(0, len(columns))
    t.setHorizontalHeaderLabels(list(columns))
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    return t


def _alive(widget) -> bool:
    if widget is None:
        return False
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


def _raise(win):
    win.show()
    win.raise_()
    win.activateWindow()


# The one live map window of the app (the review of CE48-ID, L3): whoever
# opens it re-centres it; another results database closes it and opens anew.
_MAP_WINDOW = None


def say_busy(parent) -> None:
    """The results database is held by another run: said so (BUSY_WORDS),
    never "no links yet" (the follow-ups from c0925533b, busy openers)."""
    from PyQt5.QtWidgets import QMessageBox
    QMessageBox.information(parent, "Files and programs", BUSY_WORDS)


def open_map_window(owner, database_path: str, subject_key: Optional[str], direction: str,
                    window=None, mask_names: Sequence[str] = (), notes: str = ""):
    """The app's one live map window: re-centred and raised again when it is
    open on the same results database; else the old one is closed and a new
    one made (parented to the owner's top-level window, so it is its own
    window and never a tab)."""
    global _MAP_WINDOW
    win = _MAP_WINDOW
    if _alive(win) and win.database_path == database_path:
        win.set_subject(subject_key, direction, window=window, notes=notes)
    else:
        if _alive(win):
            win.close()
            win.deleteLater()
        win = FileAppMapWindow(database_path, subject_key, direction, window=window, mask_names=mask_names,
                               parent=owner.window() if owner is not None else None, notes=notes)
        _MAP_WINDOW = win
    _raise(win)
    return win


# ====================================================================== #
# The search view
# ====================================================================== #

# Running searches, held here so a worker outlives a view closed under it
_WORKERS = set()


class _SearchWorker(QThread):
    """One search off the GUI thread: file_links.search_info, and what the
    view says when nothing is found. Its result carries its number: the view
    keeps only the newest (the stale guard)."""

    done = pyqtSignal(int, object)

    def __init__(self, seq: int, database_path: str, text: str, direction: str, mask_names,
                 names_unread: bool = False):
        super().__init__()
        self.seq = seq
        self._args = (database_path, text, direction, list(mask_names))
        self._names_unread = bool(names_unread)

    def run(self):
        database_path, text, direction, names = self._args
        names_read = None
        try:
            if self._names_unread:
                # the case's names were left unread (busy): read before the
                # search, never searched without them (the final re-check, L1)
                names = names + [n for n in file_links.stored_mask_names(database_path) if n not in names]
                names_read = names
            info = file_links.search_info(database_path, text, direction, mask_names=names)
            info["counts"] = file_links.counts(database_path) if not info["subjects"] else {"built": 1}
            info["limits"] = {"subjects": file_links.SEARCH_LIMIT, "nearby": file_links.NEARBY_LIMIT,
                              "changes": file_links.CHANGE_LIMIT, "total": file_links.TOTAL_LINK_LIMIT}
        except Exception as e:
            if file_links.is_busy_error(e):
                # another run holds the results: said so, never "not built" (M2)
                logger.info("File and program search: the results database is busy (%s)", e)
                info = {"subjects": [], "caps": {}, "busy": True}
            else:
                logger.exception("File and program search failed")
                info = {"subjects": [], "caps": {}, "error": str(e)}
        if names_read is not None:
            info["mask_names"] = names_read
        self.done.emit(self.seq, info)


def _cap_notes(caps: Dict[str, bool], limits: Dict[str, int]) -> List[str]:
    """What the search left out, said plainly (the review's H5)."""
    out = []
    if caps.get("subjects"):
        out.append("Only the first %d subjects are listed (the search limit): type more of the name to "
                   "narrow it." % limits.get("subjects", file_links.SEARCH_LIMIT))
    if caps.get("total"):
        out.append("Links are listed for the first %d links only (the total limit): a subject marked "
                   "\"not loaded\" shows its links on its map." % limits.get("total", file_links.TOTAL_LINK_LIMIT))
    if caps.get("nearby"):
        out.append("Nearby links are capped at %d per subject (the nearby limit): the rest are not shown."
                   % limits.get("nearby", file_links.NEARBY_LIMIT))
    if caps.get("changes"):
        out.append("Only the first %d changes of a file are read (the change limit)."
                   % limits.get("changes", file_links.CHANGE_LIMIT))
    return out


class FileAppSearchView(QWidget):
    """Search a file (every program that read or changed it) or a program
    (every file it read or changed). The table's columns are addressed by
    name (SEARCH_COLUMNS); a row opens the map pop-up. search() returns at
    once: the rows arrive from a worker thread."""

    def __init__(self, database_path: str, mask_names: Sequence[str] = (), parent=None):
        super().__init__(parent)
        self.database_path = database_path
        # names unread under a lock are read by the next search first (L1)
        self.mask_names, self._names_unread = _read_names(database_path, mask_names)
        self.subjects: List[Dict[str, Any]] = []
        self._rows: List[Tuple[int, Optional[Dict[str, Any]]]] = []
        self._pending: List[Tuple[int, Optional[Dict[str, Any]]]] = []
        self._seq = 0
        self._col = {name: i for i, name in enumerate(SEARCH_COLUMNS)}
        self._fill_timer = QTimer(self)
        self._fill_timer.setSingleShot(True)
        self._fill_timer.setInterval(0)
        self._fill_timer.timeout.connect(self._fill_step)
        self._build()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        head = QHBoxLayout()
        glyph = QLabel()
        glyph.setPixmap(CrowEyeIcons.link().pixmap(22, 22))
        head.addWidget(glyph)
        title = QLabel("Files and programs")
        _theme.set_role(title, "section")
        head.addWidget(title)
        hint = QLabel("Proven: one record names both the program and the file. "
                      "Nearby: the file changed while the program ran - not proof.")
        _theme.set_role(hint, "muted")
        hint.setWordWrap(True)
        head.addWidget(hint, 1)
        lay.addLayout(head)

        bar = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("A file's path or name, or a program's path or name")
        self.query.returnPressed.connect(self._on_search)
        bar.addWidget(self.query, 1)
        self.direction = QComboBox()
        for d in DIRECTIONS:
            self.direction.addItem(DIRECTION_TEXT[d], d)
        bar.addWidget(self.direction)
        self.search_btn = QPushButton("Search")
        self.search_btn.setIcon(CrowEyeIcons.search())
        self.search_btn.setToolTip("Search the case's file and program links")
        _theme.set_variant(self.search_btn, "primary")
        self.search_btn.clicked.connect(self._on_search)
        bar.addWidget(self.search_btn)
        self.map_btn = QPushButton("Open map")
        self.map_btn.setIcon(CrowEyeIcons.link())
        self.map_btn.setToolTip("Open the selected row's subject on the map, in its own window")
        _theme.set_variant(self.map_btn, "ghost")
        self.map_btn.clicked.connect(lambda: self.open_map(max(0, self.table.currentRow())))
        bar.addWidget(self.map_btn)
        lay.addLayout(bar)

        self.summary = QLabel("")
        _theme.set_role(self.summary, "muted")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        # what the search left out (a cap hit); empty and hidden otherwise
        self.cap_note = QLabel("")
        _theme.set_role(self.cap_note, "caption")
        self.cap_note.setWordWrap(True)
        self.cap_note.setVisible(False)
        lay.addWidget(self.cap_note)

        self.table = _table(SEARCH_COLUMNS)
        self.table.cellDoubleClicked.connect(lambda row, _col: self.open_map(row))
        widths = {"Link": 80, "File": 360, "Program": 300, "Source": 110, "Time": 150}
        for name, w in widths.items():
            self.table.setColumnWidth(self._col[name], w)
        lay.addWidget(self.table, 1)
        if self._names_unread:
            # the names' read found the results busy: no further read on the
            # GUI thread (fail fast, the last re-check's B2)
            self.summary.setText(BUSY_WORDS)
        else:
            self._say_status()

    def _say_status(self, counts: Optional[Dict[str, int]] = None):
        if counts is None:
            try:
                counts = file_links.counts(self.database_path)
            except Exception as e:
                if file_links.is_busy_error(e):
                    self.summary.setText(BUSY_WORDS)
                    return
                logger.warning("File and program search: the results could not be read (%s)", e)
                counts = {}
        if not counts.get("built"):
            self.summary.setText("This case's results hold no file and program links yet: run the Identity "
                                 "or Time-Window engine on the case to build them.")
        elif not counts.get("changes"):
            self.summary.setText("No file changes were read (the MFT/USN correlation has not been run on this "
                                 "case), so only proven links can be found; nearby links need it.")
        else:
            self.summary.setText("Type a file or a program and choose which way to search.")

    def _on_search(self):
        self.search(self.query.text(), self.direction.currentData() or "file")

    def search(self, text: str, direction: str = "file") -> int:
        """Start the search on a worker and return at once (its number);
        the table fills when the result arrives. A newer search discards an
        older one's result."""
        direction = "program" if str(direction).lower().startswith("prog") else "file"
        if self.query.text() != str(text or ""):
            self.query.setText(str(text or ""))
        idx = self.direction.findData(direction)
        if idx >= 0 and idx != self.direction.currentIndex():
            self.direction.setCurrentIndex(idx)
        self._seq += 1
        self._fill_timer.stop()
        self._pending = []
        self.summary.setText("Searching...")
        worker = _SearchWorker(self._seq, self.database_path, str(text or ""), direction, self.mask_names,
                               names_unread=self._names_unread)
        worker.done.connect(self._on_result)
        worker.finished.connect(lambda w=worker: (w.wait(), _WORKERS.discard(w)))
        _WORKERS.add(worker)
        worker.start()
        return self._seq

    def _on_result(self, seq: int, info: Dict[str, Any]):
        """A worker's result, on the GUI thread: opens no database."""
        if not _alive(self):
            return
        if info.get("mask_names") is not None and self._names_unread:
            # the case's names, read by the worker (L1): kept, even from an older search
            self.mask_names = list(info["mask_names"])
            self._names_unread = False
        if seq != self._seq:
            return                        # an older search's result: discarded
        self.subjects = list(info.get("subjects") or [])
        t = self.table
        t.setSortingEnabled(False)
        t.setRowCount(0)
        self._rows = []
        for si, subject in enumerate(self.subjects):
            if subject.get("links_loaded", True):
                self._rows.extend((si, link) for link in subject["links"])
            else:
                self._rows.append((si, None))
        self._pending = list(self._rows)
        notes = _cap_notes(info.get("caps") or {}, info.get("limits") or {})
        self.cap_note.setText("  ".join(notes))
        self.cap_note.setVisible(bool(notes))
        if info.get("busy"):
            self.summary.setText(BUSY_WORDS)
        elif info.get("error"):
            self.summary.setText("The search could not be run: %s" % info["error"])
        elif self.subjects:
            proven = sum(s["proven_count"] for s in self.subjects)
            nearby = sum(s["nearby_count"] or 0 for s in self.subjects)
            self.summary.setText("%d %s found: %d proven and %d nearby links listed. Double-click a row to "
                                 "open its map." % (len(self.subjects), "subject" if len(self.subjects) == 1
                                                    else "subjects", proven, nearby))
        elif self.query.text().strip():
            counts = info.get("counts") or {}
            if counts.get("built"):
                self.summary.setText("Nothing found for that %s." % (self.direction.currentData() or "file"))
            else:
                self._say_status(counts)
        self._fill_step()

    def _fill_step(self):
        """Add the next ROWS_PER_STEP rows; the rest on the next turn of
        the event loop."""
        if not self._pending:
            return
        t, c = self.table, self._col
        step, self._pending = self._pending[:ROWS_PER_STEP], self._pending[ROWS_PER_STEP:]
        row = t.rowCount()
        t.setUpdatesEnabled(False)
        t.setRowCount(row + len(step))
        for si, link in step:
            if link is None:
                subject = self.subjects[si]
                name = subject["subject"]
                cell = _item("not loaded", "Past the total limit: open its map to read its links")
                cell.setForeground(QBrush(QColor(MUTED)))
                t.setItem(row, c["Link"], cell)
                t.setItem(row, c["File" if subject["direction"] == "file" else "Program"], _item(name, name))
                t.setItem(row, c["Evidence"], _item("%d proven links: open its map for them"
                                                    % subject["proven_count"]))
                row += 1
                continue
            kind = link["link_kind"]
            cell = _item(kind, "The record names both the program and the file" if kind == "proven"
                         else "The file changed while the program ran: not proof that it changed it")
            cell.setForeground(QBrush(QColor(PROVEN if kind == "proven" else NEARBY)))
            t.setItem(row, c["Link"], cell)
            t.setItem(row, c["File"], _item(link["file"], _trailing_tip(link["file"])))
            t.setItem(row, c["Program"], _item(link["program"], link["words"]))
            t.setItem(row, c["Source"], _item(link["source"]))
            t.setItem(row, c["Time"], _item(link["ts"] or ""))
            t.setItem(row, c["Evidence"], _item("; ".join(_ref_text(r) for r in link["evidence"])))
            row += 1
        t.setUpdatesEnabled(True)
        if self._pending:
            self._fill_timer.start()

    def open_map(self, row: int = 0):
        """The map pop-up, centred on the subject of table row `row` (the
        first subject when the table is empty), in its own window."""
        if not self.subjects:
            return None
        if 0 <= row < len(self._rows):
            subject = self.subjects[self._rows[row][0]]
        else:
            subject = self.subjects[0]
        return open_map_window(self, self.database_path, subject["subject_key"], subject["direction"],
                               mask_names=self.mask_names)


class FileAppSearchWindow(QWidget):
    """The search view in a window of its own (from the Identity results)."""

    def __init__(self, database_path: str, mask_names: Sequence[str] = (), parent=None):
        super().__init__(parent)
        _site_window(self)
        _theme.begin_theme(self, extra=_engine_extra())
        self.setWindowTitle("Crow-Eye - Files and programs")
        self.setWindowIcon(CrowEyeIcons.link())
        _taskbar(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = FileAppSearchView(database_path, mask_names, self)
        lay.addWidget(self.view)
        self.resize(1200, 700)
        _theme.apply_theme(self, extra=_engine_extra())


def _engine_extra() -> str:
    try:
        from .ui_styling import engine_extra
        return engine_extra()
    except Exception:
        return ""


def _taskbar(widget):
    """Owned windows get no taskbar button on Windows, whatever their title
    says (CrowEyeStyles.give_window_a_taskbar_button)."""
    try:
        from styles import CrowEyeStyles
        CrowEyeStyles.give_window_a_taskbar_button(widget)
    except Exception:
        pass


def _site_window(widget):
    """A window of its own, in the theme's ground: the theme paints a
    window's ground only on QDialog or #siteWindow, and a QWidget subclass
    paints a sheet's background only with WA_StyledBackground."""
    widget.setWindowFlags(Qt.Window)
    widget.setObjectName("siteWindow")
    widget.setAttribute(Qt.WA_StyledBackground, True)


# ====================================================================== #
# The map pop-up
# ====================================================================== #

class _MapView(QGraphicsView):
    """The map's view: a click on a node or a link (or its time-strip dot)
    tells the window; a resize refits the map."""

    def __init__(self, owner, scene):
        super().__init__(scene)
        self._owner = owner
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setRenderHint(QPainter.TextAntialiasing, True)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setFrameShape(QGraphicsView.NoFrame)

    def mousePressEvent(self, event):
        item = self.itemAt(event.pos())
        while item is not None and item.data(0) not in ("node", "link", "tick"):
            item = item.parentItem()
        if item is not None and event.button() == Qt.LeftButton:
            self._owner._on_map_click(item.data(0), item.data(1))
        super().mousePressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._owner._fit()

    def wheelEvent(self, event):
        """Ctrl and the wheel zoom (ending Fit all); the wheel alone scrolls."""
        if event.modifiers() & Qt.ControlModifier:
            steps = event.angleDelta().y() / 120.0
            if steps:
                self._owner.zoom(1.15 ** steps)
            event.accept()
            return
        super().wheelEvent(event)


class FileAppMapWindow(QWidget):
    """The Application story map of one file or program, in its own window.

    map_model(): {"centre", "direction", "window", "nodes": [{"id", "kind",
    "label"}], "links": [{"file_node", "program_node", "link_kind",
    "source", "ts", "evidence", "words"}]}: every link of the subject,
    proven first, then nearby (each in time order). At most MAP_NODE_CAP
    nodes: past it the satellites with the fewest proven links are gathered
    in one "+N programs" / "+N files" node, which their links go to. A node
    item on the map has data(0) "node" and data(1) its id; a link item
    data(0) "link" and data(1) its index in map_model()["links"]; a label
    box data(0) "label", drawn below the links."""

    def __init__(self, database_path: str, subject_key: Optional[str], direction: str, window=None,
                 mask_names: Sequence[str] = (), parent=None, notes: str = ""):
        super().__init__(parent)
        _site_window(self)
        _theme.begin_theme(self, extra=_engine_extra())
        self.setWindowIcon(CrowEyeIcons.link())
        _taskbar(self)
        self.database_path = database_path
        # a busy results DB (the final re-check of 4484b2f29, B1): the names
        # are read again by the next load, and this load reads nothing more
        self.mask_names, busy = _read_names(database_path, mask_names)
        self._names_unread = busy
        self.subject_key = subject_key
        self.direction = "program" if str(direction).lower().startswith("prog") else "file"
        self._window: Optional[Tuple[datetime, datetime]] = None
        self._notes_raw = str(notes or "")
        self._notes = _mask(self._notes_raw, self.mask_names)
        self._model: Dict[str, Any] = {}
        self._model_of: Optional[Tuple[Optional[str], str]] = None    # (subject_key, direction) drawn
        self._busy = False
        self._first: Dict[str, str] = {}
        self._subject = None
        self._link_items: Dict[int, QGraphicsPathItem] = {}
        self._node_items: Dict[str, QGraphicsPathItem] = {}
        self._selected: Optional[Tuple[str, Any]] = None
        self._evidence_links: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        self._fade = None
        self._zoomed = False
        self._artifacts_dir = ""
        self._artifacts_unread = False
        self._build()
        self.resize(1200, 800)
        self._set_subject(subject_key, self.direction, window=window, busy=busy)
        _theme.apply_theme(self, extra=_engine_extra())

    # ------------------------------------------------------------ the widgets
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        head = QHBoxLayout()
        glyph = QLabel()
        glyph.setPixmap(CrowEyeIcons.link().pixmap(22, 22))
        head.addWidget(glyph)
        self.title = QLabel("")
        _theme.set_role(self.title, "section")
        head.addWidget(self.title, 1)
        lay.addLayout(head)

        self.legend = QLabel(
            "<span style='color:%s'><b>&#9472;&#9472;&#9472; proven</b></span> one record names both the "
            "program and the file &nbsp;&nbsp; <span style='color:%s'><b>- - - nearby</b></span> the file "
            "changed while the program ran (not proof) &nbsp;&nbsp; <span style='color:%s'>&#9632; file</span>"
            " &nbsp; <span style='color:%s'>&#9632; program</span>" % (PROVEN, NEARBY, FILE, PROGRAM))
        self.legend.setTextFormat(Qt.RichText)
        self.legend.setWordWrap(True)
        lay.addWidget(self.legend)

        bar = QHBoxLayout()
        clock = QLabel()
        clock.setPixmap(CrowEyeIcons.clock().pixmap(18, 18))
        bar.addWidget(clock)
        self.window_check = QCheckBox("Only a time window (UTC)")
        self.window_check.setToolTip("Off: every link, at any time. On: choose a start and an end, then Apply "
                                     "(the end itself is not included)")
        self.window_check.toggled.connect(self._on_window_check)
        bar.addWidget(self.window_check)
        self.start_edit = QDateTimeEdit()
        self.end_edit = QDateTimeEdit()
        for edit in (self.start_edit, self.end_edit):
            edit.setTimeSpec(Qt.UTC)
            edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            edit.setCalendarPopup(True)
            edit.setMinimumWidth(170)
            # with no window the picker sits at its minimum, which reads "every time"
            edit.setSpecialValueText(EVERY_TIME)
            edit.dateTimeChanged.connect(self._on_edit_changed)
        bar.addWidget(self.start_edit)
        to = QLabel("to")
        _theme.set_role(to, "muted")
        bar.addWidget(to)
        bar.addWidget(self.end_edit)
        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setIcon(CrowEyeIcons.clock())
        self.apply_btn.setToolTip("Redraw the map with only the links inside this window")
        _theme.set_variant(self.apply_btn, "primary")
        self.apply_btn.clicked.connect(self._apply_edits)
        bar.addWidget(self.apply_btn)
        self.all_btn = QPushButton("All times")
        self.all_btn.setIcon(CrowEyeIcons.refresh())
        self.all_btn.setToolTip("Every link, at any time (a Prefetch run then reaches the reach set in Settings)")
        _theme.set_variant(self.all_btn, "ghost")
        self.all_btn.clicked.connect(lambda: self.set_window(None, None))
        bar.addWidget(self.all_btn)
        self.window_state = QLabel("")
        _theme.set_role(self.window_state, "muted")
        bar.addWidget(self.window_state)
        bar.addStretch(1)
        self.fit_all_btn = QPushButton("Fit all")
        self.fit_all_btn.setCheckable(True)
        self.fit_all_btn.setToolTip("Show the whole map, however small (until you zoom with Ctrl and the wheel "
                                    "or change the time window); off: readable, the rest scrolls")
        _theme.set_variant(self.fit_all_btn, "ghost")
        self.fit_all_btn.toggled.connect(self._on_fit_all)
        bar.addWidget(self.fit_all_btn)
        lay.addLayout(bar)
        self.counts = QLabel("")
        _theme.set_role(self.counts, "muted")
        self.counts.setWordWrap(True)
        lay.addWidget(self.counts)

        self._edit_timer = QTimer(self)
        self._edit_timer.setSingleShot(True)
        self._edit_timer.setInterval(600)
        self._edit_timer.timeout.connect(self._apply_edits)
        self._evidence_links: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        self._evidence_pending: List[int] = []
        self._evidence_timer = QTimer(self)
        self._evidence_timer.setSingleShot(True)
        self._evidence_timer.setInterval(0)
        self._evidence_timer.timeout.connect(self._evidence_step)

        self.scene = QGraphicsScene(self)
        self.scene.setBackgroundBrush(QBrush(QColor(GROUND)))
        self.view = _MapView(self, self.scene)

        self.evidence = _table(EVIDENCE_COLUMNS)
        self._ecol = {name: i for i, name in enumerate(EVIDENCE_COLUMNS)}
        for name, w in {"Source": 90, "Database": 170, "Table": 140, "Row": 50, "Time": 140}.items():
            self.evidence.setColumnWidth(self._ecol[name], w)
        self.evidence.itemSelectionChanged.connect(self._on_evidence_row)
        self.record = _table(RECORD_COLUMNS)
        self.record.setColumnWidth(0, 170)
        ev_box = QWidget()
        ev_lay = QVBoxLayout(ev_box)
        ev_lay.setContentsMargins(0, 0, 0, 0)
        self.evidence_title = QLabel("Evidence: click a node or a link on the map")
        _theme.set_role(self.evidence_title, "caption")
        ev_lay.addWidget(self.evidence_title)
        # what the evidence list left out (EVIDENCE_ROW_CAP hit); hidden otherwise
        self.evidence_note = QLabel("")
        _theme.set_role(self.evidence_note, "muted")
        self.evidence_note.setWordWrap(True)
        self.evidence_note.setVisible(False)
        ev_lay.addWidget(self.evidence_note)
        ev_lay.addWidget(self.evidence, 1)
        rec_box = QWidget()
        rec_lay = QVBoxLayout(rec_box)
        rec_lay.setContentsMargins(0, 0, 0, 0)
        rec_title = QLabel("The selected evidence row")
        _theme.set_role(rec_title, "caption")
        rec_lay.addWidget(rec_title)
        rec_lay.addWidget(self.record, 1)
        bottom = QSplitter(Qt.Horizontal)
        bottom.addWidget(ev_box)
        bottom.addWidget(rec_box)
        bottom.setStretchFactor(0, 3)
        bottom.setStretchFactor(1, 2)

        split = QSplitter(Qt.Vertical)
        split.addWidget(self.view)
        split.addWidget(bottom)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([520, 190])
        lay.addWidget(split, 1)

    # ------------------------------------------------------------ the subject
    def set_subject(self, subject_key: Optional[str], direction: str, window=None,
                    database_path: Optional[str] = None, notes: Optional[str] = None):
        """Centre the map on another subject (the one live window raised
        again), at `window` when given (else every time). Busy results say
        so in the counts line and keep the last map (B1)."""
        self._set_subject(subject_key, direction, window=window, database_path=database_path, notes=notes)

    def _set_subject(self, subject_key: Optional[str], direction: str, window=None,
                     database_path: Optional[str] = None, notes: Optional[str] = None, busy: bool = False):
        """set_subject; `busy`: a read of this action already found the
        results busy, so it reads nothing more (fail fast, B1)."""
        if database_path and database_path != self.database_path:
            # another case: its own names, never the last case's (the
            # review of 8668ce35e, L4), none of the last case's notes, and
            # never the last case's map
            self.database_path = database_path
            self.mask_names, busy = _read_names(database_path, ())
            self._names_unread = busy
            self._notes_raw = ""
            self._notes = ""
            self._artifacts_dir = ""
            self._model, self._model_of = {}, None
        self.subject_key = subject_key
        self.direction = "program" if str(direction).lower().startswith("prog") else "file"
        if notes is not None:
            self._notes_raw = str(notes)
            self._notes = _mask(notes, self.mask_names)
        # read by the next load when busy (kept as it was till then)
        self._artifacts_unread = True
        if not busy:
            try:
                self._artifacts_dir = file_links.stored_artifacts_dir(self.database_path)
                self._artifacts_unread = False
            except Exception as e:
                if file_links.is_busy_error(e):
                    busy = True
                else:
                    self._artifacts_dir = ""
                    self._artifacts_unread = False
        start, end = (window[0], window[1]) if window else (None, None)
        self._previous = None
        self._set_window(start, end, _fade=False, busy=busy)

    def window_range(self) -> Optional[Tuple[datetime, datetime]]:
        """The chosen window (start, end), None for every time."""
        return self._window

    def set_window(self, start, end, _fade: bool = True):
        """Redraw the map with only the links inside [start, end) - the end
        itself not included, as the Time-Window engine's windows are (a run
        with no recorded end that starts inside it reaches min(the end, its
        start + the reach setting)); None and None for every time. Busy
        results say so in the counts line and keep the last map (B1)."""
        self._set_window(start, end, _fade=_fade)

    def _set_window(self, start, end, _fade: bool = True, busy: bool = False):
        s, e = _as_datetime(start), _as_datetime(end)
        if s is not None and e is not None:
            if e < s:
                s, e = e, s
            self._window = (start if isinstance(start, datetime) and start == s else s,
                            end if isinstance(end, datetime) and end == e else e)
        else:
            self._window = None
        previous = self._model.get("links") if (_fade and self._model) else None
        if not self._load(busy):
            # busy, the last map kept as drawn: its subject and window too
            self._sync_edits()
            return
        self._end_fit_all()               # another window: the readable scale again
        self._zoomed = False
        self._sync_edits()
        self._draw(previous)

    def _say_busy(self) -> bool:
        """The results are busy (another run is writing them): the counts
        line says so, never "0 proven" (B1). The last map is kept, with the
        subject and the window it shows; with none yet, the centre alone,
        marked busy. True when there is a map to draw."""
        self._busy = True
        self.counts.setText(BUSY_WORDS)
        if self._model and self._model_of is not None:
            self.subject_key, self.direction = self._model_of
            self._window = self._model.get("window")
            return False
        kind = self.direction
        centre_id = "%s|%s" % (kind, self.subject_key or "")
        # the case's names may be unread: no subject's path is shown
        centre = {"id": centre_id, "kind": kind, "label": "The case's results are busy", "busy": True}
        self._model = {"centre": centre_id, "direction": kind, "window": self._window,
                       "nodes": [centre], "links": []}
        self._model_of = None
        self._first = {}
        self._subject = None
        self.title.setText("%s: the case's results are busy" % ("File" if kind == "file" else "Program"))
        self.setWindowTitle("Crow-Eye - File and program map")
        self.evidence.setRowCount(0)
        self.record.setRowCount(0)
        self.evidence_title.setText("Evidence: click a node or a link on the map")
        return True

    def _load(self, busy: bool = False) -> bool:
        """The subject's links into the model; False when the results were
        busy and the last map is kept (nothing to draw again). After the
        first busy read the load reads nothing more (fail fast, B1)."""
        if not busy and self._names_unread:
            # the case's names first, never a subject shown without them
            try:
                stored = file_links.stored_mask_names(self.database_path)
                self.mask_names += [n for n in stored if n not in self.mask_names]
                self._names_unread = False
                self._notes = _mask(self._notes_raw, self.mask_names)
            except Exception as e:
                if file_links.is_busy_error(e):
                    busy = True
                else:
                    logger.warning("File and program map: the case's names could not be read (%s)", e)
        if not busy and self._artifacts_unread:
            try:
                self._artifacts_dir = file_links.stored_artifacts_dir(self.database_path)
                self._artifacts_unread = False
            except Exception as e:
                busy = file_links.is_busy_error(e)
                if not busy:
                    self._artifacts_unread = False
        names = self.mask_names
        subject = None
        if not busy and self.subject_key:
            try:
                subject = file_links.subject(self.database_path, self.subject_key, self.direction,
                                             window=self._window, mask_names=names)
            except Exception as e:
                if file_links.is_busy_error(e):
                    busy = True
                else:
                    logger.exception("File and program map: the subject could not be read")
        if busy:
            return self._say_busy()
        self._busy = False
        centre_kind = self.direction
        other = "program" if centre_kind == "file" else "file"
        centre_id = "%s|%s" % (centre_kind, self.subject_key or "")
        label = subject["subject"] if subject else _mask(self.subject_key or "(no program found)", names)
        centre = {"id": centre_id, "kind": centre_kind, "label": label}
        # every link of the subject: proven first, then nearby, each in time
        # order (the review's M6: a nearby link never pushes a proven one out)
        links = sorted(subject["links"] if subject else [], key=lambda l: 0 if l["link_kind"] == "proven" else 1)

        # the satellites, those with the most proven links first; past
        # MAP_NODE_CAP boxes the rest are gathered in one "+N" node
        sats: Dict[str, Dict[str, Any]] = {}
        for link in links:
            key = link["program_key"] if other == "program" else link["file_key"]
            sat = sats.get(key)
            if sat is None:
                sat = sats[key] = {"id": "%s|%s" % (other, key), "kind": other, "proven": 0, "first": "",
                                   "label": link["program"] if other == "program" else link["file"]}
            if link["link_kind"] == "proven":
                sat["proven"] += 1
            if link["ts"] and (not sat["first"] or link["ts"] < sat["first"]):
                sat["first"] = link["ts"]
        ranked = sorted(sats.values(), key=lambda s: (0 if s["proven"] else 1, -s["proven"],
                                                      s["first"] or "9999", s["label"]))
        room = MAP_NODE_CAP - 1                      # the centre's box
        if len(ranked) > room:
            shown, hidden = ranked[:room - 1], ranked[room - 1:]
        else:
            shown, hidden = ranked, []
        overflow_id = "%s|+%d" % (other, len(hidden))
        node_of = {s["id"]: s["id"] for s in shown}
        node_of.update({s["id"]: overflow_id for s in hidden})
        first = {s["id"]: s["first"] for s in shown}
        nodes = [centre] + [{"id": s["id"], "kind": s["kind"], "label": s["label"]}
                            for s in sorted(shown, key=lambda s: (s["first"] or "9999", s["label"]))]
        if hidden:
            nodes.append({"id": overflow_id, "kind": other, "overflow": len(hidden),
                          "label": "+{:,} {}s".format(len(hidden), other)})
            first[overflow_id] = min((s["first"] for s in hidden if s["first"]), default="")

        model_links = []
        for link in links:
            fid, pid = "file|" + link["file_key"], "program|" + link["program_key"]
            if other == "program":
                pid = node_of.get(pid, pid)
            else:
                fid = node_of.get(fid, fid)
            model_links.append({"file_node": fid, "program_node": pid, "link_kind": link["link_kind"],
                                "source": link["source"], "ts": link["ts"], "evidence": link["evidence"],
                                "words": link["words"]})
        self._model = {"centre": centre_id, "direction": self.direction, "window": self._window,
                       "nodes": nodes, "links": model_links}
        self._model_of = (self.subject_key, self.direction)
        self._first = first
        self._subject = subject
        kind_word = "File" if centre_kind == "file" else "Program"
        self.title.setText("%s: %s" % (kind_word, label))
        base = label.rsplit("\\", 1)[-1] if label else ""
        self.setWindowTitle(_mask("Crow-Eye - File and program map - %s" % (base or kind_word), names))

        # the true counts: the subject's own, never the boxes drawn
        proven = subject["proven_count"] if subject else 0
        nearby = subject["nearby_count"] if subject else 0
        said = "{:,} proven, {:,} nearby".format(proven, nearby or 0)
        capped = (subject or {}).get("capped") or {}
        if capped.get("nearby"):
            said += " (nearby links capped at {:,}: the limit was reached)".format(file_links.NEARBY_LIMIT)
        if capped.get("changes"):
            said += " (only the first {:,} changes of the file are read)".format(file_links.CHANGE_LIMIT)
        if hidden:
            said += "; {:,} {}s gathered in the \"+{:,}\" box (click it for their evidence)".format(
                len(hidden), other, len(hidden))
        self.counts.setText(said)
        self.evidence.setRowCount(0)
        self.record.setRowCount(0)
        self.evidence_title.setText("Evidence: click a node or a link on the map")
        return True

    def _sync_edits(self):
        """The window control (the review's M1): with a window, its box is
        ticked and the pickers show the window; with none, the pickers are
        off at their minimum, which reads "every time"."""
        on = bool(self._window)
        self.window_check.blockSignals(True)
        self.window_check.setChecked(on)
        self.window_check.blockSignals(False)
        if on:
            values = (_as_datetime(self._window[0]), _as_datetime(self._window[1]))
            self._set_pickers(*values)
            self.window_state.setText("Showing [start, end): the end itself is not included")
        else:
            for edit in (self.start_edit, self.end_edit):
                edit.blockSignals(True)
                edit.setDateTime(edit.minimumDateTime())
                edit.setEnabled(False)
                edit.blockSignals(False)
            self.window_state.setText("Showing every time")

    def _set_pickers(self, start: datetime, end: datetime):
        for edit, value in ((self.start_edit, start), (self.end_edit, end)):
            edit.blockSignals(True)
            edit.setEnabled(True)
            edit.setDateTime(_qdt(value))
            edit.blockSignals(False)

    def _on_window_check(self, checked: bool):
        """Ticked: the pickers open on the links' own span - the end one
        second past the last link, as the window is [start, end) (the
        re-review's B4) - and nothing is redrawn until Apply. Unticked:
        every time again."""
        if checked:
            times = sorted(l["ts"] for l in self._model.get("links", []) if l["ts"])
            if times:
                s, e = _as_datetime(times[0]), _as_datetime(times[-1]) + timedelta(seconds=1)
            else:
                s = datetime.utcnow().replace(microsecond=0)
                e = s + timedelta(seconds=1)
            self._set_pickers(s, e)
            self.window_state.setText("Choose the window, then Apply")
        elif self._window is not None:
            self.set_window(None, None)
        else:
            self._sync_edits()

    def _on_edit_changed(self, *_):
        if self.window_check.isChecked():
            self._edit_timer.start()

    def _apply_edits(self):
        """Apply: the pickers' window when the box is ticked; untouched
        pickers (no window) change nothing."""
        self._edit_timer.stop()
        if not self.window_check.isChecked():
            if self._window is not None:
                self.set_window(None, None)
            return
        self.set_window(_py(self.start_edit.dateTime()), _py(self.end_edit.dateTime()))

    # ------------------------------------------------------------ the model
    def map_model(self) -> Dict[str, Any]:
        return self._model

    # ------------------------------------------------------------ drawing
    def _font(self, px, bold=False) -> QFont:
        f = _theme.font("ui", px, QFont.Bold if bold else QFont.Normal)
        return f

    def _text(self, text, x, y, px=12, colour=TEXT, bold=False, parent=None) -> QGraphicsSimpleTextItem:
        item = QGraphicsSimpleTextItem(str(text))
        item.setFont(self._font(px, bold))
        item.setBrush(QBrush(QColor(colour)))
        if parent is not None:
            item.setParentItem(parent)
        else:
            self.scene.addItem(item)
        item.setPos(x, y)
        return item

    def _elide(self, text, px, width) -> str:
        fm = QFontMetricsF(self._font(px))
        return fm.elidedText(str(text), Qt.ElideMiddle, width) if fm.width(str(text)) > width else str(text)

    def _box(self, rect: QRectF, fill, stroke, width=1.2) -> QGraphicsPathItem:
        path = QPainterPath()
        path.addRoundedRect(rect, 10, 10)
        item = QGraphicsPathItem(path)
        item.setBrush(QBrush(QColor(fill)))
        item.setPen(QPen(QColor(stroke), width))
        self.scene.addItem(item)
        return item

    def _node(self, node, rect: QRectF, centre=False) -> QGraphicsPathItem:
        program = node["kind"] == "program"
        stroke = PROGRAM if program else FILE
        box = self._box(rect, PROGRAM_FILL if program else FILE_FILL, stroke, 2.4 if centre else 1.3)
        box.setData(0, "node")
        box.setData(1, node["id"])
        box.setCursor(Qt.PointingHandCursor)
        label = node["label"]
        links = [l for l in self._model["links"]
                 if (l["program_node"] if program else l["file_node"]) == node["id"]]
        proven = sum(1 for l in links if l["link_kind"] == "proven")
        nearby = len(links) - proven
        name = label.rsplit("\\", 1)[-1] if "\\" in label else label
        pad = 14.0
        width = rect.width() - 2 * pad
        self._text(self._elide(name, 15 if centre else 13, width), rect.x() + pad, rect.y() + 10,
                   15 if centre else 13, TEXT, True, box)
        if node.get("overflow"):
            box.setToolTip("%s with fewer proven links, gathered in one box: click it for their evidence"
                           % label)
            path_text = "gathered: the map shows %d boxes at most" % MAP_NODE_CAP
            info = "{:,} proven, {:,} nearby".format(proven, nearby)
            first = self._first.get(node["id"]) if not centre else None
            if first:
                info += " - first %s" % _ts_short(first)
        elif node.get("busy"):
            # busy results, no map yet (B1): said so, never "0 proven"
            box.setToolTip(BUSY_WORDS)
            path_text = "another run is writing them"
            info = "search again in a moment"
        else:
            box.setToolTip(label)
            path_text = label if centre else self._elide(label, 11, width)
            # one line, no kind word (CE48-ID-2's (b)): the box's colour says it
            info = "%d proven · %d nearby" % (proven, nearby)
            first = self._first.get(node["id"]) if not centre else None
            if first:
                info += " · first %s" % _ts_detail(first)
        self._text(self._elide(path_text, 11, width) if node.get("overflow") else path_text,
                   rect.x() + pad, rect.y() + (36 if centre else 33), 11, MUTED, False, box)
        self._text(self._elide(info, 11, width), rect.x() + pad, rect.y() + (58 if centre else 54),
                   11, MUTED, False, box)
        self._node_items[node["id"]] = box
        return box

    def _sides(self, sats: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Left and right by time (the review's M3): a satellite whose first
        link is at or before the median first time goes left (ties stay
        together there), a later one right; one with no time and the "+N"
        box go right."""
        plain = [n for n in sats if not n.get("overflow")]
        times = sorted(self._first[n["id"]] for n in plain if self._first.get(n["id"]))
        median = times[(len(times) - 1) // 2] if times else None
        left = [n for n in plain if median is not None and self._first.get(n["id"])
                and self._first[n["id"]] <= median]
        ids = {n["id"] for n in left}
        right = [n for n in plain if n["id"] not in ids] + [n for n in sats if n.get("overflow")]
        return left, right

    def _draw(self, previous=None):
        """The map. Per side, three columns: the satellites, their label
        column (each satellite's link labels at its own row) and the curves,
        which start at the label column's outer edge with a short straight
        lead-in - so no curve crosses a label (the re-review's V1)."""
        if self._fade is not None:
            self._fade.stop()
            self._fade = None
        self.scene.clear()
        self._link_items, self._node_items = {}, {}
        model = self._model
        nodes = {n["id"]: n for n in model["nodes"]}
        centre_id = model["centre"]
        left, right = self._sides(model["nodes"][1:])

        # the header: the chosen window, written on the map
        if self._window:
            s, e = _as_datetime(self._window[0]), _as_datetime(self._window[1])
            head = "Window %s to %s (UTC, the end not included)" % (s.strftime("%Y-%m-%d %H:%M"),
                                                                    e.strftime("%Y-%m-%d %H:%M"))
        else:
            head = "Window: every time (a Prefetch run reaches %d minutes past its start)" % (
                file_links.run_reach_minutes())
        self._text(head, 24, 16, 15, TEXT, True)
        sub = ("Earlier on the left, later on the right. Click a node or a link for its evidence rows.")
        if self._notes:
            sub += "  " + self._notes
        self._text(sub, 24, 44, 11, MUTED)

        # the centre box, wide enough for its whole (masked) path
        centre = nodes[centre_id]
        fm = QFontMetricsF(self._font(11))
        cw = max(320.0, min(620.0, fm.width(centre["label"]) + 40.0))
        rows = max(len(left), len(right), 1)
        col_h = rows * _ROW_H
        lx = 24.0
        left_outer = lx + _COL_W + _LABEL_W          # the left label column's outer edge
        cx = left_outer + _GAP if left else lx + 40.0
        right_outer = cx + cw + _GAP                   # the right label column's outer edge
        rx = right_outer + _LABEL_W
        ch = 92.0
        cy = _TOP + max(col_h, ch) / 2 - ch / 2
        crect = QRectF(cx, cy, cw, ch)
        self._node(centre, crect, centre=True)

        rects: Dict[str, QRectF] = {}
        for column, x in ((left, lx), (right, rx)):
            top = _TOP + (max(col_h, ch) - len(column) * _ROW_H) / 2
            for i, node in enumerate(column):
                r = QRectF(x, top + i * _ROW_H + 6, _COL_W, _ROW_H - 16)
                rects[node["id"]] = r
                self._node(node, r)

        if not model["links"] and not centre.get("busy"):
            # a busy centre (no map yet) says so itself, never "No links" (B1)
            self._text("No links %s." % ("in this window" if self._window else "for this subject"),
                       cx + 14, cy + ch + 18, 12, MUTED)

        # the links: one curve each, program -> file (LINKS_PER_PAIR at most
        # between one pair; its node lists them all)
        pairs: Dict[Tuple[str, str], List[int]] = {}
        for i, link in enumerate(model["links"]):
            pairs.setdefault((link["file_node"], link["program_node"]), []).append(i)
        old = set()
        for link in previous or ():
            old.add((link["file_node"], link["program_node"], link["ts"], link["source"], link["link_kind"]))
        fresh = []
        for (fid, pid), idxs in pairs.items():
            sat = pid if fid == centre_id else fid
            r = rects.get(sat)
            if r is None:
                continue
            on_left = r.x() < cx
            outer = left_outer if on_left else right_outer
            drawn = idxs[:LINKS_PER_PAIR]
            for k, i in enumerate(drawn):
                link = model["links"][i]
                spread = (k - (len(drawn) - 1) / 2.0) * min(9.0, 50.0 / max(1, len(drawn)))
                a = QPointF(outer, r.center().y() + spread * 0.4)
                b = QPointF(crect.left(), crect.center().y() + spread) if on_left else \
                    QPointF(crect.right(), crect.center().y() + spread)
                item = self._link(i, link, a, b, program_at_sat=(sat == pid), on_left=on_left)
                if previous is not None and (fid, pid, link["ts"], link["source"], link["link_kind"]) not in old:
                    fresh.append(item)
            labelled = idxs[:LABELS_PER_PAIR]
            for k, i in enumerate(labelled):
                more = len(idxs) - len(labelled) if k == len(labelled) - 1 else 0
                self._label(model["links"][i], i, r, k, len(labelled), on_left, outer, more)

        right_edge = rx + _COL_W if right else cx + cw
        self._timeline(_TOP + max(col_h, ch) + 40, max(right_edge, 900.0))
        rect = self.scene.itemsBoundingRect().adjusted(-16, -16, 16, 16)
        self.scene.setSceneRect(rect)
        self._fit()
        if fresh:
            self._fade_in(fresh)

    def _link(self, index, link, at_column: QPointF, at_centre: QPointF, program_at_sat: bool,
              on_left: bool) -> QGraphicsPathItem:
        """One link: from the label column's outer edge, a short straight
        lead-in, then a curve to the centre box; drawn from the program's
        side to the file's, the arrowhead at the file."""
        proven = link["link_kind"] == "proven"
        colour = QColor(PROVEN if proven else NEARBY)
        lead = QPointF(at_column.x() + (_LEAD if on_left else -_LEAD), at_column.y())
        dx = (at_centre.x() - lead.x()) * 0.5
        path = QPainterPath()
        if program_at_sat:                # program (satellite) -> file (centre)
            path.moveTo(at_column)
            path.lineTo(lead)
            path.cubicTo(QPointF(lead.x() + dx, lead.y()), QPointF(at_centre.x() - dx, at_centre.y()), at_centre)
            end = at_centre
        else:                             # program (centre) -> file (satellite)
            path.moveTo(at_centre)
            path.cubicTo(QPointF(at_centre.x() - dx, at_centre.y()), QPointF(lead.x() + dx, lead.y()), lead)
            path.lineTo(at_column)
            end = at_column
        item = QGraphicsPathItem(path)
        pen = QPen(colour, 2.0)
        pen.setStyle(Qt.SolidLine if proven else Qt.DashLine)
        pen.setCapStyle(Qt.RoundCap)
        item.setPen(pen)
        item.setBrush(QBrush(Qt.NoBrush))
        item.setData(0, "link")
        item.setData(1, index)
        item.setToolTip("%s  %s (%s)" % (link["ts"] or "no time", link["words"], link["source"]))
        item.setCursor(Qt.PointingHandCursor)
        item.setZValue(-1)
        self.scene.addItem(item)
        # the arrowhead: the program's side towards the file's
        angle = path.angleAtPercent(1.0)
        from math import cos, radians, sin
        rad = radians(angle)
        back = QPointF(-cos(rad), sin(rad))
        side = QPointF(-sin(rad), -cos(rad))
        head = QPolygonF([end, end + back * 10 + side * 5, end + back * 10 - side * 5])
        arrow = QGraphicsPolygonItem(head)
        arrow.setBrush(QBrush(colour))
        arrow.setPen(QPen(colour, 1.0))
        arrow.setZValue(-1)
        self.scene.addItem(arrow)
        item._arrow = arrow
        self._link_items[index] = item
        return item

    def _label(self, link, index: int, sat: QRectF, k: int, count: int, on_left: bool, outer: float,
               more: int = 0):
        """A link's time and words in its satellite's label column, at the
        satellite's own row (the re-review's V1): no curve enters the
        column, so none crosses a label. The box has data(0) "label" and
        data(1) the index of its link; its two texts are its children, the
        words not bold. The words are short (CE48-ID-2's (a), _label_words);
        the box's tooltip holds the full ones."""
        time_text = _ts_label(link["ts"])
        if more > 0:
            time_text += "   +%d more: click the node" % more
        fm_b = QFontMetricsF(self._font(11, True))
        fm = QFontMetricsF(self._font(11))
        room = _LABEL_W - 28
        words = _label_words(link, fm, room)
        if fm_b.width(time_text) > room:
            time_text = fm_b.elidedText(time_text, Qt.ElideRight, room)
        width = max(fm_b.width(time_text), fm.width(words)) + 14
        height = 32.0
        x = outer - 6 - width if on_left else outer + 6
        top = sat.center().y() - (count * height + (count - 1) * 4) / 2
        y = top + k * (height + 4)
        bg = QGraphicsRectItem(QRectF(x, y, width, height))
        bg.setBrush(QBrush(QColor(GROUND)))
        bg.setPen(QPen(Qt.NoPen))
        bg.setData(0, "label")
        bg.setData(1, int(index))
        bg.setToolTip("%s  %s" % (link["ts"] or "no time", link["words"]))
        self.scene.addItem(bg)
        self._text(time_text, x + 7, y + 1, 11, TEXT, True, parent=bg)
        self._text(words, x + 7, y + 16, 11, PROVEN if link["link_kind"] == "proven" else NEARBY,
                   False, parent=bg)

    def _timeline(self, y: float, right: float):
        """A dot per link at its time, under the map (the window's span when
        one is chosen, else the links' own)."""
        links = self._model["links"]
        times = [file_links._dt(l["ts"]) for l in links if l["ts"]]
        if self._window:
            lo, hi = _as_datetime(self._window[0]), _as_datetime(self._window[1])
        elif times:
            lo, hi = min(times), max(times)
        else:
            return
        x0, x1 = 40.0, right - 40.0
        line = QGraphicsRectItem(QRectF(x0, y, x1 - x0, 1.5))
        line.setBrush(QBrush(QColor(EDGE)))
        line.setPen(QPen(Qt.NoPen))
        self.scene.addItem(line)
        span = max(1.0, (hi - lo).total_seconds())
        for i, link in enumerate(links):
            t = file_links._dt(link["ts"])
            if t is None:
                continue
            x = x0 + (x1 - x0) * min(1.0, max(0.0, (t - lo).total_seconds() / span))
            dot = QGraphicsEllipseItem(QRectF(x - 5, y - 4.5, 10, 10))
            colour = QColor(PROVEN if link["link_kind"] == "proven" else NEARBY)
            dot.setBrush(QBrush(colour))
            dot.setPen(QPen(QColor(GROUND), 1.0))
            dot.setData(0, "tick")
            dot.setData(1, i)
            dot.setToolTip("%s  %s" % (link["ts"], link["words"]))
            self.scene.addItem(dot)
        self._text(lo.strftime("%Y-%m-%d %H:%M"), x0, y + 12, 11, MUTED)
        end_text = self._text(hi.strftime("%Y-%m-%d %H:%M"), x1, y + 12, 11, MUTED)
        end_text.setPos(x1 - end_text.boundingRect().width(), y + 12)
        self._text("time (UTC)", (x0 + x1) / 2 - 30, y + 12, 11, MUTED)

    def _fade_in(self, items):
        """A window change: the links that arrive fade in (motion only where
        it means something; nothing moves while idle)."""
        anim = QVariantAnimation(self)
        anim.setStartValue(0.15)
        anim.setEndValue(1.0)
        anim.setDuration(400)

        def step(value):
            for it in items:
                try:
                    it.setOpacity(float(value))
                    it._arrow.setOpacity(float(value))
                except RuntimeError:
                    pass
        anim.valueChanged.connect(step)
        step(0.15)
        anim.start()
        self._fade = anim

    def _fit(self):
        """Whole when it reads (CE48-ID-2's V3): a map whose whole scene fits
        at FIT_WHOLE_SCALE (0.6) or more is fitted whole; a bigger one is
        shown at MIN_SCALE (the re-review's V2), the rest scrolled, centred
        on the centre node's box. With Fit all on the whole scene fits at
        any scale, also when the window is resized."""
        if getattr(self, "_zoomed", False):
            return                        # the user's own zoom stays
        rect = self.scene.sceneRect()
        vp = self.view.viewport().size()
        if rect.width() <= 0 or rect.height() <= 0 or vp.width() <= 0 or vp.height() <= 0:
            return
        whole = min((vp.width() - 6) / rect.width(), (vp.height() - 6) / rect.height())
        if self._fit_all_on() or whole >= FIT_WHOLE_SCALE:
            # Fit all, or a map small enough to be read whole (V3)
            scale = max(0.05, min(1.0, whole))
            self.view.resetTransform()
            self.view.scale(scale, scale)
            self.view.centerOn(rect.center())
            return
        scale = MIN_SCALE
        self.view.resetTransform()
        self.view.scale(scale, scale)
        centre = self._node_items.get(self._model.get("centre"))
        self.view.centerOn(centre.sceneBoundingRect().center() if centre is not None else rect.center())

    def _fit_all_on(self) -> bool:
        btn = getattr(self, "fit_all_btn", None)
        return btn is not None and btn.isChecked()

    def _on_fit_all(self, on: bool):
        """The Fit all button: the whole scene, or back to the readable scale."""
        self._zoomed = False
        self._fit()

    def _end_fit_all(self):
        """The user zoomed or chose another time window: Fit all ends."""
        btn = getattr(self, "fit_all_btn", None)
        if btn is not None and btn.isChecked():
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)

    def zoom(self, factor: float):
        """Ctrl and the wheel: the user's own zoom (ends Fit all; kept on a
        resize until the map is redrawn or Fit all is clicked), clamped to
        ZOOM_MIN..ZOOM_MAX (past the range it stops at the limit)."""
        self._end_fit_all()
        self._zoomed = True
        now = self.view.transform().m11()
        if now <= 0:
            return
        target = min(ZOOM_MAX, max(ZOOM_MIN, now * factor))
        self.view.scale(target / now, target / now)

    # ------------------------------------------------------------ evidence
    def _on_map_click(self, kind, value):
        if kind in ("link", "tick"):
            self.show_evidence(int(value))
        elif kind == "node":
            self.show_node_evidence(str(value))

    def _highlight(self, links: Sequence[int], node_id: Optional[str] = None):
        for i, item in self._link_items.items():
            pen = item.pen()
            pen.setWidthF(3.6 if i in links else 2.0)
            item.setPen(pen)
        for nid, box in self._node_items.items():
            pen = box.pen()
            pen.setWidthF(3.4 if nid == node_id else (2.4 if nid == self._model.get("centre") else 1.3))
            box.setPen(pen)

    def _fill_evidence(self, pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]]):
        """List evidence rows in steps (ROWS_PER_STEP a turn of the event
        loop), EVIDENCE_ROW_CAP at most; a cap hit is said (the re-review's
        L-b). A newer click replaces what is still to come."""
        cap = EVIDENCE_ROW_CAP
        total = len(pairs)
        self._evidence_links = pairs[:cap]
        self._evidence_pending = list(range(len(self._evidence_links)))
        self._evidence_timer.stop()
        self.evidence.setRowCount(0)
        self.record.setRowCount(0)
        if total > cap:
            self.evidence_note.setText("Only the first {:,} of {:,} evidence rows are listed (the evidence "
                                       "limit): click one link for its own rows.".format(cap, total))
        else:
            self.evidence_note.setText("")
        self.evidence_note.setVisible(total > cap)
        self._evidence_step()

    def _evidence_step(self):
        if not self._evidence_pending:
            return
        t, c = self.evidence, self._ecol
        step = self._evidence_pending[:ROWS_PER_STEP]
        self._evidence_pending = self._evidence_pending[ROWS_PER_STEP:]
        row = t.rowCount()
        t.setUpdatesEnabled(False)
        t.setRowCount(row + len(step))
        for i in step:
            ref, link = self._evidence_links[i]
            t.setItem(row, c["Source"], _item(_ref_source(ref, link)))
            t.setItem(row, c["Database"], _item(ref.get("db")))
            t.setItem(row, c["Table"], _item(ref.get("table")))
            t.setItem(row, c["Row"], _item(ref.get("rowid")))
            t.setItem(row, c["Time"], _item(link.get("ts") or ""))
            t.setItem(row, c["Link"], _item("%s: %s" % (link["link_kind"], link["words"])))
            row += 1
        t.setUpdatesEnabled(True)
        if self._evidence_pending:
            self._evidence_timer.start()

    def show_evidence(self, link_index: int) -> List[Dict[str, Any]]:
        """List one link's evidence rows; returns its refs."""
        links = self._model.get("links") or []
        if not 0 <= link_index < len(links):
            return []
        link = links[link_index]
        refs = link["evidence"]
        self._fill_evidence([(ref, link) for ref in refs])
        self.evidence_title.setText("Evidence of one %s link (%s)" % (link["link_kind"], _ts_short(link["ts"])))
        self._highlight([link_index])
        return refs

    def show_node_evidence(self, node_id: str) -> List[Dict[str, Any]]:
        """List the evidence rows of every link of one node; returns the refs."""
        links = self._model.get("links") or []
        centre = self._model.get("centre")
        picked = [i for i, l in enumerate(links)
                  if node_id == centre or l["file_node"] == node_id or l["program_node"] == node_id]
        pairs = [(ref, links[i]) for i in picked for ref in links[i]["evidence"]]
        self._fill_evidence(pairs)
        node = next((n for n in self._model.get("nodes", []) if n["id"] == node_id), None)
        self.evidence_title.setText("Evidence of %d %s of %s" % (
            len(picked), "link" if len(picked) == 1 else "links",
            (node or {}).get("label", "the node").rsplit("\\", 1)[-1]))
        self._highlight(picked, node_id)
        return [ref for ref, _link in pairs]

    def _on_evidence_row(self):
        row = self.evidence.currentRow()
        self.record.setRowCount(0)
        if not 0 <= row < len(self._evidence_links) or not self._artifacts_dir:
            return
        ref, _link = self._evidence_links[row]
        values = file_links.read_evidence_row(self._artifacts_dir, ref)
        self.record.setRowCount(len(values))
        for i, (name, value) in enumerate(values):
            shown = _mask(value if value is not None else "", self.mask_names)
            self.record.setItem(i, 0, _item(name))
            self.record.setItem(i, 1, _item(shown[:2000], shown[:4000]))
