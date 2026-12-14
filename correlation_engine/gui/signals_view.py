"""
Signals view - the case's signal alerts (Signal over noise, round CE48-4;
design section 3, "Desktop").

A signal Wing (first seen on this machine, a staged chain) raises one alert
per program and kind; the Behavioural engine stores them in
correlation_results.db (``signal_alerts``, ResultsDatabase.get_signal_alerts)
and keeps them across runs: a re-run updates a row it finds again (latest
severity, the highest any run gave in ``peak_severity``) and never drops one.

Layout:
- Header: how many signals, and what a signal is (a program, never a person).
- Table: Severity, Title, Program, First seen, Origin, Steps - newest first by
  first seen. The Program is the alert's masked ``subject_path`` (profile
  folders and account names read ``<user>``); no cell names a person.
- Evidence: selecting a row lists the ``behaviour_hits`` rows the alert rests
  on (``evidence_for``); the Behaviour Results tab beside this one has their
  people, steps and artifact rows.

Severity is the Behaviour Results palette (``behaviour_results_view.
display_severity``), never a second one: red is for high and critical only.
A row whose severity was lowered by a later run says "was <peak>" (the lead's
ruling Q4). Origin (provenance, round CE48-5) says where the program came
from: a download's host, the kind of arrival (web mark, mail attachment,
archive, installer), "unknown" when nothing records it, and "Not checked
yet" for an alert no origin was read for (the download-less chain, an alert
stored before step 5). Its tooltip has the origin's words.

Headless parts (SIGNAL_COLUMNS, severity_token, alert_title, severity_text,
origin_text, load_signal_alerts) need no QApplication.
"""

import logging
from typing import Any, Dict, List

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QScrollArea, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import behaviour_results_view as _brv
from .crow_eye_icons import CrowEyeIcons
from ui import app_theme as _theme

logger = logging.getLogger(__name__)

SIGNAL_COLUMNS = ("Severity", "Title", "Program", "First seen", "Origin", "Steps")

# What an alert's kind says, as its row's title (the design's titles; the
# chain's "every hour since" waits for rhythm, step 7)
KIND_TITLES = {
    "first_seen": {"program": "New program on this machine", "file": "New file on this machine"},
    "chain": {"program": "Program staged and set to start", "file": "File staged and set to start"},
}
ORIGIN_NOT_CHECKED = "Not checked yet"
# How an origin's kind reads in its cell (a download reads its host)
ORIGIN_LABELS = {
    "browser_download": "a browser download", "mark_of_the_web": "web mark",
    "mail_attachment": "mail attachment", "archive_extraction": "archive",
    "installer": "installer", "usb_copy": "USB copy", "mounted_image": "mounted image",
    "unknown": "unknown",
}
EVIDENCE_COLUMNS = ("Behaviour Wing", "Severity", "When", "Steps", "Note")


def origin_text(alert: Dict[str, Any]) -> str:
    """An alert's Origin cell: a download's host, the kind of arrival, or
    "unknown"; ", risky" after a risky one; ORIGIN_NOT_CHECKED when no
    origin was read."""
    origin = alert.get("origin")
    if not isinstance(origin, dict) or not origin.get("kind"):
        return ORIGIN_NOT_CHECKED
    kind = str(origin.get("kind"))
    text = str(origin.get("host") or "") if kind == "browser_download" else ""
    text = text or ORIGIN_LABELS.get(kind, kind.replace("_", " "))
    return text + (", risky" if origin.get("risky") else "")


def signals_tab_icon():
    """The Signals tab's icon (CrowEyeIcons, never an emoji)."""
    return CrowEyeIcons.target()


def severity_token(alert: Dict[str, Any]) -> str:
    """The Behaviour Results palette's token for an alert's severity."""
    return _brv.display_severity({"severity": alert.get("severity")})


def alert_title(alert: Dict[str, Any]) -> str:
    """Never empty: the kind's title for its subject, else the kind itself."""
    kind = str(alert.get("kind") or "").strip()
    subject = str(alert.get("subject") or "program").strip().lower()
    titles = KIND_TITLES.get(kind) or {}
    return titles.get(subject) or titles.get("program") or (
        "Signal: %s" % kind.replace("_", " ") if kind else "Signal")


def severity_text(alert: Dict[str, Any]) -> str:
    """'Low', or 'Low (was medium)' when a later run lowered it (Q4)."""
    severity = str(alert.get("severity") or "info").strip().lower()
    peak = str(alert.get("peak_severity") or "").strip().lower()
    text = severity.title()
    if peak and peak != severity:
        text += " (was %s)" % peak
    return text


def _first_seen_text(alert: Dict[str, Any]) -> str:
    first, last = alert.get("first_ts"), alert.get("last_ts")
    text = str(first or "(no time)")
    if last and last != first:
        text += "\nlast %s" % last
    return text


def load_signal_alerts(database_path: str) -> List[Dict[str, Any]]:
    """The case's alerts, newest first by first seen."""
    from ..engine.database_persistence import ResultsDatabase
    db = ResultsDatabase(database_path)
    try:
        alerts = db.get_signal_alerts()
    finally:
        db.close()
    alerts.sort(key=lambda a: (str(a.get("first_ts") or ""), a.get("alert_id") or 0), reverse=True)
    return alerts


