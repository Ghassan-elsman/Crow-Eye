"""
Database Results Loader Dialog
Allows users to browse and load correlation results from multiple databases.
"""

import sqlite3
from pathlib import Path
from typing import List, Dict, Any, Optional
import sys
from datetime import datetime, timedelta

from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QFileDialog, QMessageBox,
    QHeaderView, QCheckBox, QGroupBox, QComboBox, QLineEdit,
    QSplitter, QTextEdit, QWidget
)
from PyQt5.QtCore import Qt, pyqtSignal, QThread, QObject
from PyQt5.QtGui import QFont

from ..engine.database_persistence import ResultsDatabase, not_skipped_sql
from .ui_styling import CorrelationEngineStyles
from .crow_eye_icons import CrowEyeIcons
from ui.app_theme import set_variant, set_status, STATUS_COLORS, font as theme_font
from PyQt5.QtGui import QColor


# Windows' own UTC-to-local conversion, which keeps each year's zone rule
# (local_offset_minutes): set up once, on a kernel32 handle of this module's
# own, so its argtypes are not every caller's
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _SYSTEMTIME(ctypes.Structure):
        _fields_ = [(n, wintypes.WORD) for n in (
            "wYear", "wMonth", "wDayOfWeek", "wDay", "wHour", "wMinute", "wSecond", "wMilliseconds")]

    try:
        _to_local_time = ctypes.WinDLL("kernel32").SystemTimeToTzSpecificLocalTimeEx
        _to_local_time.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SYSTEMTIME), ctypes.POINTER(_SYSTEMTIME)]
        _to_local_time.restype = wintypes.BOOL
    except (AttributeError, OSError):
        _to_local_time = None
else:
    _SYSTEMTIME = _to_local_time = None


def local_run_time(stored):
    """An execution's time as the list shows it: stored as UTC (SQLite's
    CURRENT_TIMESTAMP), shown in this computer's time with its zone -
    '2026-12-13 14:46:43 (UTC+02:00)' for '2026-12-13 12:46:43'. The build
    #6 test read 12:46 for a run started at 14:46, with no zone named.
    Text that is not such a time, or a time this computer cannot place
    (before 1601 or at the end of year 9999, from a database opened with
    Load Other Database), is returned as it is: one such row never stops
    the list."""
    if not stored:
        return ""
    text = str(stored).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            moment = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    else:
        return text
    minutes = local_offset_minutes(moment)
    if minutes is None:
        return text
    try:
        local = moment + timedelta(minutes=minutes)
    except OverflowError:
        return text
    sign, minutes = ("-" if minutes < 0 else "+"), abs(int(minutes))
    return f"{local.strftime('%Y-%m-%d %H:%M:%S')} (UTC{sign}{minutes // 60:02d}:{minutes % 60:02d})"


def local_offset_minutes(moment):
    """This computer's UTC offset, in minutes, at a naive UTC `moment` - by
    that date's own rule. datetime.astimezone() reads Windows' current rule
    for every year (the C runtime's localtime): on an Egypt machine,
    2020-07-01 12:00 UTC read +03:00, a summer time Egypt only kept again
    from 2023. Windows' own SystemTimeToTzSpecificLocalTimeEx keeps each
    year's rule (dynamic daylight saving), so it is asked first; elsewhere,
    or when it fails, astimezone() is the answer (the UBA's NamedZone falls
    back the same way when it has no zone name). None for a time neither
    can place (Windows' range is 1601-30827; the C runtime's is narrower)."""
    from datetime import timezone
    if sys.platform == "win32" and _to_local_time is not None:
        try:
            utc = _SYSTEMTIME(moment.year, moment.month, 0, moment.day, moment.hour, moment.minute,
                              moment.second, 0)
            out = _SYSTEMTIME()
            if _to_local_time(None, ctypes.byref(utc), ctypes.byref(out)):
                shown = datetime(out.wYear, out.wMonth, out.wDay, out.wHour, out.wMinute, out.wSecond)
                return round((shown - moment.replace(microsecond=0)).total_seconds() / 60.0)
        except (OSError, ValueError, OverflowError, ctypes.ArgumentError):
            pass
    try:
        off = moment.replace(tzinfo=timezone.utc).astimezone().utcoffset()
    except (OSError, ValueError, OverflowError):
        return None                     # [Errno 22] for 0001-01-01, 1600-06-01, 9999-12-31
    return round(off.total_seconds() / 60.0) if off is not None else 0


