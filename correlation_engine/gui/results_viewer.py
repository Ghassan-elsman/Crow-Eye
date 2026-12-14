"""
Results Viewer
Display, filter, and analyze correlation results.
"""

import json
import os
from pathlib import Path
from typing import List, Dict, Any, Optional
from datetime import datetime

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QTableWidget,
    QTableWidgetItem, QHeaderView, QLabel, QGroupBox, QFormLayout,
    QPushButton, QLineEdit, QSlider, QCheckBox, QComboBox,
    QSplitter, QTextEdit, QMessageBox, QFileDialog, QDateTimeEdit,
    QFrame, QGridLayout, QProgressDialog, QToolTip, QScrollArea,
    # Used by load_last_results to keep the window responsive while it builds
    # the Summary tab. Three other call sites import it locally and one did
    # not, so "Load Last Results" died with
    # `NameError: name 'QApplication' is not defined` after aggregating the
    # statistics and before showing any of them - the Results tab kept its
    # "will appear here after wing execution completes" placeholder and the
    # analyst got an error dialog.
    QApplication
)
from PyQt5.QtCore import Qt, pyqtSignal, QDateTime, QRect, QPoint
from PyQt5.QtGui import QColor, QPainter, QBrush, QPen, QFont, QFontMetrics, QPalette

# Matplotlib availability (optional). Charts default to the pure-PyQt5
# PyQt5BarChart renderer; matplotlib is NOT imported at startup — importing it
# eagerly cost ~0.3-0.8s of first-paint lag for a backend nothing here uses.
# Probe cheaply with find_spec; any future matplotlib code must import it lazily
# inside the render method (guarded by MATPLOTLIB_AVAILABLE).
import importlib.util as _importlib_util
MATPLOTLIB_AVAILABLE = _importlib_util.find_spec("matplotlib") is not None


def format_time_duration(seconds: float) -> str:
    """Format time duration into human-readable format (seconds, minutes, hours)"""
    try:
        if seconds == 0:
            return "0s"
        elif seconds < 60:
            return f"{seconds:.1f}s"
        elif seconds < 3600:
            minutes = int(seconds // 60)
            secs = int(seconds % 60)
            return f"{minutes}m {secs}s"
        else:
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = int(seconds % 60)
            if secs > 0:
                return f"{hours}h {minutes}m {secs}s"
            else:
                return f"{hours}h {minutes}m"
    except Exception as e:
        return f"{seconds:.1f}s"


def _json_list(value) -> list:
    """A JSON list column read back as a list, whatever is actually in it.

    `executions.errors` / `.warnings` hold a JSON array, but older rows hold a
    plain string and empty rows hold NULL. Returning [] for anything
    unreadable keeps a malformed column from emptying a whole breakdown.
    """
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    try:
        import json as _json
        parsed = _json.loads(value)
    except Exception:
        return [str(value)]
    if isinstance(parsed, list):
        return parsed
    return [parsed] if parsed else []


def _feather_databases(cursor, execution_id, database_path) -> dict:
    """{feather_id: feather database path} for one execution, from the wing
    and pipeline configuration it stored (feather_id -> feather_config_name ->
    the pipeline's output_database), else <case>/Correlation/feathers/<name>.db."""
    found = {}
    try:
        cursor.execute("SELECT wing_config_json, pipeline_config_json FROM executions "
                       "WHERE execution_id = ?", (execution_id,))
        row = cursor.fetchone()
    except Exception:
        return found
    if not row:
        return found
    wing = json.loads(row[0]) if row[0] else {}
    pipeline = json.loads(row[1]) if row[1] else {}
    outputs = {}
    for fc in pipeline.get('feather_configs') or []:
        for key in (fc.get('feather_name'), fc.get('config_name')):
            if key and fc.get('output_database'):
                outputs[str(key).lower()] = fc['output_database']
    feathers_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(database_path))),
                                "feathers")
    for spec in wing.get('feathers') or []:
        fid = spec.get('feather_id')
        name = spec.get('feather_config_name') or ''
        if not fid:
            continue
        path = spec.get('database_path') or outputs.get(name.lower()) or \
            os.path.join(feathers_dir, name + ".db")
        if path and os.path.exists(path):
            found[fid] = path
    return found