class SignalsView(QWidget):
    """The case's signal alerts, one row each, and the hits behind the
    selected one."""

    def __init__(self, database_path: str, parent=None):
        super().__init__(parent)
        self.database_path = database_path
        self.alerts: List[Dict[str, Any]] = []
        self._evidence_cache: Dict[int, List[Dict[str, Any]]] = {}
        try:
            self.alerts = load_signal_alerts(database_path)
            self._prefetch_evidence()
        except Exception as e:
            logger.exception("Signals: the case's signal alerts could not be read")
            self._error = str(e)
        else:
            self._error = ""
        self._build()
        self._fill()

    def _prefetch_evidence(self):
        """Every alert's behaviour_hits rows, read in one pass (the Steps
        column needs them)."""
        from ..engine.database_persistence import ResultsDatabase
        self._evidence_cache = {row: [] for row in range(len(self.alerts))}
        wanted = {int(h) for a in self.alerts for h in (a.get("hit_ids") or [])}
        if not wanted:
            return
        db = ResultsDatabase(self.database_path)
        try:
            by_id = {h["hit_id"]: h for h in db.get_behaviour_hits_by_ids(sorted(wanted))}
        finally:
            db.close()
        for row, alert in enumerate(self.alerts):
            hits = [by_id[int(h)] for h in (alert.get("hit_ids") or []) if int(h) in by_id]
            self._evidence_cache[row] = sorted(
                hits, key=lambda h: (h.get("first_ts") or "", h.get("hit_id") or 0))

    # ------------------------------------------------------------------ layout
    def _build(self):
        root = QVBoxLayout(self)
        root.setSpacing(6)
        root.setContentsMargins(4, 4, 4, 4)

        header = QFrame()
        header.setObjectName("sgHeader")
        _theme.set_card(header)
        hl = QVBoxLayout(header)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(12)
        glyph = QLabel()
        glyph.setPixmap(signals_tab_icon().pixmap(22, 22))
        top.addWidget(glyph)
        top.addWidget(_brv._label("Signals", role="section"))
        self.count_lbl = _brv._label("", status="accent")
        self.count_lbl.setFont(_theme.font("ui", 12, QFont.Bold))
        top.addWidget(self.count_lbl)
        top.addStretch()
        hl.addLayout(top)
        self.note_lbl = _brv._label(
            "All runs of this case, not only the last one: one row per program a signal Wing "
            "raised on this machine (first seen, a staged chain). A signal names a program, "
            "never a person: profile "
            "folders and account names read <user>. Select a row for the behaviour hits it "
            "rests on; the Behaviour Results tab has their steps and artifact rows.",
            role="note", wrap=True)
        self.note_lbl.setTextFormat(Qt.PlainText)
        hl.addWidget(self.note_lbl)
        root.addWidget(header)

        split = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, len(SIGNAL_COLUMNS))
        self.table.setObjectName("sgSignals")
        self.table.setHorizontalHeaderLabels(list(SIGNAL_COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        # One row of at most two lines (first and last seen); a long Steps
        # cell is elided, its tooltip has it whole. Rows measured before the
        # columns are laid out came out hundreds of pixels tall.
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.itemSelectionChanged.connect(self._show_selected)
        self.table.setMinimumHeight(150)
        split.addWidget(self.table)

        # The evidence pane scrolls as a whole, so a long note never takes
        # the signals' room (the splitter honours a child's minimum size).
        self.detail = QFrame()
        self.detail.setObjectName("sgDetail")
        _theme.set_card(self.detail)
        self.detail_layout = QVBoxLayout(self.detail)
        self.detail_layout.setContentsMargins(12, 8, 12, 8)
        self.detail_layout.setSpacing(6)
        self.detail_title = _brv._label("Evidence", role="section")
        self.detail_layout.addWidget(self.detail_title)
        self.detail_hint = _brv._label("Select a signal to see the behaviour hits it rests on.",
                                       role="muted", wrap=True)
        self.detail_layout.addWidget(self.detail_hint)
        self.detail_note = _brv._label("", role="note", wrap=True, select=True)
        self.detail_note.setTextFormat(Qt.PlainText)
        self.detail_note.hide()
        self.detail_layout.addWidget(self.detail_note)
        self.detail_layout.addStretch()
        self._evidence_table = None
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.detail)
        split.addWidget(scroll)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([300, 200])
        root.addWidget(split, 1)

    def _fill(self):
        n = len(self.alerts)
        self.count_lbl.setText("%d signal%s" % (n, "" if n == 1 else "s"))
        if self._error:
            self.detail_hint.setText("The signal alerts could not be read: %s" % self._error)
        elif not n:
            self.detail_hint.setText("This case holds no signal alerts.")
        col = {name: i for i, name in enumerate(SIGNAL_COLUMNS)}
        self.table.setRowCount(n)
        for r, alert in enumerate(self.alerts):
            token = severity_token(alert)
            sev = QTableWidgetItem(severity_text(alert))
            sev.setToolTip("%s - shown in the Behaviour Results colour '%s'%s" % (
                severity_text(alert), _brv.SEVERITY_LABELS.get(token, token),
                "; a later run lowered it from its peak" if "(was" in sev.text() else ""))
            _brv._paint_severity(sev, col["Severity"], token)
            title = QTableWidgetItem(alert_title(alert))
            title.setIcon(signals_tab_icon())
            program = QTableWidgetItem(str(alert.get("subject_path") or ""))
            program.setToolTip(program.text())
            first = QTableWidgetItem(_first_seen_text(alert))
            origin = QTableWidgetItem(origin_text(alert))
            said = alert.get("origin") if isinstance(alert.get("origin"), dict) else None
            if said is None:
                origin.setToolTip("No origin was read for this alert (it has no arrival step, or it "
                                  "was stored before origins were read).")
                _theme_muted(origin)
            else:
                origin.setToolTip(str(said.get("words") or origin.text()))
            steps = QTableWidgetItem(self._steps_text(r, alert))
            steps.setToolTip(steps.text())
            for name, item in (("Severity", sev), ("Title", title), ("Program", program),
                               ("First seen", first), ("Origin", origin), ("Steps", steps)):
                self.table.setItem(r, col[name], item)
        _brv._fit_columns(self.table, stretch=col["Steps"], cap=420)
        if n:
            self.table.horizontalHeader().setSectionResizeMode(col["Program"], QHeaderView.Interactive)

    # ---------------------------------------------------------------- evidence
    def evidence_for(self, row: int) -> List[Dict[str, Any]]:
        """The behaviour_hits rows (get_behaviour_hits dicts) the alert in
        ``row`` lists, oldest first."""
        if row < 0 or row >= len(self.alerts):
            return []
        if row not in self._evidence_cache:
            from ..engine.database_persistence import ResultsDatabase
            db = ResultsDatabase(self.database_path)
            try:
                self._evidence_cache[row] = db.get_behaviour_hits_by_ids(
                    self.alerts[row].get("hit_ids") or [])
            finally:
                db.close()
        return self._evidence_cache[row]

    def _steps_text(self, row: int, alert: Dict[str, Any]) -> str:
        """The steps of the alert's fullest hit, and how many hits it joins."""
        try:
            hits = self.evidence_for(row)
        except Exception as e:
            logger.warning("Signals: the evidence of an alert could not be read: %s", e)
            hits = []
        if not hits:
            n = int(alert.get("hits") or 0)
            return "%d hit%s" % (n, "" if n == 1 else "s")
        fullest = max(hits, key=lambda h: len(h.get("steps") or []))
        text = _brv.step_summary(fullest) or str(fullest.get("wing_name") or "")
        if len(hits) > 1:
            text += "  (+%d more hit%s)" % (len(hits) - 1, "" if len(hits) == 2 else "s")
        return text

    def _show_selected(self):
        rows = sorted({i.row() for i in self.table.selectedItems()})
        if not rows:
            return
        alert = self.alerts[rows[0]]
        hits = self.evidence_for(rows[0])
        # The section role is upper-case; the path goes in the hint, as stored.
        self.detail_title.setText("Evidence: %d behaviour hit%s" % (
            len(hits), "" if len(hits) == 1 else "s"))
        self.detail_hint.setText(
            "%s - pointers to UBA behaviour events, not evidence on their own: open the "
            "Behaviour Results tab for each hit's events and the artifact rows they name." % (
                alert.get("subject_path") or "this signal"))
        values = []
        for h in hits:
            # The word shown is the hit's alert severity, so its colour is too
            # (one palette with the signal rows above).
            token = severity_token(h)
            sev = QTableWidgetItem(str(h.get("severity") or "").title() or "-")
            _brv._paint_severity(sev, 1, token)
            values.append([h.get("wing_name") or h.get("wing_id") or "", sev,
                           _brv.span_text(h.get("first_ts"), h.get("last_ts")),
                           _brv.step_summary(h), h.get("note") or ""])
        # One line per hit (the note is long; it is in the row's tooltip and,
        # once per distinct note, in full under the table).
        table = _brv._table(list(EVIDENCE_COLUMNS), values, stretch=4, max_rows=6, cap=320,
                            wrap=False)
        if self._evidence_table is not None:
            self.detail_layout.removeWidget(self._evidence_table)
            self._evidence_table.setParent(None)
            self._evidence_table.deleteLater()
        # _fit_height measures the header before the theme's font reaches it
        # and came out a few pixels short (a scroll bar over two rows).
        table.setFixedHeight(table.minimumHeight() + 10)
        self._evidence_table = table
        self.detail_layout.insertWidget(2, table)
        notes = []
        for h in hits:
            note = str(h.get("note") or "").strip()
            if note and note not in notes:
                notes.append(note)
        self.detail_note.setText("\n\n".join(notes))
        self.detail_note.setVisible(bool(notes))


def _theme_muted(item: QTableWidgetItem):
    from PyQt5.QtGui import QBrush, QColor
    item.setData(Qt.ForegroundRole, QBrush(QColor(_brv.MUTED_TONE)))