def group_runs(executions):
    """One row per run, from _query_executions' rows (newest first). A run's
    wings each have their execution, and a Resume adds executions for the
    wings it ran again; they share the run group. Each row keeps its
    executions (oldest first), the run's listed results counted once over
    them, its start time, and whether a Resume ran a wing of it again - so a
    stopped run and the Resume after it read as one run (the build #6 test:
    run 1 read 0 results, its Resume, run 2, read 1, for one stopped wing).
    An execution with no run group is a run of its own."""
    runs, order = {}, []
    for row in executions or []:
        key = row.get('run_group_id') or ('execution', row.get('execution_id'))
        if key not in runs:
            runs[key] = []
            order.append(key)
        runs[key].append(row)
    grouped = []
    for key in order:
        members = sorted(runs[key], key=lambda r: r.get('execution_id') or 0)
        first, last = members[0], members[-1]
        seen, resumed = set(), False
        for m in members:
            wings = set(m.get('wing_keys') or ())
            if wings & seen:
                resumed = True
            seen |= wings
        engines = []
        for m in members:
            if m.get('engine_type') and m['engine_type'] not in engines:
                engines.append(m['engine_type'])
        grouped.append({
            'execution_id': last.get('execution_id'),
            'execution_ids': [m.get('execution_id') for m in members],
            'engine_types': {m.get('execution_id'): m.get('engine_type') for m in members},
            'pipeline_name': first.get('pipeline_name'),
            'engine_type': ", ".join(engines),
            'case_name': first.get('case_name'),
            'investigator': first.get('investigator'),
            'execution_time': first.get('execution_time'),
            'result_count': sum(int(m.get('result_count') or 0) for m in members),
            'resumed': resumed,
            'run_group_id': first.get('run_group_id'),
        })
    return grouped


def run_ids_text(run):
    """The Execution ID cell: '3', or '1-4' for a run of several executions,
    with '(resumed)' when a Resume ran a wing of it again."""
    ids = [i for i in run.get('execution_ids') or [run.get('execution_id')] if i is not None]
    if not ids:
        return ""
    text = str(ids[0]) if len(ids) == 1 else (
        f"{ids[0]}-{ids[-1]}" if ids == list(range(ids[0], ids[-1] + 1)) else ", ".join(str(i) for i in ids))
    return text + (" (resumed)" if run.get('resumed') else "")


class _ExecutionsQueryWorker(QObject):
    """Runs the executions-list SQLite query off the UI thread so the loader
    dialog doesn't freeze while reading a large database."""
    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, db_path):
        super().__init__()
        self._db_path = db_path

    def run(self):
        try:
            self.finished.emit(DatabaseResultsLoaderDialog._query_executions(self._db_path))
        except Exception as e:
            self.error.emit(str(e))