def _feather_record_count(path):
    """Rows in a feather database's data table (the one that is not its
    feather_metadata), read-only; None when it cannot be read."""
    import sqlite3 as _sqlite3
    try:
        con = _sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
    except Exception:
        return None
    try:
        tables = [t for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if t != 'feather_metadata' and not t.startswith('sqlite_')]
        return sum(con.execute('SELECT COUNT(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0]
                   for t in tables)
    except Exception:
        return None
    finally:
        con.close()


def _counted_feather_metadata(cursor, result_id, execution_id=None, database_path=None) -> dict:
    """Per-feather statistics counted from what a run left behind.

    For a run that never wrote its feather_metadata - stopped, killed, or
    still inside the semantic phase - so its Summary still has its statistics
    and charts. From the stored matches: matches per feather, and the
    identities (matched applications) each feather took part in. From the
    feather databases the wing read: records per feather. How many records
    yielded an identity is not stored anywhere, so there is no extraction
    rate; `_counted` marks the entry as such."""
    from ..engine.identity_based_engine_adapter import _feathers_of_match
    counts, identities = {}, {}
    cursor.execute("SELECT feather_records, matched_application FROM matches WHERE result_id = ?",
                   (result_id,))
    while True:
        rows = cursor.fetchmany(10000)
        if not rows:
            break
        for records_json, app in rows:
            for feather_id in _feathers_of_match(records_json):
                counts[feather_id] = counts.get(feather_id, 0) + 1
                if app:
                    identities.setdefault(feather_id, set()).add(app)
    records = {}
    if execution_id is not None and database_path:
        for fid, path in _feather_databases(cursor, execution_id, database_path).items():
            n = _feather_record_count(path)
            if n is not None:
                records[fid] = n
    all_identities = set()
    for apps in identities.values():
        all_identities |= apps
    out = {'_counted_totals': {'identities': len(all_identities)}}
    for fid in set(counts) | set(records):
        out[fid] = {'feather_name': fid,
                    'matches_created': counts.get(fid, 0),
                    'identities_found': len(identities.get(fid, ())),
                    'records_processed': records.get(fid, 0),
                    '_counted': True}
    return out


def _run_state(wing_summaries):
    """'failed', 'cancelled', 'incomplete' or None for the run these wings
    belong to. A wing that failed inside the engine (its row FAILED) makes
    the run read failed, not finished, when it is opened again."""
    wings = wing_summaries or []
    if any(w.get('failed') for w in wings):
        return 'failed'
    if any(w.get('cancelled') for w in wings):
        return 'cancelled'
    if any(w.get('incomplete') for w in wings):
        return 'incomplete'
    return None


def _unfinished_chip(wing_summaries):
    """A small amber NOT FINISHED / CANCELLED label for the Summary's stats
    line, the explanation in its tooltip; None for a run that finished."""
    state = _run_state(wing_summaries)
    if state is None:
        return None
    counted = any(isinstance(m, dict) and m.get('_counted')
                  for w in (wing_summaries or [])
                  for m in (w.get('feather_metadata') or {}).values())
    source = ("The statistics were counted from the matches and feathers it saved."
              if counted else "The statistics are the ones it saved before it stopped.")
    if state == 'failed':
        failed = [w for w in wing_summaries if w.get('failed')]
        names = ", ".join(str(w.get('wing_name') or '') for w in failed)
        chip = QLabel("FAILED")
        shown = ("The matches it saved before it failed are listed"
                 if not any(w.get('failed_later') for w in failed) else
                 "Where its latest run saved less than an earlier partial run, the earlier "
                 "partial run is the one listed")
        chip.setToolTip(f"A wing of this run failed: {names}. {shown}; Resume runs it again. " + source)
    elif state == 'cancelled':
        chip = QLabel("CANCELLED")
        chip.setToolTip("This run was stopped before it finished. " + source +
                        " Semantic labels may be missing.")
    else:
        chip = QLabel("NOT FINISHED")
        chip.setToolTip("This run did not finish - it stopped during semantic mapping, "
                        "or is still running. " + source + " Semantic labels may be missing.")
    chip.setObjectName("runStateChip")
    # Amber by status only: a role (caption) brings its own colour, and it won.
    set_status(chip, "warn")
    f = chip.font()
    f.setBold(True)
    chip.setFont(f)
    return chip


def _run_identities(wing_summaries):
    """Identities the run formed, summed over its wings, or None: the engine's
    own count when it saved one, else the one counted from the matches."""
    total, known = 0, False
    for w in wing_summaries or []:
        fm = w.get('feather_metadata') or {}
        if not fm and w.get('results'):
            # A live run's wing summary carries it inside its result dict.
            first = w['results'][0] if isinstance(w['results'][0], dict) else {}
            fm = first.get('feather_metadata') or {}
        n = (fm.get('_engine_metadata') or {}).get('identities_processed')
        if n is None:
            n = (fm.get('_counted_totals') or {}).get('identities')
        if n is not None:
            total += int(n)
            known = True
    return total if known else None


def _stats_line_extra(wing_summaries, total_time):
    """(time text, identities html) for a Summary's stats line. An unfinished
    run never wrote its duration, so its time is unknown, not 0 s."""
    if not total_time and _run_state(wing_summaries) == 'incomplete':
        time_text = "unknown"
    else:
        time_text = None
    n = _run_identities(wing_summaries)
    ident = (f" | Identities: <span style='color:#4ADE80;font-weight:bold;'>{n:,}</span>"
             if n is not None else "")
    return time_text, ident


def _matches_by_feather(feather_statistics, limit=10):
    """What a chart titled "Matches by Feather" should plot.

    A chart titled "Matches" plots matches. It used to read `identities_found`
    first and fall back to `matches_created`, because the time-window engine
    left identities at 0 and the feathers would otherwise have vanished - and
    once the engine started filling both in, the chart quietly began drawing
    identity counts under a "Matches" axis.

    **The fallback is decided once per run, not per feather**, which is what
    the first attempt at this got wrong. Deciding it per feather means a
    feather with no matches but plenty of identities substitutes one for the
    other and keeps the bug alive for exactly the rows where it matters:
    measured on one real run, 10 of 14 feathers had zero matches, and `mft_usn`
    drew 132,446 identities on a chart whose largest real bar was 1,029.

    So: if ANY feather in this run reports matches, the database records match
    counts, and a feather reporting none contributed none - it is left off the
    chart rather than filled in with something else. Only a database that
    records no matches at all - written before the engine kept per-feather
    counts - falls back to identities, wholesale.
    """
    stats = {fid: s for fid, s in (feather_statistics or {}).items()
             if not str(fid).startswith('_') and isinstance(s, dict)}
    records_matches = any((s.get('matches_created') or 0) > 0 for s in stats.values())

    data = {}
    for fid, s in stats.items():
        if records_matches:
            count = s.get('matches_created') or 0
        else:
            count = (s.get('identities_found') or 0) or (s.get('identities_final') or 0)
        if count > 0:
            data[fid] = count
    return dict(sorted(data.items(), key=lambda kv: kv[1], reverse=True)[:limit])


from ui.app_theme import (font as _theme_font, chart_color, CHART_PALETTE, STATUS_COLORS,
                           SCORE_COLORS, severity_kind, set_card, set_role, set_status, set_variant,
                           keep_style, apply_theme)

# Chart surfaces in the site's tokens (ui/app_theme.py): the card behind,
# light text, hairline grid. Series colours come from chart_color(), so one
# feather keeps one colour in every chart.
_CHART_BG = "#0F172A"           # the card the charts sit on
_CHART_TEXT = "#F8FAFC"
_CHART_BODY = "#E2E8F0"
_CHART_MUTED = "#94A3B8"
_CHART_GRID = QColor(255, 255, 255, 15)
_CHART_AXIS = "#334155"
_CHART_ACCENT = "#A5B4FC"       # the site's section colour


def _series_color(label, order=None) -> QColor:
    """The series colour for ``label``: chart_color over the chart's full key
    list (``order``), so the bar and pie of one Summary agree."""
    return QColor(chart_color(label, order))


def _feather_order(feather_statistics) -> list:
    """Every feather of a run, the key list both Summary charts colour by."""
    return [fid for fid in (feather_statistics or {}) if not str(fid).startswith('_')]


def _in_run_order(wing_summaries):
    """A run's wings in the order they ran, numbered from 1 - by where each
    first appeared in its run group (run_order, read_run_group_wings), else
    by the place in the run its execution kept (run_position): a wing a
    Resume ran again, a Behaviour Wing too, stays in its place (A, B, C,
    not A, C, B). Wings with neither keep the order they came in, after
    the others."""
    def place(iw):
        w = iw[1]
        at = w.get('run_order') if w.get('run_order') is not None else w.get('run_position')
        return (at is None, at or 0, iw[0])
    ordered = sorted(enumerate(wing_summaries or []), key=place)
    out = [w for _i, w in ordered]
    for position, wing_summary in enumerate(out, start=1):
        wing_summary['wing_index'] = position
    return out


def read_run_group_wings(database_path, run_group_id, detect=None):
    """Every wing a run lists, across the executions of its run group
    (D152-CEBAR3): a wing that did not finish once (not_skipped_sql), each
    in the order the run first ran it (run_order), and a listed wing whose
    latest run in the group FAILED marked failed - its earlier partial run,
    which saved more, is the one listed. `detect` reads one execution's
    wings (DynamicResultsTabWidget._detect_wings_from_execution)."""
    import sqlite3
    from ..engine.database_persistence import _table_columns, wing_key_sql, wing_place_sql
    if detect is None:
        detect = lambda d, e: DynamicResultsTabWidget._detect_wings_from_execution(None, d, e)
    try:
        conn = sqlite3.connect(database_path)
        try:
            eids = [r[0] for r in conn.execute(
                "SELECT execution_id FROM executions WHERE run_group_id = ? ORDER BY execution_id",
                (run_group_id,))]
            status = "x.status" if 'status' in _table_columns(conn, "results") else "NULL"
            info = "x.progress_info" if 'progress_info' in _table_columns(conn, "results") else "NULL"
            # every run of every wing in the group, superseded and skipped too
            history = conn.execute(
                "SELECT x.result_id, x.execution_id, " + wing_key_sql("x") + ", "
                + wing_place_sql(_table_columns(conn, "executions")) + f", {status}, {info} "
                "FROM results x JOIN executions e ON e.execution_id = x.execution_id "
                "WHERE e.run_group_id = ? ORDER BY x.result_id", (run_group_id,)).fetchall()
        finally:
            conn.close()
    except Exception as e:
        print(f"[DynamicResultsTabWidget] Could not read the run group: {e}")
        return []
    first, latest = {}, {}
    for result_id, execution_id, key, place, row_status, row_info in history:
        first.setdefault((key, place), execution_id)
        if str(row_status or '').upper() not in ('SKIPPED', 'SUPERSEDED'):
            latest[(key, place)] = (result_id, str(row_status or '').upper(), row_info)
    wings = []
    for eid in eids:
        wings.extend(detect(database_path, eid))
    for w in wings:
        key = (f"id:{w['wing_id']}" if w.get('wing_id') else f"name:{w.get('wing_name') or ''}",
               w.get('run_occurrence') or 1)
        w['run_order'] = first.get(key)
        last = latest.get(key)
        unfinished = w.get('cancelled') or w.get('incomplete') or w.get('failed')
        if unfinished and last and last[0] != w.get('result_id') and last[1] == 'FAILED':
            w['failed'], w['failed_later'] = True, True
            try:
                w['failure'] = ((json.loads(last[2]) or {}).get('failed') or {}).get('error')
            except (TypeError, ValueError, AttributeError):
                w['failure'] = None
    return _in_run_order(wings)


def _not_skipped(conn, alias=""):
    from ..engine.database_persistence import not_skipped_sql
    return not_skipped_sql(conn, alias)


class PyQt5BarChart(QWidget):
    """
    A simple bar chart widget using pure PyQt5.
    No external dependencies required.
    """

    # Color palette for bars (the site's chart palette)
    COLORS = [QColor(c) for c in CHART_PALETTE]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = {} # {label: value}
        self.title = "Bar Chart"
        self.ylabel = "Count"
        self.color_order = None # the key list series colours are assigned over
        self.setMinimumHeight(250)
        self.setMinimumWidth(400)
        self.hovered_bar = -1
        self.setMouseTracking(True)

        # Store bar rectangles for hover detection
        self.bar_rects = []

    def set_data(self, data: Dict[str, float], title: str = "Bar Chart", ylabel: str = "Count",
                 order=None):
        """Set chart data and labels. ``order``: the full key list colours are
        assigned over (pass the same one to every chart of a view)."""
        self.data = data
        self.title = title
        self.ylabel = ylabel
        self.color_order = list(order) if order else None
        self.update()

    def color_for(self, label) -> QColor:
        """The colour this chart paints ``label`` in."""
        return _series_color(label, self.color_order or list(self.data))

    def paintEvent(self, event):
        """Draw the bar chart."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # Get widget dimensions
        width = self.width()
        height = self.height()

        # Margins
        left_margin = 80
        right_margin = 20
        top_margin = 40
        bottom_margin = 80

        # Chart area
        chart_width = width - left_margin - right_margin
        chart_height = height - top_margin - bottom_margin

        # Draw background
        painter.fillRect(self.rect(), QColor(_CHART_BG))

        if not self.data or chart_width <= 0 or chart_height <= 0:
            painter.setPen(QPen(QColor(_CHART_MUTED)))
            painter.setFont(_theme_font("ui", 13))
            painter.drawText(self.rect(), Qt.AlignCenter, "No data available")
            return

        # Calculate max value for scaling
        max_value = max(self.data.values()) if self.data.values() else 1
        if max_value == 0:
            max_value = 1

        # Draw title
        painter.setPen(QPen(QColor(_CHART_TEXT)))
        painter.setFont(_theme_font("ui", 15, QFont.Bold))
        painter.drawText(QRect(0, 5, width, 30), Qt.AlignCenter, self.title)

        # Draw Y-axis label
        painter.save()
        painter.translate(15, height // 2)
        painter.rotate(-90)
        painter.setPen(QPen(QColor(_CHART_MUTED)))
        painter.setFont(_theme_font("ui", 12, QFont.DemiBold))
        painter.drawText(QRect(-50, -10, 100, 20), Qt.AlignCenter, self.ylabel)
        painter.restore()

        # Draw Y-axis grid lines and labels
        num_grid_lines = 5
        painter.setFont(_theme_font("mono", 11))

        for i in range(num_grid_lines + 1):
            y = top_margin + chart_height - (i * chart_height // num_grid_lines)
            value = int(max_value * i / num_grid_lines)

            # Grid line
            painter.setPen(QPen(_CHART_GRID))
            painter.drawLine(left_margin, y, width - right_margin, y)

            # Y-axis label
            painter.setPen(QPen(QColor(_CHART_MUTED)))
            painter.drawText(QRect(5, y - 10, left_margin - 10, 20),
                           Qt.AlignRight | Qt.AlignVCenter, f"{value:,}")

        # Calculate bar dimensions
        num_bars = len(self.data)
        if num_bars == 0:
            return

        bar_spacing = 10
        total_spacing = bar_spacing * (num_bars + 1)
        bar_width = max(20, (chart_width - total_spacing) // num_bars)

        # Clear bar rectangles
        self.bar_rects = []
        value_font = _theme_font("mono", 11, QFont.DemiBold)
        label_font = _theme_font("ui", 12)

        # Draw bars
        for i, (label, value) in enumerate(self.data.items()):
            # Calculate bar position and size
            x = left_margin + bar_spacing + i * (bar_width + bar_spacing)
            bar_height = int((value / max_value) * chart_height) if max_value > 0 else 0
            y = top_margin + chart_height - bar_height

            # Store bar rectangle for hover detection
            bar_rect = QRect(x, y, bar_width, bar_height)
            self.bar_rects.append((bar_rect, label, value))

            # Get color
            color = self.color_for(label)

            # Highlight hovered bar
            if i == self.hovered_bar:
                color = color.lighter(130)

            # Draw bar
            painter.setBrush(QBrush(color))
            painter.setPen(QPen(color.darker(120), 1))
            painter.drawRect(bar_rect)

            # Draw value on top of bar
            painter.setPen(QPen(QColor(_CHART_BODY)))
            painter.setFont(value_font)
            value_text = f"{int(value):,}"
            painter.drawText(QRect(x - 10, y - 20, bar_width + 20, 20),
                           Qt.AlignCenter, value_text)

            # Draw label below bar (rotated if needed)
            painter.save()
            label_x = x + bar_width // 2
            label_y = top_margin + chart_height + 5

            # Truncate long labels
            display_label = label if len(label) <= 12 else label[:10] + "..."

            painter.translate(label_x, label_y)
            painter.rotate(45)
            painter.setPen(QPen(QColor(_CHART_MUTED)))
            painter.setFont(label_font)
            painter.drawText(QRect(0, 0, 100, 20), Qt.AlignLeft, display_label)
            painter.restore()

        # Draw axes
        painter.setPen(QPen(QColor(_CHART_AXIS), 1))
        # Y-axis
        painter.drawLine(left_margin, top_margin, left_margin, top_margin + chart_height)
        # X-axis
        painter.drawLine(left_margin, top_margin + chart_height,
                        width - right_margin, top_margin + chart_height)

    def mouseMoveEvent(self, event):
        """Handle mouse movement for hover effects."""
        pos = event.pos()
        new_hovered = -1

        for i, (rect, label, value) in enumerate(self.bar_rects):
            if rect.contains(pos):
                new_hovered = i
                # Show tooltip
                total = sum(self.data.values())
                percentage = (value / total * 100) if total > 0 else 0
                QToolTip.showText(
                    self.mapToGlobal(pos),
                    f"{label}\nCount: {int(value):,}\nPercentage: {percentage:.1f}%"
                )
                break

        if new_hovered != self.hovered_bar:
            self.hovered_bar = new_hovered
            self.update()

    def leaveEvent(self, event):
        """Handle mouse leaving widget."""
        self.hovered_bar = -1
        self.update()


class PyQt5PieChart(QWidget):
    """
    A simple pie chart widget using pure PyQt5.
    No external dependencies required.
    """

    # Color palette for slices (the site's chart palette)
    COLORS = [QColor(c) for c in CHART_PALETTE]

    def __init__(self, parent=None, show_legend=True):
        super().__init__(parent)
        self.data = {} # {label: value}
        self.title = "Pie Chart"
        self.color_order = None # the key list series colours are assigned over
        self.setMinimumHeight(200)
        self.setMinimumWidth(200)
        self.hovered_slice = -1
        self.setMouseTracking(True)
        self.slice_angles = [] # Store slice info for hover detection
        self.show_legend = show_legend # Control whether to show built-in legend

    def set_data(self, data: Dict[str, float], title: str = "Pie Chart", order=None):
        """Set chart data and labels. ``order``: the full key list colours are
        assigned over (pass the same one to every chart of a view)."""
        self.data = data
        self.title = title
        self.color_order = list(order) if order else None
        self.update()

    def color_for(self, label) -> QColor:
        """The colour this chart paints ``label`` in."""
        return _series_color(label, self.color_order or list(self.data))

    def _pie_rect(self) -> QRect:
        """Where the pie is drawn - ONE geometry for paint and hover. Hover
        used to compute its own (a 120px legend where paint reserved 200 or
        400), so the slice under the cursor was not the slice highlighted."""
        width = self.width()
        height = self.height()
        top_margin = 30
        # Reserve space for legend on the right - more space if we have many items
        legend_width = 400 if len(self.data) > 8 else 200 # Double width for two columns
        pie_size = max(0, min(width - legend_width - 30, height - top_margin - 10))
        pie_x = 10
        pie_y = top_margin + (height - top_margin - pie_size) // 2
        return QRect(pie_x, pie_y, pie_size, pie_size)

    def paintEvent(self, event):
        """Draw the pie chart."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        width = self.width()
        height = self.height()

        # Draw background
        painter.fillRect(self.rect(), QColor(_CHART_BG))

        if not self.data:
            painter.setPen(QPen(QColor(_CHART_MUTED)))
            painter.setFont(_theme_font("ui", 13))
            painter.drawText(self.rect(), Qt.AlignCenter, "No data available")
            return

        # Draw title
        painter.setPen(QPen(QColor(_CHART_TEXT)))
        painter.setFont(_theme_font("ui", 14, QFont.Bold))
        painter.drawText(QRect(0, 5, width, 25), Qt.AlignCenter, self.title)

        # Calculate pie dimensions
        top_margin = 30
        pie_rect = self._pie_rect()
        pie_x, pie_size = pie_rect.x(), pie_rect.width()

        # Calculate total
        total = sum(self.data.values())
        if total == 0:
            return

        # Clear slice angles
        self.slice_angles = []

        # Draw pie slices
        start_angle = 90 * 16 # Start from top (in 1/16th degrees)

        for i, (label, value) in enumerate(self.data.items()):
            span_angle = int((value / total) * 360 * 16)

            color = self.color_for(label)
            if i == self.hovered_slice:
                color = color.lighter(130)

            painter.setBrush(QBrush(color))
            painter.setPen(QPen(QColor(_CHART_BG), 1))
            painter.drawPie(pie_rect, start_angle, span_angle)

            # Store slice info for hover
            self.slice_angles.append((start_angle, span_angle, label, value))

            start_angle += span_angle

        # Draw legend as text labels next to pie chart (always visible)
        if self.show_legend:
            # Legend positioned to the right of pie chart
            legend_x = pie_x + pie_size + 20
            legend_y = top_margin + 10

            # Draw "Feathers:" title
            painter.setPen(QPen(QColor(_CHART_ACCENT)))
            painter.setFont(_theme_font("ui", 12, QFont.Bold, upper=True, spacing=106))
            painter.drawText(legend_x, legend_y, "Feathers:")
            legend_y += 20

            # Draw legend items
            name_font = _theme_font("ui", 12)
            stats_font = _theme_font("ui", 12)

            legend_items = list(self.data.items())

            # Determine if we need two columns (more than 8 items)
            use_two_columns = len(legend_items) > 8
            items_per_column = (len(legend_items) + 1) // 2 if use_two_columns else len(legend_items)
            column_width = 200 # Width of each column

            for i, (label, value) in enumerate(legend_items):
                color = self.color_for(label)

                # Calculate position based on column
                if use_two_columns and i >= items_per_column:
                    # Second column
                    col_x = legend_x + column_width
                    row_index = i - items_per_column
                else:
                    # First column
                    col_x = legend_x
                    row_index = i

                # Color box
                painter.setBrush(QBrush(color))
                painter.setPen(Qt.NoPen)
                painter.drawRoundedRect(col_x, legend_y + row_index * 18, 12, 12, 3, 3)

                # Label
                painter.setPen(QPen(QColor(_CHART_BODY)))
                painter.setFont(name_font)
                display_label = label if len(label) <= 18 else label[:16] + ".."
                painter.drawText(col_x + 18, legend_y + row_index * 18 + 10, display_label)

                # Count and percentage
                percentage = (value / total * 100) if total > 0 else 0
                stats_text = f"{int(value):,} ({percentage:.0f}%)"
                painter.setPen(QPen(QColor(_CHART_MUTED)))
                painter.setFont(stats_font)
                painter.drawText(col_x + 120, legend_y + row_index * 18 + 10, stats_text)

    def _slice_at(self, pos) -> int:
        """Index of the slice under ``pos``, or -1 - in the angles drawPie
        uses (degrees counter-clockwise from 3 o'clock). Hover used to turn
        the angle into "clockwise from the top" and compare it with these,
        which picked the mirror-image slice."""
        import math
        rect = self._pie_rect()
        radius = rect.width() / 2.0
        if radius <= 0:
            return -1
        dx = pos.x() - (rect.x() + radius)
        dy = pos.y() - (rect.y() + radius)
        if (dx * dx + dy * dy) ** 0.5 > radius:
            return -1
        angle = math.degrees(math.atan2(-dy, dx)) % 360 # y grows downward
        for i, (start, span, label, value) in enumerate(self.slice_angles):
            if span > 0 and (angle - start / 16.0) % 360 < span / 16.0:
                return i
        return -1

    def mouseMoveEvent(self, event):
        """Handle mouse movement for hover effects."""
        if not self.slice_angles:
            return

        pos = event.pos()
        new_hovered = self._slice_at(pos)

        if new_hovered != self.hovered_slice:
            self.hovered_slice = new_hovered
            self.update()

        if new_hovered >= 0:
            _, _, label, value = self.slice_angles[new_hovered]
            total = sum(self.data.values())
            percentage = (value / total * 100) if total > 0 else 0
            QToolTip.showText(
                self.mapToGlobal(pos),
                f"{label}\nRecords: {int(value):,}\nPercentage: {percentage:.1f}%"
            )

    def leaveEvent(self, event):
        """Handle mouse leaving widget."""
        self.hovered_slice = -1
        self.update()


class PieChartWithBreakdown(QWidget):
    """
    A widget that combines a pie chart with a detailed breakdown table.
    When there are 8+ categories, the breakdown table is shown next to the pie chart.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = {}
        self.title = "Pie Chart"
        self._setup_ui()

    def _setup_ui(self):
        """Setup the UI layout."""
        self.main_layout = QHBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(10)

        # Create pie chart without built-in legend
        self.pie_chart = PyQt5PieChart(show_legend=False)

        # Create legend widget (grid layout with colored indicators)
        self.legend_widget = QWidget()
        self.legend_main_layout = QVBoxLayout(self.legend_widget)
        self.legend_main_layout.setContentsMargins(5, 5, 5, 5)
        self.legend_main_layout.setSpacing(3)

        # Add title for legend
        legend_title = QLabel("Feathers:")
        set_role(legend_title, "section")
        self.legend_main_layout.addWidget(legend_title)

        # Scroll area for legend items
        self.legend_scroll = QScrollArea()
        self.legend_scroll.setWidgetResizable(True)
        self.legend_scroll.setFrameShape(QFrame.NoFrame)
        self.legend_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.legend_scroll.setMinimumWidth(180)
        self.legend_scroll.setMaximumWidth(400) # Wider to accommodate multiple columns

        self.legend_content = QWidget()
        self.legend_items_layout = QGridLayout(self.legend_content) # Changed to QGridLayout
        self.legend_items_layout.setContentsMargins(5, 5, 5, 5)
        self.legend_items_layout.setSpacing(4)
        self.legend_items_layout.setColumnStretch(0, 1)
        self.legend_items_layout.setColumnStretch(1, 1)

        self.legend_scroll.setWidget(self.legend_content)
        self.legend_main_layout.addWidget(self.legend_scroll)

        self.legend_widget.hide()

        # Add widgets to layout
        self.main_layout.addWidget(self.pie_chart, stretch=1)
        self.main_layout.addWidget(self.legend_widget, stretch=0)

    def set_data(self, data: Dict[str, float], title: str = "Pie Chart", order=None):
        """Set chart data and update display."""
        self.data = data
        self.title = title

        # Update pie chart
        self.pie_chart.set_data(data, title, order=order)

        # Show legend if 8+ categories
        if len(data) >= 8:
            self._populate_legend()
            self.legend_widget.show()
        else:
            self.legend_widget.hide()

    def _populate_legend(self):
        """Populate the legend with colored indicators in a grid layout."""
        # Clear existing legend items
        while self.legend_items_layout.count() > 0:
            item = self.legend_items_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Calculate total
        total = sum(self.data.values())

        # Sort by count descending
        sorted_items = sorted(self.data.items(), key=lambda x: x[1], reverse=True)

        # Determine number of columns based on item count
        # If more than 8 items, use 2 columns; otherwise use 1 column
        num_items = len(sorted_items)
        num_columns = 2 if num_items > 8 else 1
        items_per_column = (num_items + num_columns - 1) // num_columns # Ceiling division

        # Create legend items in grid layout
        for idx, (feather_name, count) in enumerate(sorted_items):
            percentage = (count / total * 100) if total > 0 else 0

            # Get color for this item (same as pie chart)
            color = self.pie_chart.color_for(feather_name)

            # Calculate grid position
            if num_columns == 2:
                # Fill first column, then second column
                col = idx // items_per_column
                row = idx % items_per_column
            else:
                # Single column
                row = idx
                col = 0

            # Create horizontal layout for each legend item
            item_widget = QWidget()
            item_layout = QHBoxLayout(item_widget)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(6)

            # Color indicator (square box) - the series colour is data, so
            # its sheet is kept through theme passes
            color_box = QLabel()
            color_box.setFixedSize(12, 12)
            color_box.setStyleSheet(
                "QLabel { background-color: %s; border: none; border-radius: 3px; }" % color.name())
            keep_style(color_box)
            item_layout.addWidget(color_box)

            # Feather name and stats
            text_label = QLabel(f"{feather_name}")
            text_label.setFont(_theme_font("ui", 12, QFont.DemiBold))
            text_label.setWordWrap(False)
            text_label.setToolTip(f"{feather_name}\nRecords: {int(count):,}\nPercentage: {percentage:.1f}%")
            item_layout.addWidget(text_label, stretch=1)

            # Count
            count_label = QLabel(f"{int(count):,}")
            set_role(count_label, "mono")
            count_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            item_layout.addWidget(count_label)

            # Percentage
            pct_label = QLabel(f"({percentage:.0f}%)")
            set_role(pct_label, "muted")
            pct_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            item_layout.addWidget(pct_label)

            # Add to grid layout
            self.legend_items_layout.addWidget(item_widget, row, col)

    def setMinimumHeight(self, height: int):
        """Set minimum height for the widget."""
        super().setMinimumHeight(height)
        self.pie_chart.setMinimumHeight(height)
        self.legend_widget.setMinimumHeight(height)


def _banner(label: QLabel, kind: str = "warn") -> QLabel:
    """An error / notice banner in the site look: the note box, coloured by
    meaning (warn / bad / ok), no per-widget sheet a theme pass would undo."""
    set_role(label, "note")
    set_status(label, kind)
    return label


def _retheme(owner, page):
    """The site look on a page built after the window was themed (results
    pages are rebuilt on every run and load); walks only ``page``."""
    from .results_tab_widget import retheme_page
    retheme_page(owner, page)


def _pct(value) -> str:
    """A 0..1 confidence as a percentage; '-' for None or anything else that
    is not a number (an f-string :.0% on None raised and lost the row)."""
    try:
        return f"{float(value):.0%}"
    except (TypeError, ValueError):
        return "-"


from .ui_styling import CorrelationEngineStyles
from .crow_eye_icons import (apply_status_to_label, CrowEyeIcons, engine_icon, engine_wing_icon,
                             icon_table_item, pair_icon_size)


from ..engine.correlation_result import CorrelationResult, CorrelationMatch
from .scoring_breakdown_widget import ScoringBreakdownWidget
from .results_tab_widget import ResultsTabWidget
from .results_exporter import show_export_dialog, export_results_with_progress


class LoadingProgressDialog(QProgressDialog):
    """Helper class for showing loading progress with convenience methods - Crow Eye styled."""
    
    def __init__(self, title: str, parent=None):
        super().__init__(title, "Cancel", 0, 100, parent)
        self.setWindowModality(Qt.WindowModal)
        self.setMinimumDuration(0) # Show immediately
        self.setAutoClose(True)
        self.setAutoReset(True)
        self.setWindowTitle("Loading Results")
        self.setMinimumWidth(350)
        self.setMinimumHeight(120)
        
        # The site look: card, gradient bar, ghost Cancel (ui/app_theme.py)
        apply_theme(self)
        for button in self.findChildren(QPushButton):
            set_variant(button, "ghost")
    
    def update_progress(self, current: int, total: int, message: str = ""):
        """Update progress bar and message."""
        if total > 0:
            percentage = int((current / total) * 100)
            self.setValue(percentage)
        
        if message:
            self.setLabelText(f"{message}\n{current:,}/{total:,} items")
        
        # Process events to keep UI responsive
        from PyQt5.QtWidgets import QApplication
        QApplication.processEvents()


class ResultsTableWidget(QTableWidget):
    """Table widget for displaying correlation matches"""
    
    match_selected = pyqtSignal(dict)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        self.all_matches: List[CorrelationMatch] = []
        self.filtered_matches: List[CorrelationMatch] = []
        
        self._init_ui()
    
    def _init_ui(self):
        """Initialize table"""
        # Set columns - added Interpretation column for weighted scoring
        self.setColumnCount(8)
        self.setHorizontalHeaderLabels([
            "Match ID", "Timestamp", "Score", "Interpretation",
            "Feather Count", "Time Spread (s)", "Application", "File Path"
        ])
        
        # Configure table
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.setSelectionMode(QTableWidget.SingleSelection)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSortingEnabled(True)
        
        # Resize columns
        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.Stretch)
        header.setSectionResizeMode(7, QHeaderView.Stretch)
        
        # Connect selection
        self.itemSelectionChanged.connect(self._on_selection_changed)
    
    def populate_results(self, matches: List[CorrelationMatch]):
        """Populate table with matches"""
        self.all_matches = matches
        self.filtered_matches = matches.copy()
        self._update_table()
    
    def _update_table(self):
        """Update table display"""
        self.setSortingEnabled(False)
        self.setRowCount(0)
        
        for match in self.filtered_matches:
            row = self.rowCount()
            self.insertRow(row)
            
            # Match ID
            self.setItem(row, 0, QTableWidgetItem(match.match_id[:8]))
            
            # Timestamp
            self.setItem(row, 1, QTableWidgetItem(match.timestamp))
            
            # Score - check if weighted scoring is used
            if match.weighted_score and isinstance(match.weighted_score, dict):
                score_value = match.weighted_score.get('score', match.match_score)
                score_item = QTableWidgetItem(f"{score_value:.2f}")
                score_item.setData(Qt.UserRole, score_value)
                
                # Color code based on interpretation (the words the engines
                # emit - Critical / High / ... - not Confirmed / Probable)
                interpretation = match.weighted_score.get('interpretation', '')
                kind = CorrelationEngineStyles.interpretation_kind(interpretation)
                if kind != "none":
                    score_item.setForeground(QColor(SCORE_COLORS[kind]))
            else:
                score_item = QTableWidgetItem(f"{match.match_score:.2f}")
                score_item.setData(Qt.UserRole, match.match_score)
            
            self.setItem(row, 2, score_item)
            
            # Interpretation (for weighted scoring)
            if match.weighted_score and isinstance(match.weighted_score, dict):
                interpretation = match.weighted_score.get('interpretation', '-')
                interp_item = QTableWidgetItem(interpretation)
                # Apply same color coding
                kind = CorrelationEngineStyles.interpretation_kind(interpretation)
                if kind != "none":
                    interp_item.setForeground(QColor(SCORE_COLORS[kind]))
                self.setItem(row, 3, interp_item)
            else:
                self.setItem(row, 3, QTableWidgetItem('-'))
            
            # Feather count
            count_item = QTableWidgetItem(str(match.feather_count))
            count_item.setData(Qt.UserRole, match.feather_count)
            self.setItem(row, 4, count_item)
            
            # Time spread
            spread_item = QTableWidgetItem(f"{match.time_spread_seconds:.1f}")
            spread_item.setData(Qt.UserRole, match.time_spread_seconds)
            self.setItem(row, 5, spread_item)
            
            # Application
            app = match.matched_application or "-"
            self.setItem(row, 6, QTableWidgetItem(app))
            
            # File path
            path = match.matched_file_path or "-"
            self.setItem(row, 7, QTableWidgetItem(path))
            
            # Store full match data
            self.item(row, 0).setData(Qt.UserRole + 1, match)
        
        self.setSortingEnabled(True)
    
    def apply_filters(self, filters: Dict[str, Any]):
        """Apply filter criteria"""
        self.filtered_matches = []
        
        for match in self.all_matches:
            # Application filter
            if filters.get('application'):
                if not match.matched_application:
                    continue
                if filters['application'].lower() not in match.matched_application.lower():
                    continue
            
            # File path filter
            if filters.get('file_path'):
                if not match.matched_file_path:
                    continue
                if filters['file_path'].lower() not in match.matched_file_path.lower():
                    continue
            
            # Score range filter
            if 'score_min' in filters and match.match_score < filters['score_min']:
                continue
            if 'score_max' in filters and match.match_score > filters['score_max']:
                continue
            
            # Add to filtered list
            self.filtered_matches.append(match)
        
        self._update_table()
    
    def _on_selection_changed(self):
        """Handle selection change"""
        selected_items = self.selectedItems()
        if selected_items:
            row = selected_items[0].row()
            match = self.item(row, 0).data(Qt.UserRole + 1)
            if match:
                self.match_selected.emit(match.to_dict())


class MatchDetailViewer(QWidget):
    """Widget for displaying match details"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        self._init_ui()
    
    def _init_ui(self):
        """Initialize UI with improved layout"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        
        # Match info section (compact)
        info_group = QGroupBox("Match Information")
        info_layout = QFormLayout()
        info_layout.setSpacing(5)
        
        self.match_id_label = QLabel("-")
        info_layout.addRow("Match ID:", self.match_id_label)
        
        self.timestamp_label = QLabel("-")
        info_layout.addRow("Timestamp:", self.timestamp_label)
        
        self.feather_count_label = QLabel("-")
        info_layout.addRow("Feather Count:", self.feather_count_label)
        
        self.time_spread_label = QLabel("-")
        info_layout.addRow("Time Spread:", self.time_spread_label)
        
        info_group.setLayout(info_layout)
        info_group.setMaximumHeight(150)
        layout.addWidget(info_group)
        
        # Weighted scoring breakdown widget
        self.scoring_widget = ScoringBreakdownWidget()
        layout.addWidget(self.scoring_widget)
        
        # Create vertical splitter for Feather Records and Semantic Mappings
        self.splitter = QSplitter(Qt.Vertical)
        
        # === FEATHER RECORDS SECTION (80% height by default, 100% if no semantic data) ===
        # This section is now FIRST (top position)
        feather_widget = QWidget()
        feather_layout = QVBoxLayout(feather_widget)
        feather_layout.setContentsMargins(0, 0, 0, 0)
        feather_layout.setSpacing(5)
        
        feather_label = QLabel("Feather Records")
        feather_label.setFont(_theme_font("ui", 13, QFont.Bold))
        feather_layout.addWidget(feather_label)
        
        # Feather selector label
        self.feather_selector_label = QLabel("")
        feather_layout.addWidget(self.feather_selector_label)
        
        # TWO-COLUMN TABLE for feather records
        self.feather_table = QTableWidget()
        self.feather_table.setColumnCount(2)
        self.feather_table.setHorizontalHeaderLabels(["Field", "Value"])
        
        # Configure feather table
        header = self.feather_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents) # Field column
        header.setSectionResizeMode(1, QHeaderView.Stretch) # Value column stretches
        
        self.feather_table.setAlternatingRowColors(True)
        self.feather_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.feather_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.feather_table.verticalHeader().setVisible(False)
        
        feather_layout.addWidget(self.feather_table)
        self.splitter.addWidget(feather_widget)
        
        # === SEMANTIC MAPPINGS SECTION (20% height by default, hidden if no data) ===
        # This section is now SECOND (bottom position)
        self.semantic_widget = QWidget()
        semantic_layout = QVBoxLayout(self.semantic_widget)
        semantic_layout.setContentsMargins(0, 0, 0, 0)
        semantic_layout.setSpacing(5)
        
        # Semantic Mappings header — Crow-Eye settings icon + bold label.
        from .crow_eye_icons import CrowEyeIcons
        semantic_header = QHBoxLayout()
        semantic_header.setSpacing(6)
        semantic_header.setContentsMargins(0, 0, 0, 0)
        semantic_icon = QLabel()
        semantic_icon.setPixmap(CrowEyeIcons.settings().pixmap(14, 14))
        semantic_label = QLabel("Semantic Mappings")
        semantic_label.setFont(_theme_font("ui", 13, QFont.Bold))
        semantic_header.addWidget(semantic_icon)
        semantic_header.addWidget(semantic_label)
        semantic_header.addStretch()
        semantic_layout.addLayout(semantic_header)
        
        self.semantic_table = QTableWidget()
        self.semantic_table.setColumnCount(6)
        self.semantic_table.setHorizontalHeaderLabels([
            "Semantic Value", "Identity Type", "Rule Name", 
            "Category", "Confidence", "Severity"
        ])
        
        # Configure semantic table
        header = self.semantic_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch) # Semantic Value
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents) # Identity Type
        header.setSectionResizeMode(2, QHeaderView.Stretch) # Rule Name
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents) # Category
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents) # Confidence
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents) # Severity
        
        self.semantic_table.setAlternatingRowColors(True)
        self.semantic_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.semantic_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.semantic_table.verticalHeader().setVisible(False)
        
        semantic_layout.addWidget(self.semantic_table)
        self.splitter.addWidget(self.semantic_widget)
        
        # Set splitter sizes: 80% feather (index 0), 20% semantic (index 1)
        # Total height = 1000, so 800 for feather, 200 for semantic
        self.splitter.setSizes([800, 200])
        self.splitter.setStretchFactor(0, 4) # Feather gets 4x more space (index 0 now)
        self.splitter.setStretchFactor(1, 1) # Semantic can shrink (index 1 now)
        
        # Add splitter with stretch factor 1 to fill all remaining vertical space
        layout.addWidget(self.splitter, 1)
    
    def display_match(self, match_data: dict):
        """Display match details with semantic value highlighting"""
        self.match_id_label.setText(str(match_data.get('match_id', '-')))
        self.timestamp_label.setText(match_data.get('timestamp', '-'))
        self.feather_count_label.setText(str(match_data.get('feather_count', 0)))
        self.time_spread_label.setText(f"{match_data.get('time_spread_seconds', 0):.1f} seconds")
        
        # Display weighted scoring using the dedicated widget
        weighted_score = match_data.get('weighted_score')
        self.scoring_widget.display_scoring(weighted_score)
        
        # Get semantic data from the match (stored in separate semantic_data column)
        semantic_data = match_data.get('semantic_data', {})
        
        # === POPULATE SEMANTIC MAPPINGS TABLE ===
        self.semantic_table.setRowCount(0)
        has_semantic_data = False
        
        if semantic_data:
            row = 0
            for semantic_key, semantic_info in semantic_data.items():
                if not isinstance(semantic_info, dict):
                    continue
                
                semantic_mappings = semantic_info.get('semantic_mappings', [])
                if semantic_mappings and isinstance(semantic_mappings, list):
                    for mapping in semantic_mappings:
                        if isinstance(mapping, dict):
                            has_semantic_data = True
                            self.semantic_table.insertRow(row)
                            
                            # Semantic Value
                            self.semantic_table.setItem(row, 0, QTableWidgetItem(
                                mapping.get('semantic_value', '')
                            ))
                            
                            # Identity Type
                            identity_type = semantic_info.get('identity_type', 'unknown')
                            self.semantic_table.setItem(row, 1, QTableWidgetItem(identity_type))
                            
                            # Rule Name
                            self.semantic_table.setItem(row, 2, QTableWidgetItem(
                                mapping.get('rule_name', '')
                            ))
                            
                            # Category
                            self.semantic_table.setItem(row, 3, QTableWidgetItem(
                                mapping.get('category', '')
                            ))
                            
                            # Confidence
                            confidence = mapping.get('confidence', 0.0)
                            self.semantic_table.setItem(row, 4, QTableWidgetItem(
                                _pct(confidence)
                            ))
                            
                            # Severity
                            severity = str(mapping.get('severity') or 'info').upper()
                            severity_item = QTableWidgetItem(severity)
                            severity_item.setForeground(QColor(STATUS_COLORS[severity_kind(severity)]))
                            self.semantic_table.setItem(row, 5, severity_item)
                            
                            row += 1
        
        # Hide/show semantic section based on whether there's data
        if has_semantic_data:
            self.semantic_widget.setVisible(True)
            # Reset to default sizes: 80% feather (index 0), 20% semantic (index 1)
            self.splitter.setSizes([800, 200])
        else:
            self.semantic_widget.setVisible(False)
            # Feather table takes 100% when no semantic data
            self.splitter.setSizes([1000, 0])
        
        # === POPULATE FEATHER RECORDS TABLE (TWO COLUMNS) ===
        feather_records = match_data.get('feather_records', {})
        self.feather_table.setRowCount(0)
        
        if feather_records:
            # For now, show first feather (in future, could add tabs/dropdown for multiple feathers)
            first_feather = list(feather_records.keys())[0]
            record = feather_records[first_feather]
            
            feather_count = len(feather_records)
            self.feather_selector_label.setText(f"{first_feather} ({feather_count})")
            
            row = 0
            for key, value in record.items():
                # Skip internal fields
                if key.startswith('_'):
                    continue
                
                self.feather_table.insertRow(row)
                
                # Field column (bold)
                field_item = QTableWidgetItem(key)
                field_item.setFont(_theme_font("ui", 12, QFont.Bold))
                self.feather_table.setItem(row, 0, field_item)
                
                # Value column
                value_str = str(value)
                
                # Check if this field has semantic mapping
                identity_value = record.get('identity_value', '')
                semantic_match = None
                
                if identity_value and semantic_data:
                    # Find semantic data for this identity
                    for semantic_key, semantic_info in semantic_data.items():
                        if not isinstance(semantic_info, dict):
                            continue
                        
                        # Check if this semantic data matches the identity
                        semantic_identity = semantic_info.get('identity_value', '')
                        if semantic_identity:
                            # Split by | and check if identity matches
                            semantic_values = [v.strip().upper() for v in semantic_identity.split('|')]
                            if identity_value.upper() in semantic_values:
                                # Get the semantic value
                                semantic_mappings = semantic_info.get('semantic_mappings', [])
                                if semantic_mappings and isinstance(semantic_mappings, list):
                                    semantic_match = semantic_mappings[0].get('semantic_value', '')
                                    break
                
                # Add semantic value indicator if available
                if semantic_match and isinstance(value, str) and identity_value.upper() in value_str.upper():
                    value_str += f" ({semantic_match})"
                
                value_item = QTableWidgetItem(value_str)
                self.feather_table.setItem(row, 1, value_item)
                
                row += 1


class FilterPanelWidget(QWidget):
    """Widget for filtering results"""
    
    filters_changed = pyqtSignal(dict)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        self._init_ui()
    
    def _init_ui(self):
        """Initialize UI"""
        layout = QVBoxLayout(self)
        
        # Application filter
        app_layout = QHBoxLayout()
        app_layout.addWidget(QLabel("Application:"))
        self.app_input = QLineEdit()
        self.app_input.setPlaceholderText("Filter by application...")
        self.app_input.textChanged.connect(self._emit_filters)
        app_layout.addWidget(self.app_input)
        layout.addLayout(app_layout)
        
        # File path filter
        path_layout = QHBoxLayout()
        path_layout.addWidget(QLabel("File Path:"))
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Filter by file path...")
        self.path_input.textChanged.connect(self._emit_filters)
        path_layout.addWidget(self.path_input)
        layout.addLayout(path_layout)
        
        # Score range
        score_layout = QVBoxLayout()
        score_layout.addWidget(QLabel("Score Range:"))
        
        self.score_slider = QSlider(Qt.Horizontal)
        self.score_slider.setMinimum(0)
        self.score_slider.setMaximum(100)
        self.score_slider.setValue(0)
        self.score_slider.valueChanged.connect(self._emit_filters)
        score_layout.addWidget(self.score_slider)
        
        self.score_label = QLabel("Min: 0.00")
        score_layout.addWidget(self.score_label)
        
        layout.addLayout(score_layout)
        
        # Reset button
        reset_btn = QPushButton("Reset Filters")
        set_variant(reset_btn, "ghost")
        reset_btn.clicked.connect(self.reset_filters)
        layout.addWidget(reset_btn)
        
        layout.addStretch()
    
    def get_filter_criteria(self) -> dict:
        """Get current filter settings"""
        return {
            'application': self.app_input.text().strip(),
            'file_path': self.path_input.text().strip(),
            'score_min': self.score_slider.value() / 100.0
        }
    
    def reset_filters(self):
        """Clear all filters"""
        self.app_input.clear()
        self.path_input.clear()
        self.score_slider.setValue(0)
    
    def _emit_filters(self):
        """Emit filter change signal"""
        self.score_label.setText(f"Min: {self.score_slider.value() / 100.0:.2f}")
        self.filters_changed.emit(self.get_filter_criteria())


class DynamicResultsTabWidget(QWidget):
    """Widget with dynamic tabs for wing results with semantic and scoring support"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        self.results_data: Dict[str, CorrelationResult] = {}
        self.engine_type = "time_based" # Default engine type

        # Unified identity tab state for live runs. Each identity wing runs in
        # its own execution (execution_control creates one PipelineExecutor per
        # wing), so we accumulate execution_ids and rebuild ONE shared
        # identity tab as each wing completes.
        self._identity_run_exec_ids: List[str] = []
        self._identity_run_wing_names: List[str] = []
        self._identity_tab_container: Optional[QWidget] = None
        self._identity_tab_viewer: Optional[QWidget] = None
        # Behaviour Wings of a live run share one "Behaviour Results" tab too.
        self._behaviour_tab_container: Optional[QWidget] = None
        self._behaviour_tab_viewer: Optional[QWidget] = None
        # ... and the case's signal alerts a "Signals" tab beside it (CE48-4).
        self._signals_tab_container: Optional[QWidget] = None
        self._signals_tab_viewer: Optional[QWidget] = None

        # Use results tab widget
        self.enhanced_tab_widget = ResultsTabWidget()
        self.enhanced_tab_widget.match_selected.connect(self._on_match_selected)
        self.enhanced_tab_widget.export_requested.connect(self._on_export_requested)
        
        self._init_ui()

        # Create Summary tab (index 0) - will be populated when execution completes
        self._create_summary_tab()

        # Create Issues tab (index 1) - displays structured diagnostics from
        # summary['errors'], summary['warnings'], rule_diagnostics, and
        # evidence_accounting. Populated by update_summary_tab() so it's
        # in sync with whatever the Summary tab is showing.
        self._create_issues_tab()
    
    def _init_ui(self):
        """Initialize UI"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        # Add enhanced tab widget
        layout.addWidget(self.enhanced_tab_widget)
    
    def _create_summary_tab(self):
        """
        Create the Summary tab (index 0) with placeholder content.
        Will be populated with aggregate statistics when execution completes.
        
        Requirements: 5.1
        """
        # Create placeholder widget for Summary tab
        summary_widget = QWidget()
        summary_layout = QVBoxLayout(summary_widget)
        summary_layout.setContentsMargins(20, 20, 20, 20)
        
        # Placeholder message
        placeholder_label = QLabel("Summary\n\nAggregate statistics will appear here after wing execution completes.")
        set_role(placeholder_label, "note")
        set_status(placeholder_label, "neutral")
        placeholder_label.setAlignment(Qt.AlignCenter)
        placeholder_label.setWordWrap(True)
        summary_layout.addWidget(placeholder_label)
        
        # Add Summary tab at index 0
        self.enhanced_tab_widget.tab_widget.insertTab(0, summary_widget, "Summary")

        print("[DynamicResultsTabWidget] [OK] Summary tab created at index 0")

    def _create_issues_tab(self):
        """Construct the Issues tab widget but do NOT insert it into the
        tab bar. The tab is shown only when `_refresh_issues_tab` finds at
        least one entry; keeps the tab bar clean on healthy runs."""
        from .issues_tab import IssuesTab

        self._issues_tab = IssuesTab()
        self._issues_tab_inserted = False
        print("[DynamicResultsTabWidget] Issues tab widget prepared (hidden until populated)")

    def _refresh_issues_tab(self, summary: dict):
        """Re-render the Issues tab from a summary dict, inserting or
        removing it from the tab bar based on whether the summary has any
        entries. Safe to call repeatedly; IssuesTab.populate is idempotent."""
        if not hasattr(self, '_issues_tab') or self._issues_tab is None:
            return
        try:
            total = self._issues_tab.populate(summary or {})
            tab_widget = self.enhanced_tab_widget.tab_widget
            if total > 0:
                from .crow_eye_icons import CrowEyeIcons
                title = f"Issues ({total})"
                if not self._issues_tab_inserted:
                    idx = tab_widget.insertTab(1, self._issues_tab, title)
                    self._issues_tab_inserted = True
                else:
                    idx = tab_widget.indexOf(self._issues_tab)
                    if idx >= 0:
                        tab_widget.setTabText(idx, title)
                if idx >= 0:
                    tab_widget.setTabIcon(idx, CrowEyeIcons.warning())
            elif self._issues_tab_inserted:
                idx = tab_widget.indexOf(self._issues_tab)
                if idx >= 0:
                    tab_widget.removeTab(idx)
                self._issues_tab_inserted = False
        except Exception as e:
            print(f"[DynamicResultsTabWidget] Issues tab refresh failed: {e}")
    
    def set_engine_type(self, engine_type: str):
        """Set the engine type for results display and reconfigure layout."""
        self.engine_type = engine_type
        self.enhanced_tab_widget.set_engine_type(engine_type)
        
        # Reconfigure display layout based on engine type
        print(f"[DynamicResultsTabWidget] Engine type set to: {engine_type}")
        
        # Clear any existing charts
        if hasattr(self, 'chart_container'):
            self.chart_container.setParent(None)
            self.chart_container.deleteLater()
            delattr(self, 'chart_container')
    
    def _render_identity_charts(self, feather_metadata: Dict) -> PyQt5BarChart:
        """
        Render charts for Identity Engine results using PyQt5 native chart.
        
        MODIFIED: Returns PyQt5BarChart widget instead of adding to tab directly.
        Reusable for both wing-specific and aggregate charts.
        
        Requirements: 1.3
        
        Args:
            feather_metadata: Dictionary of feather_id -> metadata
            
        Returns:
            PyQt5BarChart widget or None if no data available
        """
        try:
            # Extract data from feather_metadata
            chart_data = {}
            
            for feather_id, metadata in feather_metadata.items():
                if isinstance(metadata, dict) and not feather_id.startswith('_'):
                    count = metadata.get('identities_found', metadata.get('identities_final', metadata.get('matches_created', 0)))
                    if count > 0:
                        chart_data[feather_id] = count
            
            if not chart_data:
                print("[DynamicResultsTabWidget] No chart data available")
                return None
            
            # Sort by value descending and limit to top 15
            sorted_data = dict(sorted(chart_data.items(), key=lambda x: x[1], reverse=True)[:15])
            
            # Create PyQt5 native bar chart
            chart = PyQt5BarChart()
            chart.set_data(sorted_data, "Identity Extraction by Feather", "Identities Found")
            
            # Store chart data for export
            chart.chart_data = {
                'feathers': list(sorted_data.keys()),
                'counts': list(sorted_data.values()),
                'title': 'Identity Extraction by Feather',
                'ylabel': 'Identities Found'
            }
            
            print(f"[DynamicResultsTabWidget] Created PyQt5 bar chart with {len(sorted_data)} bars")
            return chart
            
        except Exception as e:
            print(f"[Error] Failed to render identity charts: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    def _render_timebased_charts(self, time_windows: List):
        """Render charts for Time-Based Engine results using PyQt5 native chart."""
        try:
            # Extract timestamp counts per feather from time windows
            feather_timestamps = {}
            
            for window in time_windows:
                for identity in window.get('identities', []):
                    for feather in identity.get('feathers_found', []):
                        if feather not in feather_timestamps:
                            feather_timestamps[feather] = 0
                        feather_timestamps[feather] += identity.get('total_matches', 0)
            
            if not feather_timestamps:
                print("[DynamicResultsTabWidget] No time window data available")
                return None
            
            # Sort by value descending and limit to top 15
            sorted_data = dict(sorted(feather_timestamps.items(), key=lambda x: x[1], reverse=True)[:15])
            
            # Create PyQt5 native bar chart
            chart = PyQt5BarChart()
            chart.set_data(sorted_data, "Timestamp Extraction by Feather", "Timestamp Records")
            
            # Store chart data for export
            chart.chart_data = {
                'feathers': list(sorted_data.keys()),
                'counts': list(sorted_data.values()),
                'title': 'Timestamp Extraction by Feather',
                'ylabel': 'Timestamp Records'
            }
            
            print(f"[DynamicResultsTabWidget] Created PyQt5 bar chart with {len(sorted_data)} bars")
            return chart
            
        except Exception as e:
            print(f"[Error] Failed to render time-based charts: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    def _render_text_summary(self, feather_data: Dict, engine_name: str):
        """
        Render a text-based summary when matplotlib charts are not available.
        
        Args:
            feather_data: Dictionary of feather_id -> metadata or feather_id -> count
            engine_name: Name of the engine for display
            
        Returns:
            QWidget containing the text summary
        """
        try:
            # Create summary widget
            summary_widget = QWidget()
            layout = QVBoxLayout(summary_widget)
            layout.setContentsMargins(10, 10, 10, 10)
            
            # Title
            title_label = QLabel(f"{engine_name} - Feather Statistics")
            set_role(title_label, "subtitle")
            layout.addWidget(title_label)
            
            # Note about charts
            note_label = QLabel()
            apply_status_to_label(note_label, "INFO", "Charts unavailable (matplotlib Qt5Agg backend not loaded)")
            _banner(note_label, "warn")
            layout.addWidget(note_label)
            
            # Create table for feather statistics
            table = QTableWidget()
            table.setColumnCount(3)
            table.setHorizontalHeaderLabels(["Feather", "Count", "Percentage"])
            table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            table.setAlternatingRowColors(True)
            # The table takes the window's site look
            
            # Extract and sort data
            sorted_data = []
            total_count = 0
            
            for feather_id, data in feather_data.items():
                if feather_id.startswith('_'): # Skip metadata entries
                    continue
                if isinstance(data, dict):
                    count = data.get('identities_found', data.get('matches_created', 0))
                else:
                    count = data
                sorted_data.append((feather_id, count))
                total_count += count
            
            # Sort by count descending
            sorted_data.sort(key=lambda x: x[1], reverse=True)
            
            # Populate table
            table.setRowCount(len(sorted_data))
            for row, (feather_id, count) in enumerate(sorted_data):
                percentage = (count / total_count * 100) if total_count > 0 else 0
                
                table.setItem(row, 0, icon_table_item(CrowEyeIcons.feather(), feather_id))
                table.setItem(row, 1, QTableWidgetItem(f"{count:,}"))
                table.setItem(row, 2, QTableWidgetItem(f"{percentage:.1f}%"))
            
            layout.addWidget(table)
            
            # Total summary
            total_label = QLabel(f"Total: {total_count:,} items across {len(sorted_data)} feathers")
            set_status(total_label, "ok")
            layout.addWidget(total_label)
            
            print(f"[DynamicResultsTabWidget] Text summary created for {len(sorted_data)} feathers")
            return summary_widget
            
        except Exception as e:
            print(f"[Error] Failed to render text summary: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    def update_global_semantic_mappings(self, semantic_mappings: Dict[str, Any]):
        """Update global semantic mappings for all tabs."""
        self.enhanced_tab_widget.update_global_semantic_mappings(semantic_mappings)
    
    def update_global_scoring_configuration(self, scoring_config: Dict[str, Any]):
        """Update global scoring configuration for all tabs."""
        self.enhanced_tab_widget.update_global_scoring_configuration(scoring_config)
    
    def _on_match_selected(self, tab_id: str, match_data: dict):
        """Handle match selection from enhanced tab widget."""
        print(f"[Results Viewer] Match selected in tab {tab_id}: {match_data.get('match_id', 'Unknown')}")
    
    def _on_export_requested(self, tab_id: str, export_options: dict):
        """Handle export request from enhanced tab widget."""
        try:
            # Get all tab states for export
            all_tab_states = self.enhanced_tab_widget.get_all_tab_states()
            
            # Convert tab states to export format
            export_tab_states = {}
            for state_id, tab_state in all_tab_states.items():
                export_tab_states[state_id] = {
                    'tab_id': tab_state.tab_id,
                    'wing_name': tab_state.wing_name,
                    'matches': [match.to_dict() for match in tab_state.result.matches],
                    'semantic_mappings': tab_state.semantic_mappings,
                    'scoring_configuration': tab_state.scoring_configuration,
                    'filter_state': tab_state.filter_state,
                    'created_timestamp': tab_state.created_timestamp.isoformat(),
                    'last_accessed': tab_state.last_accessed.isoformat()
                }
            
            # Show export dialog
            export_config = show_export_dialog(export_tab_states, self)
            
            if export_config:
                # Perform export with progress
                success, message = export_results_with_progress(export_config, self)
                
                if success:
                    QMessageBox.information(
                        self,
                        "Export Successful",
                        f"Results exported successfully:\n{message}"
                    )
                else:
                    QMessageBox.warning(
                        self,
                        "Export Failed",
                        f"Export failed:\n{message}"
                    )
        
        except Exception as e:
            QMessageBox.critical(
                self,
                "Export Error",
                f"An error occurred during export:\n{str(e)}"
            )
    
    def _show_error_message(self, message: str):
        """Display error message in the tab with retry functionality."""
        from PyQt5.QtWidgets import QWidget, QVBoxLayout, QPushButton
        from PyQt5.QtCore import Qt
        
        # Create error widget
        error_widget = QWidget()
        error_layout = QVBoxLayout(error_widget)
        error_layout.setContentsMargins(20, 20, 20, 20)
        
        # Error message
        error_label = QLabel()
        apply_status_to_label(error_label, "WARN", message)
        _banner(error_label, "warn")
        error_label.setAlignment(Qt.AlignCenter)
        error_label.setWordWrap(True)
        error_layout.addWidget(error_label)
        
        # Retry button
        retry_btn = QPushButton("Retry Loading")
        retry_btn.clicked.connect(self._retry_load_results)
        set_variant(retry_btn, "warning")
        retry_btn.setMaximumWidth(200)
        retry_btn.setMaximumWidth(16777215)  # the cap fit the old 8pt label, not the site button font
        error_layout.addWidget(retry_btn, alignment=Qt.AlignCenter)
        
        error_layout.addStretch()
        
        # Add to main layout, and remember it so a retry can take it down
        self.layout().insertWidget(0, error_widget)
        if not hasattr(self, '_error_banners'):
            self._error_banners = []
        self._error_banners.append(error_widget)
        print(f"[DynamicResultsTabWidget] Error message displayed: {message}")
    
    def _retry_load_results(self):
        """Retry loading results."""
        print("[DynamicResultsTabWidget] Retrying result load...")
        if hasattr(self, 'output_dir') and self.output_dir:
            # Clear the error banners shown so far. They used to be found by
            # looking for "[WARN]" in their label text, which the status icon
            # replaced long ago - so nothing was removed and every retry
            # stacked another banner on top of the last.
            for widget in getattr(self, '_error_banners', []):
                try:
                    self.layout().removeWidget(widget)
                    widget.setParent(None)
                    widget.deleteLater()
                except RuntimeError:
                    pass                    # already deleted with its parent
            self._error_banners = []
            
            # Retry loading
            self.load_results(self.output_dir)
        else:
            print("[DynamicResultsTabWidget] ERROR: No output_dir set for retry")
            QMessageBox.warning(
                self,
                "Cannot Retry",
                "No output directory is set. Please run a correlation first."
            )
    
    def load_results(self, output_dir: str, wing_id: Optional[str] = None, pipeline_id: Optional[str] = None, engine_type: Optional[str] = None):
        """
        Load results from output directory with enhanced semantic and scoring support.
        
        Args:
            output_dir: Directory containing result files (typically Case/Correlation/output)
            wing_id: Optional Wing ID for Wing-specific semantic mappings
            pipeline_id: Optional Pipeline ID for Pipeline-specific semantic mappings
            engine_type: Optional engine type to render appropriate charts
        """
        try:
            # Store output_dir for database queries (Requirement 4.6)
            # Database is located at: output_dir/correlation_results.db
            # Typical path: E:\Cases\CaseName\Correlation\output\correlation_results.db
            self.output_dir = output_dir
            
            # Set engine type if provided
            if engine_type:
                self.set_engine_type(engine_type)
            
            # Delegate to enhanced tab widget
            self.enhanced_tab_widget.load_results(output_dir, wing_id, pipeline_id)
            
            # Update local results data for compatibility
            self.results_data.clear()
            all_tab_states = self.enhanced_tab_widget.get_all_tab_states()
            
            for tab_state in all_tab_states.values():
                self.results_data[tab_state.wing_name] = tab_state.result
            
            # Render charts based on engine type and available data
            self._render_charts_for_results()
                
            print(f"[OK] Results loaded successfully from {output_dir}")
            
        except Exception as e:
            print(f"[ERROR] Failed to load results from {output_dir}: {e}")
            import traceback
            traceback.print_exc()
    
    def _render_charts_for_results(self):
        """Render charts based on loaded results and engine type."""
        try:
            print("[DynamicResultsTabWidget] DEBUG: _render_charts_for_results() called")
            
            # CRITICAL CHECK: Verify results_data is populated
            if not self.results_data:
                print("[DynamicResultsTabWidget] ERROR: results_data is EMPTY")
                print("[DynamicResultsTabWidget] ERROR: Cannot render charts without data")
                self._show_error_message("No correlation results available")
                return
            
            print(f"[DynamicResultsTabWidget] DEBUG: results_data has {len(self.results_data)} entries")
            print(f"[DynamicResultsTabWidget] DEBUG: results_data keys: {list(self.results_data.keys())}")
            
            first_result = next(iter(self.results_data.values()))
            print(f"[DynamicResultsTabWidget] DEBUG: first_result type: {type(first_result)}")
            
            # Check if we have feather_metadata
            # Requirement 4.7: Check for feather_metadata in CorrelationResult
            feather_metadata = getattr(first_result, 'feather_metadata', {})
            print(f"[DynamicResultsTabWidget] DEBUG: feather_metadata found: {bool(feather_metadata)}")
            if feather_metadata:
                print(f"[DynamicResultsTabWidget] DEBUG: feather_metadata has {len(feather_metadata)} feathers")
                print(f"[DynamicResultsTabWidget] DEBUG: feather_metadata keys: {list(feather_metadata.keys())}")
            
            # Requirement 4.3, 4.5, 4.7: If no feather_metadata and streaming mode, query database
            if not feather_metadata:
                print("[DynamicResultsTabWidget] No feather_metadata found, attempting database fallback...")
                # Try to query database for feather statistics
                feather_metadata = self._query_feather_metadata_from_database(first_result)
                print(f"[DynamicResultsTabWidget] DEBUG: Database query returned {len(feather_metadata)} feathers")
                
                if not feather_metadata:
                    print("[DynamicResultsTabWidget] ERROR: No feather_metadata available from any source")
                    self._show_error_message("Feather statistics unavailable - charts cannot be rendered")
                    return
            
            # Update the feather stats table in the enhanced_tab_widget
            if feather_metadata and hasattr(self.enhanced_tab_widget, 'update_feather_stats_from_data'):
                total_matches = first_result.total_matches if hasattr(first_result, 'total_matches') else 0
                self.enhanced_tab_widget.update_feather_stats_from_data(feather_metadata, total_matches)
                print(f"[DynamicResultsTabWidget] Updated feather stats table with {len(feather_metadata)} feathers")
            
            chart_widget = None
            
            print(f"[DynamicResultsTabWidget] DEBUG: engine_type = {self.engine_type}")
            
            from ..engine import engine_registry
            view = engine_registry.results_view_or_none(self.engine_type)
            if view == 'identity' and feather_metadata:
                print("[DynamicResultsTabWidget] Rendering Identity Engine charts...")
                try:
                    chart_widget = self._render_identity_charts(feather_metadata)
                    print(f"[DynamicResultsTabWidget] DEBUG: chart_widget created: {chart_widget is not None}")
                except Exception as e:
                    print(f"[DynamicResultsTabWidget] ERROR rendering identity charts: {e}")
                    import traceback
                    traceback.print_exc()
            
            elif view == 'timebased':
                # Try to get time_windows data
                print("[DynamicResultsTabWidget] Rendering Time-Based Engine charts...")
                try:
                    # For time-based, we need to extract time windows from results
                    # This might be in a different format, so we'll handle it
                    time_windows = self._extract_time_windows_from_results()
                    if time_windows:
                        chart_widget = self._render_timebased_charts(time_windows)
                    else:
                        print("[DynamicResultsTabWidget] WARNING: No time windows extracted")
                except Exception as e:
                    print(f"[DynamicResultsTabWidget] ERROR rendering time-based charts: {e}")
                    import traceback
                    traceback.print_exc()
            
            # Add chart to layout if created
            if chart_widget:
                print(f"[DynamicResultsTabWidget] Chart widget created successfully: {type(chart_widget)}")
                
                # Remove existing chart container if present
                if hasattr(self, 'chart_container') and self.chart_container:
                    self.chart_container.setParent(None)
                    self.chart_container.deleteLater()
                
                # Create new chart container with horizontal layout (chart + results viewer)
                self.chart_container = QWidget()
                main_layout = QHBoxLayout(self.chart_container)
                main_layout.setContentsMargins(5, 5, 5, 5)
                main_layout.setSpacing(10)
                
                # Left side: Chart section
                chart_section = QWidget()
                chart_layout = QVBoxLayout(chart_section)
                chart_layout.setContentsMargins(0, 0, 0, 0)
                
                # Add engine type label
                engine_display = self.engine_type.replace('_', ' ').title()
                engine_label = QLabel(f"{engine_display} - Feather Statistics")
                set_role(engine_label, "subtitle")
                chart_layout.addWidget(engine_label)
                
                # Add the chart widget
                chart_widget.setMinimumHeight(300)
                chart_layout.addWidget(chart_widget)
                
                # Summary tab should only contain charts - no results table
                # Detailed results will be shown in wing-specific tabs (Requirements 1.1, 1.2)
                main_layout.addWidget(chart_section, stretch=1)
                
                # Add chart container to the Summary tab - found by its name: the tabs
                # are movable, so index 0 is not always Summary.
                _tabs = self.enhanced_tab_widget.tab_widget
                _i = next((k for k in range(_tabs.count()) if _tabs.tabText(k).strip() == "Summary"), -1)
                summary_tab = _tabs.widget(_i) if _i >= 0 else None
                if summary_tab:
                    summary_layout = summary_tab.layout()
                    if summary_layout:
                        # Insert chart at the beginning of the summary tab
                        summary_layout.insertWidget(0, self.chart_container)
                        _retheme(self, self.chart_container)
                        print("[DynamicResultsTabWidget] [OK] Chart added to Summary tab (Requirements 1.1, 1.2)")
                    else:
                        print("[DynamicResultsTabWidget] ERROR: Summary tab has no layout!")
                else:
                    print("[DynamicResultsTabWidget] ERROR: Summary tab not found!")
                
                print("[DynamicResultsTabWidget] [OK] Charts rendered successfully")
            else:
                # Requirement 4.8: Display error message if no data available
                print("[DynamicResultsTabWidget] WARNING: No chart widget was created")
                self._show_error_message("Unable to render charts")
        
        except Exception as e:
            print(f"[DynamicResultsTabWidget] CRITICAL ERROR in _render_charts_for_results: {e}")
            import traceback
            traceback.print_exc()
            self._show_error_message(f"Chart rendering failed: {str(e)}")
    
    def _extract_time_windows_from_results(self) -> List:
        """Extract time windows data from results for chart rendering."""
        try:
            # This is a helper to extract time window data
            # The actual structure depends on how results are stored
            time_windows = []
            
            for result in self.results_data.values():
                # Check if result has time_windows attribute or similar
                if hasattr(result, 'time_windows'):
                    time_windows.extend(result.time_windows)
                # Or if matches can be grouped into windows
                elif hasattr(result, 'matches'):
                    # Group matches by time window (simplified)
                    # This is a placeholder - actual implementation depends on data structure
                    pass
            
            return time_windows
            
        except Exception as e:
            print(f"[Error] Failed to extract time windows: {e}")
            return []
    
    def _query_feather_metadata_from_database(self, result) -> Dict:
        """
        Query database to reconstruct feather_metadata when not available in result.
        
        Requirements: 4.3, 4.4, 4.5, 4.7
        
        Args:
            result: CorrelationResult object
            
        Returns:
            Dictionary of feather_id -> metadata
        """
        try:
            # Requirement 4.6: Get database path from result or output directory
            db_path = getattr(result, 'database_path', None)
            
            # Try to get from output_dir if database_path not set
            if not db_path and hasattr(self, 'output_dir') and self.output_dir:
                from pathlib import Path
                db_path = str(Path(self.output_dir) / "correlation_results.db")
            
            if not db_path:
                print("[DynamicResultsTabWidget] No database path available to query feather metadata")
                return {}
            
            # Check if database file exists
            from pathlib import Path
            if not Path(db_path).exists():
                print(f"[DynamicResultsTabWidget] Database file not found: {db_path}")
                return {}
            
            import sqlite3
            print(f"[DynamicResultsTabWidget] Querying database for feather statistics: {db_path}")
            
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            
            # Get execution_id from result
            execution_id = getattr(result, 'execution_id', None)
            
            if not execution_id:
                # Try to get the most recent execution
                cursor.execute("SELECT MAX(execution_id) FROM executions")
                row = cursor.fetchone()
                if row and row[0]:
                    execution_id = row[0]
                    print(f"[DynamicResultsTabWidget] Using most recent execution_id: {execution_id}")
                else:
                    print("[DynamicResultsTabWidget] No execution_id found in database")
                    conn.close()
                    return {}
            
            # Requirement 4.4: Query feather_metadata table first, then fall back to matches
            # First try the feather_metadata table which has proper feather info
            cursor.execute("""
                SELECT 
                    fm.feather_id,
                    fm.artifact_type,
                    fm.total_records,
                    fm.identities_extracted,
                    fm.identities_found,
                    COUNT(m.match_id) as matches_count
                FROM feather_metadata fm
                LEFT JOIN results r ON fm.result_id = r.result_id
                LEFT JOIN matches m ON m.result_id = r.result_id AND m.anchor_feather_id = fm.feather_id
                WHERE r.execution_id = ?
                GROUP BY fm.feather_id
            """, (execution_id,))
            
            feather_metadata = {}
            rows = cursor.fetchall()
            
            if rows:
                for row in rows:
                    feather_id, artifact_type, total_records, identities_extracted, identities_found, matches_count = row
                    if feather_id: # Skip None feather_ids
                        feather_metadata[feather_id] = {
                            'feather_name': feather_id,
                            'artifact_type': artifact_type or 'Unknown',
                            'identities_found': identities_found or 0, # FIXED: Read from database
                            'identities_final': identities_found or 0,
                            'matches_created': matches_count,
                            'records_processed': total_records or 0,
                            'identities_extracted': identities_extracted or 0,
                            'identities_filtered': 0
                        }
            
            # If no feather_metadata found, fall back to querying matches table directly
            if not feather_metadata:
                print("[DynamicResultsTabWidget] No feather_metadata table data, trying results.feather_metadata JSON column...")
                
                # Try to get feather_metadata from results table JSON column
                cursor.execute("""
                    SELECT feather_metadata FROM results WHERE execution_id = ? AND feather_metadata IS NOT NULL
                """, (execution_id,))
                row = cursor.fetchone()
                if row and row[0]:
                    try:
                        feather_metadata = json.loads(row[0])
                        # Filter out engine metadata
                        feather_metadata = {k: v for k, v in feather_metadata.items() if not k.startswith('_')}
                        print(f"[DynamicResultsTabWidget] Loaded {len(feather_metadata)} feathers from results.feather_metadata JSON")
                    except Exception as e:
                        pass
            
            # Final fallback: query matches table directly
            if not feather_metadata:
                print("[DynamicResultsTabWidget] Falling back to matches table query...")
                cursor.execute("""
                    SELECT 
                        m.anchor_feather_id,
                        m.anchor_artifact_type,
                        COUNT(*) as matches_count
                    FROM matches m
                    JOIN results r ON m.result_id = r.result_id
                    WHERE r.execution_id = ?
                    GROUP BY m.anchor_feather_id
                """, (execution_id,))
                
                for row in cursor.fetchall():
                    feather_id, artifact_type, matches_count = row
                    if feather_id:
                        feather_metadata[feather_id] = {
                            'feather_name': feather_id,
                            'artifact_type': artifact_type or 'Unknown',
                            'identities_found': 0, # FIXED: Can't determine from matches table alone
                            'identities_final': 0,
                            'matches_created': matches_count,
                            'records_processed': 0,
                            'identities_extracted': 0, # FIXED: Can't determine from matches table alone
                            'identities_filtered': 0
                        }
            
            conn.close()
            
            print(f"[DynamicResultsTabWidget] Reconstructed metadata for {len(feather_metadata)} feathers from database")
            return feather_metadata
            
        except Exception as e:
            print(f"[DynamicResultsTabWidget] Failed to query feather metadata from database: {e}")
            import traceback
            traceback.print_exc()
            return {}
    
    def _export_chart_as_png(self, chart_widget, filepath: str):
        """Export chart to PNG file."""
        try:
            if not hasattr(chart_widget, 'figure'):
                QMessageBox.warning(self, "Export Error", "Chart figure not available for export")
                return False
            
            # Save figure to file
            chart_widget.figure.savefig(filepath, dpi=300, bbox_inches='tight')
            print(f"[Export] Chart saved to: {filepath}")
            return True
            
        except Exception as e:
            print(f"[Error] Failed to export chart as PNG: {e}")
            QMessageBox.critical(self, "Export Error", f"Failed to export chart:\n{str(e)}")
            return False
    
    def _export_chart_data_as_csv(self, chart_data: Dict, filepath: str):
        """Export chart data to CSV file."""
        try:
            import csv
            
            if not chart_data:
                QMessageBox.warning(self, "Export Error", "No chart data available for export")
                return False
            
            feathers = chart_data.get('feathers', [])
            counts = chart_data.get('counts', [])
            
            if not feathers or not counts:
                QMessageBox.warning(self, "Export Error", "Chart data is incomplete")
                return False
            
            # Calculate percentages
            total = sum(counts)
            percentages = [(c / total * 100) if total > 0 else 0 for c in counts]
            
            # Write to CSV
            with open(filepath, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(['Feather', 'Count', 'Percentage'])
                for feather, count, percentage in zip(feathers, counts, percentages):
                    writer.writerow([feather, count, f"{percentage:.2f}%"])
            
            print(f"[Export] Chart data saved to: {filepath}")
            return True
            
        except Exception as e:
            print(f"[Error] Failed to export chart data as CSV: {e}")
            QMessageBox.critical(self, "Export Error", f"Failed to export data:\n{str(e)}")
            return False
    
    def _setup_chart_context_menu(self, chart_widget):
        """Setup right-click context menu for chart."""
        try:
            from PyQt5.QtWidgets import QMenu
            from PyQt5.QtCore import QPoint
            
            def show_context_menu(event):
                if event.button == 3: # Right click
                    menu = QMenu(self)
                    
                    export_png_action = menu.addAction("Export as PNG")
                    export_csv_action = menu.addAction("Export Data as CSV")
                    
                    action = menu.exec_(chart_widget.mapToGlobal(QPoint(int(event.x), int(event.y))))
                    
                    if action == export_png_action:
                        self._handle_export_png(chart_widget)
                    elif action == export_csv_action:
                        self._handle_export_csv(chart_widget)
            
            chart_widget.mpl_connect('button_press_event', show_context_menu)
            
        except Exception as e:
            print(f"[Error] Failed to setup context menu: {e}")
    
    def _handle_export_png(self, chart_widget):
        """Handle PNG export action."""
        try:
            # Generate default filename
            wing_name = next(iter(self.results_data.keys()), "chart")
            timestamp = datetime.now().strftime("%Y-%m-%d")
            default_filename = f"{wing_name}_{self.engine_type}_chart_{timestamp}.png"
            
            filepath, _ = QFileDialog.getSaveFileName(
                self,
                "Export Chart as PNG",
                default_filename,
                "PNG Files (*.png);;All Files (*)"
            )
            
            if filepath:
                if self._export_chart_as_png(chart_widget, filepath):
                    QMessageBox.information(self, "Export Successful", f"Chart exported to:\n{filepath}")
                    
        except Exception as e:
            print(f"[Error] Failed to handle PNG export: {e}")
            QMessageBox.critical(self, "Export Error", f"Failed to export:\n{str(e)}")
    
    def _handle_export_csv(self, chart_widget):
        """Handle CSV export action."""
        try:
            if not hasattr(chart_widget, 'chart_data'):
                QMessageBox.warning(self, "Export Error", "Chart data not available")
                return
            
            # Generate default filename
            wing_name = next(iter(self.results_data.keys()), "chart")
            timestamp = datetime.now().strftime("%Y-%m-%d")
            default_filename = f"{wing_name}_{self.engine_type}_data_{timestamp}.csv"
            
            filepath, _ = QFileDialog.getSaveFileName(
                self,
                "Export Chart Data as CSV",
                default_filename,
                "CSV Files (*.csv);;All Files (*)"
            )
            
            if filepath:
                if self._export_chart_data_as_csv(chart_widget.chart_data, filepath):
                    QMessageBox.information(self, "Export Successful", f"Data exported to:\n{filepath}")
                    
        except Exception as e:
            print(f"[Error] Failed to handle CSV export: {e}")
            QMessageBox.critical(self, "Export Error", f"Failed to export:\n{str(e)}")
    
    def create_wing_result_tab(self, wing_summary: dict, show_progress=True) -> Optional[int]:
        """
        Create (or update) the result tab for a completed wing.

        Time-Window wings each get their own tab (summary section + tree).
        Identity wings share ONE unified tab that is rebuilt as each wing
        completes, with per-identity wing attribution.

        Returns the index of the created/updated tab, or None on error.
        
        Args:
            wing_summary: Dictionary containing:
                - wing_name: str
                - engine_type: str ('identity_based' or 'time_window_scanning')
                - execution_id: str
                - database_path: str
                - total_matches: int
                - wing_index: int
                - feather_metadata: dict (for wing-specific charts)
            show_progress: If False, suppresses progress dialogs
        
        Requirements: 2.1, 2.2, 2.3
        """
        try:
            # Validate required fields
            required_fields = ['wing_name', 'engine_type', 'execution_id', 'database_path']
            missing = [f for f in required_fields if f not in wing_summary]
            
            if missing:
                print(f"[Error] Cannot create wing tab: missing fields {missing}")
                # Create error tab with message
                error_widget = QLabel(f"Error: Missing data for wing results\nMissing: {', '.join(missing)}")
                _banner(error_widget, "warn")
                error_widget.setAlignment(Qt.AlignCenter)
                error_widget.setWordWrap(True)
                tab_name = wing_summary.get('wing_name', 'Unknown Wing')
                self.enhanced_tab_widget.tab_widget.addTab(error_widget, tab_name)
                return
            
            # Extract wing information
            wing_name = wing_summary['wing_name']
            engine_type = wing_summary['engine_type']
            execution_id = wing_summary['execution_id']
            database_path = wing_summary['database_path']

            print(f"[DynamicResultsTabWidget] Creating wing tab: {wing_name} (engine: {engine_type})")

            # Identity wings share ONE unified tab (with wing attribution per
            # identity) instead of one tab per wing
            from ..engine import engine_registry
            view = engine_registry.results_view_or_none(engine_type)
            if view is None:
                return None
            if view == 'identity':
                return self.create_or_update_identity_tab(wing_summary, show_progress=show_progress)
            if view == 'behaviour':
                return self.create_or_update_behaviour_tab([wing_summary])

            # Create container widget for the tab
            tab_container = QWidget()
            tab_layout = QVBoxLayout(tab_container)
            tab_layout.setContentsMargins(5, 5, 5, 5)
            tab_layout.setSpacing(5)

            # Add wing-specific summary section at top
            summary_section = self._create_wing_summary_section(wing_summary)
            if summary_section:
                tab_layout.addWidget(summary_section)

            # Add appropriate tree viewer below (Time-Based)
            viewer = None
            if engine_type in ['time_window_scanning', 'time_based']:
                viewer = self._create_timebased_viewer(database_path, execution_id, show_progress=show_progress)
            else:
                # Unknown engine type - create error widget
                print(f"[Error] Unknown engine type: {engine_type}")
                error_widget = QLabel(f"Error: Unknown engine type '{engine_type}'\nCannot display results.\n\nSupported types: identity_based, time_window_scanning")
                _banner(error_widget, "warn")
                error_widget.setAlignment(Qt.AlignCenter)
                error_widget.setWordWrap(True)
                viewer = error_widget
            
            if viewer:
                tab_layout.addWidget(viewer)

            # Add tab to ResultsTabWidget with wing name
            tab_index = self.enhanced_tab_widget.tab_widget.addTab(tab_container, wing_name)
            self.enhanced_tab_widget.tab_widget.setTabIcon(tab_index, engine_icon(engine_type))
            _retheme(self, tab_container)

            print(f"[DynamicResultsTabWidget] [OK] Wing tab created: {wing_name}")
            return tab_index

        except Exception as e:
            print(f"[Error] Failed to create wing result tab: {e}")
            import traceback
            traceback.print_exc()
            
            # Create error tab
            error_widget = QLabel(f"Error creating wing tab:\n{str(e)}")
            _banner(error_widget, "bad")
            error_widget.setAlignment(Qt.AlignCenter)
            error_widget.setWordWrap(True)
            tab_name = wing_summary.get('wing_name', 'Error')
            self.enhanced_tab_widget.tab_widget.addTab(error_widget, tab_name)
            return None

    def create_or_update_identity_tab(self, wing_summary: dict, show_progress=False) -> Optional[int]:
        """
        Create or refresh the single unified Identity results tab.

        Live runs execute each wing in its own PipelineExecutor/execution, so
        this accumulates execution_ids across wing completions and rebuilds
        the viewer from the database each time (the viewer query joins
        results to tag every match with its wing for attribution).

        Returns the tab index of the unified identity tab, or None on error.
        """
        try:
            tab_widget = self.enhanced_tab_widget.tab_widget

            # A new run started: wing_index restarts at 1 (execution_control
            # always numbers wings from 1). Reset accumulators so a previous
            # run's wings don't bleed into this run's unified tab.
            if wing_summary.get('wing_index') == 1:
                self._identity_run_exec_ids = []
                self._identity_run_wing_names = []
                # Drop reference to any stale tab from a previous run; the tab
                # itself is cleared elsewhere (or replaced below if still present)
                if self._identity_tab_container is not None and tab_widget.indexOf(self._identity_tab_container) == -1:
                    self._identity_tab_container = None
                    self._identity_tab_viewer = None

            execution_id = wing_summary.get('execution_id')
            wing_name = wing_summary.get('wing_name', 'Unknown Wing')
            database_path = wing_summary.get('database_path')

            if execution_id is not None and execution_id not in self._identity_run_exec_ids:
                self._identity_run_exec_ids.append(execution_id)
            if wing_name not in self._identity_run_wing_names:
                self._identity_run_wing_names.append(wing_name)

            n_wings = len(self._identity_run_wing_names)
            tab_title = f"Identity Results ({n_wings} wing{'s' if n_wings != 1 else ''})"

            # Rebuild the unified viewer from the database (covers all wings so far)
            viewer = self._create_identity_viewer(
                database_path,
                list(self._identity_run_exec_ids),
                show_progress=show_progress,
                wing_count=n_wings
            )

            existing_index = -1
            if self._identity_tab_container is not None:
                existing_index = tab_widget.indexOf(self._identity_tab_container)

            if existing_index == -1:
                # First identity wing of this run: create the unified tab
                container = QWidget()
                layout = QVBoxLayout(container)
                layout.setContentsMargins(5, 5, 5, 5)
                layout.setSpacing(5)
                layout.addWidget(viewer)

                self._identity_tab_container = container
                self._identity_tab_viewer = viewer
                tab_index = tab_widget.addTab(container, tab_title)
                tab_widget.setTabIcon(tab_index, engine_icon("identity_based"))
                _retheme(self, container)
                print(f"[DynamicResultsTabWidget] [OK] Unified identity tab created: {tab_title}")
                return tab_index

            # Subsequent wings: swap the viewer inside the existing tab
            layout = self._identity_tab_container.layout()
            if self._identity_tab_viewer is not None:
                layout.removeWidget(self._identity_tab_viewer)
                self._identity_tab_viewer.setParent(None)
                self._identity_tab_viewer.deleteLater()
            layout.addWidget(viewer)
            self._identity_tab_viewer = viewer
            _retheme(self, self._identity_tab_container)
            tab_widget.setTabText(existing_index, tab_title)
            print(f"[DynamicResultsTabWidget] [OK] Unified identity tab updated: {tab_title}")
            return existing_index

        except Exception as e:
            print(f"[Error] Failed to create/update unified identity tab: {e}")
            import traceback
            traceback.print_exc()
            return None

    def create_run_result_tabs(self, wing_summaries: list,
                               show_progress: bool = False) -> Optional[int]:
        """Build every tab for a finished run, in one pass.

        The live run used to call `create_wing_result_tab` from the
        `wing_completed` signal, i.e. after EVERY wing. For identity wings that
        goes through `create_or_update_identity_tab`, which rebuilds the unified
        viewer by re-reading and re-parsing every match of every wing finished
        so far — on the UI thread, while the next wing is already running. Eleven
        wings meant eleven rebuilds over a growing result set, which is the lag
        the analyst sees between wings.

        Here the whole run is known, so the identity viewer is built ONCE over
        all of its executions and each time-window wing gets its own tab. The
        per-wing methods are untouched: the load-from-database path still uses
        them.

        `show_progress` puts up the same "Loading identity data…" dialog the
        load-from-database path uses. The live run asks for it: building a
        run's worth of matches takes time, and without it the window sits
        silent while it happens.

        Returns the index of the tab to show, or None.
        """
        try:
            tab_widget = self.enhanced_tab_widget.tab_widget

            from ..engine import engine_registry
            identity_wings = [w for w in wing_summaries
                              if engine_registry.results_view_or_none(w.get('engine_type')) == 'identity']
            other_wings = [w for w in wing_summaries
                           if engine_registry.results_view_or_none(w.get('engine_type')) == 'timebased']
            behaviour_wings = [w for w in wing_summaries
                               if engine_registry.results_view_or_none(w.get('engine_type')) == 'behaviour']

            show_index = None

            for wing_summary in other_wings:
                index = self.create_wing_result_tab(wing_summary,
                                                    show_progress=show_progress)
                if index is not None:
                    show_index = index

            if identity_wings:
                # Seed the run accumulators from the whole run, then build the
                # unified viewer a single time.
                self._identity_run_exec_ids = []
                self._identity_run_wing_names = []
                database_path = None
                for wing_summary in identity_wings:
                    execution_id = wing_summary.get('execution_id')
                    wing_name = wing_summary.get('wing_name', 'Unknown Wing')
                    if execution_id is not None and execution_id not in self._identity_run_exec_ids:
                        self._identity_run_exec_ids.append(execution_id)
                    if wing_name not in self._identity_run_wing_names:
                        self._identity_run_wing_names.append(wing_name)
                    database_path = wing_summary.get('database_path') or database_path

                if self._identity_tab_container is not None and \
                        tab_widget.indexOf(self._identity_tab_container) == -1:
                    self._identity_tab_container = None
                    self._identity_tab_viewer = None

                if not self._identity_run_exec_ids or not database_path:
                    print("[DynamicResultsTabWidget] [WARN] Identity wings finished "
                          "with no execution id or database path; no identity tab built")
                else:
                    n_wings = len(self._identity_run_wing_names)
                    tab_title = f"Identity Results ({n_wings} wing{'s' if n_wings != 1 else ''})"
                    viewer = self._create_identity_viewer(
                        database_path,
                        list(self._identity_run_exec_ids),
                        show_progress=show_progress,
                        wing_count=n_wings
                    )

                    existing_index = -1
                    if self._identity_tab_container is not None:
                        existing_index = tab_widget.indexOf(self._identity_tab_container)

                    if existing_index == -1:
                        container = QWidget()
                        layout = QVBoxLayout(container)
                        layout.setContentsMargins(5, 5, 5, 5)
                        layout.setSpacing(5)
                        layout.addWidget(viewer)
                        self._identity_tab_container = container
                        self._identity_tab_viewer = viewer
                        show_index = tab_widget.addTab(container, tab_title)
                        tab_widget.setTabIcon(show_index, engine_icon("identity_based"))
                        _retheme(self, container)
                    else:
                        layout = self._identity_tab_container.layout()
                        if self._identity_tab_viewer is not None:
                            layout.removeWidget(self._identity_tab_viewer)
                            self._identity_tab_viewer.setParent(None)
                            self._identity_tab_viewer.deleteLater()
                        layout.addWidget(viewer)
                        self._identity_tab_viewer = viewer
                        _retheme(self, self._identity_tab_container)
                        tab_widget.setTabText(existing_index, tab_title)
                        show_index = existing_index

                    print(f"[DynamicResultsTabWidget] [OK] Unified identity tab built once "
                          f"for {n_wings} wing(s) across {len(self._identity_run_exec_ids)} execution(s)")

            if behaviour_wings:
                index = self.create_or_update_behaviour_tab(behaviour_wings)
                if index is not None:
                    show_index = index

            return show_index

        except Exception as e:
            print(f"[Error] Failed to build run result tabs: {e}")
            import traceback
            traceback.print_exc()
            return None

    def _create_wing_summary_section(self, wing_summary: dict) -> QWidget:
        """
        Create summary section for a specific wing.
        
        Returns a widget containing:
        - Wing-specific charts (feather extraction for THIS wing)
        - Wing-specific statistics (matches, time, feathers used)
        - Execution metadata (execution_id, timestamp, engine type)
        
        Requirements: 2.1
        """
        try:
            # Create container widget
            summary_widget = QWidget()
            summary_layout = QVBoxLayout(summary_widget)
            summary_layout.setContentsMargins(5, 5, 5, 5)
            summary_layout.setSpacing(5)
            
            # Wing header with metadata
            header_frame = QFrame()
            set_card(header_frame)
            header_layout = QHBoxLayout(header_frame)
            header_layout.setContentsMargins(10, 5, 10, 5)
            
            # Wing name and engine type
            wing_name = wing_summary.get('wing_name', 'Unknown Wing')
            engine_type = wing_summary.get('engine_type', 'unknown')
            engine_display = engine_type.replace('_', ' ').title()
            
            title_label = QLabel(f"{wing_name}")
            set_role(title_label, "subtitle")
            header_layout.addWidget(title_label)
            
            engine_label = QLabel(f"Engine: {engine_display}")
            set_role(engine_label, "muted")
            header_layout.addWidget(engine_label)
            
            header_layout.addStretch()
            
            # Statistics
            total_matches = wing_summary.get('total_matches', 0)
            matches_label = QLabel(f"Matches: {total_matches:,}")
            set_status(matches_label, "ok")
            matches_label.setFont(_theme_font("ui", 13, QFont.Bold))
            header_layout.addWidget(matches_label)
            
            execution_time = wing_summary.get('execution_time', 0)
            time_display = format_time_duration(execution_time)
            time_label = QLabel(f"Time: {time_display}")
            set_role(time_label, "muted")
            header_layout.addWidget(time_label)
            
            # Execution ID (truncated)
            execution_id = wing_summary.get('execution_id', 'N/A')
            # Convert to string if it's an integer
            exec_id_str = str(execution_id) if isinstance(execution_id, int) else execution_id
            exec_id_display = exec_id_str[:8] if len(exec_id_str) > 8 else exec_id_str
            exec_label = QLabel(f"ID: {exec_id_display}")
            set_role(exec_label, "mono")
            exec_label.setToolTip(f"Execution ID: {exec_id_str}")
            header_layout.addWidget(exec_label)
            
            summary_layout.addWidget(header_frame)
            
            # No chart here: the "Identities Found" chart is in the Summary tab only;
            # each wing's tab keeps its header and its results.
            return summary_widget
            
        except Exception as e:
            print(f"[Error] Failed to create wing summary section: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    @staticmethod
    def _behaviour_run_of(wing_summaries: list):
        """(database path, execution ids, Wing count) of a run's Behaviour Wings.

        Each Wing of a live run is its own execution, so the view is given
        every one of them; a Wing listed twice is counted once.
        """
        database_path, execution_ids, names = None, [], []
        for w in wing_summaries:
            database_path = database_path or w.get('database_path')
            eid = w.get('execution_id')
            if eid is not None and eid not in execution_ids:
                execution_ids.append(eid)
            name = w.get('wing_id') or w.get('wing_name')
            if name not in names:
                names.append(name)
        return database_path, execution_ids, len(names)

    @staticmethod
    def behaviour_tab_title(n_wings: int) -> str:
        return f"Behaviour Results ({n_wings} wing{'s' if n_wings != 1 else ''})"

    def _create_behaviour_viewer(self, database_path: str, execution_ids) -> QWidget:
        """The Behaviour Results view (person -> Behaviour Wing -> hits) over
        the given Behavioural executions."""
        try:
            from .behaviour_results_view import BehaviourResultsView
            return BehaviourResultsView(database_path, list(execution_ids))
        except Exception as e:
            import traceback
            traceback.print_exc()
            label = QLabel(f"The Behaviour Results could not be shown: {e}\n\n"
                           f"The hits are stored in {database_path} "
                           f"(behaviour_hits, executions {', '.join(str(i) for i in execution_ids)}).")
            _banner(label, "warn")
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
            return label

    @staticmethod
    def _behaviour_tab_icon():
        try:
            from .behaviour_results_view import behaviour_tab_icon
            return behaviour_tab_icon()
        except Exception:
            return None

    def create_or_update_behaviour_tab(self, behaviour_wings: list) -> Optional[int]:
        """Build the one "Behaviour Results" tab of a run, replacing the
        previous run's. Returns its index, or None when nothing can be shown."""
        database_path, execution_ids, n_wings = self._behaviour_run_of(behaviour_wings)
        if not database_path or not execution_ids:
            print("[DynamicResultsTabWidget] [WARN] Behaviour Wings finished with no "
                  "execution id or database path; no Behaviour Results tab built")
            return None
        tab_widget = self.enhanced_tab_widget.tab_widget
        viewer = self._create_behaviour_viewer(database_path, execution_ids)
        title = self.behaviour_tab_title(n_wings)

        container = self._behaviour_tab_container
        index = tab_widget.indexOf(container) if container is not None else -1
        if index == -1:
            container = QWidget()
            layout = QVBoxLayout(container)
            layout.setContentsMargins(5, 5, 5, 5)
            layout.setSpacing(5)
            layout.addWidget(viewer)
            self._behaviour_tab_container = container
            index = tab_widget.addTab(container, title)
        else:
            layout = container.layout()
            old = self._behaviour_tab_viewer
            if old is not None:
                layout.removeWidget(old)
                old.setParent(None)
                old.deleteLater()
            layout.addWidget(viewer)
            tab_widget.setTabText(index, title)
        self._behaviour_tab_viewer = viewer
        icon = self._behaviour_tab_icon()
        if icon is not None:
            tab_widget.setTabIcon(index, icon)
        _retheme(self, container)
        print(f"[DynamicResultsTabWidget] [OK] Behaviour Results tab built for {n_wings} "
              f"wing(s) across {len(execution_ids)} execution(s)")
        self._create_or_update_signals_tab(database_path, index)
        return index

    @staticmethod
    def signals_tab_title(n_alerts: int) -> str:
        return f"Signals ({n_alerts})"

    @staticmethod
    def create_signals_viewer(database_path: str) -> Optional[QWidget]:
        """The Signals view over the case's signal alerts, or None when the
        case holds none (or they cannot be read: said on the console). Used
        by every place a Behaviour Results tab is built (round CE48-4)."""
        try:
            from .signals_view import SignalsView
            viewer = SignalsView(database_path)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"[DynamicResultsTabWidget] [WARN] Signals tab not built: {e}")
            return None
        if not viewer.alerts:
            viewer.deleteLater()
            return None
        return viewer

    def _create_or_update_signals_tab(self, database_path: str, behaviour_index: int) -> Optional[int]:
        """The "Signals" tab, right of Behaviour Results, when the case holds
        signal alerts (round CE48-4; design section 3). Rebuilt with the
        Behaviour Results tab, so both callers of create_or_update_behaviour_tab
        get it. Returns its index, or None when the case holds none."""
        from .signals_view import signals_tab_icon
        viewer = self.create_signals_viewer(database_path)
        tab_widget = self.enhanced_tab_widget.tab_widget
        container = self._signals_tab_container
        index = tab_widget.indexOf(container) if container is not None else -1
        if viewer is None:
            if index != -1:                  # an earlier case's tab: not this one's
                tab_widget.removeTab(index)
                self._signals_tab_container = self._signals_tab_viewer = None
            return None
        title = self.signals_tab_title(len(viewer.alerts))
        if index == -1:
            container = QWidget()
            layout = QVBoxLayout(container)
            layout.setContentsMargins(5, 5, 5, 5)
            layout.setSpacing(5)
            layout.addWidget(viewer)
            self._signals_tab_container = container
            index = tab_widget.insertTab(behaviour_index + 1, container, title)
        else:
            layout = container.layout()
            old = self._signals_tab_viewer
            if old is not None:
                layout.removeWidget(old)
                old.setParent(None)
                old.deleteLater()
            layout.addWidget(viewer)
            tab_widget.setTabText(index, title)
        self._signals_tab_viewer = viewer
        tab_widget.setTabIcon(index, signals_tab_icon())
        _retheme(self, container)
        print(f"[DynamicResultsTabWidget] [OK] Signals tab built: {len(viewer.alerts)} alert(s)")
        return index

    def _create_identity_viewer(self, database_path: str, execution_ids, show_progress=True, wing_count=None):
        """
        Create and populate the unified Identity-Based results viewer.

        Loads matches from ALL given executions into a single view and tags
        each match with the wing that produced it (matches.result_id ->
        results.wing_id/wing_name), so the viewer can show per-identity
        wing attribution.

        Args:
            database_path: Path to the database
            execution_ids: A single execution ID or a list of execution IDs
                to load (live runs create one execution per wing)
            show_progress: If False, suppresses the progress dialog
            wing_count: Optional override for the wing count shown in the
                result title (defaults to distinct wing names found)

        Requirements: 2.4, 3.1
        """
        try:
            from .identity_results_view import IdentityResultsView

            # Normalize to a list (single id accepted for backward compatibility)
            if isinstance(execution_ids, (list, tuple, set)):
                exec_ids = [e for e in execution_ids if e is not None]
            else:
                exec_ids = [execution_ids] if execution_ids is not None else []

            if not exec_ids:
                raise ValueError("No execution IDs provided for identity viewer")

            print(f"[DynamicResultsTabWidget] Creating Identity viewer for execution(s) {exec_ids}")

            # The matches are read (SQLite, gzip, JSON per row) and grouped into
            # identities on a worker thread; the viewer is returned at once with a
            # loading panel and filled when the worker is done. Both steps ran on the
            # GUI thread, pumped with processEvents, freezing Crow-Eye for tens of
            # seconds after a large run (2026-11-01).
            viewer = IdentityResultsView()
            # The run's results: the file and program links are read there
            viewer.database_path = database_path
            self._fill_identity_viewer_async(viewer, database_path, exec_ids, wing_count)
            return viewer
            
        except Exception as e:
            print(f"[Error] Failed to create identity viewer: {e}")
            import traceback
            traceback.print_exc()
            
            # Return viewer with error message
            from .identity_results_view import IdentityResultsView
            viewer = IdentityResultsView()
            
            # Create error message widget
            error_label = QLabel(f"Failed to load identity results:\n{str(e)}")
            _banner(error_label, "bad")
            error_label.setAlignment(Qt.AlignCenter)
            error_label.setWordWrap(True)
            
            # Add error to viewer layout
            viewer.layout().insertWidget(0, error_label)

            return viewer

    def _fill_identity_viewer_async(self, viewer, database_path, exec_ids, wing_count):
        """Read and group the identity results on a worker; fill `viewer` when done."""
        from ui.app_acquisition_dialog import _Worker
        from ui.loading_panel import LoadingPanel, step
        from .identity_results_view import IdentityResultsView, convert_matches_to_identities

        lay = viewer.layout()
        hidden = []
        for i in range(lay.count()):
            w = lay.itemAt(i).widget()
            if w is not None and not w.isHidden():
                hidden.append(w)
                w.hide()
        panel = LoadingPanel("Loading identity results",
                             "The matches are read and grouped in the background; Crow-Eye stays usable.",
                             ["Reading the matches", "Grouping identities"], compact=True)
        lay.insertWidget(0, panel, 1)

        def work(report):
            step(report, "Reading the matches")
            result = self._read_identity_result(
                database_path, exec_ids, wing_count,
                progress_cb=lambda d, t: report("Reading the matches - %s of %s" % ("{:,}".format(d), "{:,}".format(t)), d, t),
                is_canceled=lambda: worker.cancelled)
            if result is None:
                return None
            step(report, "Grouping identities")
            identities = convert_matches_to_identities(
                result.matches, IdentityResultsView._normalize_for_grouping,
                IdentityResultsView._get_display_name_for_gui,
                progress_cb=lambda d, t: report("Grouping identities - %s of %s matches" % ("{:,}".format(d), "{:,}".format(t)), d, t),
                is_canceled=lambda: worker.cancelled)
            return (result, identities)

        def done(payload):
            viewer._results_load_worker = None
            if payload is None or payload[1] is None:
                panel.fail("Stopped before the results were loaded.")
                return
            result, identities = payload
            panel.hide()
            panel.deleteLater()
            for w in hidden:
                w.show()
            viewer.load_from_correlation_result(result, show_progress=False, identities=identities)

        def failed(message):
            viewer._results_load_worker = None
            panel.fail(message)

        worker = _Worker(work, viewer)
        worker.progress.connect(panel.report)
        worker.finished_ok.connect(done)
        worker.failed.connect(failed)
        viewer._results_load_worker = worker          # kept alive while it runs
        viewer.destroyed.connect(lambda *_a, w=worker: setattr(w, "cancelled", True))
        worker.start()

    @staticmethod
    def _read_identity_result(database_path, exec_ids, wing_count=None,
                              progress_cb=None, is_canceled=None):
        """PURE-DATA load (no Qt): read matches for the given executions from
        SQLite, parse/decompress them, and return a combined CorrelationResult.

        Safe to run on a background thread — touches no widgets. Optional worker
        hooks: ``progress_cb(done, total)`` and ``is_canceled() -> bool`` (return
        None if canceled)."""
        from pathlib import Path
        import sqlite3
        import gzip
        import json
        from ..engine.correlation_result import CorrelationResult, CorrelationMatch

        if not Path(database_path).exists():
            raise FileNotFoundError(f"Database not found: {database_path}")

        conn = sqlite3.connect(database_path)
        try:
            cursor = conn.cursor()

            # Legacy DBs may predate some columns, so probe first.
            cursor.execute("PRAGMA table_info(matches)")
            match_columns = {row[1] for row in cursor.fetchall()}
            has_compressed = 'compressed' in match_columns
            has_anchor_cols = 'anchor_start_time' in match_columns

            optional_cols = []
            optional_cols.append("m.compressed" if has_compressed else "0 AS compressed")
            if has_anchor_cols:
                optional_cols.extend(["m.anchor_start_time", "m.anchor_end_time", "m.anchor_record_count"])
            else:
                optional_cols.extend(["NULL AS anchor_start_time", "NULL AS anchor_end_time", "NULL AS anchor_record_count"])
            # What the Behavioural engine said about the match (added by
            # engine/behaviour_context.py): never read here, so the detail window's
            # behaviour section did not appear for these results.
            optional_cols.append("m.behaviour_context" if 'behaviour_context' in match_columns
                                 else "NULL AS behaviour_context")

            placeholders = ",".join("?" for _ in exec_ids)
            cursor.execute(f"""
                SELECT
                    m.match_id,
                    m.anchor_feather_id,
                    m.anchor_artifact_type,
                    m.match_score,
                    m.feather_count,
                    m.time_spread_seconds,
                    m.matched_application,
                    m.matched_file_path,
                    m.timestamp,
                    m.feather_records,
                    m.weighted_score_value,
                    m.weighted_score_interpretation,
                    m.semantic_data,
                    m.result_id,
                    r.wing_id,
                    r.wing_name,
                    m.confidence_score,
                    m.confidence_category,
                    m.score_breakdown,
                    {", ".join(optional_cols)}
                FROM matches m
                JOIN results r ON m.result_id = r.result_id
                WHERE r.execution_id IN ({placeholders})
            """, tuple(exec_ids))

            rows = cursor.fetchall()
            total_rows = len(rows)
            matches = []
            failed_rows = 0
            for _row_i, row in enumerate(rows):
                if _row_i and _row_i % 250 == 0:
                    if progress_cb is not None:
                        progress_cb(_row_i, total_rows)
                    if is_canceled is not None and is_canceled():
                        return None
                try:
                    (match_id, feather_id, artifact_type, score, feather_count,
                     time_spread, app, file_path, timestamp, feather_records_json,
                     weighted_score_value, weighted_score_interpretation, semantic_data_json,
                     result_id, wing_id, wing_name,
                     confidence_score, confidence_category, score_breakdown_json,
                     compressed, anchor_start_time, anchor_end_time, anchor_record_count,
                     behaviour_context_json) = row

                    feather_records = {}
                    if feather_records_json:
                        if compressed:
                            raw = feather_records_json
                            if isinstance(raw, str):
                                raw = raw.encode('latin1')
                            feather_records = json.loads(gzip.decompress(raw).decode('utf-8'))
                        else:
                            feather_records = json.loads(feather_records_json)

                    semantic_data = None
                    if semantic_data_json:
                        try:
                            semantic_data = json.loads(semantic_data_json)
                        except Exception:
                            pass

                    score_breakdown = None
                    if score_breakdown_json:
                        try:
                            score_breakdown = json.loads(score_breakdown_json)
                        except Exception:
                            pass

                    weighted_score = None
                    if weighted_score_value is not None:
                        weighted_score = {
                            'score': weighted_score_value,
                            'interpretation': weighted_score_interpretation or ''
                        }

                    match = CorrelationMatch(
                        match_id=match_id,
                        timestamp=timestamp,
                        feather_records=feather_records,
                        match_score=score,
                        feather_count=feather_count,
                        time_spread_seconds=time_spread,
                        anchor_feather_id=feather_id,
                        anchor_artifact_type=artifact_type,
                        matched_application=app,
                        matched_file_path=file_path,
                        score_breakdown=score_breakdown,
                        confidence_score=confidence_score,
                        confidence_category=confidence_category,
                        weighted_score=weighted_score,
                        semantic_data=semantic_data
                    )
                    match.wing_id = wing_id
                    match.wing_name = wing_name or "Unknown Wing"
                    match.result_id = result_id
                    if anchor_start_time is not None:
                        match.anchor_start_time = anchor_start_time
                    if anchor_end_time is not None:
                        match.anchor_end_time = anchor_end_time
                    if anchor_record_count is not None:
                        match.anchor_record_count = anchor_record_count
                    if behaviour_context_json:
                        try:
                            match.behaviour_context = json.loads(behaviour_context_json)
                        except Exception:
                            pass
                    matches.append(match)
                except Exception as row_error:
                    failed_rows += 1
                    print(f"[DynamicResultsTabWidget] Skipping unreadable match row: {row_error}")

            if failed_rows:
                print(f"[DynamicResultsTabWidget] WARNING: {failed_rows} match rows could not be parsed")

            cursor.execute(f"""
                SELECT wing_name, feather_metadata, feathers_processed,
                       total_records_scanned, execution_duration_seconds
                FROM results
                WHERE execution_id IN ({placeholders}){_not_skipped(conn)}
            """, tuple(exec_ids))

            feather_metadata = {}
            wing_names = []
            total_records_scanned = 0
            execution_duration_seconds = 0.0
            max_feathers_processed = 0
            for wing_name, fm_json, feathers_col, records, duration in cursor.fetchall():
                if wing_name and wing_name not in wing_names:
                    wing_names.append(wing_name)
                if fm_json:
                    try:
                        fm = json.loads(fm_json)
                        if isinstance(fm, dict):
                            for k, v in fm.items():
                                if k not in feather_metadata:
                                    feather_metadata[k] = v
                    except Exception:
                        pass
                max_feathers_processed = max(max_feathers_processed, feathers_col or 0)
                total_records_scanned += records or 0
                execution_duration_seconds += duration or 0.0

            feathers_processed = max(
                max_feathers_processed,
                len([k for k in feather_metadata.keys() if not k.startswith('_')])
            )

            print(f"[DynamicResultsTabWidget] Loaded {len(matches)} matches from {len(wing_names)} wing(s)")

            n_wings = wing_count if wing_count is not None else (len(wing_names) or 1)
            return CorrelationResult(
                wing_id="identity_unified",
                wing_name=f"Identity Results ({n_wings} wing{'s' if n_wings != 1 else ''})",
                matches=matches,
                total_matches=len(matches),
                feather_metadata=feather_metadata,
                feathers_processed=feathers_processed,
                total_records_scanned=total_records_scanned,
                execution_duration_seconds=execution_duration_seconds
            )
        finally:
            conn.close()

    def _create_timebased_viewer(self, database_path: str, execution_id: str,
                                 show_progress=True, result_id=None):
        """
        Create and populate Time-Based results viewer from timebased_results_viewer.py.

        Args:
            database_path: Path to the database
            execution_id: Execution ID to load
            show_progress: If False, suppresses the progress dialog
            result_id: The wing's own results row. Required for a per-wing tab -
                without it the viewer shows every match in the execution, so
                each wing's tab renders all of them.

        Requirements: 2.5, 3.2
        """
        try:
            from .timebased_results_viewer import TimeBasedResultsViewer
            
            print(f"[DynamicResultsTabWidget] Creating Time-Based viewer for execution {execution_id}")
            
            # Create viewer instance
            viewer = TimeBasedResultsViewer()
            
            # Set database path
            viewer.set_database_path(database_path)
            
            # Read the CorrelationResult from the DB (pure-data helper, no Qt —
            # also called by the background ResultsLoadWorker), then populate.
            # Pump the event loop between row batches on this UI-thread path.
            from PyQt5.QtWidgets import QApplication as _QApp
            result = self._read_timebased_result(
                database_path, execution_id,
                progress_cb=lambda done, total: _QApp.processEvents(),
                result_id=result_id)
            viewer.load_from_correlation_result(result, show_progress=show_progress)

            return viewer
            
        except Exception as e:
            print(f"[Error] Failed to create time-based viewer: {e}")
            import traceback
            traceback.print_exc()
            
            # Return viewer with error message
            from .timebased_results_viewer import TimeBasedResultsViewer
            viewer = TimeBasedResultsViewer()
            
            # Create error message widget
            error_label = QLabel(f"Failed to load time-based results:\n{str(e)}")
            _banner(error_label, "bad")
            error_label.setAlignment(Qt.AlignCenter)
            error_label.setWordWrap(True)
            
            # Add error to viewer layout
            viewer.layout().insertWidget(0, error_label)

            return viewer

    @staticmethod
    def _read_timebased_result(database_path, execution_id, progress_cb=None,
                               is_canceled=None, result_id=None):
        """PURE-DATA load (no Qt) for a time-based execution: returns a
        CorrelationResult. Safe to run on a background thread.

        `result_id` narrows the read to ONE wing. Without it every per-wing tab
        showed the whole execution: on a two-wing run both tabs rendered the
        same 84 windows and the same 2,378 matches, where the wings owned 2,357
        and 21. That went unnoticed while each wing happened to get its own
        execution row - filtering by execution separated them by accident.
        """
        from pathlib import Path
        import sqlite3
        import json
        from ..engine.correlation_result import CorrelationResult, CorrelationMatch

        if not Path(database_path).exists():
            raise FileNotFoundError(f"Database not found: {database_path}")

        conn = sqlite3.connect(database_path)
        try:
            cursor = conn.cursor()
            where = "r.execution_id = ?"
            params = [execution_id]
            if result_id is not None:
                where += " AND m.result_id = ?"
                params.append(result_id)
            cursor.execute("""
                SELECT
                    m.match_id, m.anchor_feather_id, m.anchor_artifact_type, m.match_score,
                    m.feather_count, m.time_spread_seconds, m.matched_application,
                    m.matched_file_path, m.timestamp, m.feather_records,
                    m.weighted_score_value, m.weighted_score_interpretation, m.semantic_data
                FROM matches m
                JOIN results r ON m.result_id = r.result_id
                WHERE """ + where, tuple(params))

            rows = cursor.fetchall()
            total_rows = len(rows)
            matches = []
            for _row_i, row in enumerate(rows):
                if _row_i and _row_i % 250 == 0:
                    if progress_cb is not None:
                        progress_cb(_row_i, total_rows)
                    if is_canceled is not None and is_canceled():
                        return None
                (match_id, feather_id, artifact_type, score, feather_count,
                 time_spread, app, file_path, timestamp, feather_records_json,
                 weighted_score_value, weighted_score_interpretation, semantic_data_json) = row

                feather_records = json.loads(feather_records_json) if feather_records_json else {}
                semantic_data = None
                if semantic_data_json:
                    try:
                        semantic_data = json.loads(semantic_data_json)
                    except Exception:
                        pass
                weighted_score = None
                if weighted_score_value is not None:
                    weighted_score = {
                        'score': weighted_score_value,
                        'interpretation': weighted_score_interpretation or ''
                    }
                matches.append(CorrelationMatch(
                    match_id=match_id, timestamp=timestamp, feather_records=feather_records,
                    match_score=score, feather_count=feather_count, time_spread_seconds=time_spread,
                    anchor_feather_id=feather_id, anchor_artifact_type=artifact_type,
                    matched_application=app, matched_file_path=file_path,
                    weighted_score=weighted_score, semantic_data=semantic_data
                ))

            cursor.execute("""
                SELECT feather_metadata FROM results
                WHERE execution_id = ? AND feather_metadata IS NOT NULL LIMIT 1
            """, (execution_id,))
            feather_metadata = {}
            row = cursor.fetchone()
            if row and row[0]:
                try:
                    feather_metadata = json.loads(row[0])
                except Exception:
                    pass

            cursor.execute("""
                SELECT feathers_processed, total_records_scanned, execution_duration_seconds
                FROM results WHERE execution_id = ? LIMIT 1
            """, (execution_id,))
            stats_row = cursor.fetchone()
            feathers_processed = stats_row[0] if stats_row and stats_row[0] is not None else 0
            total_records_scanned = stats_row[1] if stats_row and stats_row[1] is not None else 0
            execution_duration_seconds = stats_row[2] if stats_row and stats_row[2] is not None else 0.0

            print(f"[DynamicResultsTabWidget] Loaded {len(matches)} matches from database")

            exec_id_str = str(execution_id)
            return CorrelationResult(
                wing_id=f"wing_{exec_id_str}",
                wing_name=f"Wing {exec_id_str[:8] if len(exec_id_str) > 8 else exec_id_str}",
                matches=matches,
                total_matches=len(matches),
                feather_metadata=feather_metadata,
                feathers_processed=feathers_processed,
                total_records_scanned=total_records_scanned,
                execution_duration_seconds=execution_duration_seconds
            )
        finally:
            conn.close()

    def load_last_results(self, output_dir: str, progress_callback=None) -> None:
        """
        Load the most recent execution results from output directory.
        
        NEW METHOD for "Load Last Results" button support.
        
        Process:
        1. Scan output directory for most recent execution
        2. Detect all wings from that execution
        3. Update Summary tab with aggregate statistics
        4. Create single Results tab with all wings combined as sub-tabs
        5. Handle both database and JSON formats
        
        Tab Structure Created:
        - Summary (index 0): Aggregate statistics, charts, wing breakdown
        - Results - Exec XXX (index 1): Combined viewer with wing sub-tabs
          ├── Wing 1 (sub-tab)
          ├── Wing 2 (sub-tab)
          └── Wing N (sub-tab)
        
        This keeps all wings from the same execution grouped together.
        
        Requirements: 5.1, 5.2, 5.3, 5.4, 9.1, 9.2, 9.3
        
        Args:
            output_dir: Path to output directory containing results
            progress_callback: Optional callback function(message: str, percent: int)
        """
        try:
            from pathlib import Path
            import sqlite3
            
            def update_progress(message: str, percent: int):
                """Helper to update progress if callback provided."""
                if progress_callback:
                    progress_callback(message, percent)
            
            print(f"[DynamicResultsTabWidget] Loading last results from: {output_dir}")
            update_progress("Checking output directory...", 10)
            
            # Check if output directory exists
            output_path = Path(output_dir)
            if not output_path.exists():
                print(f"[DynamicResultsTabWidget] ERROR: Output directory does not exist: {output_dir}")
                QMessageBox.warning(
                    self,
                    "Directory Not Found",
                    f"Output directory does not exist:\n{output_dir}"
                )
                return
            
            update_progress("Looking for database file...", 20)
            
            # Look for database file
            db_path = output_path / "correlation_results.db"
            if not db_path.exists():
                print(f"[DynamicResultsTabWidget] ERROR: Database file not found: {db_path}")
                QMessageBox.warning(
                    self,
                    "No Results Found",
                    f"No correlation results database found in:\n{output_dir}\n\nPlease run a correlation first."
                )
                return
            
            update_progress("Connecting to database...", 30)
            
            # Connect to database and find most recent execution
            conn = sqlite3.connect(str(db_path))
            cursor = conn.cursor()
            
            update_progress("Finding most recent execution...", 40)
            
            # Get the most recent execution_id (+ its run_group_id when the
            # column exists — legacy DBs predate it)
            cursor.execute("PRAGMA table_info(executions)")
            has_run_group = 'run_group_id' in {r[1] for r in cursor.fetchall()}

            if has_run_group:
                cursor.execute("""
                    SELECT execution_id, engine_type, execution_time, run_group_id
                    FROM executions
                    ORDER BY execution_time DESC
                    LIMIT 1
                """)
            else:
                cursor.execute("""
                    SELECT execution_id, engine_type, execution_time, NULL
                    FROM executions
                    ORDER BY execution_time DESC
                    LIMIT 1
                """)

            row = cursor.fetchone()
            if not row:
                conn.close()
                print(f"[DynamicResultsTabWidget] ERROR: No executions found in database")
                QMessageBox.information(
                    self,
                    "No Results",
                    "No correlation executions found in the database.\n\nPlease run a correlation first."
                )
                return

            execution_id, engine_type, execution_time, run_group_id = row
            print(f"[DynamicResultsTabWidget] Found most recent execution: {execution_id} ({engine_type}) at {execution_time}")

            # Live runs execute each wing in its OWN execution; the run_group_id
            # links them. Load every sibling execution of the last run so the
            # results show ALL wings, not just the final one.
            run_execution_ids = [execution_id]
            if run_group_id:
                cursor.execute("""
                    SELECT execution_id FROM executions
                    WHERE run_group_id = ?
                    ORDER BY execution_id
                """, (run_group_id,))
                sibling_ids = [r[0] for r in cursor.fetchall()]
                if sibling_ids:
                    run_execution_ids = sibling_ids
                print(f"[DynamicResultsTabWidget] Run group {run_group_id}: {len(run_execution_ids)} execution(s)")

            conn.close()

            update_progress(f"Detecting wings from {len(run_execution_ids)} execution(s)...", 50)

            # Detect all wings across every execution of the run
            if run_group_id:
                wing_summaries = read_run_group_wings(str(db_path), run_group_id,
                                                      detect=self._detect_wings_from_execution)
            else:
                wing_summaries = []
                for exec_id in run_execution_ids:
                    wing_summaries.extend(self._detect_wings_from_execution(str(db_path), exec_id))

            # Number the wings ONCE, across the whole run. _detect_wings_from_execution
            # counts from 0 within a single execution, and a live run puts each
            # wing in its own execution - so an 11-wing run came back as eleven
            # wings all numbered 0, and the sort below did nothing. By their
            # place in the run, not their execution: a wing a Resume ran
            # again has a later execution (D152-CEBAR3).
            wing_summaries = _in_run_order(wing_summaries)

            if not wing_summaries:
                print(f"[DynamicResultsTabWidget] ERROR: No wings found for execution {execution_id}")
                QMessageBox.information(
                    self,
                    "No Wings Found",
                    f"No wing data found for execution {execution_id}.\n\nThe execution may be incomplete or corrupted."
                )
                return
            
            print(f"[DynamicResultsTabWidget] Detected {len(wing_summaries)} wings for execution {execution_id}")
            
            # Calculate aggregate statistics first
            update_progress("Calculating aggregate statistics...", 60)
            
            aggregate_stats = {
                'total_wings_executed': len(wing_summaries),
                'total_matches_all_wings': sum(ws.get('total_matches', 0) for ws in wing_summaries),
                'execution_times': [ws.get('execution_time', 0) for ws in wing_summaries],
                'wing_summaries': wing_summaries,
                'feather_statistics': {}
            }
            
            # Aggregate feather statistics from all wings
            print(f"[DynamicResultsTabWidget] Aggregating feather statistics from {len(wing_summaries)} wings...")
            for wing_summary in wing_summaries:
                wing_feather_metadata = wing_summary.get('feather_metadata', {})
                wing_name = wing_summary.get('wing_name', 'Unknown')
                print(f"[DynamicResultsTabWidget] Wing '{wing_name}': {len(wing_feather_metadata)} feathers in metadata")
                
                for feather_id, metadata in wing_feather_metadata.items():
                    if feather_id.startswith('_'):
                        continue
                    
                    if feather_id not in aggregate_stats['feather_statistics']:
                        aggregate_stats['feather_statistics'][feather_id] = {
                            'identities_found': 0,
                            'identities_extracted': 0, # Add this for extraction rate
                            'records_processed': 0,
                            'matches_created': 0
                        }
                    
                    if isinstance(metadata, dict):
                        identities = metadata.get('identities_found', metadata.get('identities_final', 0))
                        extracted = metadata.get('identities_extracted', identities) # Get extracted count
                        records = metadata.get('records_processed', 0)
                        matches = metadata.get('matches_created', 0)
                        
                        aggregate_stats['feather_statistics'][feather_id]['identities_found'] += identities
                        aggregate_stats['feather_statistics'][feather_id]['identities_extracted'] += extracted
                        aggregate_stats['feather_statistics'][feather_id]['records_processed'] += records
                        aggregate_stats['feather_statistics'][feather_id]['matches_created'] += matches
                        
                        print(f"[DynamicResultsTabWidget] - {feather_id}: identities={identities}, extracted={extracted}, records={records}, matches={matches}")
                    else:
                        print(f"[DynamicResultsTabWidget] - {feather_id}: metadata is not a dict (type={type(metadata)})")
            
            print(f"[DynamicResultsTabWidget] [OK] Aggregated statistics for {len(aggregate_stats['feather_statistics'])} feathers")
            
            # Don't clear existing tabs - add new tabs for this execution (Requirements 5.1, 5.2)
            update_progress("Creating new tabs...", 70)
            tab_widget = self.enhanced_tab_widget.tab_widget
            
            # Create Summary tab for this execution (Requirements 5.1, 5.2)
            update_progress("Creating Summary tab...", 75)
            
            # Create a new widget for the summary
            summary_widget = QWidget()
            summary_layout = QVBoxLayout(summary_widget)
            summary_layout.setContentsMargins(0, 0, 0, 0)
            
            # Build summary content (reuse update_summary_tab logic but in a new widget)
            exec_id_str = str(execution_id) if isinstance(execution_id, int) else execution_id
            exec_id_display = exec_id_str[:8] if len(exec_id_str) > 8 else exec_id_str
            
            # Create scroll area for summary content
            scroll_area = QScrollArea()
            scroll_area.setWidgetResizable(True)
            scroll_area.setFrameShape(QFrame.NoFrame)
            
            # Create container widget for scroll area
            scroll_content = QWidget()
            scroll_layout = QVBoxLayout(scroll_content)
            scroll_layout.setContentsMargins(10, 10, 10, 10)
            scroll_layout.setSpacing(12)
            
            # Create aggregate statistics section - compact horizontal layout with execution ID
            stats_frame = QFrame()
            set_card(stats_frame)
            stats_layout = QHBoxLayout(stats_frame)
            stats_layout.setContentsMargins(6, 4, 6, 4)
            stats_layout.setSpacing(4)
            
            # Title
            title_label = QLabel("Stats:")
            set_role(title_label, "section")
            stats_layout.addWidget(title_label)
            
            # All stats in one horizontal line including execution ID
            total_wings = aggregate_stats.get('total_wings_executed', 0)
            total_matches = aggregate_stats.get('total_matches_all_wings', 0)
            execution_times = aggregate_stats.get('execution_times', [])
            total_time = sum((t or 0) for t in execution_times) if execution_times else 0
            avg_matches = total_matches / total_wings if total_wings > 0 else 0
            
            # Format time for display
            time_display = format_time_duration(total_time)
            _time_text, _identities_html = _stats_line_extra(wing_summaries, total_time)
            if _time_text:
                time_display = _time_text
            
            stats_text = QLabel(f"Exec ID: <span style='color:#22D3EE;font-weight:bold;'>{exec_id_display}</span> | "
                               f"Wings: <span style='color:#4ADE80;font-weight:bold;'>{total_wings}</span> | "
                               f"Matches: <span style='color:#4ADE80;font-weight:bold;'>{total_matches:,}</span> | "
                               f"Time: <span style='color:#22D3EE;font-weight:bold;'>{time_display}</span> | "
                               f"Avg: <span style='color:#FBBF24;font-weight:bold;'>{avg_matches:.0f}</span>"
                               f"{_identities_html}")
            set_status(stats_text, "neutral")
            stats_text.setTextFormat(Qt.RichText)
            stats_text.setToolTip(f"Full Execution ID: {exec_id_str}")
            stats_layout.addWidget(stats_text)
            stats_layout.addStretch()

            scroll_layout.addWidget(stats_frame)
            chip = _unfinished_chip(wing_summaries)
            if chip is not None:
                stats_layout.insertWidget(stats_layout.count() - 1, chip)   # before the stretch

            # Add charts if feather statistics available
            feather_statistics = aggregate_stats.get('feather_statistics', {})
            if feather_statistics:
                # Create charts frame
                charts_frame = QFrame()
                set_card(charts_frame)
                charts_layout = QVBoxLayout(charts_frame)
                charts_layout.setContentsMargins(8, 8, 8, 8)
                charts_layout.setSpacing(8)
                
                # Title
                charts_title = QLabel("Feather Statistics Charts")
                set_role(charts_title, "section")
                charts_layout.addWidget(charts_title)
                
                # Create horizontal layout for charts
                charts_row = QHBoxLayout()
                charts_row.setSpacing(10)
                
                # Chart 1: Matches by Feather (Bar Chart)
                matches_data = _matches_by_feather(feather_statistics)
                # One colour per feather in both charts: colours are assigned
                # over the run's whole feather list, not each chart's own top 10
                feather_order = _feather_order(feather_statistics)

                if matches_data:
                    sorted_data = matches_data        # already sorted and capped
                    chart1 = PyQt5BarChart()
                    chart1.set_data(sorted_data, "Matches by Feather", "Matches", order=feather_order)
                    chart1.setMinimumHeight(180)
                    chart1.show() # Ensure chart is visible
                    charts_row.addWidget(chart1, stretch=1)
                
                # Chart 2: Records by Feather (Pie Chart with Breakdown)
                records_data = {}
                for feather_id, stats in feather_statistics.items():
                    if feather_id.startswith('_'):
                        continue
                    records = stats.get('records_processed', 0)
                    if records > 0:
                        records_data[feather_id] = records
                
                if records_data:
                    sorted_data = dict(sorted(records_data.items(), key=lambda x: x[1], reverse=True)[:10])
                    # Always use PyQt5PieChart with legend displayed as text labels
                    chart2 = PyQt5PieChart(show_legend=True)
                    chart2.set_data(sorted_data, "Records by Feather", order=feather_order)
                    chart2.setMinimumHeight(200)
                    chart2.setMinimumWidth(700) # Ensure enough width for pie + two-column legend
                    chart2.show() # Ensure chart is visible
                    charts_row.addWidget(chart2, stretch=1)
                
                charts_layout.addLayout(charts_row)
                scroll_layout.addWidget(charts_frame)
                
                # Force update of charts to ensure they render
                QApplication.processEvents()
                print(f"[DynamicResultsTabWidget] [OK] Charts created and added to layout")
            
            # Add wing breakdown table
            wing_frame = QFrame()
            # Scoped by object name — see wingBreakdownFrame in
            # update_summary_tab: an unscoped QFrame rule is inherited by the
            # QTableWidget inside it (a QTableWidget is a QFrame) and clips the
            # table's own header.
            wing_frame.setObjectName("wingBreakdownFrameLast")
            # (The card rule matches the frame by its property, so nothing
            # cascades into the table - a QTableWidget is a QFrame too.)
            set_card(wing_frame)
            wing_layout = QVBoxLayout(wing_frame)
            wing_layout.setContentsMargins(6, 4, 6, 4)
            wing_layout.setSpacing(4)
            
            wing_title = QLabel(f"Wing Breakdown ({total_wings} wings):")
            set_role(wing_title, "section")
            wing_layout.addWidget(wing_title)
            
            # The same builder the Summary tab uses. This table used to be a
            # second, hand-maintained copy - four columns where the other had
            # five, and reading `execution_time` where the other read the
            # wing's own duration.
            wing_summaries = aggregate_stats.get('wing_summaries', [])
            wing_table = self._build_wing_breakdown_table(wing_summaries)
            # Enough for the taller header plus a few wings; the rest scrolls.
            wing_table.setMaximumHeight(260)

            wing_layout.addWidget(wing_table)
            scroll_layout.addWidget(wing_frame)
            # Without this the LAST frame absorbs every spare pixel in the
            # scroll area, and inside it the one-line "Wing Breakdown" QLabel
            # took the slack: measured 1516x274 for a line of text, against
            # 1520x20 for the identical "Feather Statistics Charts" label
            # above. The title floated in the middle of a tall empty box.
            scroll_layout.addStretch(1)

            scroll_area.setWidget(scroll_content)
            summary_layout.addWidget(scroll_area)
            
            # Update the existing Summary tab (index 0) instead of adding a new one
            # The Summary tab was created in _create_summary_tab() during __init__
            existing_summary_tab = tab_widget.widget(0)
            if existing_summary_tab:
                # Replace the content of the existing Summary tab
                existing_layout = existing_summary_tab.layout()
                if existing_layout:
                    # Clear existing content
                    while existing_layout.count():
                        item = existing_layout.takeAt(0)
                        if item.widget():
                            # hidden now: deletion is deferred, and until it
                            # runs the old page would paint behind the new one
                            item.widget().hide()
                            item.widget().deleteLater()
                    # Add new summary content
                    existing_layout.addWidget(scroll_area)
                    _retheme(self, existing_summary_tab)
                    print(f"[DynamicResultsTabWidget] [OK] Updated existing Summary tab (index 0)")
                else:
                    # No layout, create one and add content
                    new_layout = QVBoxLayout(existing_summary_tab)
                    new_layout.setContentsMargins(0, 0, 0, 0)
                    new_layout.addWidget(scroll_area)
                    _retheme(self, existing_summary_tab)
                    print(f"[DynamicResultsTabWidget] [OK] Created layout and updated Summary tab (index 0)")
                
                # Update tab title
                tab_widget.setTabText(0, f"Summary - Exec {exec_id_display}")
            else:
                # No existing Summary tab, add a new one (shouldn't happen)
                summary_tab_index = tab_widget.addTab(summary_widget, f"Summary - Exec {exec_id_display}")
                _retheme(self, summary_widget)
                print(f"[DynamicResultsTabWidget] [OK] Summary tab created at index {summary_tab_index}")
            
            # Create single combined Results tab for all wings from this execution (Requirements 5.1, 5.3, 5.4)
            # All wings from the same execution are grouped together in one tab
            update_progress("Creating Results tab with all wings...", 85)
            
            # Create a tabbed widget to hold all wing viewers from this execution
            from PyQt5.QtWidgets import QTabWidget
            combined_viewer = QTabWidget()      # the window's site tabs
            
            # Identity wings share ONE unified sub-tab (with per-identity wing
            # attribution); time-window wings keep one sub-tab per wing
            from ..engine import engine_registry
            identity_wings = [w for w in wing_summaries
                              if engine_registry.results_view_or_none(w.get('engine_type')) == 'identity']
            time_wings = [w for w in wing_summaries
                          if engine_registry.results_view_or_none(w.get('engine_type')) == 'timebased']
            behaviour_wings = [w for w in wing_summaries
                               if engine_registry.results_view_or_none(w.get('engine_type')) == 'behaviour']

            if behaviour_wings:
                update_progress("Loading Behaviour Wings...", 85)
                b_db, b_ids, b_count = self._behaviour_run_of(behaviour_wings)
                viewer = self._create_behaviour_viewer(b_db or str(db_path), b_ids or [execution_id])
                index = combined_viewer.addTab(viewer, self.behaviour_tab_title(b_count))
                icon = self._behaviour_tab_icon()
                if icon is not None:
                    combined_viewer.setTabIcon(index, icon)

            if identity_wings:
                update_progress("Loading identity wings (unified view)...", 85)
                identity_db_path = identity_wings[0].get('database_path', str(db_path))
                n_wings = len(identity_wings)
                # Each wing may live in its own execution (live runs) — pass
                # every identity wing's execution id to the unified viewer
                identity_exec_ids = []
                for w in identity_wings:
                    eid = w.get('execution_id', execution_id)
                    if eid not in identity_exec_ids:
                        identity_exec_ids.append(eid)
                viewer = self._create_identity_viewer(
                    identity_db_path, identity_exec_ids,
                    show_progress=False, wing_count=n_wings
                )
                if viewer:
                    index = combined_viewer.addTab(viewer, f"Identity Results ({n_wings} wing{'s' if n_wings != 1 else ''})")
                    combined_viewer.setTabIcon(index, engine_icon("identity_based"))
                    print(f"[DynamicResultsTabWidget] [OK] Added unified identity view ({n_wings} wings)")

            for i, wing_summary in enumerate(time_wings):
                wing_name = wing_summary.get('wing_name', f'Wing {i}')
                engine_type = wing_summary.get('engine_type', 'unknown')
                database_path = wing_summary.get('database_path', str(db_path))

                progress_percent = 85 + int((i / max(len(time_wings), 1)) * 10)
                update_progress(f"Loading {wing_name}...", progress_percent)

                print(f"[DynamicResultsTabWidget] Creating viewer for wing: {wing_name} ({engine_type})")

                viewer = None
                if engine_registry.results_view_or_none(engine_type) == 'timebased':
                    # Use the wing's own execution id (live runs give each
                    # wing its own execution)
                    wing_exec_id = wing_summary.get('execution_id', execution_id)
                    viewer = self._create_timebased_viewer(
                        database_path, wing_exec_id, show_progress=False,
                        result_id=wing_summary.get('result_id'))

                if viewer:
                    index = combined_viewer.addTab(viewer, wing_name)
                    combined_viewer.setTabIcon(index, engine_icon(engine_type))
                    print(f"[DynamicResultsTabWidget] [OK] Added {wing_name} to combined viewer")
            
            # Add the combined viewer as a single Results tab (Requirements 5.1, 5.3)
            # This keeps all wings from the same execution together
            tab_widget.addTab(combined_viewer, f"Results - Exec {exec_id_display}")
            _retheme(self, combined_viewer)
            print(f"[DynamicResultsTabWidget] [OK] Results tab created with {len(wing_summaries)} wings combined")
            
            update_progress("Loading complete!", 100)
            
            print(f"[DynamicResultsTabWidget] [OK] Successfully loaded last results: {len(wing_summaries)} wings, {aggregate_stats['total_matches_all_wings']} total matches")
            print(f"[DynamicResultsTabWidget] [OK] Created 2 tabs: Summary and Results (all wings combined) (Requirements 5.1, 5.2, 5.3)")
            
            QMessageBox.information(
                self,
                "Results Loaded",
                f"Successfully loaded results from execution {execution_id}\n\n"
                f"Wings: {len(wing_summaries)}\n"
                f"Total Matches: {aggregate_stats['total_matches_all_wings']:,}\n\n"
                f"Two tabs created:\n"
                f" • Summary - Exec {exec_id_display}\n"
                f" • Results - Exec {exec_id_display} (all {len(wing_summaries)} wings combined)"
            )
            
        except Exception as e:
            print(f"[DynamicResultsTabWidget] ERROR: Failed to load last results: {e}")
            import traceback
            traceback.print_exc()
            QMessageBox.critical(
                self,
                "Error Loading Results",
                f"Failed to load last results:\n\n{str(e)}"
            )
    
    def _detect_wings_from_run_group(self, database_path: str, run_group_id: str) -> List[dict]:
        """Every wing a run lists, across the executions of its run group,
        in the order they ran (read_run_group_wings)."""
        return read_run_group_wings(database_path, run_group_id, detect=self._detect_wings_from_execution)

    def _detect_wings_from_execution(self, database_path: str, execution_id: str) -> List[dict]:
        """
        Detect all wings from a specific execution.
        
        Requirements: 9.2, 9.5
        
        Args:
            database_path: Path to SQLite database
            execution_id: Execution ID to query
            
        Returns:
            List of wing_summary dicts sorted by wing_index
        """
        try:
            import sqlite3
            import json
            
            conn = sqlite3.connect(database_path)
            cursor = conn.cursor()
            from ..engine.database_persistence import _table_columns
            result_columns = _table_columns(conn, "results")
            row_status = "r.status" if 'status' in result_columns else "NULL"
            row_info = "r.progress_info" if 'progress_info' in result_columns else "NULL"
            
            # Query for all results in this execution
            cursor.execute("""
                SELECT
                    """ + row_status + """, """ + row_info + """, e.wing_config_json,
                    r.result_id,
                    r.wing_id,
                    r.wing_name,
                    e.engine_type,
                    r.execution_id,
                    r.total_matches,
                    r.execution_duration_seconds,
                    r.feather_metadata,
                    e.errors,
                    e.warnings,
                    e.execution_duration_seconds,
                    e.total_matches
                FROM results r
                JOIN executions e ON r.execution_id = e.execution_id
                WHERE r.execution_id = ?""" + _not_skipped(conn, "r") + """
                ORDER BY r.result_id ASC
            """, (execution_id,))
            
            wing_summaries = []
            wing_index = 0 # Track wing index manually

            # Collapse the duplicate result row an identity wing used to write.
            # Until the adapter recorded the row it streamed into, every wing
            # ended up with two rows: the streamed one (which holds the
            # matches) and an empty copy inserted at report time carrying the
            # same counts. Keeping the LOWEST result_id keeps the row the
            # matches actually point at. Rows already in a case are never
            # rewritten, so this guard is what makes an existing run read
            # correctly.
            seen_wings = {}

            for row in cursor.fetchall():
                row_status, row_info, wing_config_json = row[:3]
                row = row[3:]
                result_id, wing_id, wing_name, engine_type, exec_id, \
                total_matches, execution_duration, feather_metadata_json, \
                errors_json, warnings_json, exec_duration, exec_matches = row

                # A run the pipeline never finalized: its execution row still
                # reads 0 s / 0 matches while the result row holds the matches
                # streamed into it. Stopped, killed, or still running.
                incomplete = bool(total_matches) and not exec_duration and not exec_matches
                # A run stopped on request: the pipeline stores the cancel in the
                # execution's warnings (pipeline_executor.CANCELLED_WARNING).
                cancelled = any('cancelled' in str(m).lower()
                                for m in _json_list(errors_json) + _json_list(warnings_json))
                # A wing that failed inside the engine (D152-CEBAR3): its row
                # is FAILED, its error in progress_info
                failed = str(row_status or '').upper() == 'FAILED'
                failure = None
                if failed:
                    try:
                        failure = ((json.loads(row_info) or {}).get('failed') or {}).get('error')
                    except (TypeError, ValueError, AttributeError):
                        failure = None
                # its place in the run, and which of the run's Wings sharing
                # its id it is, kept with its execution
                run_position = run_occurrence = None
                try:
                    stored = (json.loads(wing_config_json) or {}) if wing_config_json else {}
                    run_position = stored.get('run_position')
                    run_occurrence = stored.get('run_occurrence')
                except (TypeError, ValueError, AttributeError):
                    pass

                signature = (exec_id, wing_id, wing_name, total_matches,
                             execution_duration)
                if signature in seen_wings:
                    print(f"[DynamicResultsTabWidget] Duplicate result row "
                          f"{result_id} for wing '{wing_name}' collapsed into "
                          f"{seen_wings[signature]}")
                    continue
                seen_wings[signature] = result_id

                # Parse feather_metadata JSON
                feather_metadata = {}
                if feather_metadata_json:
                    try:
                        feather_metadata = json.loads(feather_metadata_json)
                        print(f"[DynamicResultsTabWidget] Parsed feather_metadata for '{wing_name}': {len(feather_metadata)} feathers")
                        # Log first few feather IDs for debugging
                        feather_ids = [fid for fid in feather_metadata.keys() if not fid.startswith('_')]
                        if feather_ids:
                            print(f"[DynamicResultsTabWidget] Feather IDs: {feather_ids[:5]}{'...' if len(feather_ids) > 5 else ''}")
                    except Exception as e:
                        print(f"[DynamicResultsTabWidget] Warning: Failed to parse feather_metadata for wing {wing_name}: {e}")

                # No feather_metadata on a result that has matches (a run that
                # stopped before writing it): count the matches per feather, so
                # the Summary still has its statistics and chart.
                if not feather_metadata and total_matches:
                    try:
                        feather_metadata = _counted_feather_metadata(conn.cursor(), result_id,
                                                                     exec_id, database_path)
                        print(f"[DynamicResultsTabWidget] '{wing_name}' has no feather_metadata - "
                              f"counted matches for {len(feather_metadata)} feathers")
                    except Exception as e:
                        print(f"[DynamicResultsTabWidget] Warning: could not count matches per feather: {e}")

                # Create wing summary dict
                wing_summary = {
                    'wing_name': wing_name or f"Wing {wing_index}",
                    # which Wing it is: two Wings may share a name (D152-CEBAR3)
                    'wing_id': wing_id,
                    'wing_index': wing_index,
                    'engine_type': engine_type or 'unknown',
                    'execution_id': exec_id,
                    # The wing's own results row. A per-wing tab must read by
                    # this, not by execution: several wings share one execution
                    # and filtering by execution gives every tab everything.
                    'result_id': result_id,
                    'database_path': database_path,
                    'total_matches': total_matches or 0,
                    'execution_time': execution_duration or 0.0,
                    # The wing's own duration, under the name the live path
                    # also uses, so the breakdown reads one field either way.
                    'execution_duration_seconds': execution_duration or 0.0,
                    # What the run recorded about this wing. Without these the
                    # breakdown cannot tell a wing that failed from a wing that
                    # ran and found nothing.
                    'errors': _json_list(errors_json),
                    'warnings': _json_list(warnings_json),
                    'feather_metadata': feather_metadata,
                    'incomplete': incomplete,
                    'cancelled': cancelled,
                    'failed': failed,
                    'failure': failure,
                    'run_position': run_position,
                    'run_occurrence': run_occurrence,
                    'row_status': row_status,
                    # No 'timestamp' key: this dict used to carry
                    # `'timestamp': execution_duration`, a duration in seconds
                    # under a name that means a point in time. Nothing read it,
                    # and anything that started to would have been wrong.
                }
                
                wing_index += 1 # Increment for next wing
                
                wing_summaries.append(wing_summary)
                print(f"[DynamicResultsTabWidget] Detected wing: {wing_name} (index={wing_index}, matches={total_matches})")
            
            conn.close()
            
            # Sort by wing_index to ensure correct order
            wing_summaries.sort(key=lambda x: x.get('wing_index', 0))
            
            return wing_summaries
            
        except Exception as e:
            print(f"[DynamicResultsTabWidget] ERROR: Failed to detect wings from execution: {e}")
            import traceback
            traceback.print_exc()
            return []
    
    # Columns of the Wing Breakdown, in order. One definition: the table is
    # built in two places (the Summary after a run, and the Summary built when
    # loading the most recent results) and they had already drifted apart -
    # one of them never got the Status column.
    WING_BREAKDOWN_COLUMNS = ("Wing Name", "Engine Type", "Matches", "Time",
                              "Status")

    def _build_wing_breakdown_table(self, wing_summaries: list):
        """The Wing Breakdown table, built once and used by both Summary paths.

        Header height is derived from the header's own font rather than fixed.
        Qt sizes a header from its section size hint, and a table that set its
        OWN stylesheet dropped the section padding from 8px to 4px - a header
        strip too short for its own text, worse when a fifth column was added.
        The table now takes the window's site look; a hardcoded pixel height
        would fix today's font and break the next one, so the floor is computed.
        """
        from PyQt5.QtWidgets import QTableWidget, QTableWidgetItem, QHeaderView

        def format_time(seconds):
            """Format time as seconds, minutes, or hours."""
            seconds = seconds or 0  # tolerate None / missing durations
            if seconds < 60:
                return f"{seconds:.1f}s"
            elif seconds < 3600:
                return f"{seconds / 60:.1f}m"
            else:
                return f"{seconds / 3600:.2f}h"

        table = QTableWidget()
        table.setColumnCount(len(self.WING_BREAKDOWN_COLUMNS))
        table.setHorizontalHeaderLabels(list(self.WING_BREAKDOWN_COLUMNS))
        # The wing NAME is what identifies the row, so it takes the slack and
        # the four short columns take only what they need. Stretching all five
        # equally elided every wing name to "Account Logon & Privilege Use ..."
        # while four columns sat half empty.
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, len(self.WING_BREAKDOWN_COLUMNS)):
            table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeToContents)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)

        # Reserve room for the text plus the 8px of padding above and below it
        # that the theme sheet's header sections draw. Derived, so a larger system font still
        # fits; floored so the band never looks cramped at the default one.
        header = table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        text_height = QFontMetrics(header.font()).height()
        header.setMinimumHeight(max(32, text_height + 16))

        table.setRowCount(len(wing_summaries))
        table.setIconSize(pair_icon_size(16))  # the Wing + engine pair in column 0

        # Every wing, no filtering (Requirements 4.1, 4.2, 4.4)
        for row, wing_summary in enumerate(wing_summaries):
            wing_name = wing_summary.get('wing_name', 'Unknown')
            engine_type = wing_summary.get('engine_type', 'unknown').replace('_', ' ').title()
            matches = wing_summary.get('total_matches', 0)
            exec_time = self._wing_seconds(wing_summary)
            time_formatted = format_time(exec_time)
            if not exec_time and wing_summary.get('incomplete'):
                time_formatted = "unknown"      # never written, not 0 s
            status, reason = self._wing_status(wing_summary)

            print(f"[DynamicResultsTabWidget] Row {row}: {wing_name} | {engine_type} | "
                  f"{matches:,} matches | {time_formatted} | {status}")

            # A Wing is the Wing art beside the icon of the engine that ran it.
            table.setItem(row, 0, icon_table_item(engine_wing_icon(wing_summary.get('engine_type')), wing_name))
            table.setItem(row, 1, icon_table_item(engine_icon(wing_summary.get('engine_type')), engine_type))

            matches_item = QTableWidgetItem(f"{matches:,}")
            matches_item.setForeground(QColor(STATUS_COLORS["ok"]))
            table.setItem(row, 2, matches_item)

            time_item = QTableWidgetItem(time_formatted)
            time_item.setForeground(QColor(STATUS_COLORS["info"]))
            table.setItem(row, 3, time_item)

            status_item = QTableWidgetItem(status)
            if reason:
                status_item.setToolTip(reason)
            if status == "Failed":
                status_item.setForeground(QColor(STATUS_COLORS["bad"]))
            elif status in ("Skipped", "Not finished", "Stopped"):
                status_item.setForeground(QColor(STATUS_COLORS["warn"]))
            else:
                status_item.setForeground(QColor(STATUS_COLORS["ok"]))
            table.setItem(row, 4, status_item)

        # Row height for the body; the header is sized above and separately,
        # because setDefaultSectionSize on the vertical header does not touch it.
        table.verticalHeader().setDefaultSectionSize(24)
        table.verticalHeader().setVisible(False)

        return table

    @staticmethod
    def _wing_seconds(wing_summary: dict) -> float:
        """How long THIS wing took.

        Two shapes reach the breakdown and they do not agree. The
        load-from-database path already carries the wing's own
        `execution_duration_seconds`. The live path carries the whole
        executor's wall clock under `execution_time`, which also covers feather
        creation and report generation for that wing — so the same run read back
        from the database showed different times than it had shown live. Prefer
        the wing's own duration wherever it exists.
        """
        results = wing_summary.get('results') or []
        for entry in results:
            if isinstance(entry, dict) and entry.get('execution_duration_seconds'):
                return float(entry['execution_duration_seconds'] or 0)
        for key in ('execution_duration_seconds', 'execution_time'):
            value = wing_summary.get(key)
            if value:
                return float(value)
        return 0.0

    @staticmethod
    def _wing_status(wing_summary: dict):
        """(status, reason) for one wing: Completed / Failed / Skipped.

        A wing that could not run and a wing that ran and found nothing both
        showed as a row of zeros, which is how nine wings that never executed
        read as nine wings with no findings. The status column is the
        difference, and the reason is the wing's own first error or warning.
        """
        errors = [e for e in (wing_summary.get('errors') or []) if e]
        warnings = [w for w in (wing_summary.get('warnings') or []) if w]
        matches = wing_summary.get('total_matches', 0) or 0

        if errors:
            return "Failed", str(errors[0])
        if wing_summary.get('failed_later'):
            return "Failed", ("Its latest run failed: " + str(wing_summary.get('failure') or 'see the log')
                              + ". Its earlier partial run, which saved more, is the one shown; "
                              "Resume runs it again.")
        if wing_summary.get('failed'):
            return "Failed", ("Failed inside the engine: " + str(wing_summary.get('failure') or 'see the log')
                              + ". The matches it saved before it failed are listed; Resume runs it again.")

        # Stopped, killed, or still running: the run never wrote its totals.
        if wing_summary.get('incomplete'):
            return "Not finished", ("The run did not finish - it stopped during semantic "
                                    "mapping, or is still running")
        if wing_summary.get('cancelled'):
            return "Stopped", "Stopped on request before the run finished"

        if matches == 0:
            skip_reason = next(
                (w for w in warnings
                 if 'skipped' in str(w).lower() or 'not enough feathers' in str(w).lower()),
                None)
            if skip_reason:
                return "Skipped", str(skip_reason)
            if wing_summary.get('wings_executed') == 0:
                return "Skipped", (str(warnings[0]) if warnings else
                                   "The wing was selected but never executed")

        return "Completed", (str(warnings[0]) if warnings else "")

    def update_summary_tab(self, aggregate_stats: dict) -> None:
        """
        Update Summary tab with aggregate statistics across ALL wings.
        
        Requirements: 5.1, 5.2, 5.3
        
        Args:
            aggregate_stats: Dictionary containing:
                - total_wings_executed: int
                - total_matches_all_wings: int
                - feather_statistics: dict (combined across all wings)
                - execution_times: list
                - wing_summaries: list (individual wing summaries)
        """
        try:
            print(f"[DynamicResultsTabWidget] Updating Summary tab with aggregate statistics")

            # Mirror diagnostics into the Issues tab. Idempotent — safe to
            # call alongside summary tab refresh whenever stats change.
            self._refresh_issues_tab(aggregate_stats)

            # Get Summary tab (index 0)
            summary_tab = self.enhanced_tab_widget.tab_widget.widget(0)
            if not summary_tab:
                print("[DynamicResultsTabWidget] ERROR: Summary tab not found!")
                return
            
            # Clear existing content in summary tab
            summary_layout = summary_tab.layout()
            if not summary_layout:
                summary_layout = QVBoxLayout(summary_tab)
                summary_tab.setLayout(summary_layout)
            
            # Clear all widgets from summary tab
            while summary_layout.count():
                item = summary_layout.takeAt(0)
                if item.widget():
                    item.widget().hide()  # deletion is deferred; don't paint meanwhile
                    item.widget().deleteLater()
            
            # The page takes the window's site look (re-themed at the end). The
            # sheet that sat here carried a bare QFrame rule that every table
            # inside inherited (a QTableWidget is a QFrame).
            summary_tab.setStyleSheet("")
            
            # Add Execution ID header (Requirements 3.1, 3.3)
            # Extract execution_id from wing_summaries
            wing_summaries = aggregate_stats.get('wing_summaries', [])
            execution_id = None
            if wing_summaries and len(wing_summaries) > 0:
                execution_id = wing_summaries[0].get('execution_id', None)
            
            # Create scroll area for summary content
            scroll_area = QScrollArea()
            scroll_area.setWidgetResizable(True)
            scroll_area.setFrameShape(QFrame.NoFrame)
            
            # Create container widget for scroll area
            scroll_content = QWidget()
            scroll_layout = QVBoxLayout(scroll_content)
            scroll_layout.setContentsMargins(10, 10, 10, 10)
            scroll_layout.setSpacing(12)
            
            # Create aggregate statistics section - compact horizontal layout
            stats_frame = QFrame()
            set_card(stats_frame)
            stats_layout = QHBoxLayout(stats_frame)
            stats_layout.setContentsMargins(6, 4, 6, 4)
            stats_layout.setSpacing(4)
            
            # Title
            title_label = QLabel("Stats:")
            set_role(title_label, "section")
            stats_layout.addWidget(title_label)
            
            # All stats in one horizontal line including execution ID
            total_wings = aggregate_stats.get('total_wings_executed', 0)
            total_matches = aggregate_stats.get('total_matches_all_wings', 0)
            execution_times = aggregate_stats.get('execution_times', [])
            total_time = sum((t or 0) for t in execution_times) if execution_times else 0
            avg_matches = total_matches / total_wings if total_wings > 0 else 0
            
            # Format time for display
            time_display = format_time_duration(total_time)
            _time_text, _identities_html = _stats_line_extra(wing_summaries, total_time)
            if _time_text:
                time_display = _time_text
            
            # Format execution ID
            exec_id_str = str(execution_id) if isinstance(execution_id, int) else execution_id if execution_id else "N/A"
            exec_id_display = exec_id_str[:8] if len(exec_id_str) > 8 else exec_id_str
            
            stats_text = QLabel(f"Exec ID: <span style='color:#22D3EE;font-weight:bold;'>{exec_id_display}</span> | "
                               f"Wings: <span style='color:#4ADE80;font-weight:bold;'>{total_wings}</span> | "
                               f"Matches: <span style='color:#4ADE80;font-weight:bold;'>{total_matches:,}</span> | "
                               f"Time: <span style='color:#22D3EE;font-weight:bold;'>{time_display}</span> | "
                               f"Avg: <span style='color:#FBBF24;font-weight:bold;'>{avg_matches:.0f}</span>"
                               f"{_identities_html}")
            set_status(stats_text, "neutral")
            stats_text.setTextFormat(Qt.RichText)
            if execution_id:
                stats_text.setToolTip(f"Full Execution ID: {exec_id_str}")
            stats_layout.addWidget(stats_text)
            stats_layout.addStretch()
            
            scroll_layout.addWidget(stats_frame)
            print(f"[DynamicResultsTabWidget] [OK] Stats with Execution ID added to Summary tab: {exec_id_str}")
            chip = _unfinished_chip(wing_summaries)
            if chip is not None:
                stats_layout.insertWidget(stats_layout.count() - 1, chip)   # before the stretch
            
            # Combine feather statistics from all wings
            feather_statistics = aggregate_stats.get('feather_statistics', {})
            
            print(f"[DynamicResultsTabWidget] feather_statistics from aggregate_stats: {len(feather_statistics)} feathers")
            
            # If feather_statistics is empty, try to aggregate from wing_summaries
            if not feather_statistics:
                print("[DynamicResultsTabWidget] feather_statistics empty, aggregating from wing_summaries...")
                wing_summaries = aggregate_stats.get('wing_summaries', [])
                print(f"[DynamicResultsTabWidget] Found {len(wing_summaries)} wing summaries")
                feather_statistics = {}
                
                for wing_summary in wing_summaries:
                    # CRITICAL FIX: feather_metadata is inside results array, not at wing_summary level
                    # wing_summary structure: {'results': [result_dict], 'wing_name': ..., 'execution_id': ...}
                    # result_dict structure: {'feather_metadata': {...}, 'matches': [...], ...}
                    
                    wing_feather_metadata = {}
                    
                    # Check if feather_metadata is at top level (legacy format)
                    if 'feather_metadata' in wing_summary:
                        wing_feather_metadata = wing_summary.get('feather_metadata', {})
                        print(f"[DynamicResultsTabWidget] Wing '{wing_summary.get('wing_name')}' has feather_metadata at top level: {len(wing_feather_metadata)} feathers")
                    # Check if results array exists (current format)
                    elif 'results' in wing_summary:
                        results_list = wing_summary.get('results', [])
                        print(f"[DynamicResultsTabWidget] Wing '{wing_summary.get('wing_name')}' has {len(results_list)} results")
                        
                        # Extract feather_metadata from first result (single wing execution)
                        if results_list and len(results_list) > 0:
                            first_result = results_list[0]
                            wing_feather_metadata = first_result.get('feather_metadata', {})
                            print(f"[DynamicResultsTabWidget] Extracted feather_metadata from results[0]: {len(wing_feather_metadata)} feathers")
                        else:
                            print(f"[DynamicResultsTabWidget] [WARN] No results in wing_summary for '{wing_summary.get('wing_name')}'")
                    else:
                        print(f"[DynamicResultsTabWidget] [WARN] Wing '{wing_summary.get('wing_name')}' has no feather_metadata or results")
                    
                    # Aggregate feather statistics
                    for feather_id, metadata in wing_feather_metadata.items():
                        if feather_id.startswith('_'): # Skip metadata entries
                            continue
                        
                        if feather_id not in feather_statistics:
                            feather_statistics[feather_id] = {
                                'identities_found': 0,
                                'identities_extracted': 0, # FIXED: Add identities_extracted
                                'records_processed': 0,
                                'matches_created': 0
                            }
                        
                        # Aggregate counts
                        if isinstance(metadata, dict):
                            feather_statistics[feather_id]['identities_found'] += metadata.get('identities_found', metadata.get('identities_final', 0))
                            feather_statistics[feather_id]['identities_extracted'] += metadata.get('identities_extracted', metadata.get('identities_found', 0)) # FIXED: Add with fallback
                            feather_statistics[feather_id]['records_processed'] += metadata.get('records_processed', 0)
                            feather_statistics[feather_id]['matches_created'] += metadata.get('matches_created', 0)
                            print(f"[DynamicResultsTabWidget] - {feather_id}: identities={metadata.get('identities_found', 0)}, extracted={metadata.get('identities_extracted', 0)}, records={metadata.get('records_processed', 0)}, matches={metadata.get('matches_created', 0)}")
                
                print(f"[DynamicResultsTabWidget] After aggregation: {len(feather_statistics)} feathers with data")
            
            # Create charts section with three charts
            if feather_statistics:
                print(f"[DynamicResultsTabWidget] [OK] Creating charts for {len(feather_statistics)} feathers...")
                try:
                    charts_frame = QFrame()
                    set_card(charts_frame)
                    charts_layout = QVBoxLayout(charts_frame)
                    charts_layout.setContentsMargins(8, 8, 8, 8)
                    charts_layout.setSpacing(10)
                    
                    charts_title = QLabel("Feather Statistics Charts")
                    set_role(charts_title, "section")
                    charts_layout.addWidget(charts_title)
                    
                    # Create horizontal layout for Chart 1 and Chart 2 side by side
                    charts_row = QHBoxLayout()
                    charts_row.setSpacing(10)
                    
                    # Chart 1: Matches by Feather (Bar Chart)
                    # The second of two copies of this chart. Both go
                    # through the same helper so they cannot drift
                    # apart again - this one carried the bug for a
                    # release after the other was fixed.
                    matches_data = _matches_by_feather(feather_statistics)
                    # One colour per feather in both charts (see load_last_results)
                    feather_order = _feather_order(feather_statistics)

                    if matches_data:
                        sorted_data = matches_data    # already sorted and capped
                        chart1 = PyQt5BarChart()
                        chart1.set_data(sorted_data, "Matches by Feather", "Matches", order=feather_order)
                        chart1.setMinimumHeight(180)
                        charts_row.addWidget(chart1, stretch=1)
                        print(f"[DynamicResultsTabWidget] [OK] Chart 1 added: Matches Found ({len(sorted_data)} feathers)")
                    
                    # Chart 2: Records Processed per Feather (Pie Chart with Breakdown)
                    records_data = {}
                    for feather_id, stats in feather_statistics.items():
                        if not feather_id.startswith('_'):
                            count = stats.get('records_processed', 0)
                            if count > 0:
                                records_data[feather_id] = count
                    
                    if records_data:
                        sorted_data = dict(sorted(records_data.items(), key=lambda x: x[1], reverse=True)[:10])
                        # Always use PyQt5PieChart with legend displayed as text labels
                        chart2 = PyQt5PieChart(show_legend=True)
                        chart2.set_data(sorted_data, "Records by Feather", order=feather_order)
                        chart2.setMinimumHeight(200)
                        chart2.setMinimumWidth(700) # Ensure enough width for pie + two-column legend
                        charts_row.addWidget(chart2, stretch=1)
                        print(f"[DynamicResultsTabWidget] [OK] Chart 2 added: Records Pie ({len(sorted_data)} feathers)")

                    
                    charts_layout.addLayout(charts_row)
                    
                    # Identities found per feather (Identity engine runs): here in Summary
                    # only, no longer repeated at the top of every wing's Results tab.
                    if any(isinstance(v, dict) and (v.get('identities_found') or v.get('identities_final'))
                           for k, v in feather_statistics.items() if not str(k).startswith('_')):
                        ident_chart = self._render_identity_charts(feather_statistics)
                        if ident_chart is not None:
                            ident_chart.setMinimumHeight(200)
                            charts_layout.addWidget(ident_chart)

                    # Chart 3: Feather Extraction Summary - Compact Grid Layout (4 per row)
                    extraction_frame = QFrame()
                    set_card(extraction_frame)
                    extraction_layout = QVBoxLayout(extraction_frame)
                    extraction_layout.setContentsMargins(4, 4, 4, 4)
                    extraction_layout.setSpacing(2)
                    
                    extraction_title = QLabel("Evidence Extracted By Feathers")
                    set_role(extraction_title, "section")
                    extraction_layout.addWidget(extraction_title)
                    
                    # Build extraction data with percentages
                    # Show evidence extraction rate: identities_extracted / records_processed
                    # Also show correlation rate: identities_found / extracted (secondary)
                    extraction_data = []
                    for feather_id, stats in feather_statistics.items():
                        if feather_id.startswith('_'):
                            continue
                        
                        # Get extracted evidence count (identities_extracted)
                        extracted = stats.get('identities_extracted', 0)
                        has_extraction_data = extracted > 0 # Track if we have real extraction data
                        
                        # Fallback for display purposes only
                        if extracted == 0:
                            extracted = stats.get('identities_found', 0)
                        if extracted == 0:
                            extracted = stats.get('matches_created', 0)
                        
                        # Get correlated feathers count (identities_found or matches_created)
                        correlated = stats.get('identities_found', 0)
                        if correlated == 0:
                            correlated = stats.get('matches_created', 0)
                        
                        records = stats.get('records_processed', 0)
                        # Calculate extraction rate (PRIMARY - what percentage of records had evidence extracted)
                        extraction_percentage = (extracted / records * 100) if records > 0 else 0
                        
                        # Calculate correlation rate (SECONDARY - only if we have real extraction data)
                        # This prevents showing 100% when extracted and correlated are the same fallback value
                        if has_extraction_data and extracted > 0:
                            correlation_percentage = (correlated / extracted * 100)
                        else:
                            correlation_percentage = 0 # N/A when using fallback data
                        
                        extraction_data.append((feather_id, extracted, records, correlated, extraction_percentage, correlation_percentage))
                    
                    # Sort by extraction percentage descending (primary metric)
                    extraction_data.sort(key=lambda x: x[4], reverse=True)
                    
                    # Create compact grid layout - 4 items per row
                    grid_widget = QWidget()
                    grid_layout = QGridLayout(grid_widget)
                    grid_layout.setContentsMargins(0, 0, 0, 0)
                    grid_layout.setSpacing(3)
                    
                    items_per_row = 4
                    for idx, (feather_id, extracted, records, correlated, extraction_percentage, correlation_percentage) in enumerate(extraction_data):
                        row = idx // items_per_row
                        col = idx % items_per_row
                        
                        # Create compact card for each feather
                        card = QFrame()
                        # Colour by the extraction rate. A low rate is not urgent (some
                        # artifacts name few identities), so it never takes the red
                        # that means urgent; a feather with no records stays neutral.
                        if records == 0:
                            rate_status = "neutral"
                        elif extraction_percentage >= 50:
                            rate_status = "ok"      # green
                        elif extraction_percentage >= 20:
                            rate_status = "warn"    # amber
                        else:
                            rate_status = "info"

                        set_card(card)
                        set_status(card, rate_status)
                        card_layout = QVBoxLayout(card)
                        card_layout.setContentsMargins(4, 2, 4, 2)
                        card_layout.setSpacing(1)
                        
                        # Feather name (truncated if too long) - smaller font
                        display_name = feather_id if len(feather_id) <= 18 else feather_id[:15] + "..."
                        name_label = QLabel(display_name)
                        name_label.setFont(_theme_font("ui", 13, QFont.Bold))
                        name_label.setToolTip(feather_id)
                        card_layout.addWidget(name_label)
                        
                        # Stats line: Extracted / Records - smaller font
                        stats_label = QLabel(f"{extracted:,} / {records:,}")
                        set_role(stats_label, "mono")
                        stats_label.setToolTip(f"Evidence Extracted: {extracted:,} | Total Records: {records:,}")
                        card_layout.addWidget(stats_label)
                        
                        # PRIMARY Percentage (Extraction Rate) - larger, bold, colored
                        pct_label = QLabel(f"{extraction_percentage:.1f}%")
                        set_status(pct_label, rate_status)
                        pct_label.setFont(_theme_font("ui", 13, QFont.Bold))
                        pct_label.setToolTip(f"Extraction Rate: {extraction_percentage:.1f}% of records had evidence extracted")
                        card_layout.addWidget(pct_label)
                        
                        # SECONDARY Percentage (Correlation Rate) - smaller, gray
                        corr_label = QLabel()
                        corr_label.setTextFormat(Qt.RichText)
                        corr_label.setText(
                            f'<img src="{CrowEyeIcons.icon_path("subarrow")}" width="9" height="9"> '
                            f'{correlation_percentage:.1f}% correlated'
                        )
                        set_role(corr_label, "muted")
                        corr_label.setToolTip(f"Correlation Rate: {correlation_percentage:.1f}% of extracted evidence resulted in correlations ({correlated:,} / {extracted:,})")
                        card_layout.addWidget(corr_label)
                        
                        grid_layout.addWidget(card, row, col)
                    
                    extraction_layout.addWidget(grid_widget)
                    # Only with real extraction counts. Statistics counted from
                    # an unfinished run's matches and feathers have records but
                    # not how many of them yielded an identity, so a rate drawn
                    # from them would be invented.
                    counted = any(isinstance(m, dict) and m.get('_counted')
                                  for ws in (wing_summaries or [])
                                  for m in (ws.get('feather_metadata') or {}).values())
                    if any(item[2] for item in extraction_data) and not counted:
                        charts_layout.addWidget(extraction_frame)
                    else:
                        extraction_frame.deleteLater()
                    print(f"[DynamicResultsTabWidget] [OK] Chart 3 added: Extraction grid with {len(extraction_data)} feathers")
                    
                    scroll_layout.addWidget(charts_frame)
                    print(f"[DynamicResultsTabWidget] [OK] Charts frame added to scroll layout")
                    
                except Exception as e:
                    print(f"[DynamicResultsTabWidget] [FAIL] ERROR creating charts: {e}")
                    import traceback
                    traceback.print_exc()
            else:
                print("[DynamicResultsTabWidget] [WARN] WARNING: No feather_statistics available - charts not created")
                print(f"[DynamicResultsTabWidget] aggregate_stats keys: {list(aggregate_stats.keys())}")
                print(f"[DynamicResultsTabWidget] feather_statistics content: {aggregate_stats.get('feather_statistics', {})}")
                
                # Add a message to the summary tab
                no_charts_label = QLabel()
                apply_status_to_label(no_charts_label, "WARN", "No feather statistics available for charts")
                _banner(no_charts_label, "warn")
                no_charts_label.setAlignment(Qt.AlignCenter)
                scroll_layout.addWidget(no_charts_label)
            
            # Add wing breakdown section (Requirements 4.1, 4.2, 4.3, 4.4)
            wing_summaries = aggregate_stats.get('wing_summaries', [])
            if wing_summaries:
                print(f"[DynamicResultsTabWidget] Creating wing breakdown table with {len(wing_summaries)} wings")
                
                breakdown_frame = QFrame()
                # Scoped by object name, and it has to be. A widget stylesheet
                # applies to the widget AND its children, and QTableWidget is
                # itself a QFrame - so a bare `QFrame { padding: 8px }` here was
                # inherited by the breakdown table, pushing its header 8px into
                # its own frame and slicing the top off every header label.
                breakdown_frame.setObjectName("wingBreakdownFrame")
                # (The card rule matches the frame by its property, not every
                # QFrame below it.)
                set_card(breakdown_frame)
                breakdown_layout = QVBoxLayout(breakdown_frame)
                breakdown_layout.setContentsMargins(8, 8, 8, 8)
                breakdown_layout.setSpacing(6)
                
                breakdown_title = QLabel(f"Wing Breakdown ({len(wing_summaries)} wings)")
                set_role(breakdown_title, "section")
                breakdown_layout.addWidget(breakdown_title)
                
                # One builder, shared with the Summary built by
                # load_last_results, so the two cannot show different columns
                # for the same thing again.
                wing_table = self._build_wing_breakdown_table(wing_summaries)

                breakdown_layout.addWidget(wing_table)
                scroll_layout.addWidget(breakdown_frame)
                
                print(f"[DynamicResultsTabWidget] [OK] Wing breakdown table created with {len(wing_summaries)} wings")
            else:
                print(f"[DynamicResultsTabWidget] [WARN] No wing summaries available for breakdown table")
            
            scroll_layout.addStretch()
            
            # Set scroll content
            scroll_area.setWidget(scroll_content)
            summary_layout.addWidget(scroll_area)
            _retheme(self, summary_tab)
            
            print(f"[DynamicResultsTabWidget] [OK] Summary tab updated with aggregate statistics")
            print(f" - Execution ID: {execution_id if execution_id else 'N/A'}")
            print(f" - Total wings: {total_wings}")
            print(f" - Total matches: {total_matches:,}")
            print(f" - Total time: {total_time:.2f}s")
            print(f" - Charts displayed: 3")
            print(f" - Wing breakdown rows: {len(wing_summaries)}")
            
        except Exception as e:
            print(f"[Error] Failed to update summary tab: {e}")
            import traceback
            traceback.print_exc()


class ResultsViewer(QWidget):
    """
    Main Results Viewer Widget
    
    Provides a comprehensive interface for viewing, filtering, and analyzing correlation results.
    Integrates enhanced tab management, semantic mapping, and weighted scoring support.
    """
    
    # Signals
    results_loaded = pyqtSignal(str) # output_dir
    match_selected = pyqtSignal(dict) # match_data
    export_completed = pyqtSignal(str) # export_path
    
    def __init__(self, parent=None):
        """Initialize the Results Viewer"""
        super().__init__(parent)
        
        # Initialize centralized score configuration manager via the
        # integrated façade so all external entry points share one route.
        # Requirements: 7.2, 8.4
        from ..config.integrated_configuration_manager import IntegratedConfigurationManager
        self.score_config_manager = IntegratedConfigurationManager().score_config_manager
        
        self.current_output_dir = None
        self.engine_type = "time_based"
        
        self._init_ui()
        self._connect_signals()
    
    def _init_ui(self):
        """Initialize the user interface"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(5)
        
        # Header section
        header_frame = self._create_header_section()
        layout.addWidget(header_frame)
        
        # Main content - use DynamicResultsTabWidget
        self.results_widget = DynamicResultsTabWidget()
        # Also create enhanced_tab_widget alias for compatibility
        self.enhanced_tab_widget = self.results_widget.enhanced_tab_widget
        layout.addWidget(self.results_widget)
        
        # Status bar
        self.status_label = QLabel("Ready to load results")
        set_role(self.status_label, "muted")
        layout.addWidget(self.status_label)
    
    def _create_header_section(self) -> QFrame:
        """Create the header section with controls"""
        frame = QFrame()
        frame.setMaximumHeight(50)
        set_card(frame)
        
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(10, 5, 10, 5)
        
        # Title
        title_label = QLabel("Correlation Results Viewer")
        set_role(title_label, "subtitle")
        layout.addWidget(title_label)
        
        layout.addStretch()
        
        # Engine type indicator
        self.engine_label = QLabel("Engine: Time-Based")
        set_role(self.engine_label, "muted")
        layout.addWidget(self.engine_label)
        
        # Load results button
        load_btn = QPushButton("Load Results")
        load_btn.setMaximumWidth(100)
        set_variant(load_btn, "ghost")
        load_btn.setMaximumWidth(16777215)  # the cap fit the old 8pt label, not the site button font
        load_btn.clicked.connect(self._load_results_dialog)
        layout.addWidget(load_btn)
        
        # Refresh button
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setMaximumWidth(70)
        set_variant(refresh_btn, "ghost")
        refresh_btn.setMaximumWidth(16777215)  # the cap fit the old 8pt label, not the site button font
        refresh_btn.clicked.connect(self._refresh_results)
        layout.addWidget(refresh_btn)
        
        return frame
    
    def _connect_signals(self):
        """Connect internal signals"""
        if hasattr(self.results_widget, 'match_selected'):
            self.results_widget.match_selected.connect(self._on_match_selected)
        # This pair used to sit inside _get_score_interpretation, AFTER its
        # return statement, so it never executed and Export from this viewer
        # did nothing at all. Unreachable code does not announce itself.
        if hasattr(self.results_widget, 'export_requested'):
            self.results_widget.export_requested.connect(self._on_export_requested)
    
    def _get_score_interpretation(self, score: float) -> str:
        """
        Get score interpretation using centralized configuration.
        
        Args:
            score: Score value to interpret (0.0 to 1.0)
        
        Returns:
            String interpretation ('Critical', 'High', 'Medium', 'Low', or 'Minimal')
        
        Requirements: 7.2, 8.4
        """
        config = self.score_config_manager.get_configuration()
        return config.interpret_score(score)

    def _load_results_dialog(self):
        """Show dialog to select results directory"""
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Results Directory",
            self.current_output_dir or ".",
            QFileDialog.ShowDirsOnly
        )
        
        if directory:
            self.load_results(directory)
    
    def _refresh_results(self):
        """Refresh current results"""
        if self.current_output_dir:
            self.load_results(self.current_output_dir)
        else:
            QMessageBox.information(
                self,
                "No Results",
                "No results directory loaded. Please load results first."
            )
    
    def _on_match_selected(self, tab_id: str, match_data: dict):
        """Handle match selection from results widget"""
        self.match_selected.emit(match_data)
    
    def _on_export_requested(self, tab_id: str, export_options: dict):
        """Handle export request from results widget"""
        # The DynamicResultsTabWidget handles the export internally
        pass
    
    def load_results(self, output_dir: str, wing_id: Optional[str] = None, pipeline_id: Optional[str] = None):
        """
        Load correlation results from output directory
        
        Args:
            output_dir: Directory containing result files
            wing_id: Optional Wing ID for semantic mappings
            pipeline_id: Optional Pipeline ID for semantic mappings
        """
        try:
            # Handle None input
            if output_dir is None:
                self.status_label.setText("No directory specified")
                return
            
            self.current_output_dir = output_dir
            self.status_label.setText(f"Loading results from {output_dir}...")
            
            # Delegate to results widget
            self.results_widget.load_results(output_dir, wing_id, pipeline_id)
            
            # Update status
            result_count = len(self.results_widget.results_data)
            if result_count > 0:
                self.status_label.setText(f"Loaded {result_count} result sets from {output_dir}")
            else:
                self.status_label.setText(f"No results found in {output_dir}")
            
            # Emit signal
            self.results_loaded.emit(output_dir)
            
        except Exception as e:
            error_msg = f"Failed to load results: {str(e)}"
            self.status_label.setText(error_msg)
            print(f"[ERROR] {error_msg}")
            import traceback
            traceback.print_exc()
    
    def set_engine_type(self, engine_type: str):
        """Set the correlation engine type"""
        self.engine_type = engine_type
        self.results_widget.set_engine_type(engine_type)
        
        # Update engine label. An engine type nobody registered is named as
        # such; it used to be described as the Time-Window engine.
        from ..engine import engine_registry
        self.engine_label.setText(f"Engine: {engine_registry.display_name_or_raw(engine_type)}")
        if engine_registry.results_view_or_none(engine_type) is None:
            print(f"[ResultsViewer] ERROR: unregistered engine type '{engine_type}'")
    
    def clear_and_reconfigure(self, engine_type: str = None):
        """
        Clear all results and reconfigure display for a new engine type.
        
        This method should be called when switching between correlation engines
        to ensure the display is properly configured for the new engine type.
        
        Args:
            engine_type: Optional new engine type. If not provided, uses current engine type.
        """
        # Clear existing results
        self.clear_results()
        
        # Reconfigure for new engine type if provided
        if engine_type:
            self.set_engine_type(engine_type)
        
        # Clear all tabs in the results widget
        if hasattr(self.results_widget, 'enhanced_tab_widget'):
            self.results_widget.enhanced_tab_widget.clear_all_tabs()
        
        # Update status
        engine_display = {
            "time_based": "Time-Based",
            "time_window_scanning": "Time-Based",
            "identity_based": "Identity-Based"
        }.get(self.engine_type, self.engine_type)
        
        self.status_label.setText(f"Ready for {engine_display} correlation results")
    
    def update_semantic_mappings(self, semantic_mappings: Dict[str, Any]):
        """Update semantic mappings for all result tabs"""
        self.results_widget.update_global_semantic_mappings(semantic_mappings)
    
    def update_scoring_configuration(self, scoring_config: Dict[str, Any]):
        """Update scoring configuration for all result tabs"""
        self.results_widget.update_global_scoring_configuration(scoring_config)
    
    def get_current_results(self) -> Dict[str, Any]:
        """Get currently loaded results data"""
        return self.results_widget.results_data
    
    def clear_results(self):
        """Clear all loaded results"""
        self.results_widget.results_data.clear()
        self.current_output_dir = None
        self.status_label.setText("Ready to load results")
    
    def export_all_results(self, export_path: str, export_format: str = "json"):
        """
        Export all results to file
        
        Args:
            export_path: Path to export file
            export_format: Export format (json, csv, xlsx)
        """
        try:
            # Use the results exporter
            from .results_exporter import export_results_with_progress
            
            # Get all tab states for export
            all_tab_states = {}
            if hasattr(self.results_widget, 'enhanced_tab_widget'):
                all_tab_states = self.results_widget.enhanced_tab_widget.get_all_tab_states()
            
            # Convert to export format
            export_data = {}
            for state_id, tab_state in all_tab_states.items():
                export_data[state_id] = {
                    'tab_id': tab_state.tab_id,
                    'wing_name': tab_state.wing_name,
                    'matches': [match.to_dict() for match in tab_state.result.matches],
                    'semantic_mappings': tab_state.semantic_mappings,
                    'scoring_configuration': tab_state.scoring_configuration
                }
            
            # Export configuration
            export_config = {
                'export_path': export_path,
                'format': export_format,
                'data': export_data,
                'include_semantic': True,
                'include_scoring': True
            }
            
            # Perform export
            success, message = export_results_with_progress(export_config, self)
            
            if success:
                self.export_completed.emit(export_path)
                QMessageBox.information(self, "Export Complete", f"Results exported to:\n{export_path}")
            else:
                QMessageBox.warning(self, "Export Failed", f"Export failed:\n{message}")
        
        except Exception as e:
            QMessageBox.critical(self, "Export Error", f"Export error:\n{str(e)}")