class DatabaseResultsLoaderDialog(QDialog):
    """Dialog for browsing and loading correlation results from databases."""
    
    results_selected = pyqtSignal(list) # List of (database_path, execution_id, engine_type) tuples
    
    def __init__(self, parent=None, default_db_path: str = None):
        super().__init__(parent)
        self.setWindowTitle("Load Correlation Results from Database")
        self.resize(1000, 700)
        
        self.current_db_path = default_db_path
        self.executions_data = []
        
        self._init_ui()
        
        if default_db_path:
            db_path_obj = Path(default_db_path)
            if db_path_obj.exists():
                self._load_database(default_db_path)
    
    def _init_ui(self):
        """Initialize the user interface."""
        layout = QVBoxLayout(self)
        
        # Database selection section
        db_group = QGroupBox("Database Selection")
        db_layout = QVBoxLayout()
        
        db_path_layout = QHBoxLayout()
        db_path_layout.addWidget(QLabel("Current Database:"))
        self.db_path_edit = QLineEdit()
        self.db_path_edit.setReadOnly(True)
        db_path_layout.addWidget(self.db_path_edit, 1)
        
        self.browse_btn = QPushButton("Browse Current Case...")
        self.browse_btn.clicked.connect(self._browse_database)
        db_path_layout.addWidget(self.browse_btn)
        
        self.browse_other_btn = QPushButton("Load Other Database...")
        self.browse_other_btn.clicked.connect(self._browse_other_database)
        db_path_layout.addWidget(self.browse_other_btn)
        
        db_layout.addLayout(db_path_layout)
        db_group.setLayout(db_layout)
        layout.addWidget(db_group)
        
        # Executions table
        executions_group = QGroupBox("Available Executions (Select one or more)")
        executions_layout = QVBoxLayout()
        
        self.executions_table = QTableWidget()
        self.executions_table.setColumnCount(8)
        self.executions_table.setHorizontalHeaderLabels([
            "Select", "Execution ID", "Pipeline", "Engine Type", "Case Name", 
            "Investigator", "Execution Time (this computer)", "Results Count"
        ])
        self.executions_table.horizontalHeader().setStretchLastSection(False)
        self.executions_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.executions_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.executions_table.setSelectionMode(QTableWidget.MultiSelection)
        self.executions_table.itemSelectionChanged.connect(self._on_execution_selected)
        self.executions_table.doubleClicked.connect(self._load_selected)
        
        executions_layout.addWidget(self.executions_table)
        
        # Selection buttons
        selection_btn_layout = QHBoxLayout()
        select_all_btn = QPushButton("Select All")
        select_all_btn.clicked.connect(self._select_all_executions)
        selection_btn_layout.addWidget(select_all_btn)
        
        deselect_all_btn = QPushButton("Deselect All")
        deselect_all_btn.clicked.connect(self._deselect_all_executions)
        selection_btn_layout.addWidget(deselect_all_btn)
        
        selection_btn_layout.addStretch()
        
        self.selection_count_label = QLabel("0 selected")
        self.selection_count_label.setFont(theme_font("ui", 13, QFont.Bold))
        set_status(self.selection_count_label, "info")
        selection_btn_layout.addWidget(self.selection_count_label)
        
        executions_layout.addLayout(selection_btn_layout)
        
        executions_group.setLayout(executions_layout)
        layout.addWidget(executions_group, 1)
        
        # Details section
        details_group = QGroupBox("Execution Details")
        details_layout = QVBoxLayout()
        
        self.details_text = QTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setMaximumHeight(150)
        details_layout.addWidget(self.details_text)
        
        details_group.setLayout(details_layout)
        layout.addWidget(details_group)
        
        # Buttons
        button_layout = QHBoxLayout()
        button_layout.addStretch()
        
        self.load_btn = QPushButton("Load Selected")
        self.load_btn.clicked.connect(self._load_selected)
        self.load_btn.setEnabled(False)
        button_layout.addWidget(self.load_btn)
        
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(cancel_btn)

        layout.addLayout(button_layout)

        # Descriptive icons (Crow-Eye SVG set — no emojis)
        self.browse_btn.setIcon(CrowEyeIcons.folder())
        self.browse_other_btn.setIcon(CrowEyeIcons.folder())
        select_all_btn.setIcon(CrowEyeIcons.add())
        deselect_all_btn.setIcon(CrowEyeIcons.close())
        self.load_btn.setIcon(CrowEyeIcons.history())
        cancel_btn.setIcon(CrowEyeIcons.close())

        # The site look for the whole dialog (without it the dialog renders in
        # default white Qt chrome). Must run AFTER all widgets exist. The
        # buttons take the role family: Load Selected is the main action,
        # the rest are everyday.
        for b, variant in ((self.load_btn, "primary"), (self.browse_btn, "ghost"),
                           (self.browse_other_btn, "ghost"), (select_all_btn, "ghost"),
                           (deselect_all_btn, "ghost"), (cancel_btn, "ghost")):
            set_variant(b, variant)
        CorrelationEngineStyles.apply_evidence_detail_styling(self, clear_inline=True)
    
    def _browse_database(self):
        """Browse for a database file in current case."""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Correlation Results Database",
            str(Path(self.current_db_path).parent) if self.current_db_path else "",
            "SQLite Database (*.db);;All Files (*.*)"
        )
        
        if file_path:
            self._load_database(file_path)
    
    def _browse_other_database(self):
        """Browse for a database file from any location."""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Correlation Results Database from Other Case",
            "",
            "SQLite Database (*.db);;All Files (*.*)"
        )
        
        if file_path:
            self._load_database(file_path)
    
    @staticmethod
    def _query_executions(db_path: str) -> List[Dict[str, Any]]:
        """PURE-DATA: read the executions list from the DB (no Qt). Safe to run
        on a worker thread — opens/uses/closes its own connection within scope."""
        with ResultsDatabase(db_path) as db:
            cursor = db.conn.cursor()
            columns = {r[1] for r in cursor.execute("PRAGMA table_info(executions)")}
            group = "e.run_group_id" if 'run_group_id' in columns else "NULL"
            # the results a run lists: not a SKIPPED Wing's row, nor a partial
            # run a Resume ran again (SUPERSEDED), as the execution row counts
            cursor.execute("""
                SELECT
                    e.execution_id, e.pipeline_name, e.engine_type, e.case_name,
                    e.investigator, e.execution_time, COUNT(r.result_id) as result_count,
                    """ + group + """ AS run_group_id
                FROM executions e
                LEFT JOIN results r ON e.execution_id = r.execution_id""" + not_skipped_sql(db.conn, "r") + """
                GROUP BY e.execution_id
                ORDER BY e.execution_time DESC, e.execution_id DESC
            """)
            rows = [
                {
                    'execution_id': row[0], 'pipeline_name': row[1], 'engine_type': row[2],
                    'case_name': row[3], 'investigator': row[4], 'execution_time': row[5],
                    'result_count': row[6], 'run_group_id': row[7],
                }
                for row in cursor.fetchall()
            ]
            # the wings each execution ran (any row but a SKIPPED one), by the
            # listing rule's key - the wing and its place among the run's
            # Wings sharing that id (run_occurrence): a wing run again in its
            # run group is a Resume's, a pipeline holding one Wing twice is not
            from ..engine.database_persistence import wing_key_sql, wing_place_sql
            skipped = ("WHERE COALESCE(x.status, '') != 'SKIPPED'"
                       if 'status' in {r[1] for r in cursor.execute("PRAGMA table_info(results)")} else "")
            wings = {}
            for eid, key, place in cursor.execute(
                    "SELECT x.execution_id, " + wing_key_sql("x") + ", " + wing_place_sql(columns)
                    + " FROM results x JOIN executions e ON e.execution_id = x.execution_id " + skipped).fetchall():
                wings.setdefault(eid, set()).add(f"{key}#{place}")
            for row in rows:
                row['wing_keys'] = sorted(wings.get(row['execution_id'], ()))
            return rows

    def _load_database(self, db_path: str):
        """Load executions from the specified database on a background thread so
        the dialog stays responsive on large databases."""
        db_path_obj = Path(db_path)
        if not db_path_obj.exists():
            QMessageBox.warning(self, "Database Not Found",
                                f"Database file not found:\n{db_path}")
            return

        # Ignore a new load while one is already running.
        if getattr(self, '_exec_thread', None) is not None and self._exec_thread.isRunning():
            return

        self.current_db_path = db_path
        self.db_path_edit.setText(db_path)
        self._set_loading_state(True)

        self._exec_thread = QThread(self)
        self._exec_worker = _ExecutionsQueryWorker(db_path)
        self._exec_worker.moveToThread(self._exec_thread)
        self._exec_thread.started.connect(self._exec_worker.run)
        self._exec_worker.finished.connect(self._on_executions_loaded, Qt.QueuedConnection)
        self._exec_worker.error.connect(self._on_executions_error, Qt.QueuedConnection)
        self._exec_worker.finished.connect(self._exec_thread.quit)
        self._exec_worker.error.connect(self._exec_thread.quit)
        self._exec_thread.finished.connect(self._exec_worker.deleteLater)
        self._exec_thread.start()

    def _set_loading_state(self, loading: bool):
        """Show/clear a lightweight 'loading' state on the executions table."""
        try:
            self.browse_btn.setEnabled(not loading)
        except Exception:
            pass
        if loading:
            self.executions_table.clearContents()
            self.executions_table.setRowCount(1)
            self.executions_table.setItem(0, 1, QTableWidgetItem("Loading executions…"))

    def _on_executions_loaded(self, executions_data):
        """UI-thread slot: populate the table with the worker's results."""
        # one row per run: its wings' and its Resumes' executions together
        self.executions_data = group_runs(executions_data)
        self._set_loading_state(False)
        self._populate_executions_table()

    def _on_executions_error(self, message: str):
        """UI-thread slot: surface a load failure."""
        self._set_loading_state(False)
        QMessageBox.critical(self, "Database Error",
                             f"Failed to load database:\n{message}")
    
    def _populate_executions_table(self):
        """Populate the executions table with data."""
        self.executions_table.setRowCount(len(self.executions_data))
        
        for row_idx, execution in enumerate(self.executions_data):
            # Checkbox column
            checkbox = QCheckBox()
            checkbox.setChecked(False)
            checkbox.stateChanged.connect(self._update_selection_count)
            checkbox_widget = QWidget()
            checkbox_layout = QHBoxLayout(checkbox_widget)
            checkbox_layout.addWidget(checkbox)
            checkbox_layout.setAlignment(Qt.AlignCenter)
            checkbox_layout.setContentsMargins(0, 0, 0, 0)
            self.executions_table.setCellWidget(row_idx, 0, checkbox_widget)
            
            ids_item = QTableWidgetItem(run_ids_text(execution))
            ids = execution.get('execution_ids') or [execution['execution_id']]
            if len(ids) > 1:
                ids_item.setToolTip(
                    f"One run in {len(ids)} executions ({', '.join(str(i) for i in ids)}): one for each "
                    "wing" + (", and one for each wing a Resume ran again" if execution.get('resumed') else "")
                    + ". It loads as one run.")
            self.executions_table.setItem(row_idx, 1, ids_item)
            self.executions_table.setItem(row_idx, 2, 
                QTableWidgetItem(execution['pipeline_name'] or ""))
            
            # Engine type with color coding
            engine_item = QTableWidgetItem(execution['engine_type'] or "")
            from ..engine import engine_registry
            view = engine_registry.results_view_or_none(execution['engine_type'])
            if view == 'identity':
                engine_item.setForeground(QColor(STATUS_COLORS["accent"]))
            elif view == 'timebased':
                engine_item.setForeground(QColor(STATUS_COLORS["info"]))
            elif view is None:
                engine_item.setForeground(QColor(STATUS_COLORS["bad"]))
                engine_item.setToolTip("No registered engine has this type")
            self.executions_table.setItem(row_idx, 3, engine_item)
            
            self.executions_table.setItem(row_idx, 4, 
                QTableWidgetItem(execution['case_name'] or ""))
            self.executions_table.setItem(row_idx, 5, 
                QTableWidgetItem(execution['investigator'] or ""))
            time_item = QTableWidgetItem(local_run_time(execution['execution_time']))
            time_item.setToolTip(f"This computer's time; stored as {execution['execution_time'] or '-'} UTC")
            self.executions_table.setItem(row_idx, 6, time_item)
            self.executions_table.setItem(row_idx, 7, 
                QTableWidgetItem(str(execution['result_count'])))
        
        self.executions_table.resizeColumnsToContents()
        self._update_selection_count()
    
    def _on_execution_selected(self):
        """Handle execution selection."""
        selected_rows = self.executions_table.selectedItems()
        if not selected_rows:
            self.load_btn.setEnabled(False)
            self.details_text.clear()
            return
        
        row_idx = self.executions_table.currentRow()
        if row_idx < 0 or row_idx >= len(self.executions_data):
            return
        
        execution = self.executions_data[row_idx]
        
        # Check checkbox when row is selected
        checkbox_widget = self.executions_table.cellWidget(row_idx, 0)
        if checkbox_widget:
            checkbox = checkbox_widget.findChild(QCheckBox)
            if checkbox and not checkbox.isChecked():
                checkbox.setChecked(True)
        
        self.load_btn.setEnabled(self._get_selected_count() > 0)
        
        # Display execution details
        details = []
        details.append(f"<b>Execution ID:</b> {run_ids_text(execution)}")
        details.append(f"<b>Pipeline:</b> {execution['pipeline_name']}")
        details.append(f"<b>Engine Type:</b> {execution['engine_type']}")
        details.append(f"<b>Case Name:</b> {execution['case_name'] or 'N/A'}")
        details.append(f"<b>Investigator:</b> {execution['investigator'] or 'N/A'}")
        details.append(f"<b>Execution Time:</b> {local_run_time(execution['execution_time'])}")
        details.append(f"<b>Results Count:</b> {execution['result_count']}")
        
        # Get additional statistics
        try:
            with ResultsDatabase(self.current_db_path) as db:
                conn = db.conn
                cursor = conn.cursor()
                
                # Get total matches count
                ids = [int(i) for i in execution.get('execution_ids') or [execution['execution_id']]]
                cursor.execute("""
                    SELECT COUNT(*)
                    FROM matches m
                    JOIN results r ON m.result_id = r.result_id
                    WHERE r.execution_id IN (%s)""" % ",".join("?" * len(ids)) + not_skipped_sql(conn, "r") + """
                """, ids)
                match_count = cursor.fetchone()[0]
                details.append(f"<b>Total Matches:</b> {match_count:,}")
                
        except Exception as e:
            details.append(f"<i>Could not load additional statistics: {str(e)}</i>")
        
        self.details_text.setHtml("<br>".join(details))
    
    def _select_all_executions(self):
        """Select all executions."""
        for row_idx in range(self.executions_table.rowCount()):
            checkbox_widget = self.executions_table.cellWidget(row_idx, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox:
                    checkbox.setChecked(True)
    
    def _deselect_all_executions(self):
        """Deselect all executions."""
        for row_idx in range(self.executions_table.rowCount()):
            checkbox_widget = self.executions_table.cellWidget(row_idx, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox:
                    checkbox.setChecked(False)
    
    def _get_selected_count(self) -> int:
        """Get count of selected executions."""
        count = 0
        for row_idx in range(self.executions_table.rowCount()):
            checkbox_widget = self.executions_table.cellWidget(row_idx, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox and checkbox.isChecked():
                    count += 1
        return count
    
    def _update_selection_count(self):
        """Update the selection count label."""
        count = self._get_selected_count()
        self.selection_count_label.setText(f"{count} selected")
        self.load_btn.setEnabled(count > 0)
    
    def _load_selected(self):
        """Load the selected executions."""
        selected_executions = []
        
        for row_idx in range(self.executions_table.rowCount()):
            checkbox_widget = self.executions_table.cellWidget(row_idx, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox and checkbox.isChecked():
                    execution = self.executions_data[row_idx]
                    # a run: each of its executions (its wings', its Resumes')
                    engines = execution.get('engine_types') or {}
                    for execution_id in execution.get('execution_ids') or [execution['execution_id']]:
                        selected_executions.append((
                            self.current_db_path,
                            execution_id,
                            engines.get(execution_id, execution['engine_type'])
                        ))
        
        if not selected_executions:
            QMessageBox.warning(self, "No Selection", "Please select at least one execution to load.")
            return
        
        # Emit signal with list of selected executions
        self.results_selected.emit(selected_executions)
        self.accept()
    
    def get_selected_executions(self) -> List[tuple]:
        """Get the selected executions as list of (database_path, execution_id, engine_type) tuples."""
        selected_executions = []
        
        for row_idx in range(self.executions_table.rowCount()):
            checkbox_widget = self.executions_table.cellWidget(row_idx, 0)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QCheckBox)
                if checkbox and checkbox.isChecked():
                    execution = self.executions_data[row_idx]
                    # a run: each of its executions (its wings', its Resumes')
                    engines = execution.get('engine_types') or {}
                    for execution_id in execution.get('execution_ids') or [execution['execution_id']]:
                        selected_executions.append((
                            self.current_db_path,
                            execution_id,
                            engines.get(execution_id, execution['engine_type'])
                        ))
        
        return selected_executions
