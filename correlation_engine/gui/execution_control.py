"""
Execution Control Widget
Orchestrate correlation engine execution and monitor progress.
"""

import gc
import os
import re
import sys
import time
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

# Set up logger
logger = logging.getLogger(__name__)

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel, QPushButton,
    QProgressBar, QTextEdit, QFileDialog, QLineEdit, QFormLayout,
    QMessageBox, QListWidget, QListWidgetItem, QComboBox, QDateTimeEdit,
    QCheckBox, QDialog, QInputDialog
)
from PyQt5.QtCore import Qt, pyqtSignal, QThread, QObject, QMetaType, QDateTime, QTimer, QCoreApplication
from PyQt5.QtGui import QFont, QTextCursor

# Register QTextCursor as a metatype to avoid warnings
QMetaType.type("QTextCursor")

from ..config import PipelineConfig
from ..pipeline import PipelineExecutor
from ..engine import engine_registry
from ..config.wing_config import WING_CATEGORY_BEHAVIOUR, wing_category_label

# A styled indeterminate QProgressBar renders static (looks frozen); this
# animated drop-in sweeps instead. It eases value changes itself, so the old
# QPropertyAnimation on the bar's value is replaced by the shim below.
from ui.animated_progress_bar import AnimatedProgressBar


class _EasedValueAnim:
    """Stand-in for the QPropertyAnimation that used to smooth the bar's value.

    AnimatedProgressBar eases value changes on its own, and a QPropertyAnimation
    writing the C++ value directly would fight that easing. This forwards the
    target to the bar's (eased) setValue and leaves every former call site
    (setStartValue/setEndValue/start/stop/state) unchanged.
    """
    Running = 1

    def __init__(self, bar):
        self._bar = bar
        self._end = 0

    def setStartValue(self, v):
        pass

    def setEndValue(self, v):
        try:
            self._end = int(v)
        except (TypeError, ValueError):
            self._end = 0

    def setDuration(self, ms):
        pass

    def setEasingCurve(self, curve):
        pass

    def start(self):
        try:
            self._bar.setValue(self._end)
        except RuntimeError:
            pass

    def stop(self):
        pass

    def state(self):
        return 0  # never Running

# Import styles for calendar widget
import sys
sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from styles import CrowEyeStyles
from .crow_eye_icons import CrowEyeIcons, apply_status_to_label, engine_icon, pair_icon_size, wing_icon
from ui.app_theme import (set_variant, set_status, set_role, restyle, keep_style,
                           log_view_sheet, font as theme_font)


# Crow-Eye's application-wide busy state (ui/busy_guard.py). The engine also
# runs standalone, without Crow-Eye's ui package - then there is nothing to
# coordinate with and both helpers do nothing.
def _crow_eye_busy():
    """The reason Crow-Eye is busy ('Parsing live artifacts (01:12)'), or None."""
    try:
        from ui import busy_guard
        if busy_guard.is_busy():
            reason, elapsed = busy_guard.current()
            return "%s (%s elapsed)" % (reason or "Working", busy_guard.format_elapsed(elapsed))
    except Exception:
        pass
    return None


# How long the engine's worker may hold the GIL while the GUI thread waits for
# it, for as long as a run lasts (D152-CEBAR). The engine is pure Python on a
# QThread in this process, and inside Crow-Eye every GUI-thread event enters
# Python (two application-wide event filters, Python slots and widgets), so
# each one waited up to Python's default 5 ms for the worker to let go: a frame
# of the run's bar took several of those, and the bar stuttered (probe p95
# 41 ms, stalls up to 274 ms on the D152-CEBAR harness). The worker gives the
# GIL up only when another thread asks, so a shorter interval costs the run
# almost nothing.
_RUN_SWITCH_INTERVAL_S = 0.001


class _GuiKeepsTheGil:
    """sys.setswitchinterval(_RUN_SWITCH_INTERVAL_S) for the run, then back.

    The interval is process-wide, so the old value is restored when the run
    ends - unless something else changed it meanwhile, which then stands.
    Never raises the interval, only lowers it."""

    def __enter__(self):
        self._before = sys.getswitchinterval()
        self._set = None
        if self._before > _RUN_SWITCH_INTERVAL_S:
            try:
                sys.setswitchinterval(_RUN_SWITCH_INTERVAL_S)
                self._set = sys.getswitchinterval()
            except (ValueError, TypeError):
                pass
        return self

    def __exit__(self, *exc):
        if self._set is not None and sys.getswitchinterval() == self._set:
            sys.setswitchinterval(self._before)
        return False


def _mark_crow_eye_busy(reason, thread):
    """Mark Crow-Eye busy while `thread` runs; released by itself when it stops."""
    try:
        from ui import busy_guard
        return busy_guard.begin(reason, alive=thread.isRunning)
    except Exception:
        return None


# A debug-level line printed to stdout: "[DEBUG] ...", "DEBUG: ...", or either
# after "[Tag]" prefixes ("[Pipeline] DEBUG: ...", "[DynamicResultsTabWidget]
# DEBUG: ..."). Debug-level messages are for the app log at debug level, never
# the Execution log: a run's log could end on them (D152-CEBAR3).
_DEBUG_LINE_RE = re.compile(r"^\s*(?:\[[^\]\n]*\]\s*)*(?:\[DEBUG\]|DEBUG\b)")


def _is_debug_line(text) -> bool:
    return bool(text) and _DEBUG_LINE_RE.match(str(text)) is not None


def _format_run_time(seconds) -> str:
    """'45 s', '7 min 29 s', '1 h 02 min' - the run's time in its last line."""
    from ..engine.progress_tracking import format_seconds
    return format_seconds(seconds)


class OutputRedirector(QObject):
    """Redirects stdout/stderr to a QTextEdit widget"""
    
    output_written = pyqtSignal(str)
    
    def __init__(self, text_widget=None, original_stream=None):
        super().__init__()
        self.text_widget = text_widget
        self.original_stream = original_stream
        # Who decides whether a line reaches the widget (the window's
        # _run_log_takes): False sends it to the app log instead - a debug
        # line, or anything printed after the run's last line (D152-CEBAR3).
        self.gate = None
        if text_widget:
            # Use Qt.QueuedConnection to ensure thread-safe updates
            # Use insertPlainText instead of append to avoid extra newlines
            self.output_written.connect(
                self._append_text,
                Qt.QueuedConnection
            )
    
    def _append_text(self, text):
        """Append text with single newline.

        Guarded, and `write()` being guarded is not enough. This is a QUEUED
        slot: `write` only emits, and Qt calls this later from the event loop,
        so a RuntimeError raised here never passes through `write`'s try block.

        When the widget is destroyed without the owning panel being closed -
        which is what happens whenever it is garbage-collected rather than
        closed - `sys.stdout` is still this object, and the next `print`
        anywhere in the process raises "wrapped C/C++ object of type QTextEdit
        has been deleted". Every print, for the rest of the run.

        So on the first failure the widget reference is dropped and the original
        stream restored if there is one, turning a permanently broken stdout
        into one line of lost output.
        """
        # Bound once. `insertText` on a dying widget can pump the event loop,
        # which can deliver `destroyed` and run detach() re-entrantly - so
        # reading self.text_widget again lower down turned the RuntimeError
        # into "'NoneType' object has no attribute 'setTextCursor'".
        widget = self.text_widget
        if widget is None:
            return
        try:
            cursor = widget.textCursor()
            cursor.movePosition(cursor.End)
            # Add text with single newline (text was already stripped of trailing \n)
            cursor.insertText(text + '\n')
            widget.setTextCursor(cursor)
            widget.ensureCursorVisible()
        except (RuntimeError, AttributeError):
            # The C++ side is gone. Stop trying, and hand stdout back.
            self.detach()

    def detach(self):
        """Stop writing to the widget and give the real streams back.

        Safe to call more than once, and safe to call when the widget is
        already destroyed - which is the whole point of it existing.
        """
        self.text_widget = None
        for name in ('stdout', 'stderr'):
            if getattr(sys, name, None) is self:
                sys.__dict__[name] = getattr(sys, '__%s__' % name, None) \
                    or self.original_stream

    def write(self, text):
        """Write text to the widget"""
        try:
            # Only emit if there's actual content (not just whitespace/newlines)
            if text and text.strip():
                # Remove both leading and trailing newlines
                cleaned_text = text.strip('\n')
                if cleaned_text: # Make sure there's still content after stripping
                    gate = self.gate
                    if gate is not None and not gate(cleaned_text):
                        return
                    self.output_written.emit(cleaned_text)
            # DON'T write to original stream - causes double printing
        except RuntimeError:
            # Handle case where the widget has been deleted
            pass
    
    def flush(self):
        """Flush (required for file-like object)"""
        if self.original_stream:
            try:
                self.original_stream.flush()
            except Exception as e:
                pass


def _wing_feather_files(pipeline_config, wing_config, output_dir):
    """The feather files a wing reads, resolved as PipelineExecutor does: by
    the pipeline's feather config name, then the reference's own path
    (absolute, or under the output folder, its parent, or its parent's
    feathers folder). Files not found are left out."""
    by_name = {}
    for fc in getattr(pipeline_config, 'feather_configs', None) or []:
        out = getattr(fc, 'output_database', None)
        if out:
            for key in (getattr(fc, 'config_name', None), getattr(fc, 'feather_name', None)):
                if key:
                    by_name[key] = out
    files = []
    for ref in getattr(wing_config, 'feathers', None) or []:
        path = (by_name.get(getattr(ref, 'feather_config_name', None) or '')
                or by_name.get(getattr(ref, 'feather_id', None) or '')
                or getattr(ref, 'feather_database_path', None))
        if not path:
            continue
        candidates = [Path(path)]
        if not Path(path).is_absolute() and output_dir:
            base = Path(output_dir)
            candidates = [base / path, base.parent / path, base.parent / "feathers" / Path(path).name]
        for candidate in candidates:
            try:
                if candidate.is_file():
                    files.append(str(candidate.resolve()))
                    break
            except OSError:
                continue
    return files


# A feather an earlier wing of the run read is in the run's cache: the wing
# still correlates its rows, but does not read them again
_CACHED_FEATHER_WEIGHT = 0.3


def _wing_bar_weights(pipeline_config, wings, output_dir):
    """Each wing's share of the run's bar (summing to 1), by the feather data
    it works through - a feather read first counts whole, one an earlier wing
    read (from the run's cache) less - with a floor, so a wing reading
    little still moves the bar. A run of 11 wings in which wing 1 read 5.6M
    rows gave wing 1 a eleventh of the bar: 30% through it, the bar stood at
    1% (D152-CEBAR4). Equal shares when no feather file can be sized."""
    import os as _os
    wings = list(wings or [])
    if not wings:
        return []
    seen, raw = set(), []
    for wing in wings:
        weight = 0.0
        try:
            files = _wing_feather_files(pipeline_config, wing, output_dir)
        except Exception:
            files = []
        for f in files:
            try:
                size = float(_os.path.getsize(f))
            except OSError:
                continue
            weight += size if f not in seen else size * _CACHED_FEATHER_WEIGHT
            seen.add(f)
        raw.append(weight)
    total = sum(raw)
    if total <= 0:
        return [1.0 / len(wings)] * len(wings)
    floor = total * 0.02
    raw = [max(w, floor) for w in raw]
    total = sum(raw)
    return [w / total for w in raw]


def _wing_key(wing_config):
    """Which Wing a config is, across a stop and its Resume: its id, else
    its name."""
    return str(getattr(wing_config, 'wing_id', None) or getattr(wing_config, 'wing_name', None) or '')


def _halt_step_tickers(*_args):
    """Stop the run's step tickers: a run killed by terminate() never ends its
    steps, and their tickers went on moving the bar for a dead run (the
    review's F7). Also when the run's wrapper is deleted."""
    try:
        from ..engine.progress_tracking import stop_step_tickers
        stopped = stop_step_tickers()
        if stopped:
            logger.info("Stopped %d step ticker(s) of a run that ended without them", stopped)
    except Exception as e:
        logger.debug("Step tickers not stopped: %s", e)


class CorrelationEngineWrapper(QObject):
    """Wrapper for running correlation engine in background thread"""
    
    progress_updated = pyqtSignal(int, int, str) # wing_index, total, status
    anchor_progress_updated = pyqtSignal(int, int) # NEW: anchor_index, total_anchors
    # What the engine is doing right now ("Loading mft_usn", "Correlating
    # identities") with done / total - the long phases used to show only
    # "0/1 (0.0%)" for as long as an hour. The float is how far through the
    # wing that point is (0-1), or -1 when the engine does not say.
    phase_progress = pyqtSignal(int, int, str, float)
    execution_completed = pyqtSignal(dict) # results summary
    wing_completed = pyqtSignal(dict) # NEW: Signal for individual wing completion
    execution_failed = pyqtSignal(str) # error message
    log_message = pyqtSignal(str) # NEW: Signal for log messages from worker thread
    # Carries a ProgressEvent object across the thread boundary so GUI updates
    # happen on the main thread (via QueuedConnection in set_progress_handler).
    engine_progress_event = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.executor: Optional[PipelineExecutor] = None
        self.pipeline_config: Optional[PipelineConfig] = None
        self.output_dir: str = ""
        self._original_stdout = None
        self._log_widget = None
        self.selected_wings = [] # NEW: List of wings to execute sequentially
        self.current_wing_index = 0 # NEW: Track current wing being executed
        self._cancelled = False # NEW: Cancellation flag
        self._wing_summaries = [] # NEW: Track all wing summaries for aggregate statistics
        # deleted with a step still ticking (a killed run): the ticker stops
        self.destroyed.connect(_halt_step_tickers)

    def set_pipeline(self, pipeline_config: PipelineConfig, output_dir: str, selected_wings=None, resume_execution_id: int = None,
                     resume_plan=None):
        """Set pipeline configuration and output directory"""
        self.pipeline_config = pipeline_config
        self.output_dir = output_dir
        self.selected_wings = selected_wings or pipeline_config.wing_configs
        self.current_wing_index = 0
        self._cancelled = False
        self.resume_execution_id = resume_execution_id # NEW: Resume functionality
        # A Resume of a stopped run (the window's resume plan): the wings it
        # finished, the wing it stopped in, its run group
        self.resume_plan = resume_plan
    
    def set_log_widget(self, widget):
        """Set the log widget for output redirection"""
        self._log_widget = widget
    
    def set_progress_handler(self, handler):
        """Register a callable to receive engine progress events.

        The handler is invoked on the main thread via Qt.QueuedConnection so
        it is safe to mutate widgets inside it. Calling the handler directly
        from the worker thread (previous behavior) caused the progress bar
        freeze/lag and intermittent UI deadlocks during long correlations.
        """
        self.engine_progress_event.connect(handler, Qt.QueuedConnection)

    def handle_engine_progress(self, event):
        """
        Handle progress events from correlation engine.

        Called by the engine on the WORKER thread. Forwards the event to the
        main thread via the engine_progress_event signal (QueuedConnection)
        and also emits the legacy primitive-typed signals that are already
        wired through the queued event batcher.
        """
        # Forward the full event to any registered handler — safely, via
        # the queued signal so the slot runs on the main thread.
        self.engine_progress_event.emit(event)
        
        # Handle new ProgressEvent objects with ProgressEventType
        if hasattr(event, 'event_type') and hasattr(event, 'overall_progress'):
            # New progress tracking system
            from ..engine.progress_tracking import ProgressEventType
            
            if event.event_type == ProgressEventType.WINDOW_PROGRESS:
                phase = (getattr(event, 'additional_data', None) or {}).get('phase_progress')
                if phase:
                    self._emit_phase(phase)
                    return
                # Update progress bar based on window progress
                progress = event.overall_progress
                if progress.total_windows > 0:
                    self._emit_anchor(progress.windows_processed, progress.total_windows)
            
            elif event.event_type == ProgressEventType.SCANNING_START:
                # Reset progress bar for new scanning
                progress = event.overall_progress
                self._emit_anchor(0, progress.total_windows)
            
            elif event.event_type == ProgressEventType.SCANNING_COMPLETE:
                # Complete progress bar
                progress = event.overall_progress
                self._emit_anchor(progress.total_windows, progress.total_windows)
            
            elif event.event_type == ProgressEventType.WINDOW_COMPLETE:
                # Update progress on window completion
                progress = event.overall_progress
                if progress.total_windows > 0:
                    self._emit_anchor(progress.windows_processed, progress.total_windows)
        
        # The legacy shapes. The Identity engine hands a registered callable
        # an object with a string `event_type` and a `data` dict; the
        # Time-Window engine hands it a plain dict {'event_type', 'data'}.
        # Only "anchor_progress"/"summary_progress" used to be read here, and a
        # dict was not read at all - so neither engine ever moved the run's
        # bar: it sat at 0 for the whole run and jumped to 100 at the end
        # (D152-CEBAR).
        else:
            event_type, data = self._legacy_event_parts(event)
            if event_type is None:
                return
            if event_type == "anchor_progress":
                anchor_index = data.get('anchor_index', 0)
                total_anchors = data.get('total_anchors', 1)
                self._emit_anchor(anchor_index, total_anchors)

            elif event_type == "summary_progress":
                # Also emit on summary progress
                anchors_processed = data.get('anchors_processed', 0)
                total_anchors = data.get('total_anchors', 1)
                self._emit_anchor(anchors_processed, total_anchors)

            elif event_type in self._LEGACY_WINDOW_EVENTS:
                phase = data.get('phase_progress')
                if event_type == "window_progress" and phase:
                    self._emit_phase(phase)
                    return
                try:
                    done = int(data.get('windows_processed') or 0)
                    total = int(data.get('total_windows') or 0)
                except (TypeError, ValueError):
                    return
                if total > 0:
                    self._emit_anchor(done, total)

    # Legacy event types whose windows_processed / total_windows are the run's
    # progress (the Time-Window engine's scan, sequential or parallel). The
    # Identity engine's start/complete events count one "window" per run and
    # say nothing its phase events do not.
    _LEGACY_WINDOW_EVENTS = ("window_progress", "parallel_batch_complete")

    @staticmethod
    def _legacy_event_parts(event):
        """(event_type, data) of a legacy progress event - an object with
        `event_type`/`data` or a dict with those keys - or (None, None)."""
        if isinstance(event, dict):
            event_type, data = event.get('event_type'), event.get('data')
        else:
            event_type, data = getattr(event, 'event_type', None), getattr(event, 'data', None)
        if not isinstance(event_type, str) or not isinstance(data, dict):
            return None, None
        return event_type, data

    def _core_share(self):
        """The share of the wing its reading and correlating take (the
        executor's plan, D152-CEBAR3): 1.0 when the wing runs no step after
        its identities, or the executor does not say."""
        try:
            core = float(getattr(self.executor, 'wing_core_share', 1.0))
        except (TypeError, ValueError):
            return 1.0
        return min(max(core, 0.0), 1.0)

    def _emit_phase(self, phase):
        """A phase event ({'label', 'done', 'total', ['wing_fraction'],
        ['placed']}) to the bar.

        The steps after a wing's identities (semantic mapping, rule hits,
        behaviour context, file and program links) are placed in the wing by
        their own plan ('placed'); everything else is the wing's reading and
        correlating, which take the plan's core share of it - not the whole
        wing, or the bar reaches 97% before those steps begin and stands there
        (7.5 minutes on a timed test run, D152-CEBAR3)."""
        try:
            fraction = phase.get('wing_fraction')
            done, total = int(phase.get('done', 0)), int(phase.get('total', 0))
            if not phase.get('placed'):
                core = self._core_share()
                if core < 1.0:
                    if fraction is not None:
                        fraction = float(fraction) * core
                    elif total > 0:
                        fraction = core * min(max(done / float(total), 0.0), 1.0)
            self.phase_progress.emit(done, total, str(phase.get('label', '')),
                                     -1.0 if fraction is None else float(fraction))
        except (TypeError, ValueError, AttributeError):
            pass

    _ANCHOR_EVERY_S = 0.1

    def _emit_anchor(self, done, total):
        """An anchor count to the bar. When the wing has steps after its
        identities the count is the core's: placed in the core share, as a
        phase, so it cannot carry the bar past those steps (D152-CEBAR3)."""
        core = self._core_share()
        if core >= 1.0:
            self.anchor_progress_updated.emit(done, total)
            return
        try:
            done, total = int(done), int(total)
        except (TypeError, ValueError):
            return
        if total <= 0 or done <= 0 or done >= total:
            return          # a reset, or the core's end (sent after its steps)
        now = time.monotonic()
        if now - getattr(self, '_last_anchor_at', 0.0) < self._ANCHOR_EVERY_S:
            return
        self._last_anchor_at = now
        self.phase_progress.emit(done, total, "Correlating", core * done / float(total))
    
    def run(self):
        """Execute correlation in worker thread - runs wings sequentially.

        The results database's SHA-256 before and after the whole run (all
        wings) goes into the case's custody ledger.
        """
        try:
            from pathlib import Path as _Path
            from utils import custody as _custody
            out = getattr(self.pipeline_config, "output_directory", None)
            change = _custody.database_change(
                str(_Path(out) / "correlation_results.db") if out else None, "correlation",
                pipeline=getattr(self.pipeline_config, "pipeline_name", None),
                wings=len(getattr(self, "selected_wings", None) or []))
        except Exception:
            change = None
        with _GuiKeepsTheGil():
            if change is None:
                return self._run_wings()
            with change:
                return self._run_wings()

    def _run_wings(self):
        """Execute correlation in worker thread - runs wings sequentially"""
        try:
            # Clear wing summaries from previous execution
            self._wing_summaries = []
            
            # Redirect stdout in this thread to emit signals
            class ThreadOutputRedirector:
                def __init__(self, signal, original):
                    self.signal = signal
                    self.original = original
                
                def write(self, text):
                    # Only emit if there's actual content (not just whitespace/newlines)
                    if text and text.strip():
                        # Remove both leading and trailing newlines
                        cleaned_text = text.strip('\n')
                        if cleaned_text: # Make sure there's still content after stripping
                            if _is_debug_line(cleaned_text):
                                # the app log at debug level, never the
                                # Execution log (D152-CEBAR3)
                                logger.debug(cleaned_text)
                                return
                            self.signal.emit(cleaned_text)
                    # DON'T write to original - causes double printing
                
                def flush(self):
                    if self.original:
                        try:
                            self.original.flush()
                        except Exception as e:
                            pass
            
            # Save original stdout and redirect
            self._original_stdout = sys.stdout
            sys.stdout = ThreadOutputRedirector(self.log_message, self._original_stdout)
            
            if not self.pipeline_config:
                error_msg = "No pipeline configuration set"
                self.execution_failed.emit(error_msg)
                return
            
            # Set output directory
            self.pipeline_config.output_directory = self.output_dir

            # One run-group id per run: each wing below executes in its own
            # PipelineExecutor/execution, and this id (carried through the
            # per-wing deepcopy) is what links those executions in the DB
            # for cross-wing identity reconciliation and results loading.
            # When resuming, reuse the stored group so ALL wings of the
            # resumed run (not just the first) rejoin the original run.
            import uuid
            run_group_id = None
            resume_plan = getattr(self, 'resume_plan', None) or {}
            if resume_plan.get('run_group_id'):
                run_group_id = resume_plan['run_group_id']
            elif getattr(self, 'resume_execution_id', None):
                run_group_id = self._lookup_resume_run_group(self.resume_execution_id)
            self.pipeline_config.run_group_id = run_group_id or str(uuid.uuid4())
            # A Resume (D152-CEBAR3): the wings finished before the stop are
            # not run again - by their place in the run and their id, so two
            # wings that share an id or a name stay two. Their saved results
            # stay; their summaries join this run's, so it ends as a straight
            # run would. Every other wing runs from its start; once that run
            # has saved its results, its earlier partial run is marked
            # SUPERSEDED (never before: a rerun that fails or dies first
            # leaves the partial run visible and resumable).
            done_before = {(d.get('position'), d.get('key')): d
                           for d in resume_plan.get('done') or [] if isinstance(d, dict)}
            keep_executions = {d.get('execution_id') for d in done_before.values() if d.get('execution_id')}
            stopped_at = resume_plan.get('stopped') or {}

            total_wings = len(self.selected_wings)

            # One feather cache for the whole run, shared by every wing's
            # executor. Each wing runs in its own PipelineExecutor, so without
            # this each one re-opened, re-read and re-derived every feather it
            # names - and the shipped Wings share feathers heavily (mft_usn is
            # in eight of eleven). The cache lives exactly as long as this run.
            from ..engine.feather_record_cache import FeatherRecordCache
            feather_cache = FeatherRecordCache(
                label=str(self.pipeline_config.pipeline_name or 'run'))
            # Behaviour Wings read the case's UBA analysis instead; it is
            # opened once and handed from one wing's executor to the next.
            behaviour_cache = {}

            # Execute each wing sequentially
            last_run_summary = {}
            # a run in which no wing ran (a Resume with nothing left) reads
            # these after the loop
            summary = {}
            reached = total_wings              # the wings the run got to
            for wing_index, wing_config in enumerate(self.selected_wings, start=1):
                # Check for cancellation
                if self._cancelled:
                    reached = wing_index - 1
                    break

                wing_name = getattr(wing_config, 'wing_name', f'Wing {wing_index}')

                # A Resume goes on from the wing the run stopped in: the
                # wings it finished are not run again (their results are
                # saved, in this run group)
                place = (wing_index, _wing_key(wing_config))
                if place in done_before:
                    self.log_message.emit(f"[RESUME] Wing {wing_index}/{total_wings} finished before the stop: "
                                          f"{wing_name} - not run again")
                    finished = done_before[place].get('summary')
                    if isinstance(finished, dict):
                        self._wing_summaries.append(dict(finished))
                    continue
                if resume_plan:
                    earlier = self._earlier_runs(wing_config, keep_executions, resume_plan)
                    if earlier or (stopped_at.get('position'), stopped_at.get('key')) == place:
                        self.log_message.emit(f"[RESUME] Wing {wing_index}/{total_wings}: {wing_name} - "
                                              f"run again from its start")
                
                self.progress_updated.emit(wing_index - 1, total_wings, f"Executing Wing {wing_index} of {total_wings}: {wing_name}")
                self.log_message.emit(f"\n{'='*60}")
                self.log_message.emit(f"EXECUTING WING {wing_index} OF {total_wings}: {wing_name}")
                self.log_message.emit(f"{'='*60}")
                
                # Create a copy of pipeline config with only this wing
                from copy import deepcopy
                single_wing_pipeline = deepcopy(self.pipeline_config)
                single_wing_pipeline.wing_configs = [wing_config]
                # the wing's place in the run, kept with its execution: a run
                # read back lists its wings in this order, also after a
                # Resume ran one of them again (D152-CEBAR3)
                single_wing_pipeline.run_position = wing_index
                # and which of the run's Wings sharing its id it is (1 for the
                # first): how its runs across a stop, a Resume, the wings
                # ticked again and older runs meet as one wing
                single_wing_pipeline.run_occurrence = sum(
                    1 for w in self.selected_wings[:wing_index] if _wing_key(w) == _wing_key(wing_config))
                
                # CRITICAL FIX: Force generate_report to True to ensure execution_id is created
                # Without this, execution_id will be None and Summary tab won't load
                single_wing_pipeline.generate_report = True
                
                # Create executor for this wing
                self.executor = PipelineExecutor(single_wing_pipeline)

                # Let this wing reuse what earlier wings already read
                self.executor.set_feather_cache(feather_cache)
                self.executor.set_behaviour_cache(behaviour_cache)

                # Register our progress handler to receive events
                self.executor.engine.register_progress_listener(self.handle_engine_progress)
                # The steps after the wing's identities report to the bar too
                # (D152-CEBAR3)
                self.executor.step_listener = self._emit_phase

                # Execute this wing. A Resume runs it from its start: the
                # executor's resume_execution_id only ever chose the run group
                # (the wing still ran as a new execution beside its partial
                # one), so it is not passed (D152-CEBAR3).
                try:
                    summary = self.executor.execute()
                except Exception as e:
                    # the run raised in this wing after the engine saved:
                    # what it saved is FAILED, never COMPLETED (D152-CEBAR3)
                    try:
                        self.executor.mark_run_failed(str(e) or type(e).__name__)
                    except Exception as mark_error:
                        logger.warning(f"{wing_name}: its failure was not recorded: {mark_error}")
                    raise
                if resume_plan and summary.get('execution_id') and not summary.get('failed_wings'):
                    # the rerun saved its results: its earlier partial run is
                    # superseded now when the rerun finished the wing, or was
                    # stopped again but got further. Otherwise the earlier
                    # partial run stays, and the stopped rerun is superseded.
                    # When the comparison cannot be made, nothing is
                    # superseded: the earlier run stays (R8).
                    verdict, stands, finished = self._earlier_run_that_stands(
                        wing_config, keep_executions, resume_plan, summary)
                    superseded = (self._supersede_earlier_runs(
                        wing_config, keep_executions, resume_plan, summary['execution_id'])
                        if verdict == self.RERUN_STANDS else [])
                    if verdict == self.EARLIER_STANDS:
                        earlier_run = "earlier finished run" if finished else "earlier partial run"
                        self.log_message.emit(
                            f"[RESUME] {wing_name}: stopped again without replacing its {earlier_run} "
                            f"(execution {stands}), which stays")
                    if superseded:
                        self.log_message.emit(
                            f"[RESUME] {wing_name}: its earlier partial run (execution "
                            f"{', '.join(str(e) for e in superseded)}) is superseded by execution "
                            f"{summary['execution_id']}")
                if summary.get('execution_id'):
                    # what this Resume writes is never superseded by it
                    keep_executions.add(summary['execution_id'])

                # What execute() returned: the app log at debug level, never
                # the Execution log (D152-CEBAR3)
                logger.debug(f"[DEBUG] execute() returned summary with keys: {list(summary.keys())}; "
                             f"generate_report={self.pipeline_config.generate_report}, "
                             f"execution_id={summary.get('execution_id')}, "
                             f"database_path={summary.get('database_path')}, "
                             f"engine_type={summary.get('engine_type')}")
                
                # Add wing-specific information to summary
                summary['wing_name'] = wing_name
                summary['wing_index'] = wing_index
                summary['total_wings'] = total_wings

                # Store wing summary for aggregate statistics
                self._wing_summaries.append(summary.copy())

                if summary.get('skipped_wings') and not summary.get('wings_executed'):
                    # Not run by this engine: the executor has already written
                    # the reason to the log and a SKIPPED row; there is no
                    # result to show in a tab.
                    for skip in summary['skipped_wings']:
                        self.log_message.emit(f"[WARN] {skip.get('reason')}")
                    continue
                last_run_summary = summary

                # Emit wing completion signal (for creating separate tab). The
                # window writes the wing's one line - completed, or stopped
                # (D152-CEBAR3); this loop wrote a second "[OK] Wing N
                # completed" here, for a stopped wing too.
                self.wing_completed.emit(summary)

                # Surface pre-flight rule diagnostics so the analyst sees why a
                # rule may have matched nothing, instead of digging through logs.
                rule_diagnostics = summary.get('rule_diagnostics') or []
                if rule_diagnostics:
                    from ..pipeline.rule_preflight import format_issues_for_log
                    self.log_message.emit(format_issues_for_log(rule_diagnostics))

                # Surface evidence_accounting — silent DB fallbacks, schema-
                # detection failures, parse-failure rates. The data is
                # collected by PipelineExecutor._collect_evidence_accounting
                # from existing engine counters; rendering it here is what
                # finally makes silent drops visible to the analyst.
                self._emit_evidence_accounting(summary.get('evidence_accounting') or {})
            
            if self._cancelled:
                # a user's Stop: not an error (the build #6 test read
                # "[ERROR] Execution cancelled after 1 of 11 wings"). The wing
                # it stopped in, or the wings it got through.
                last = self._wing_summaries[-1] if self._wing_summaries else {}
                if reached and last.get('cancelled'):
                    where = f"in Wing {reached} of {total_wings}"
                else:
                    where = f"after {reached} of {total_wings} Wings"
                self.log_message.emit(f"\n[STOP] Stopped {where}; Resume continues the run")

            # All wings complete
            cache_stats = feather_cache.stats()
            feather_cache.log_summary()
            self.log_message.emit(
                f"[Feathers] {cache_stats['loads']} feather load(s) for {total_wings} wing(s); "
                f"{cache_stats['hits']} reused from this run's cache"
                + (f", {cache_stats['evictions']} evicted (memory budget)"
                   if cache_stats['evictions'] else "")
            )

            if not self._cancelled:
                self.progress_updated.emit(total_wings, total_wings, "All wings executed successfully")
                
                logger.debug(f"[DEBUG] Last wing summary keys: {list(summary.keys())}; "
                             f"execution_id={summary.get('execution_id')}, "
                             f"database_path={summary.get('database_path')}, "
                             f"engine_type={summary.get('engine_type')}")

                # The Summary tab opens the last wing that actually ran.
                summary = last_run_summary or summary
                skipped_wings = [s for ws in self._wing_summaries
                                 for s in (ws.get('skipped_wings') or [])]

                # Aggregate statistics from all wings
                total_matches_all_wings = sum(ws.get('total_matches', 0) for ws in self._wing_summaries)
                execution_times = [ws.get('execution_time', 0) for ws in self._wing_summaries]
                
                # Emit final completion signal with aggregate statistics
                final_summary = {
                    'pipeline_name': self.pipeline_config.pipeline_name,
                    'total_wings_executed': total_wings,
                    'total_matches_all_wings': total_matches_all_wings,
                    'execution_times': execution_times,
                    'wing_summaries': [ws for ws in self._wing_summaries
                                       if not (ws.get('skipped_wings') and not ws.get('wings_executed'))],
                    'skipped_wings': skipped_wings,
                    # wings that failed inside the engine: the run reads failed
                    'failed_wings': [f for ws in self._wing_summaries
                                     for f in (ws.get('failed_wings') or []) if isinstance(f, dict)],
                    'execution_complete': True,
                    # Include last wing's execution info for Summary tab
                    'execution_id': summary.get('execution_id'),
                    'database_path': summary.get('database_path'),
                    'engine_type': summary.get('engine_type', 'time_window_scanning'),
                    # Groups all of this run's per-wing executions in the DB
                    'run_group_id': self.pipeline_config.run_group_id
                }
                
                logger.debug(f"[DEBUG] final_summary execution_id={final_summary.get('execution_id')}, "
                             f"database_path={final_summary.get('database_path')}, "
                             f"engine_type={final_summary.get('engine_type')}, "
                             f"total_matches_all_wings={final_summary.get('total_matches_all_wings')}")

                self.execution_completed.emit(final_summary)
            
        except Exception as e:
            import traceback
            error_msg = f"{str(e)}\n\nTraceback:\n{traceback.format_exc()}"
            self.execution_failed.emit(error_msg)
        finally:
            # Restore original stdout
            if self._original_stdout:
                sys.stdout = self._original_stdout
    
    def _lookup_resume_run_group(self, execution_id) -> str:
        """Read the run_group_id stored on the execution being resumed so the
        whole resumed run rejoins its original run group."""
        try:
            import sqlite3
            from pathlib import Path
            db_file = Path(self.output_dir) / "correlation_results.db"
            if not db_file.exists():
                return None
            conn = sqlite3.connect(str(db_file))
            try:
                cursor = conn.cursor()
                cursor.execute("PRAGMA table_info(executions)")
                if 'run_group_id' not in {row[1] for row in cursor.fetchall()}:
                    return None
                cursor.execute(
                    "SELECT run_group_id FROM executions WHERE execution_id = ?",
                    (execution_id,)
                )
                row = cursor.fetchone()
                return row[0] if row and row[0] else None
            finally:
                conn.close()
        except Exception as e:
            self.log_message.emit(f"[WARN] Could not look up run group for resume: {e}")
            return None

    def _earlier_runs(self, wing_config, keep_executions, resume_plan):
        """The executions holding this wing's earlier partial run in this run
        group (the wing the run stopped or failed in), read only."""
        try:
            db_file = Path(self.output_dir) / "correlation_results.db"
            if not db_file.exists():
                return []
            from ..engine.database_persistence import earlier_wing_results
            return earlier_wing_results(
                str(db_file), self.pipeline_config.run_group_id,
                getattr(wing_config, 'wing_id', None) or '', getattr(wing_config, 'wing_name', None) or '',
                keep_execution_ids=keep_executions,
                execution_ids=resume_plan.get('supersede_executions') or ())
        except Exception as e:
            logger.info("Resume: the wing's earlier runs were not read (%s)", e)
            return []

    def _supersede_earlier_runs(self, wing_config, keep_executions, resume_plan, replaced_by):
        """After a Resume ran a wing again and saved it (execution
        `replaced_by`): its earlier partial run in this run group is marked
        SUPERSEDED - kept for the audit trail, no longer listed, counted or
        offered for Resume. Nothing is superseded unless the rerun saved a
        results row for the wing. Returns the executions superseded."""
        try:
            db_file = Path(self.output_dir) / "correlation_results.db"
            if not db_file.exists():
                return []
            from ..engine.database_persistence import supersede_wing_results
            return supersede_wing_results(
                str(db_file), self.pipeline_config.run_group_id,
                getattr(wing_config, 'wing_id', None) or '', getattr(wing_config, 'wing_name', None) or '',
                replaced_by,
                keep_execution_ids=keep_executions,
                execution_ids=resume_plan.get('supersede_executions') or ())
        except Exception as e:
            self.log_message.emit(f"[WARN] The wing's earlier partial run was not marked superseded: {e}")
            return []

    # What _earlier_run_that_stands decided (D152-RESUME2)
    RERUN_STANDS = "rerun"          # supersede the wing's earlier runs
    EARLIER_STANDS = "earlier"      # the stopped rerun lost: it is superseded
    UNDECIDED = "undecided"         # supersede nothing: the earlier run stays

    class _Undecided(Exception):
        """The comparison of a stopped rerun with an earlier run cannot be made."""

    def _earlier_run_that_stands(self, wing_config, keep_executions, resume_plan, summary):
        """After a Resume's rerun of a wing saved: whether it supersedes the
        wing's earlier runs. Returns (verdict, the execution that stands,
        whether that execution finished the wing).

        RERUN_STANDS: the rerun finished the wing, or was stopped again but
        got further (progress_info.identities_processed; none stored counts
        as 0), or no earlier run can stand (R11: only COMPLETED and PAUSED
        rows are compared).
        EARLIER_STANDS: the stopped rerun did not get further - a finished
        earlier run (COMPLETED in an execution without the cancel, as
        unlisted_unfinished_sql reads it, R10) beats any stopped rerun, and
        a tie keeps the earlier run. A stopped Time-Window rerun stores no
        progress to compare, so it never supersedes (R9). The stopped rerun
        is then marked SUPERSEDED by the earlier execution, with the reason.
        UNDECIDED: the comparison could not be made (a read that failed, a
        progress that is no number, the rerun's superseding that failed):
        nothing is superseded and the earlier run stays (R8)."""
        rerun = summary['execution_id']
        try:
            db_file = Path(self.output_dir) / "correlation_results.db"
            if not db_file.exists():
                return self.UNDECIDED, None, False
            import sqlite3
            from utils.evidence_db import file_uri
            from ..engine.database_persistence import (
                _earlier_wing_rows, _wing_sql, supersede_wing_results)
            wing_id = getattr(wing_config, 'wing_id', None) or ''
            wing_name = getattr(wing_config, 'wing_name', None) or ''
            group = self.pipeline_config.run_group_id
            conn = sqlite3.connect(file_uri(str(db_file)) + "?mode=ro", uri=True, timeout=30)
            try:
                wing_sql, wing_params = _wing_sql(wing_id, wing_name)
                stopped = [info for status, info in conn.execute(
                    "SELECT status, progress_info FROM results WHERE execution_id = ? AND " + wing_sql,
                    [int(rerun)] + wing_params) if str(status or '').upper() == 'PAUSED']
                if not stopped:
                    return self.RERUN_STANDS, None, False        # it finished the wing
                earlier = _earlier_wing_rows(conn, group, wing_id, wing_name,
                                             set(keep_executions) | {int(rerun)},
                                             resume_plan.get('supersede_executions') or ())
                details = {}
                if earlier:
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(executions)")}
                    stop_sql = " OR ".join(f"LOWER(COALESCE(e.{c}, '')) LIKE '%cancelled%'"
                                           for c in ('warnings', 'errors') if c in columns) or "0"
                    unfinalized_sql = ("COALESCE(e.execution_duration_seconds, 0) = 0"
                                       if 'execution_duration_seconds' in columns else "0")
                    marks = ",".join("?" * len(earlier))
                    details = {result_id: (status, matches, bool(unfinished))
                               for result_id, status, matches, unfinished in conn.execute(
                                   f"SELECT r.result_id, UPPER(COALESCE(NULLIF(r.status, ''), 'COMPLETED')), "
                                   f"COALESCE(r.total_matches, 0), ({stop_sql}) OR ({unfinalized_sql}) "
                                   f"FROM results r LEFT JOIN executions e ON e.execution_id = r.execution_id "
                                   f"WHERE r.result_id IN ({marks})", [r[0] for r in earlier])}
            finally:
                conn.close()

            # R11: only the earlier rows that can stand are compared
            standing = [(result_id, execution_id, info) for result_id, execution_id, info in earlier
                        if (details.get(result_id) or ('',))[0] in ('COMPLETED', 'PAUSED')]
            if not standing:
                return self.RERUN_STANDS, None, False
            time_wing = self._is_time_window_rerun(summary, wing_config)
            progress, finished_runs = {}, set()
            for result_id, execution_id, info in standing:
                status, matches, unfinished = details[result_id]
                if status == 'COMPLETED' and not unfinished:       # R10
                    finished_runs.add(execution_id)
                    value = float('inf')
                elif time_wing:
                    value = matches                                # only to pick the earlier run
                else:
                    value = self._identities_done(info)
                progress[execution_id] = max(progress.get(execution_id, value), value)
            best = max(progress, key=lambda e: (progress[e], e))
            finished = best in finished_runs
            if time_wing:
                # R9: a stopped Time-Window rerun has no progress to compare
                reason = (f"A stopped Time-Window rerun does not replace the earlier "
                          f"{'run, which finished the Wing' if finished else 'partial run'} (execution {best})")
            else:
                got = max(self._identities_done(info) for info in stopped)
                if got > progress[best]:
                    return self.RERUN_STANDS, None, False          # it got further
                if finished:
                    reason = (f"The earlier run (execution {best}) finished the Wing; "
                              f"this rerun was stopped before it did")
                elif progress[best] > got:
                    reason = f"The earlier partial run (execution {best}) got further than this rerun"
                else:
                    reason = (f"A tie: the earlier partial run (execution {best}) got as far as "
                              f"this rerun, and is kept")
            # only the rerun's own rows: every earlier execution read for
            # this wing is kept, compared or not - a FAILED one too (R12)
            supersede_wing_results(str(db_file), group, wing_id, wing_name, best,
                                   keep_execution_ids=set(keep_executions) | {r[1] for r in earlier},
                                   execution_ids=[int(rerun)], reason=reason)
            return self.EARLIER_STANDS, best, finished
        except Exception as e:
            # R8: the earlier run stays; the stopped rerun supersedes nothing
            self.log_message.emit(f"[WARN] The rerun was not compared with the wing's earlier run, "
                                  f"which stays: {e}")
            return self.UNDECIDED, None, False

    @classmethod
    def _identities_done(cls, info):
        """progress_info's identities_processed: 0 when none is stored;
        _Undecided when it is no finite number (R8: 1e999, text)."""
        try:
            data = json.loads(info) if info else {}
        except (TypeError, ValueError) as e:
            raise cls._Undecided(f"progress_info is not JSON: {e}")
        value = data.get('identities_processed') if isinstance(data, dict) else None
        if value is None:
            return 0
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise cls._Undecided(f"identities_processed is not a number: {value!r}")
        try:
            return int(value)
        except (ArithmeticError, ValueError) as e:
            raise cls._Undecided(f"identities_processed is not a finite number: {value!r} ({e})")

    @staticmethod
    def _is_time_window_rerun(summary, wing_config):
        """True when the Time-Window engine ran the rerun (by the summary's
        engine, else the Wing's category)."""
        engine_type = summary.get('engine_type')
        if engine_type:
            try:
                return engine_registry.is_time_window_engine(engine_type)
            except Exception:
                pass
        from ..config.wing_config import WING_CATEGORY_TIME, normalize_wing_category
        return normalize_wing_category(getattr(wing_config, 'wing_category', None)) == WING_CATEGORY_TIME

    def cancel(self):
        """Request cancellation of execution"""
        self._cancelled = True
        if self.executor:
            if hasattr(self.executor, '_cancelled'):
                self.executor._cancelled = True
            if hasattr(self.executor, 'request_cancellation'):
                self.executor.request_cancellation("User requested cancellation")

    def _emit_evidence_accounting(self, ea: dict):
        """Render the executor's evidence_accounting block to the log panel.

        Delegates to `format_evidence_accounting_for_log` so the log panel
        and the Issues tab share one formatter — single source of truth for
        what a finding looks like."""
        from ..pipeline.rule_preflight import format_evidence_accounting_for_log

        rendered = format_evidence_accounting_for_log(ea or {})
        if rendered:
            self.log_message.emit(rendered)


class ExecutionControlWidget(QWidget):
    """Widget for controlling correlation execution"""
    
    execution_started = pyqtSignal()
    execution_completed = pyqtSignal(dict)
    wing_completed = pyqtSignal(dict) # NEW: Signal for individual wing completion
    load_results_requested = pyqtSignal(dict) # Signal to request loading results
    progress_message = pyqtSignal(str) # Signal for thread-safe progress messages
    # An uncategorised Wing the analyst asked to fix (main window opens it).
    open_wing_in_creator_requested = pyqtSignal(object)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        self.current_pipeline: Optional[PipelineConfig] = None
        self.worker_thread: Optional[QThread] = None
        self.engine_wrapper: Optional[CorrelationEngineWrapper] = None
        
        # Store original stdout/stderr
        self.original_stdout = sys.stdout
        self.original_stderr = sys.stderr
        self.stdout_redirector = None
        self.stderr_redirector = None
        
        # Progress throttling state
        self._last_progress_time: Optional[datetime] = None
        self._min_progress_interval: float = 0.5 # Minimum 0.5 seconds between progress updates
        self._last_progress_message: str = ""
        
        # NEW: Performance optimization components (Task 5)
        from .performance_utils import ProgressThrottler, ProgressEventQueue, BatchedTextWidget, OptimizedHeartbeat, ProgressMessageBuffer
        
        self._progress_throttler = None # Will be initialized after UI
        self._event_queue = ProgressEventQueue(max_size=1000)
        self._batched_log = None # Will be initialized after UI
        self._heartbeat = None # Will be initialized after UI
        self._processing_timer = QTimer()
        self._processing_timer.timeout.connect(self._process_event_queue)
        
        # NEW: Memory-bounded progress message storage (Task 12)
        self._progress_message_buffer = ProgressMessageBuffer(max_messages=1000, trim_count=200)
        
        # NEW: Periodic trimming timer (Task 7)
        self._trimming_timer = QTimer()
        self._trimming_timer.timeout.connect(self._periodic_trim_check)
        self._trimming_timer.setInterval(30000) # Check every 30 seconds
        
        self._init_ui()

        # Initialize performance components that depend on UI widgets
        self._progress_throttler = ProgressThrottler(min_interval_ms=50) # Reduced to 50ms for smoother updates
        self._batched_log = BatchedTextWidget(self.log_output, batch_window_ms=300) # Keep log batching at 300ms
        self._seal_batched_log()
        self._heartbeat = OptimizedHeartbeat(self.progress_bar, interval_ms=100) # Reduced to 100ms for more frequent visual updates

        # Value-interpolation animation: the time engine throttles its
        # progress events (every 100 windows), so without interpolation
        # the bar fill jumps in chunks even though work is steady.
        # We animate the QProgressBar.value property between events so the
        # fill smoothly walks from the previous value to the new target.
        # AnimatedProgressBar eases value changes itself; this shim forwards the
        # target to its (eased) setValue so the former QPropertyAnimation call
        # sites stay unchanged and the two easings don't fight.
        self._progress_anim = _EasedValueAnim(self.progress_bar)
        
        # Setup output redirection after UI is initialized
        self._setup_output_redirection()
        
        # Connect progress message signal to append method. Emitted on the GUI
        # thread (_handle_progress_event), so AutoConnection calls it at once:
        # queued, a progress line was posted behind the run's completion and
        # landed after its last line (D152-CEBAR3). From another thread it
        # is still queued.
        self.progress_message.connect(self._append_to_log, Qt.AutoConnection)
        self._log_sealed = False
        self._run_started_at = None
        # set when the run's own end (completion or failure) has been handled
        self._run_finished = False
        self._run_end_status = None
    
    # NOTE: a second `_setup_output_redirection` used to be defined here. Python
    # keeps the last definition, so this one never ran - and the two differed:
    # this one passed the original streams through, the live one further down
    # does not. Removed rather than merged, because "write to the widget only"
    # is the deliberate choice (it stops every line being printed twice).
    # The live definition is the one near closeEvent.

    def _restore_output(self):
        """Restore original stdout/stderr"""
        if self.original_stdout:
            sys.stdout = self.original_stdout
        if self.original_stderr:
            sys.stderr = self.original_stderr
    
    def _init_ui(self):
        """Initialize the user interface"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 10)
        layout.setSpacing(4) # Even more compact spacing
        
        # Row 1: Pipeline Overview + Engine Selection (side by side)
        top_layout = QHBoxLayout()
        top_layout.setSpacing(6)
        
        overview_group = self._create_overview_section()
        top_layout.addWidget(overview_group, stretch=1)
        
        engine_selection_group = self._create_engine_selection_section()
        top_layout.addWidget(engine_selection_group, stretch=1)
        
        layout.addLayout(top_layout)
        
        # Row 2: Wing Selection + Output Settings (side by side)
        wing_output_layout = QHBoxLayout()
        wing_output_layout.setSpacing(6)
        
        wing_selection_group = self._create_wing_selection_section()
        wing_output_layout.addWidget(wing_selection_group, stretch=1)
        
        output_group = self._create_output_section()
        wing_output_layout.addWidget(output_group, stretch=1)
        
        layout.addLayout(wing_output_layout)
        
        # Row 3: Time Filter + Run/Cancel Buttons (side by side, compact)
        time_control_layout = QHBoxLayout()
        time_control_layout.setSpacing(6)
        
        time_filter_group = self._create_time_period_filter_section()
        time_control_layout.addWidget(time_filter_group, stretch=2)
        
        control_group = self._create_control_section()
        time_control_layout.addWidget(control_group, stretch=1)
        
        layout.addLayout(time_control_layout)
        
        # Row 4: Identity filter (full width, hidden by default)
        self.identity_filter_section = self._create_identity_filter_section()
        layout.addWidget(self.identity_filter_section)
        
        # Row 5: Execution Terminal (large space)
        progress_group = self._create_progress_section()
        layout.addWidget(progress_group, stretch=4) # Even more space for terminal
        
        layout.addSpacing(4)
    
    def _create_overview_section(self) -> QGroupBox:
        """Create pipeline overview section"""
        group = QGroupBox("Pipeline Overview")
        layout = QFormLayout()
        
        self.pipeline_name_label = QLabel("No pipeline loaded")
        self.pipeline_name_label.setFont(theme_font("ui", 13, QFont.Bold))
        layout.addRow("Pipeline:", self.pipeline_name_label)
        
        self.feather_count_label = QLabel("0")
        layout.addRow("Feathers:", self.feather_count_label)
        
        self.wing_count_label = QLabel("0")
        layout.addRow("Wings:", self.wing_count_label)
        
        self.case_info_label = QLabel("-")
        layout.addRow("Case:", self.case_info_label)
        
        group.setLayout(layout)
        return group
    
    def _create_wing_selection_section(self) -> QGroupBox:
        """Create wing selection section"""
        group = QGroupBox()
        layout = QVBoxLayout()
        from .crow_eye_icons import group_title_label
        layout.addWidget(group_title_label("wing", "Wing Selection"))
        
        # Instructions
        info_label = QLabel("Select which Wings to execute:")
        set_role(info_label, "muted")
        layout.addWidget(info_label)
        
        # Wing list with checkboxes: only the Wings the selected engine runs
        # are tickable. Uncategorised Wings are always listed (they cannot run
        # until they have a category); Wings of other engines only with
        # "Show all", greyed and naming the engine they need.
        self.wing_list = QListWidget()
        self.wing_list.setMaximumHeight(200)
        # Each Wing shows two icons: the wing, then the engine that runs it.
        self.wing_list.setIconSize(pair_icon_size(16))
        self.wing_list.itemChanged.connect(self._update_selected_count)
        # a stopped run's Resume belongs to the wings it ran
        self.wing_list.itemChanged.connect(self._on_wing_selection_changed)
        self.wing_list.currentItemChanged.connect(self._on_wing_item_selected)
        self.wing_list.itemDoubleClicked.connect(self._on_wing_item_double_clicked)
        layout.addWidget(self.wing_list)

        self.wing_category_note = QLabel("")
        self.wing_category_note.setWordWrap(True)
        set_role(self.wing_category_note, "note")
        set_status(self.wing_category_note, "warn")
        self.wing_category_note.setVisible(False)
        layout.addWidget(self.wing_category_note)
        
        # Buttons
        button_layout = QHBoxLayout()
        
        select_all_btn = QPushButton("Select All")
        select_all_btn.setIcon(CrowEyeIcons.add())
        select_all_btn.clicked.connect(self._select_all_wings)
        select_all_btn.setMaximumWidth(110)
        button_layout.addWidget(select_all_btn)

        deselect_all_btn = QPushButton("Deselect All")
        deselect_all_btn.setIcon(CrowEyeIcons.delete())
        deselect_all_btn.clicked.connect(self._deselect_all_wings)
        deselect_all_btn.setMaximumWidth(120)
        set_variant(select_all_btn, "ghost")
        set_variant(deselect_all_btn, "ghost")
        # The site's button font is uppercase and tracked: let the cap grow
        # to the label so "Select All" is not clipped to "SELECT AL".
        for b in (select_all_btn, deselect_all_btn):
            b.setMaximumWidth(max(b.maximumWidth(), b.sizeHint().width()))
        button_layout.addWidget(deselect_all_btn)

        self.open_in_creator_btn = QPushButton("Open in Wing Creator")
        self.open_in_creator_btn.setIcon(CrowEyeIcons.wing())
        self.open_in_creator_btn.setToolTip(
            "Choose this Wing's category in the Wing Creator; it cannot run without one")
        set_variant(self.open_in_creator_btn, "warning")
        self.open_in_creator_btn.clicked.connect(self._open_selected_in_creator)
        self.open_in_creator_btn.setVisible(False)
        button_layout.addWidget(self.open_in_creator_btn)

        self.show_all_wings_cb = QCheckBox("Show all")
        self.show_all_wings_cb.setChecked(False)
        self.show_all_wings_cb.setToolTip(
            "Also list Wings the selected engine does not run, greyed, with the engine each needs")
        self.show_all_wings_cb.toggled.connect(lambda _on: self._populate_wing_list(keep_checked=True))
        button_layout.addWidget(self.show_all_wings_cb)

        button_layout.addStretch()

        # Selected count label
        self.selected_count_label = QLabel("0/0 selected")
        self.selected_count_label.setFont(theme_font("ui", 13, QFont.Bold))
        set_status(self.selected_count_label, "info")
        button_layout.addWidget(self.selected_count_label)
        
        layout.addLayout(button_layout)
        
        group.setLayout(layout)
        return group
    
    def _create_output_section(self) -> QGroupBox:
        """Create output directory section"""
        group = QGroupBox("Output Settings")
        layout = QHBoxLayout()
        
        layout.addWidget(QLabel("Output Directory:"))
        
        self.output_dir_input = QLineEdit()
        self.output_dir_input.setPlaceholderText("Select output directory...")
        # No case loaded: the configs folder's output/ (per-user in the
        # installed app), never the working folder.
        from correlation_engine.config.config_manager import resolve_output_directory
        self.output_dir_input.setText(str(resolve_output_directory()))
        # a stopped run's Resume belongs to its output folder
        self.output_dir_input.textChanged.connect(self._drop_resume_plan)
        layout.addWidget(self.output_dir_input)
        
        browse_btn = QPushButton("Browse...")
        browse_btn.setIcon(CrowEyeIcons.folder())
        browse_btn.clicked.connect(self._browse_output_dir)
        set_variant(browse_btn, "ghost")
        layout.addWidget(browse_btn)

        group.setLayout(layout)
        return group
    
    def _create_control_section(self) -> QWidget:
        """Create compact execution control section (no group box)"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        
        # Execute button (compact). Play-triangle icon from the Crow-Eye
        # set for visual affordance — same icon swapped onto Resume later.
        from .crow_eye_icons import CrowEyeIcons
        self.execute_btn = QPushButton("RUN")
        self.execute_btn.setIcon(CrowEyeIcons.play())
        self.execute_btn.setEnabled(False)
        self.execute_btn.setMinimumHeight(35)
        set_variant(self.execute_btn, "primary")
        self.execute_btn.clicked.connect(self._start_execution)
        layout.addWidget(self.execute_btn)
        
        # Cancel button (compact)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setMinimumHeight(30)
        set_variant(self.cancel_btn, "danger")
        self.cancel_btn.clicked.connect(self._cancel_execution)
        layout.addWidget(self.cancel_btn)
        
        # Load Last Results button
        self.load_results_btn = QPushButton("Load Last Results")
        self.load_results_btn.setIcon(CrowEyeIcons.history())
        self.load_results_btn.setMinimumHeight(30)
        set_variant(self.load_results_btn, "ghost")
        self.load_results_btn.clicked.connect(self._load_last_results)
        layout.addWidget(self.load_results_btn)
        
        return widget
    
    def _create_progress_section(self) -> QWidget:
        """Create progress display section (no group box for maximum space)"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0) # No margins for maximum space
        layout.setSpacing(4)
        
        # Progress bar with enhanced styling. AnimatedProgressBar so the
        # indeterminate run-start phase sweeps instead of sitting static.
        self.progress_bar = AnimatedProgressBar(accent="#A5B4FC")
        self.progress_bar.setMinimum(0)
        self.progress_bar.setMaximum(100) # Start in determinate mode (not animated)
        self.progress_bar.setValue(0) # Empty bar
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("Ready")
        self.progress_bar.setMinimumHeight(24) # Slightly taller for better visibility
        self.progress_bar.setMaximumHeight(24)
        
        # Apply enhanced progress bar styling
        
        layout.addWidget(self.progress_bar)
        
        # Status label
        self.status_label = QLabel("Ready to execute")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setMaximumHeight(20) # Compact status
        self.status_label.setFont(theme_font("ui", 13, QFont.Bold))
        set_status(self.status_label, "info")
        layout.addWidget(self.status_label)
        
        # Terminal output (takes all remaining space): the loading dialog's
        # log well - site mono font, the same background and hairline.
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMinimumHeight(300)
        self.log_output.setFont(theme_font("mono", 12))
        self.log_output.setStyleSheet(log_view_sheet()
                                      + " QTextEdit { padding: 5px 5px 30px 5px; }")
        keep_style(self.log_output)
        # Set document margins for extra bottom space
        self.log_output.document().setDocumentMargin(8)
        layout.addWidget(self.log_output, stretch=1) # Terminal gets all stretch

        # Dedicated diagnostics panel below the log. The log stream above
        # scrolls fast under wing-by-wing progress; this fixed-height
        # QListWidget captures only diagnostic lines (lines starting with
        # bracketed tags like [WARN], [ERROR], [Rule pre-flight],
        # [Evidence accounting]) so the analyst doesn't lose them when
        # the log scrolls away. Same source, separate sink.
        self.diagnostics_group = QGroupBox("Diagnostics (filtered from log)")
        diag_layout = QVBoxLayout(self.diagnostics_group)
        diag_layout.setContentsMargins(8, 14, 8, 8)
        diag_layout.setSpacing(4)

        self.diagnostics_list = QListWidget()
        self.diagnostics_list.setFont(theme_font("mono", 12))
        self.diagnostics_list.setMaximumHeight(140)
        self.diagnostics_list.setAlternatingRowColors(True)
        diag_layout.addWidget(self.diagnostics_list)

        # Hide the whole group until at least one diagnostic line arrives;
        # keeps the Execution tab clean on healthy runs.
        self.diagnostics_group.setVisible(False)
        layout.addWidget(self.diagnostics_group, stretch=0)

        return widget

    # Diagnostic markers — any log line starting with one of these is
    # mirrored into the diagnostics panel for persistent visibility.
    # Bracketed text tags rather than unicode glyphs so log lines are
    # grep-friendly and copy-paste cleanly into reports.
    _DIAGNOSTIC_MARKERS = (
        "[WARN]",
        "[ERROR]",
        "[INFO]",
        "[Rule pre-flight]",
        "[Evidence accounting]",
    )

    def _on_log_message_for_diagnostics(self, message: str):
        """Sibling slot to the batched-log append. Filters log lines by
        the diagnostic-marker set and mirrors matches into the dedicated
        diagnostics panel. The first matching line also reveals the
        (initially hidden) Diagnostics group."""
        diag_list = getattr(self, 'diagnostics_list', None)
        if diag_list is None or not message:
            return
        lines = [ln.strip() for ln in str(message).splitlines()
                 if any(ln.strip().startswith(m) for m in self._DIAGNOSTIC_MARKERS)]
        if not lines:
            return
        # Collected and added in one go every 300 ms (an addItem and a scroll per line
        # competed with the progress bar during a run), and the list is capped.
        pending = getattr(self, '_diag_pending', None)
        if pending is None:
            pending = self._diag_pending = []
        pending.extend(lines)
        if not getattr(self, '_diag_flush_queued', False):
            self._diag_flush_queued = True
            QTimer.singleShot(300, self._flush_diagnostics)

    _DIAGNOSTICS_CAP = 500

    def _flush_diagnostics(self):
        self._diag_flush_queued = False
        diag_list = getattr(self, 'diagnostics_list', None)
        pending, self._diag_pending = getattr(self, '_diag_pending', None) or [], []
        if diag_list is None or not pending:
            return
        diag_list.addItems(pending[-self._DIAGNOSTICS_CAP:])
        extra = diag_list.count() - self._DIAGNOSTICS_CAP
        for _ in range(max(0, extra)):
            diag_list.takeItem(0)
        diag_group = getattr(self, 'diagnostics_group', None)
        if diag_group is not None and not diag_group.isVisible():
            diag_group.setVisible(True)
        diag_list.scrollToBottom()

    def clear_diagnostics_panel(self):
        """Reset the diagnostics list — called when a new pipeline run begins.
        Also re-hides the group so it stays out of the way until the next
        diagnostic arrives."""
        self._diag_pending = []                  # nothing from the last run arrives late
        diag_list = getattr(self, 'diagnostics_list', None)
        if diag_list is not None:
            diag_list.clear()
        diag_group = getattr(self, 'diagnostics_group', None)
        if diag_group is not None:
            diag_group.setVisible(False)
    
    def _create_engine_selection_section(self) -> QGroupBox:
        """Create engine selection section with integration features display"""
        from ..engine.engine_selector import EngineSelector
        
        group = QGroupBox("Correlation Engine")
        layout = QVBoxLayout()
        layout.setSpacing(4)
        
        # Engine dropdown with compare button
        engine_layout = QHBoxLayout()
        engine_layout.setSpacing(4)
        
        self.engine_combo = QComboBox()
        engines = EngineSelector.get_available_engines()
        
        for engine_data in engines:
            # Handle both old and new format for backward compatibility
            if len(engine_data) >= 7: # New format with integration features
                engine_type, name, desc, complexity, use_cases, supports_id_filter, integration_features = engine_data
            else: # Old format
                engine_type, name, desc, complexity, use_cases, supports_id_filter = engine_data
                integration_features = {}
            
            spec = engine_registry.get_spec(engine_type)
            if not spec.available:
                continue
            display_name = spec.selector_name

            # Add integration feature count to display
            feature_count = len(integration_features)
            self.engine_combo.addItem(engine_icon(engine_type),
                                      f"{display_name} ({complexity}) - {feature_count} features", engine_type)
        
        # Identity-Based is the default, resolved by NAME.
        #
        # This was `setCurrentIndex(1)` under a comment that already
        # contradicted itself ("index 1, but now index 0 since we removed
        # time_based"). The order of EngineSelector.get_available_engines() is
        # not a contract, and a positional default silently follows it.
        from ..engine.engine_selector import EngineType
        default_index = self.engine_combo.findData(EngineType.IDENTITY_BASED)
        self.engine_combo.setCurrentIndex(default_index if default_index >= 0 else 0)
        
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)
        engine_layout.addWidget(self.engine_combo, stretch=1)
        
        # Compare button (smaller)
        compare_btn = QPushButton("")
        compare_btn.setIcon(CrowEyeIcons.chart())
        compare_btn.setToolTip("Compare correlation engines and integration features")
        compare_btn.setMaximumWidth(40)
        compare_btn.clicked.connect(self._show_engine_comparison)
        engine_layout.addWidget(compare_btn)

        # Integration features button
        features_btn = QPushButton("")
        features_btn.setIcon(CrowEyeIcons.star())
        features_btn.setToolTip("View integration features for selected engine")
        features_btn.setMaximumWidth(40)
        features_btn.clicked.connect(self._show_integration_features)
        engine_layout.addWidget(features_btn)
        
        layout.addLayout(engine_layout)
        
        # Engine description (more compact)
        self.engine_description = QLabel()
        self.engine_description.setWordWrap(True)
        set_role(self.engine_description, "muted")
        self.engine_description.setMaximumHeight(40)
        layout.addWidget(self.engine_description)
        
        # Recommended for - hidden (kept for backward compatibility)
        self.engine_recommendations = QLabel()
        self.engine_recommendations.setVisible(False)
        
        # Integration features display - hidden (kept for backward compatibility)
        self.integration_features_label = QLabel()
        self.integration_features_label.setVisible(False)
        
        # Set initial description for Identity-Based engine (default)
        self._on_engine_changed(1)
        
        group.setLayout(layout)
        return group
    
    def _create_time_period_filter_section(self) -> QGroupBox:
        """Create time period filter section (compact for side-by-side layout)"""
        group = QGroupBox("Time Period Filter (Optional)")
        layout = QVBoxLayout()
        layout.setSpacing(4)
        
        # Info label at top
        info_label = QLabel("Every event is correlated. Tick Enable to limit the period.")
        set_role(info_label, "muted")
        layout.addWidget(info_label)
        
        # Start time (more compact)
        start_layout = QHBoxLayout()
        start_layout.setSpacing(4)
        start_layout.addWidget(QLabel("Start:"))
        self.start_datetime = QDateTimeEdit()
        self.start_datetime.setCalendarPopup(True)
        self.start_datetime.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.start_datetime.setDateTime(QDateTime.currentDateTime().addYears(-1))
        start_layout.addWidget(self.start_datetime, stretch=1)
        
        self.start_enabled = QCheckBox("Enable")
        # Off by default: a filter switched on silently drops every older event.
        self.start_enabled.setChecked(False)
        self.start_enabled.stateChanged.connect(lambda: self.start_datetime.setEnabled(self.start_enabled.isChecked()))
        # a stopped run's Resume belongs to its filters
        self.start_enabled.stateChanged.connect(self._drop_resume_plan)
        self.start_datetime.dateTimeChanged.connect(self._drop_resume_plan)
        self.start_datetime.setEnabled(False)
        start_layout.addWidget(self.start_enabled)
        
        layout.addLayout(start_layout)
        
        # End time (more compact)
        end_layout = QHBoxLayout()
        end_layout.setSpacing(4)
        end_layout.addWidget(QLabel("End:"))
        self.end_datetime = QDateTimeEdit()
        self.end_datetime.setCalendarPopup(True)
        self.end_datetime.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.end_datetime.setDateTime(QDateTime.currentDateTime())
        end_layout.addWidget(self.end_datetime, stretch=1)
        
        self.end_enabled = QCheckBox("Enable")
        self.end_enabled.setChecked(False)
        self.end_enabled.stateChanged.connect(lambda: self.end_datetime.setEnabled(self.end_enabled.isChecked()))
        self.end_enabled.stateChanged.connect(self._drop_resume_plan)
        self.end_datetime.dateTimeChanged.connect(self._drop_resume_plan)
        self.end_datetime.setEnabled(False)
        end_layout.addWidget(self.end_enabled)
        
        layout.addLayout(end_layout)
        
        group.setLayout(layout)
        return group
    
    def _create_identity_filter_section(self) -> QGroupBox:
        """Create identity filter section (Identity engine only)"""
        group = QGroupBox("Identity Filter (Identity Engine Only)")
        layout = QVBoxLayout()
        
        # Info label
        info_label = QLabel("Enter identities to search for (one per line). Supports wildcards (* and ?).")
        info_label.setWordWrap(True)
        set_role(info_label, "muted")
        layout.addWidget(info_label)
        
        # Identity input
        self.identity_filter_input = QTextEdit()
        self.identity_filter_input.setPlaceholderText(
            "Examples:\n"
            "chrome.exe\n"
            "C:\\Windows\\System32\\*.exe\n"
            "*malware*\n"
            "abc123def456..." # Hash example
        )
        self.identity_filter_input.setMaximumHeight(100)
        # a stopped run's Resume belongs to its filters
        self.identity_filter_input.textChanged.connect(self._drop_resume_plan)
        layout.addWidget(self.identity_filter_input)
        
        # Case sensitive checkbox
        self.case_sensitive_checkbox = QCheckBox("Case Sensitive")
        self.case_sensitive_checkbox.stateChanged.connect(self._drop_resume_plan)
        layout.addWidget(self.case_sensitive_checkbox)
        
        group.setLayout(layout)
        group.setVisible(False) # Hidden by default
        return group
    
    def display_pipeline_overview(self, pipeline_config: PipelineConfig):
        """
        Display pipeline summary.
        
        Args:
            pipeline_config: Pipeline configuration to display
        """
        self._open_log()
        # a stopped run's Resume belonged to the pipeline shown before
        self._drop_resume_plan()
        self.current_pipeline = pipeline_config
        
        # Update labels
        self.pipeline_name_label.setText(pipeline_config.pipeline_name)
        self.feather_count_label.setText(str(len(pipeline_config.feather_configs)))
        self.wing_count_label.setText(str(len(pipeline_config.wing_configs)))
        
        # Case info
        if pipeline_config.case_name:
            case_text = pipeline_config.case_name
            if pipeline_config.case_id:
                case_text += f" ({pipeline_config.case_id})"
            self.case_info_label.setText(case_text)
        else:
            self.case_info_label.setText("-")
        
        # Set output directory from pipeline config
        if pipeline_config.output_directory:
            self.output_dir_input.setText(pipeline_config.output_directory)

        # Show the engine the pipeline was saved with.
        #
        # The combo is built with a hardcoded setCurrentIndex(1) and nothing
        # ever moved it, while execute() does
        # `execution_pipeline.engine_type = self.engine_combo.currentData()`.
        # So loading a pipeline saved as `time_window_scanning` and pressing
        # RUN silently ran the identity engine instead: the selector always
        # said Identity-Based, and the selector wins.
        engine_type = getattr(pipeline_config, 'engine_type', None)
        if engine_type and engine_registry.is_known_engine_type(engine_type):
            # Saved pipelines may still say 'time_based'.
            engine_type = engine_registry.normalize_engine_type(engine_type)
        if engine_type and hasattr(self, 'engine_combo'):
            index = self.engine_combo.findData(engine_type)
            if index >= 0:
                blocked = self.engine_combo.blockSignals(True)
                self.engine_combo.setCurrentIndex(index)
                self.engine_combo.blockSignals(blocked)
                # Keep the description label in step with the new selection.
                try:
                    self._on_engine_changed(index)
                except Exception as e:
                    logger.warning(
                        "[ExecutionControl] Could not refresh engine "
                        "description: %s", e)
            else:
                logger.warning(
                    "[ExecutionControl] Pipeline names engine %r, which is not "
                    "in the selector; leaving the current selection alone",
                    engine_type)

        # Populate wing list
        self.wing_list.clear()

        if not pipeline_config.wing_configs:
            # No wings in pipeline - show message
            info_item = QListWidgetItem("[WARN] No Wings configured in this pipeline")
            info_item.setFlags(Qt.ItemIsEnabled) # Not selectable
            from ui.app_theme import STATUS_COLORS
            from PyQt5.QtGui import QColor
            info_item.setForeground(QColor(STATUS_COLORS["warn"]))
            self.wing_list.addItem(info_item)
            
            # Disable execute button
            self.execute_btn.setEnabled(False)
            
            self._batched_log.append_text("\n[WARN] Warning: No Wings configured in pipeline")
            self._batched_log.append_text("Please add Wings to the pipeline before executing.")
        else:
            self._populate_wing_list(keep_checked=False)

        # Update count once now that the list is populated (signal already
        # wired in _create_wing_selection_section, connected once at construction).
        if pipeline_config.wing_configs:
            self._update_selected_count()
        
        # Clear log
        self.log_output.clear()
        self._batched_log.append_text(f"Pipeline loaded: {pipeline_config.pipeline_name}")
        self._batched_log.append_text(f"Feathers: {len(pipeline_config.feather_configs)}")
        self._batched_log.append_text(f"Wings: {len(pipeline_config.wing_configs)}")
        self._batched_log.append_text(f"Output Directory: {pipeline_config.output_directory or 'output'}")
        self._batched_log.append_text("\nReady to execute.")
        self._batched_log.flush() # Flush immediately for user feedback
    
    def _output_dir_text(self) -> str:
        """The output folder typed in the field as an absolute path, or ""
        when the field is empty. A relative path is taken under the configs
        folder (resolve_output_directory), never the working folder."""
        text = self.output_dir_input.text().strip()
        if not text:
            return ""
        from correlation_engine.config.config_manager import resolve_output_directory
        return str(resolve_output_directory(text))

    def _browse_output_dir(self):
        """Browse for output directory"""
        directory = QFileDialog.getExistingDirectory(
            self,
            "Select Output Directory",
            self.output_dir_input.text()
        )
        
        if directory:
            self.output_dir_input.setText(directory)
    
    def _start_execution(self, resume_execution_id: int = None, resume=None):
        """Start correlation execution"""
        self._open_log()
        try:
            # logger.info("[ExecutionControl] _start_execution called")

            # A pipeline reads the case databases; not while Crow-Eye is
            # parsing or loading them (ui/busy_guard.py).
            busy = _crow_eye_busy()
            if busy:
                QMessageBox.information(
                    self,
                    "Crow-Eye is still working",
                    "Crow-Eye is still working: %s.\n\n"
                    "Run the pipeline once the data has finished parsing and "
                    "loading - correlating now could read half-written data." % busy
                )
                return

            if not self.current_pipeline:
                QMessageBox.warning(
                    self,
                    "No Pipeline",
                    "No pipeline loaded. Please load a pipeline first."
                )
                return
            
            # logger.info(f"[ExecutionControl] Current pipeline: {self.current_pipeline.pipeline_name}")
            
            # Get selected wings. A Resume continues the stopped run: its own
            # wings, in its order (the plan places them by position).
            if resume and resume.get('wing_configs'):
                selected_wings = list(resume['wing_configs'])
            else:
                selected_wings = self._get_selected_wings()
            # logger.info(f"[ExecutionControl] Selected wings: {len(selected_wings)}")
            
            if not selected_wings:
                QMessageBox.warning(
                    self,
                    "No Wings Selected",
                    "Please select at least one Wing to execute."
                )
                return

            # Every listed tickable Wing is one this engine runs (see
            # _populate_wing_list); the executor still records a SKIPPED row
            # with its reason for any Wing it will not run.

            # Get output directory
            output_dir = self._output_dir_text()
            # logger.info(f"[ExecutionControl] Output directory: {output_dir}")
            
            if not output_dir:
                QMessageBox.warning(
                    self,
                    "No Output Directory",
                    "Please specify an output directory."
                )
                return
            
            # Create output directory
            try:
                Path(output_dir).mkdir(parents=True, exist_ok=True)
                # logger.info(f"[ExecutionControl] Output directory created/verified")
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Directory Error",
                    f"Failed to create output directory:\n{str(e)}"
                )
                return
            
            # Disable execute button and change appearance
            self.execute_btn.setEnabled(False)
            self.execute_btn.setText(" Executing...")
            
            # Switch cancel button to executing mode
            self._switch_to_executing_mode()
            
            # Create a copy of pipeline config with only selected wings
            from copy import deepcopy
            # logger.info("[ExecutionControl] Creating execution pipeline copy...")
            execution_pipeline = deepcopy(self.current_pipeline)
            execution_pipeline.wing_configs = selected_wings
            # The case folder, for engines that read the case rather than
            # feathers (the Behavioural engine opens <case>/UBA). Not saved
            # with the pipeline.
            execution_pipeline.case_directory = getattr(self, 'case_directory', None)
            # logger.info(f"[ExecutionControl] Execution pipeline created with {len(selected_wings)} wings")
            
            # NEW: Apply engine selection and filters
            if hasattr(self, 'engine_combo'):
                engine_type = self.engine_combo.currentData()
                execution_pipeline.engine_type = engine_type
                logger.info(f"[ExecutionControl] Engine type selected: {engine_type}")
            else:
                logger.info(f"[ExecutionControl] WARNING: No engine_combo found!")
            
            # NEW: Apply time period filter
            if hasattr(self, 'start_enabled') and self.start_enabled.isChecked():
                execution_pipeline.time_period_start = self.start_datetime.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
                self._batched_log.append_text(f"Time Filter Start: {execution_pipeline.time_period_start}")
            else:
                execution_pipeline.time_period_start = None
            
            if hasattr(self, 'end_enabled') and self.end_enabled.isChecked():
                execution_pipeline.time_period_end = self.end_datetime.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
                self._batched_log.append_text(f"Time Filter End: {execution_pipeline.time_period_end}")
            else:
                execution_pipeline.time_period_end = None
            
            # Log if time filter is applied
            if execution_pipeline.time_period_start or execution_pipeline.time_period_end:
                self._batched_log.append_text(f"[OK] Time period filter enabled")
            
            # NEW: Apply identity filter
            if hasattr(self, 'identity_filter_input') and self.identity_filter_section.isVisible():
                identity_text = self.identity_filter_input.toPlainText().strip()
                if identity_text:
                    execution_pipeline.identity_filters = [line.strip() for line in identity_text.split('\n') if line.strip()]
                    execution_pipeline.identity_filter_case_sensitive = self.case_sensitive_checkbox.isChecked()
                    # logger.info(f"[ExecutionControl] Identity filters: {len(execution_pipeline.identity_filters)} patterns")
                else:
                    execution_pipeline.identity_filters = None
            else:
                execution_pipeline.identity_filters = None
            
            # Clear log. A new run writes to it again (the last one sealed it
            # after its final line), and its time starts now.
            self._log_sealed = False
            self._run_finished = False
            self._run_end = None
            self._run_ended_itself = False
            self._run_is_resume = bool(resume)
            self._run_end_status = None
            self._run_started_at = time.monotonic()
            self.log_output.clear()
            self._batched_log.append_text("Starting correlation execution...")
            self._batched_log.append_text(f"Output directory: {output_dir}")
            self._batched_log.append_text(f"Selected wings: {len(selected_wings)}/{len(self.current_pipeline.wing_configs)}")
            
            # List selected wings
            for wing in selected_wings:
                wing_name = getattr(wing, 'wing_name', 'Unknown Wing')
                self._batched_log.append_text(f" - {wing_name}")
            resume_line = self._resume_line(resume) if resume else None
            if resume_line:
                self._batched_log.append_text(resume_line)
            self._batched_log.append_text("")
            self._batched_log.flush() # Flush immediately for user feedback
            
            # Reset progress bar to indeterminate mode
            self.progress_bar.setMaximum(0) # Indeterminate - shows activity
            # moving again: a stopped or failed run before it left it still
            self._set_bar_animated(True)
            self._overall_fraction = 0.0           # the run's bar starts again (never moves back)
            self._run_wing = (1, 1)
            # each wing's share of the bar, by the feather data it reads
            try:
                self._wing_weights = _wing_bar_weights(self.current_pipeline, selected_wings, output_dir)
            except Exception as e:
                logger.info("The wings' shares of the bar were not sized (%s)", e)
                self._wing_weights = None
            self.progress_bar.setFormat("Correlation Engine Working...")
            self._last_progress_time = None # Reset throttling for new execution
            self.status_label.setText("Initializing...")
            
            # Start optimized heartbeat (Task 5). Clear any base format left
            # from a previous run so the idle "Working..." frames show
            # until the first real progress event arrives.
            self._heartbeat.clear_base_format()
            self._heartbeat.start()
            
            # Start event processing timer (Task 5) - increased to 150ms to further reduce UI blocking
            self._processing_timer.start(150) # Process queue every 150ms (increased from 100ms)
            
            # Start periodic trimming timer (Task 7)
            self._trimming_timer.start() # Check every 30 seconds
            
            # logger.info("[ExecutionControl] Creating worker thread...")
            
            # Create worker thread
            self.worker_thread = QThread()
            self.engine_wrapper = CorrelationEngineWrapper()
            self.engine_wrapper.moveToThread(self.worker_thread)
            
            # logger.info("[ExecutionControl] Setting pipeline on engine wrapper...")
            
            # Set pipeline (use filtered pipeline with only selected wings)
            self.engine_wrapper.set_pipeline(execution_pipeline, output_dir, selected_wings, resume_execution_id,
                                             resume_plan=resume)
            # a stopped run's plan is used once: by this Resume, or dropped by a new run
            self._resume_plan = None
            
            # Set progress handler for detailed progress display in log_output
            self.engine_wrapper.set_progress_handler(self._handle_progress_event)
            
            # logger.info("[ExecutionControl] Connecting signals...")
            
            # Connect signals with explicit Qt.QueuedConnection for async handling (Task 5)
            self.worker_thread.started.connect(self.engine_wrapper.run)
            self.engine_wrapper.progress_updated.connect(
                self._queue_progress_event, 
                Qt.QueuedConnection
            )
            self.engine_wrapper.anchor_progress_updated.connect(
                self._queue_progress_event,
                Qt.QueuedConnection
            )
            self.engine_wrapper.phase_progress.connect(
                self._update_phase_progress,
                Qt.QueuedConnection
            )
            self.engine_wrapper.wing_completed.connect(
                self._on_wing_completed,
                Qt.QueuedConnection
            )
            self.engine_wrapper.log_message.connect(
                self._on_run_log,
                Qt.QueuedConnection
            )
            # Sibling sink for the dedicated diagnostics panel; receives
            # the same stream and self-filters to diagnostic lines.
            self.engine_wrapper.log_message.connect(
                self._on_log_message_for_diagnostics,
                Qt.QueuedConnection
            )
            self.engine_wrapper.execution_completed.connect(
                self._on_execution_completed,
                Qt.QueuedConnection
            )
            self.engine_wrapper.execution_failed.connect(
                self._on_execution_failed,
                Qt.QueuedConnection
            )
            self.engine_wrapper.execution_completed.connect(self.worker_thread.quit)
            self.engine_wrapper.execution_failed.connect(self.worker_thread.quit)
            self.worker_thread.finished.connect(self._cleanup_thread)
            
            # logger.info("[ExecutionControl] Starting worker thread...")
            
            # The worker lowers the switch interval for the run and puts it
            # back when it ends; a worker killed by terminate() never does, so
            # the window remembers it too (_restore_switch_interval).
            self._switch_interval_before = sys.getswitchinterval()
            # The identity engine turns the cyclic collector off while a wing
            # runs and back on in a finally - which a terminate() never runs
            # (_restore_gc).
            self._gc_enabled_before = gc.isenabled()

            # Start thread
            self.worker_thread.start()
            # Held while the pipeline runs, so Crow-Eye will not start a parse
            # or switch case underneath it. Released when the thread stops.
            _mark_crow_eye_busy("Correlation Engine pipeline", self.worker_thread)
            
            # logger.info("[ExecutionControl] Worker thread started successfully")
            
            # Emit signal
            self.execution_started.emit()
            
        except Exception as e:
            import traceback
            error_msg = f"Failed to start execution:\n{str(e)}\n\nTraceback:\n{traceback.format_exc()}"
            # logger.info(f"[ExecutionControl] EXCEPTION in _start_execution: {error_msg}")
            QMessageBox.critical(
                self,
                "Execution Error",
                error_msg
            )
            # Re-enable button
            self.execute_btn.setEnabled(True)
            self.execute_btn.setText("RUN")
            self.cancel_btn.setEnabled(False)
    
    def _cancel_execution(self):
        """Handle pause/resume functionality."""
        # By the window's state, not the button's text: the test was
        # startswith("") - an icon stripped from the string - which is true
        # of every text, so Resume stopped instead of resuming (the
        # re-review)
        if getattr(self, '_resume_offered', False):
            self._resume_execution()
        else:
            self._pause_execution()
    
    def _pause_execution(self):
        """Pause execution and save partial results."""
        if getattr(self, '_run_finished', False):
            # the run has already ended (its completion or failure handled):
            # Stop has nothing left to stop
            return
        if self.worker_thread and self.worker_thread.isRunning():
            # Switch to cancelling mode immediately for visual feedback (Requirement 8.3)
            self._switch_to_cancelling_mode()
            # The run's wrapper, kept: the worker's own end (its finished
            # signal, delivered below) runs _cleanup_thread, which drops it
            wrapper = self.engine_wrapper

            # Request graceful shutdown
            if self.engine_wrapper:
                self._batched_log.append_text("\nCancelling execution - saving partial results...")
                self._batched_log.flush() # Flush immediately for user feedback
                self.status_label.setText("Cancelling...") # Requirement 8.3
                
                # Set cancellation flag on wrapper immediately (Requirement 8.1)
                self.engine_wrapper.cancel()
                
                # Give it time to save partial results. The engine checks the
                # flag between read batches, identities and semantic-mapping
                # chunks, then saves the run's statistics and totals - which
                # takes longer than the 15 s this used to allow, so a run
                # stopped in the semantic phase was killed mid-save and left
                # with no statistics at all. Wait for it (the window stays
                # responsive meanwhile); terminate() only as a last resort
                # (killing a thread mid-write can corrupt the results DB).
                self.worker_thread.quit()
                if not self._wait_for_worker(self.CANCEL_WAIT_SECONDS):
                    self._batched_log.append_text("[WARN] Force terminating execution...")
                    self._batched_log.flush()
                    self.worker_thread.terminate()
                    self.worker_thread.wait()
                    # a killed run never ends its steps: their tickers stop here
                    _halt_step_tickers()
                    # nor its wing's finally: the collector comes back here
                    self._restore_gc()
            else:
                self.worker_thread.quit()
                self.worker_thread.wait()

            # The worker has stopped. What it posted last - its wing's line,
            # log lines, the bar - is delivered now, before the stop lines:
            # it used to land after "Stopped:" and the seal (the review's F2).
            QCoreApplication.sendPostedEvents()
            ended = getattr(self, '_run_end', None)
            if ended == 'completed' or (ended == 'failed' and getattr(self, '_run_ended_itself', False)):
                # Stop was clicked as the run completed, and its completion
                # has now run: that is the run's end. The results load once,
                # the log, status and button all say so, and the completed
                # run's summaries are not marked cancelled.
                self._run_ended_before_the_stop()
                return
            # A failure after the Stop (the worker failed while it stopped)
            # hides nothing: the wings it saved still open, Resume is still
            # offered (the re-review)
            failed = ended == 'failed'
            # what it queued last is shown before the cancellation lines, not
            # emptied away by the cleanup
            self._drain_event_queue()

            self._batched_log.append_text("Execution cancelled by user")
            self._batched_log.flush() # Flush immediately for user feedback

            # Clean up resources (Requirement 8.5)
            self._cleanup_after_cancellation()

            # The wings the run got through, saved before it stopped: their
            # results open, marked CANCELLED, instead of nothing at all.
            # what a Resume needs, read before the summaries are marked
            # cancelled below
            resume_plan = self._resume_plan_from(wrapper)
            stopped_summary = self._stopped_run_summary(wrapper)

            self._cleanup_thread()

            if stopped_summary is not None:
                self._batched_log.append_text("[OK] Partial results have been saved to database")
                self._batched_log.flush()
                self._on_execution_completed(stopped_summary)
                # _on_execution_completed resets the button; a stopped run
                # can still be resumed - unless its plan has no wing left to
                # run (without a plan, Resume looks for paused runs)
                if resume_plan is None or self._plan_has_work(resume_plan):
                    self._resume_plan = resume_plan
                    self._switch_to_resume_mode()
                if failed:
                    apply_status_to_label(self.status_label, "WARN",
                                          "Stopped after an error - the saved wings are loading, "
                                          "marked CANCELLED; Resume continues the run")
            else:
                # Nothing saved (no wing reached its results): said so, and
                # that is the run's last line (the review's F5)
                self._batched_log.append_text(self._final_run_line({}, stopped=True, saved=False))
                self._batched_log.flush()
                self._log_sealed = True
                self._run_finished = True
                self._show_bar_stopped()
                self._switch_to_cancel_mode()
                if failed:
                    apply_status_to_label(self.status_label, "ERROR", "Execution failed after Stop - nothing was saved")
                else:
                    apply_status_to_label(self.status_label, "WARN", "Stopped - nothing was saved")

    # How long Stop waits for the run to stop by itself and save what it has.
    CANCEL_WAIT_SECONDS = 180

    def _wait_for_worker(self, seconds):
        """Wait up to `seconds` for the worker thread to end, keeping the window
        responsive. True if it ended."""
        import time as _time
        from PyQt5.QtWidgets import QApplication
        deadline = _time.monotonic() + seconds
        while _time.monotonic() < deadline:
            # processEvents() can run _cleanup_thread, which sets worker_thread
            # to None once the run has ended: that is a worker that ended.
            worker = self.worker_thread
            if worker is None or worker.wait(100):
                return True
            QApplication.processEvents()
        worker = self.worker_thread
        return worker is None or worker.wait(0)

    @staticmethod
    def _resume_plan_from(wrapper):
        """What a Resume of the run this window stopped needs, from its
        wrapper (_resume_plan_from_summaries)."""
        return ExecutionControlWidget._resume_plan_from_summaries(
            list(getattr(wrapper, 'selected_wings', None) or []),
            getattr(wrapper, '_wing_summaries', None) or [],
            getattr(getattr(wrapper, 'pipeline_config', None), 'run_group_id', None))

    @staticmethod
    def _resume_plan_from_summaries(wings, summaries, run_group_id):
        """What a Resume of a stopped run needs: its wings, the ones it
        finished (not run again; their summaries), the wing it stopped in,
        the run group. A wing is its place in the run and its id, so two
        wings that share an id or a name stay two; a summary's place is its
        wing_index. None when no wing got anywhere."""
        wings = list(wings or [])
        done, stopped = [], None
        for s in summaries or []:
            if not isinstance(s, dict):
                continue
            i = s.get('wing_index')
            if not (isinstance(i, int) and 0 < i <= len(wings)):
                continue
            place = {'position': i, 'key': _wing_key(wings[i - 1]), 'execution_id': s.get('execution_id')}
            not_run = bool(s.get('skipped_wings')) and not s.get('wings_executed')
            if s.get('failed_wings'):
                continue                                   # failed: runs again
            if s.get('cancelled') and not not_run:
                stopped = place
            elif s.get('execution_id') or not_run:
                # a copy: the stop marks the run's summaries cancelled
                done.append(dict(place, summary=dict(s)))
        if not done and stopped is None:
            return None
        return {'wing_configs': wings, 'done': done, 'stopped': stopped, 'run_group_id': run_group_id}

    def _resume_plan_from_database(self, db_path, execution_id, wings):
        """What a Resume of a paused execution in the results database needs
        (D152-CEBAR3): the plan of _resume_plan_from_summaries, from what the
        paused run's group lists (read_run_group_wings) - its finished wings
        are done, not run again; the paused and failed ones run again from
        their start. A listed wing is placed among the wings ticked by its
        id and which of the Wings sharing that id it is, not by its place
        in the earlier list, which may have changed. The paused execution
        is superseded as its wing runs again."""
        import sqlite3
        from .results_viewer import read_run_group_wings
        group = None
        try:
            # a network share's path too: else the group is not read and the
            # Resume runs every wing ticked again
            from utils.evidence_db import file_uri
            conn = sqlite3.connect(file_uri(db_path) + "?mode=ro", uri=True)
            try:
                row = conn.execute("SELECT run_group_id FROM executions WHERE execution_id = ?",
                                   (execution_id,)).fetchone()
                group = row[0] if row and row[0] else None
            finally:
                conn.close()
        except Exception as e:
            logger.info("Resume: the paused run's group was not read (%s)", e)
        wings = list(wings or [])
        plan = None
        if group:
            slots, seen = {}, {}
            for i, w in enumerate(wings, start=1):
                k = _wing_key(w)
                seen[k] = seen.get(k, 0) + 1
                slots[(k, seen[k])] = i
            summaries = []
            listed = read_run_group_wings(str(db_path), group)
            for ws in listed:
                i = slots.get((str(ws.get('wing_id') or ws.get('wing_name') or ''),
                               ws.get('run_occurrence') or 1))
                if i is None:
                    continue                               # not ticked: not this Resume's
                s = dict(ws, wing_index=i)
                if ws.get('failed'):
                    s['failed_wings'] = [{'wing_name': ws.get('wing_name'), 'error': ws.get('failure')}]
                elif (ws.get('cancelled') or ws.get('incomplete')
                      or str(ws.get('row_status') or '').upper() in ('PAUSED', 'CANCELLED')):
                    s['cancelled'] = True
                summaries.append(s)
            plan = self._resume_plan_from_summaries(wings, summaries, group)
        if plan is None:
            plan = {'wing_configs': wings, 'done': [], 'stopped': None, 'run_group_id': group}
        plan['supersede_executions'] = [execution_id]
        return plan

    def _resume_stopped_run(self, plan):
        """Resume the run this window stopped, with its wings: the ones it
        finished are not run again; the wing it stopped (or failed) in runs
        again from its start, its partial run marked SUPERSEDED; then the
        rest."""
        if not self._plan_has_work(plan):
            # nothing left to run: not a run at all
            self._resume_plan = None
            self._switch_to_cancel_mode()
            return
        self._switch_to_cancel_mode()
        self._start_execution(resume=plan)

    @staticmethod
    def _resume_line(plan):
        """The one line naming what a Resume runs, or None (no plan wings)."""
        wings = list(plan.get('wing_configs') or [])
        if not wings:
            return None
        done = {d.get('position') for d in plan.get('done') or [] if isinstance(d, dict)}
        name = lambda w: str(getattr(w, 'wing_name', None) or getattr(w, 'wing_id', None) or 'unnamed wing')
        runs = [name(w) for i, w in enumerate(wings, start=1) if i not in done]
        kept = [name(w) for i, w in enumerate(wings, start=1) if i in done]
        line = "[RESUME] Resume runs: " + (", ".join(runs) or "nothing")
        if kept:
            line += "; finished before the stop, not run again: " + ", ".join(kept)
        return line

    def _on_wing_selection_changed(self, _item=None):
        """The wings ticked changed: a stopped run's Resume is dropped once
        they are no longer the wings that run ran (a Wing redrawn or
        restyled changes nothing)."""
        plan = getattr(self, '_resume_plan', None)
        if not plan or not plan.get('wing_configs'):
            return
        ticked = [_wing_key(w) for w in self._get_selected_wings() if w is not None]
        if ticked != [_wing_key(w) for w in plan['wing_configs']]:
            self._drop_resume_plan()

    def _drop_resume_plan(self, *_args):
        """A stopped run's Resume belongs to its pipeline, output folder,
        engine, wings and filters: when one of them changes, the plan is
        dropped and Resume is no longer offered."""
        self._resume_plan = None
        if getattr(self, '_resume_offered', False):
            worker = getattr(self, 'worker_thread', None)
            if worker is None or not worker.isRunning():
                self._switch_to_cancel_mode()

    def _run_ended_before_the_stop(self):
        """A Stop that came as the run completed: the run's own end stands -
        its thread cleaned up, the button back to normal, its end status shown
        again (the stop had set "Cancelling...")."""
        self._cleanup_thread()
        self._switch_to_cancel_mode()
        end = getattr(self, '_run_end_status', None)
        if end:
            apply_status_to_label(self.status_label, end[0], end[1])

    def _set_bar_animated(self, on):
        """The bar's moving sweep on or off. AnimatedProgressBar stops it by
        itself only at its maximum: a stopped or failed run's bar, left short
        of it, kept sweeping as if the run still worked (D152-CEBAR4)."""
        try:
            self.progress_bar.setAnimated(bool(on))
        except AttributeError:
            pass

    def _show_bar_stopped(self, text="Stopped"):
        """The bar after a stop that saved nothing, or a run that raised:
        determinate (no busy animation), where it stood, marked `text`."""
        bar = self.progress_bar
        self._set_bar_animated(False)
        try:
            if self._progress_anim.state() == self._progress_anim.Running:
                self._progress_anim.stop()
        except Exception:
            pass
        maximum, value = bar.maximum(), bar.value()
        shown = int(round(100.0 * value / maximum)) if maximum > 0 else 0
        bar.setUpdatesEnabled(False)
        try:
            bar.setRange(0, 100)
            bar.setValue(max(0, min(100, shown)))
        finally:
            bar.setUpdatesEnabled(True)
        bar.setFormat(text)

    def _stopped_run_summary(self, wrapper=None):
        """The completion summary of a run stopped after it saved something:
        the wings it ran, marked cancelled. None when nothing was saved."""
        if wrapper is None:
            wrapper = self.engine_wrapper
        wings = [w for w in (getattr(wrapper, '_wing_summaries', None) or [])
                 if isinstance(w, dict) and w.get('execution_id')]
        if not wings:
            return None
        for w in wings:
            w['cancelled'] = True
        last = wings[-1]
        return {
            'pipeline_name': getattr(getattr(wrapper, 'pipeline_config', None), 'pipeline_name', None),
            'total_wings_executed': len(wings),
            'total_matches_all_wings': sum(w.get('total_matches', 0) or 0 for w in wings),
            'execution_times': [w.get('execution_time', 0) for w in wings],
            'wing_summaries': wings,
            'execution_complete': False,
            'cancelled': True,
            'execution_id': last.get('execution_id'),
            'database_path': last.get('database_path'),
            'engine_type': last.get('engine_type', 'identity_based'),
            'run_group_id': last.get('run_group_id'),
        }
    
    def _resume_execution(self):
        """Resume paused execution."""
        self._open_log()
        plan = getattr(self, '_resume_plan', None)
        if plan:
            try:
                self._resume_stopped_run(plan)
            except Exception as e:
                QMessageBox.critical(self, "Resume Failed", f"Failed to resume execution:\n{str(e)}")
                self._switch_to_cancel_mode()
            return
        try:
            # Check for paused executions in current output directory
            output_dir = self._output_dir_text()
            if not output_dir:
                QMessageBox.warning(self, "No Output Directory", 
                                  "Please select an output directory first.")
                return
            
            # Get paused executions
            from ..engine.database_persistence import ResultsDatabase
            db_path = Path(output_dir) / "correlation_results.db"
            
            if not db_path.exists():
                QMessageBox.information(self, "No Database Found", 
                                      "No correlation database found in the selected output directory.")
                self._switch_to_cancel_mode()
                return
            
            with ResultsDatabase(str(db_path)) as db:
                paused_executions = db.get_paused_executions()
            
            if not paused_executions:
                QMessageBox.information(self, "No Paused Executions", 
                                      "No paused executions found in the selected output directory.")
                self._switch_to_cancel_mode()
                return
            
            # If multiple paused executions, let user choose
            if len(paused_executions) > 1:
                execution_names = []
                for exec_data in paused_executions:
                    progress = exec_data.get('progress_details', {})
                    percentage = progress.get('percentage_complete', 0)
                    execution_names.append(f"{exec_data['wing_name']} - {percentage:.1f}% complete")
                
                choice, ok = QInputDialog.getItem(
                    self, "Select Execution to Resume", 
                    "Multiple paused executions found:", 
                    execution_names, 0, False
                )
                
                if not ok:
                    return
                
                selected_index = execution_names.index(choice)
                selected_execution = paused_executions[selected_index]
            else:
                selected_execution = paused_executions[0]
            
            # Resume the selected execution
            execution_id = selected_execution['execution_id']
            progress = selected_execution.get('progress_details', {})
            
            self._batched_log.append_text(f"\n[INFO] Resuming paused execution ID: {execution_id} "
                                          f"({progress.get('percentage_complete', 0):.1f}% complete when paused)")
            self._batched_log.append_text(" Its wing runs again from its start; the paused partial run "
                                          f"({selected_execution['total_matches']:,} matches) is kept, superseded")
            self._batched_log.flush() # Flush immediately for user feedback
            
            # Switch back to cancel mode and run, in the paused run's group,
            # the wings it did not finish, from their start: the paused
            # partial run (and each wing's earlier rows there) is marked
            # SUPERSEDED as its wing runs again, never left beside it; the
            # wings it finished are not run again (D152-CEBAR3)
            plan = self._resume_plan_from_database(db_path, execution_id, self._get_selected_wings())
            if not self._plan_has_work(plan):
                self._batched_log.append_text("[RESUME] Nothing to resume: every wing ticked finished "
                                              "in that run")
                self._batched_log.flush()
                self._switch_to_cancel_mode()
                return
            self._switch_to_cancel_mode()
            self._start_execution(resume_execution_id=execution_id, resume=plan)
            
        except Exception as e:
            QMessageBox.critical(self, "Resume Failed", f"Failed to resume execution:\n{str(e)}")
            self._switch_to_cancel_mode()
    
    def _switch_to_resume_mode(self):
        """Switch cancel button to resume mode with enhanced styling."""
        from .crow_eye_icons import CrowEyeIcons
        self.cancel_btn.setText("Resume")
        self.cancel_btn.setIcon(CrowEyeIcons.play())
        restyle(self.cancel_btn, "primary")
        self.cancel_btn.setEnabled(True)
        self._resume_offered = True
        self.cancel_btn.setToolTip("Resume paused execution from where it left off")
    
    def _switch_to_cancel_mode(self):
        """Switch resume button back to cancel mode with enhanced styling."""
        self._resume_offered = False
        self.cancel_btn.setText("Cancel")
        restyle(self.cancel_btn, "danger")
        self.cancel_btn.setEnabled(False) # Will be enabled when execution starts
        self.cancel_btn.setToolTip("Cancel execution and save partial results")
    
    def _switch_to_pausing_mode(self):
        """Switch button to pausing mode with animated styling."""
        self._resume_offered = False
        self.cancel_btn.setText("Pausing...")
        restyle(self.cancel_btn, "warning")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setToolTip("Pausing execution and saving partial results...")
    
    def _switch_to_cancelling_mode(self):
        """Switch button to cancelling mode with animated styling (Requirement 8.3)."""
        self._resume_offered = False
        self.cancel_btn.setText("Cancelling...")
        restyle(self.cancel_btn, "warning")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setToolTip("Cancelling execution and saving partial results...")
    
    def _switch_to_executing_mode(self):
        """Switch button to executing mode with enhanced styling."""
        self._resume_offered = False
        self.cancel_btn.setText("Cancel")
        restyle(self.cancel_btn, "danger")
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setToolTip("Cancel execution and save partial results")
    
    def _update_progress(self, wing_index: int, total_wings: int, status: str):
        """Update progress indicators - simplified"""
        try:
            # Validate inputs
            if not isinstance(wing_index, (int, float)) or not isinstance(total_wings, (int, float)):
                logger.error(f"Invalid progress values: wing_index={wing_index}, total_wings={total_wings}")
                return
            
            if not isinstance(status, str):
                logger.error(f"Invalid status type: {type(status)}")
                status = str(status) # Try to convert
            
            # The run's place: wing N of M. The bar shows the whole run (see
            # _update_anchor_progress), so a new wing starts where the last one ended.
            #
            # `wing_index` is the number of wings already done - 0 for
            # "Executing Wing 1 of 3", M for "All wings executed" - which is
            # also what the log line below shows. It was read as the 1-based
            # wing being run, so wing 2 was placed on wing 1 (the bar stood
            # still through it) and every later wing ran one behind
            # (D152-CEBAR review).
            total = max(1, int(total_wings))
            done = min(max(0, int(wing_index)), total)
            self._run_wing = (min(done + 1, total), total)
            self._advance_overall(self._run_fraction(done + 1, total, 0.0))
            self.status_label.setText(status)
            # Use the improved _append_to_log method for consistent scrolling
            self._append_to_log(f"[{wing_index}/{total_wings}] {status}")
        except Exception as e:
            logger.error(f"Error updating progress: {e}", exc_info=True)
            # Continue processing - don't crash the UI
    
    def _update_phase_progress(self, done: int, total: int, label: str, wing_fraction: float = -1.0):
        """The engine's current phase on the bar and the status line.

        `wing_fraction` (0-1, or negative when unknown) is how far through the
        whole wing this point of the phase is. Without it every phase was
        taken as the whole wing, so reading the first feather carried the bar
        to 97% and it stood there for the rest of the wing."""
        if getattr(self, '_run_finished', False):
            # a late phase event (queued as the run ended) never moves the
            # bar the run's end has set
            return
        try:
            placed = wing_fraction is not None and wing_fraction >= 0
            if total > 0:
                self._update_anchor_progress(done, total, wing_fraction if placed else None)
            elif placed:
                # A step that cannot count (D152-CEBAR3): placed by its time,
                # `done` is the seconds it has run.
                self._place_in_wing(wing_fraction, label)
                self.status_label.setText(f"{label}: {int(done) // 60}:{int(done) % 60:02d} elapsed")
                return
            pct = (done / total * 100.0) if total else 0.0
            self.status_label.setText(f"{label}: {done:,} / {total:,} ({pct:.0f}%)")
        except Exception as e:
            logger.error(f"Error showing phase progress: {e}", exc_info=True)

    def _place_in_wing(self, wing_fraction, label):
        """The bar at `wing_fraction` of the current wing, the step's name on it."""
        wi, tw = getattr(self, '_run_wing', (1, 1))
        in_wing = min(max(float(wing_fraction), 0.0), 1.0)
        self._advance_overall(self._run_fraction(wi, tw, 0.97 * in_wing))
        base = (f"Wing {wi} of {tw} - " if tw > 1 else "") + str(label)
        if self._heartbeat is not None:
            self._heartbeat.set_base_format(base)
        else:
            self.progress_bar.setFormat(base)

    _OVERALL_SCALE = 1000

    def _run_fraction(self, wing, total_wings, in_wing):
        """How far through the run (0-1) a point `in_wing` (0-1) of wing
        `wing` (1-based; total_wings + 1 is the run's end) is: by the wings'
        shares of the bar (_wing_bar_weights), else equal shares."""
        total = max(1, int(total_wings))
        weights = getattr(self, '_wing_weights', None)
        in_wing = min(max(float(in_wing), 0.0), 1.0)
        if not weights or len(weights) != total:
            return min(1.0, ((wing - 1) + in_wing) / total)
        done = max(0, min(int(wing) - 1, total))
        here = weights[done] if done < total else 0.0
        return min(1.0, sum(weights[:done]) + here * in_wing)

    def _advance_overall(self, fraction):
        """Move the run's bar forward to `fraction` of the whole run (0-1); never back."""
        try:
            fraction = min(max(float(fraction), 0.0), 1.0)
            if fraction < getattr(self, '_overall_fraction', 0.0):
                return
            self._overall_fraction = fraction
            if self.progress_bar.maximum() != self._OVERALL_SCALE:
                self.progress_bar.setRange(0, self._OVERALL_SCALE)
                self.progress_bar.setValue(0)
            target = int(fraction * self._OVERALL_SCALE)
            if self._progress_anim.state() == self._progress_anim.Running:
                self._progress_anim.stop()
            self._progress_anim.setStartValue(self.progress_bar.value())
            self._progress_anim.setEndValue(target)
            self._progress_anim.start()
        except Exception as e:
            logger.error(f"Error moving the run's progress bar: {e}", exc_info=True)

    def _update_anchor_progress(self, anchor_index: int, total_anchors: int, wing_fraction=None):
        """
        Update progress bar based on anchor processing.
        Shows actual progress with percentage and lets the heartbeat animate
        a spinner suffix between events so the bar never appears frozen.
        `wing_fraction`, when the engine gives it, places the bar within the
        wing; the counts and percentage in the text stay the phase's own.
        """
        try:
            # Validate inputs
            if not isinstance(anchor_index, (int, float)) or not isinstance(total_anchors, (int, float)):
                logger.error(f"Invalid anchor progress values: anchor_index={anchor_index}, total_anchors={total_anchors}")
                return

            if total_anchors > 0:
                # One scale for the whole run. The bar's maximum used to follow each
                # phase's own total, so it rescaled and dropped back for every feather
                # and phase, and stood still between them (2026-11-01: "the loading bar
                # freezes or lags"). Now: finished wings + this wing's fraction, never
                # backwards; the phase and its counts are in the text.
                wi, tw = getattr(self, '_run_wing', (1, 1))
                frac = min(max(anchor_index / total_anchors, 0.0), 1.0)
                in_wing = frac if wing_fraction is None else min(max(float(wing_fraction), 0.0), 1.0)
                self._advance_overall(self._run_fraction(wi, tw, 0.97 * in_wing))

                percentage = frac * 100
                base = (f"Wing {wi} of {tw} - " if tw > 1 else "") + \
                       f"{anchor_index:,}/{total_anchors:,} ({percentage:.0f}%)"
                # Heartbeat owns the format string so the spinner suffix
                # keeps animating between progress events; setting the
                # base here updates immediately without overwriting the
                # animation on the next heartbeat tick.
                if self._heartbeat is not None:
                    self._heartbeat.set_base_format(base)
                else:
                    self.progress_bar.setFormat(base)
                self.status_label.setText(f"Processing... {anchor_index:,} items processed")
                # NOTE: Do NOT call QApplication.processEvents() here.
                # This handler is invoked via QueuedConnection on the main thread.
                # The Qt event loop will repaint naturally without manual forcing.
        except Exception as e:
            logger.error(f"Error updating anchor progress: {e}", exc_info=True)
            # Continue processing - don't crash the UI
    
    def _on_wing_completed(self, summary: dict):
        """Handle individual wing completion - emit signal for parent to create separate tab"""
        try:
            # Validate summary structure
            if not isinstance(summary, dict):
                logger.error(f"Invalid summary type: {type(summary)}")
                return
            
            wing_name = summary.get('wing_name', 'Unknown Wing')
            wing_index = summary.get('wing_index', 0)
            total_wings = summary.get('total_wings', 1)
            total_matches = summary.get('total_matches', 0)
            
            # The wing's one line (D152-CEBAR3): a stopped wing read "Wing
            # completed", three times over (this, the wrapper's own line and
            # the main window's print).
            failed = [f for f in summary.get('failed_wings') or [] if isinstance(f, dict)]
            if failed:
                self._batched_log.append_text(
                    f"\n[FAIL] Wing {wing_index}/{total_wings} failed: {wing_name} - "
                    f"{failed[0].get('error') or 'failed'} ({total_matches or 0:,} matches saved, marked FAILED)")
            elif summary.get('cancelled'):
                self._batched_log.append_text(
                    f"\n[STOPPED] Wing {wing_index}/{total_wings} stopped: {wing_name} - "
                    f"cancelled, partial results saved ({total_matches or 0:,} matches)")
            else:
                self._batched_log.append_text(
                    f"\n[OK] Wing {wing_index}/{total_wings} completed: {wing_name} - "
                    f"{total_matches or 0:,} matches")
            self._batched_log.flush() # Flush immediately for user feedback
            
            # Emit signal for parent widget to create separate result tab
            self.wing_completed.emit(summary)
        except Exception as e:
            logger.error(f"Error handling wing completion: {e}", exc_info=True)
            # Continue processing - don't crash the UI
    
    @staticmethod
    def _wings_ran(summary):
        """The wings a run actually ran: its wing summaries (the wrapper
        leaves out a wing the engine did not run), else its count."""
        ran = summary.get('wing_summaries')
        if isinstance(ran, list):
            return len(ran)
        try:
            return int(summary.get('total_wings_executed') or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _skipped_wing_names(summary):
        names = []
        for skip in summary.get('skipped_wings') or []:
            if not isinstance(skip, dict):
                continue
            name = str(skip.get('wing_name') or skip.get('wing_id') or 'unnamed wing')
            if name not in names:
                names.append(name)
        return names

    def _final_run_line(self, summary, stopped=False, saved=True, failed=None):
        """'Completed: 11,785 matches across 1 wing(s) in 39 min 36 s', or
        'Stopped: ... saved across ...' for a stopped run, or 'Stopped:
        nothing saved after ...' when it saved nothing. The wings counted are
        those that ran; the ones not run are named after them."""
        try:
            matches = int(summary.get('total_matches_all_wings') or 0)
        except (TypeError, ValueError):
            matches = 0
        wings = self._wings_ran(summary)
        skipped = self._skipped_wing_names(summary)
        not_run = f"; not run: {', '.join(skipped)}" if skipped else ""
        started = getattr(self, '_run_started_at', None)
        if started is not None:
            seconds = time.monotonic() - started
        else:
            try:
                seconds = sum(float(t or 0) for t in summary.get('execution_times') or [])
            except (TypeError, ValueError):
                seconds = 0.0
        took = _format_run_time(seconds)
        if stopped and not saved:
            return f"Stopped: nothing saved after {took}"
        if stopped:
            return f"Stopped: {matches:,} matches saved across {wings} wing(s) in {took}{not_run}"
        if failed:
            names = ", ".join(str(f.get('wing_name') or f.get('wing_id') or 'a wing') for f in failed)
            return f"Failed: {matches:,} matches saved across {wings} wing(s) in {took}; failed: {names}{not_run}"
        return f"Completed: {matches:,} matches across {wings} wing(s) in {took}{not_run}"

    def _seal_batched_log(self):
        """The Execution log's writer keeps the seal too: once the run's last
        line is written, a line sent to it - a wing's line posted late, the
        stop's own lines - goes to the app log (the review's F2). A new run,
        a resume, a pipeline or results load opens the log again."""
        log = self._batched_log
        if log is None or getattr(log, '_crow_eye_sealed_writer', False):
            return
        write = log.append_text

        def append_text(text, *args, **kwargs):
            if getattr(self, '_log_sealed', False):
                logger.info("[after the run] %s", text)
                return None
            return write(text, *args, **kwargs)

        log.append_text = append_text
        log._crow_eye_sealed_writer = True

    def _open_log(self):
        """Lines written from now on belong in the Execution log again."""
        self._log_sealed = False

    def _run_log_takes(self, text, level=logging.INFO):
        """Whether a line printed to stdout (or sent by the run) belongs in the
        Execution log. A debug-level line never does: the app log at debug
        level. Nor does anything after the run's last line ("Completed: ..."):
        the app log, so that line stays the last (D152-CEBAR3)."""
        if _is_debug_line(text):
            logger.debug(text)
            return False
        if getattr(self, '_log_sealed', False):
            logger.log(level, "[after the run] %s", text)
            return False
        return True

    def _on_run_log(self, text):
        """The run's log lines (the worker's log_message) into the log."""
        if self._run_log_takes(text):
            self._batched_log.append_text(text)

    def _on_execution_completed(self, summary: dict):
        """Handle execution completion - all wings finished"""
        # What the run queued last ("[3/3] All wings executed successfully")
        # reaches the log before the timer stops and cleanup empties the queue.
        self._drain_event_queue()
        try:
            # Stop the value-interpolation animation before we slam to 100;
            # otherwise the in-flight animation can fight the final setValue.
            if self._progress_anim.state() == self._progress_anim.Running:
                self._progress_anim.stop()

            # Stop processing timer and heartbeat (Task 6)
            if self._processing_timer.isActive():
                self._processing_timer.stop()
            
            if self._heartbeat:
                self._heartbeat.stop()
            
            # Validate summary structure
            if not isinstance(summary, dict):
                logger.error(f"Invalid summary type: {type(summary)}")
                summary = {} # Use empty dict as fallback
            
            stopped = bool(summary.get('cancelled'))
            # a wing that failed inside the engine: the run reads failed - its
            # log, status and Resume - while what it saved still opens
            failed = [] if stopped else [f for f in summary.get('failed_wings') or [] if isinstance(f, dict)]
            self._run_finished = True
            self._run_end = 'stopped' if stopped else ('failed' if failed else 'completed')
            self._run_ended_itself = True

            # Set to determinate mode: full for a run that ended; a stopped
            # or failed run's bar stays where the run got to (the build #6
            # test: a Stop in Wing 1 of 11 filled the bar)
            if self._progress_anim.state() == self._progress_anim.Running:
                self._progress_anim.stop()
            reached = 100
            if stopped or failed:
                try:
                    top = max(1, int(self.progress_bar.maximum()))
                    reached = max(0, min(100, int(round(100.0 * self.progress_bar.value() / top))))
                except (TypeError, ValueError, ZeroDivisionError):
                    reached = 0
            # Back from the run's 0-1000 scale to 0-100 in one frame: QProgressBar
            # resets (and repaints, synchronously) a value left outside its new
            # range, which flashed an empty bar between 97% and 100%.
            self.progress_bar.setUpdatesEnabled(False)
            try:
                self.progress_bar.setMaximum(100)
                self.progress_bar.setValue(reached)
            finally:
                self.progress_bar.setUpdatesEnabled(True)
            self.progress_bar.setFormat("Stopped" if stopped else ("Failed" if failed else "Complete"))
            if stopped or failed:
                self._set_bar_animated(False)       # still: the run is not working
            skipped = summary.get('skipped_wings') or []
            if stopped:
                end = ("WARN", "Stopped - the saved results are loading, marked CANCELLED")
            elif failed:
                names = ", ".join(str(f.get('wing_name') or f.get('wing_id') or 'a wing') for f in failed)
                end = ("ERROR", f"Execution failed: {names} failed - the saved results are loading")
            elif skipped:
                more = f" (+{len(skipped) - 1} more, see log)" if len(skipped) > 1 else ""
                end = ("WARN", f"{skipped[0].get('reason', '')}{more}")
            elif summary.get('error_logged'):
                # every wing saved, then the run raised: complete, and the
                # status says the error is in the log
                end = ("WARN", "All wings executed - an error after the last wing is in the log")
            else:
                end = ("OK", "All wings executed successfully")
            apply_status_to_label(self.status_label, *end)
            self._run_end_status = end
            
            # Reset button to default state
            self._switch_to_cancel_mode()
            
            # Log summary using batched log (Task 5)
            if self._batched_log:
                self._batched_log.append_text("\n" + "=" * 60)
                # a Stop is the analyst's, not the run completing
                self._batched_log.append_text("EXECUTION FAILED" if failed else (
                    "RUN STOPPED" if stopped else "ALL WINGS EXECUTION COMPLETE"))
                self._batched_log.append_text("=" * 60)
                for f in failed:
                    self._batched_log.append_text(f"[FAIL] {f.get('wing_name') or f.get('wing_id')}: "
                                                  f"{f.get('error') or 'failed'}")
                self._batched_log.append_text(f"Pipeline: {summary.get('pipeline_name', 'Unknown')}")
                self._batched_log.append_text(
                    f"{'Wings saved' if stopped else 'Total Wings Executed'}: {self._wings_ran(summary)}")
                for skip in summary.get('skipped_wings') or []:
                    self._batched_log.append_text(f"[WARN] Not run: {skip.get('reason', '')}")
                # The run's last line (D152-CEBAR3), and it stays the last:
                # what is printed after it (the results loading) goes to the
                # app log, not here (_run_log_takes).
                self._batched_log.append_text(self._final_run_line(summary, stopped, failed=failed))
                self._batched_log.flush() # Force immediate display
            self._log_sealed = True
            if failed:
                # Resume runs the failed wings again (and any not reached)
                self._offer_resume_after_failure()
            
            # Show the completion notice WITHOUT blocking, then start the
            # results loading.
            #
            # `QMessageBox.information(...)` runs its own event loop, and the
            # emit below is what makes the Results Viewer build. So the viewer
            # did not start loading when the run ended - it started when the
            # analyst got round to clicking OK, with nothing on screen saying
            # the results were waiting on a click.
            #
            # Order matters: show() returns immediately, so the notice still
            # appears the moment the run finishes and the results load
            # underneath it. Emitting first would put the notice AFTER the load.
            # The box is kept on self because Python dropping the last
            # reference destroys the window.
            self._completion_box = QMessageBox(self)
            self._completion_box.setIcon(QMessageBox.Information)
            if failed:
                self._completion_box.setIcon(QMessageBox.Warning)
                self._completion_box.setWindowTitle("Execution Failed")
                self._completion_box.setText(
                    f"Wing(s) failed: {', '.join(str(f.get('wing_name') or '') for f in failed)}.\n\n"
                    f"What the run saved is loading into the results; a failed wing is marked FAILED. "
                    f"Resume runs it again.")
            elif stopped:
                self._completion_box.setWindowTitle("Execution Stopped")
                self._completion_box.setText(
                    f"The run was stopped.\n\n"
                    f"Wings saved: {self._wings_ran(summary)}\n\n"
                    f"What it saved is loading into the results, marked CANCELLED. "
                    f"Resume continues the run."
                )
            else:
                self._completion_box.setWindowTitle("Execution Complete")
                self._completion_box.setText(
                    f"All wings executed successfully!\n\n"
                    f"Total Wings: {self._wings_ran(summary)}\n\n"
                    f"Results are loading into their tabs."
                )
            self._completion_box.setStandardButtons(QMessageBox.Ok)
            self._completion_box.setWindowModality(Qt.NonModal)
            self._completion_box.setAttribute(Qt.WA_DeleteOnClose)
            self._completion_box.show()

            # Emit signal for parent widget - this is what builds the results
            self.execution_completed.emit(summary)
        except Exception as e:
            logger.error(f"Error handling execution completion: {e}", exc_info=True)
            # Still try to clean up
            try:
                if self._processing_timer.isActive():
                    self._processing_timer.stop()
                if self._heartbeat:
                    self._heartbeat.stop()
                if self._progress_anim.state() == self._progress_anim.Running:
                    self._progress_anim.stop()
            except Exception as e:
                pass

    def _on_execution_failed(self, error_message: str):
        """Handle execution failure"""
        self._drain_event_queue()   # the wing it failed in is still shown first
        # Stop processing timer and heartbeat (Task 6)
        if self._processing_timer.isActive():
            self._processing_timer.stop()

        if self._heartbeat:
            self._heartbeat.stop()
        if self._progress_anim.state() == self._progress_anim.Running:
            self._progress_anim.stop()
        # where the run got to, marked Failed - not left on its last wing's
        # text, nor filled
        self._show_bar_stopped("Failed")

        apply_status_to_label(self.status_label, "ERROR", "Execution failed")
        self._run_finished = True
        self._run_end = 'failed'
        self._run_end_status = ("ERROR", "Execution failed")
        
        # Reset button to default state
        self._switch_to_cancel_mode()
        
        # Log error using batched log (Task 5)
        if self._batched_log:
            self._batched_log.append_text("\n" + "=" * 60)
            self._batched_log.append_text("EXECUTION FAILED")
            self._batched_log.append_text("=" * 60)
            self._batched_log.append_text(f"Error: {error_message}")
            self._batched_log.flush() # Force immediate display

        # A run that failed (not at a Stop, which offers its own): Resume is
        # offered with what it got through. The wing it failed in kept its
        # earlier partial run - superseded only once a rerun saves.
        if self._offer_resume_after_failure(completed_if_nothing_left=True,
                                            error=error_message) == 'completed':
            # every wing had saved: the run's end is its completion
            return
        
        QMessageBox.critical(
            self,
            "Execution Failed",
            f"Correlation execution failed:\n\n{error_message}"
        )
    
    @staticmethod
    def _plan_has_work(plan):
        """True when a Resume of the plan has a wing to run."""
        if not plan:
            return False
        wings = plan.get('wing_configs')
        if not wings:
            return True                                    # the database-only Resume
        done = {d.get('position') for d in plan.get('done') or [] if isinstance(d, dict)}
        return any(i not in done for i in range(1, len(wings) + 1))

    def _offer_resume_after_failure(self, completed_if_nothing_left=False, error=None):
        """After a run that failed - a wing failed inside the engine, or the
        run raised - Resume is offered when it has a wing to run. When every
        wing had finished (it failed after the last one saved), there is
        nothing to resume: the run is complete and its results open."""
        wrapper = self.engine_wrapper
        if wrapper is None or getattr(wrapper, '_cancelled', False):
            return
        plan = self._resume_plan_from(wrapper)
        if plan is None:
            return
        if self._plan_has_work(plan):
            self._resume_plan = plan
            self._switch_to_resume_mode()
            if self._batched_log and not getattr(self, '_log_sealed', False):
                self._batched_log.append_text("Resume is offered: the wings not finished run from their start")
                self._batched_log.flush()
            return
        if completed_if_nothing_left:
            self._log_sealed = False
            self._on_execution_completed(self._completion_from(wrapper, error=error))
            return 'completed'

    @staticmethod
    def _completion_from(wrapper, error=None):
        """The completion summary of a run whose wings all saved, from its
        wrapper's wing summaries (as the worker sends it); `error`, what the
        run raised after them, is named in its status."""
        wings = [w for w in (getattr(wrapper, '_wing_summaries', None) or []) if isinstance(w, dict)]
        ran = [w for w in wings if not (w.get('skipped_wings') and not w.get('wings_executed'))]
        last = ran[-1] if ran else (wings[-1] if wings else {})
        return {
            'pipeline_name': getattr(getattr(wrapper, 'pipeline_config', None), 'pipeline_name', None),
            'total_wings_executed': len(wings),
            'total_matches_all_wings': sum(w.get('total_matches', 0) or 0 for w in wings),
            'execution_times': [w.get('execution_time', 0) for w in wings],
            'wing_summaries': ran,
            'skipped_wings': [s for w in wings for s in (w.get('skipped_wings') or [])],
            'execution_complete': True,
            'execution_id': last.get('execution_id'),
            'database_path': last.get('database_path'),
            'engine_type': last.get('engine_type', 'identity_based'),
            'run_group_id': getattr(getattr(wrapper, 'pipeline_config', None), 'run_group_id', None),
            'error_logged': str(error) if error else None,
        }

    def _restore_switch_interval(self):
        """Put back the switch interval the run started with, if it is still
        the run's (_RUN_SWITCH_INTERVAL_S). The worker restores it itself when
        it ends; a worker killed by terminate() after CANCEL_WAIT_SECONDS never
        runs that, which left the whole session at 1 ms."""
        before = getattr(self, '_switch_interval_before', None)
        self._switch_interval_before = None
        if before is None:
            return
        try:
            if abs(sys.getswitchinterval() - _RUN_SWITCH_INTERVAL_S) < 1e-9:
                sys.setswitchinterval(before)
        except (ValueError, TypeError):
            pass

    def _restore_gc(self):
        """Turn the cyclic garbage collector back on if it was on when the
        run started. The identity engine turns it off for each wing and puts
        it back in a finally; a worker killed by terminate() after
        CANCEL_WAIT_SECONDS never runs that, which left the collector off for
        the rest of the session (D152-FREEZE)."""
        before = getattr(self, '_gc_enabled_before', None)
        self._gc_enabled_before = None
        if before and not gc.isenabled():
            gc.enable()

    def _cleanup_thread(self):
        """Cleanup worker thread"""
        self._restore_switch_interval()
        self._restore_gc()
        # the run has ended: a step it left ticking (a failed or killed run)
        # moves the bar no more
        _halt_step_tickers()
        # Stop processing timer and heartbeat (Task 5)
        if self._processing_timer.isActive():
            self._processing_timer.stop()

        if self._heartbeat:
            self._heartbeat.stop()
        if self._progress_anim.state() == self._progress_anim.Running:
            self._progress_anim.stop()
        
        # Stop trimming timer (Task 7)
        if self._trimming_timer.isActive():
            self._trimming_timer.stop()
        
        # The run's last progress events are applied before the queue is
        # emptied - at a Stop, the worker's finished signal runs this before
        # the stop drains the queue (the re-review's low note). Not after the
        # run's end: completion has already drained it and set the bar to its
        # end, which a late event must not move.
        if not getattr(self, '_run_finished', False):
            self._drain_event_queue()
        # Clear event queue (Task 5)
        self._event_queue.clear()
        
        # Clear progress message buffer (Task 12)
        if hasattr(self, '_progress_message_buffer'):
            self._progress_message_buffer.clear()
        
        # Flush any remaining batched log messages (Task 7)
        if self._batched_log:
            self._batched_log.flush()
            # Force scroll to bottom to show completion message
            self._batched_log.force_scroll_to_bottom()
        
        self.execute_btn.setEnabled(True)
        self.execute_btn.setText("RUN")
        
        # Reset cancel button to default state if not already in resume mode
        if not getattr(self, '_resume_offered', False):
            self._switch_to_cancel_mode()
        
        if self.worker_thread:
            self.worker_thread.deleteLater()
            self.worker_thread = None
        
        if self.engine_wrapper:
            self.engine_wrapper.deleteLater()
            self.engine_wrapper = None
    
    def _cleanup_after_cancellation(self):
        """
        Clean up resources after cancellation and re-enable controls (Requirement 8.5).
        This is called immediately after cancellation to ensure UI is responsive.
        """
        self._restore_switch_interval()
        self._restore_gc()
        # Stop all timers
        if self._processing_timer.isActive():
            self._processing_timer.stop()

        if self._heartbeat:
            self._heartbeat.stop()
        if self._progress_anim.state() == self._progress_anim.Running:
            self._progress_anim.stop()
        
        if self._trimming_timer.isActive():
            self._trimming_timer.stop()
        
        # Clear event queue and buffers
        self._event_queue.clear()
        
        if hasattr(self, '_progress_message_buffer'):
            self._progress_message_buffer.clear()
        
        # Flush any remaining batched log messages
        if self._batched_log:
            self._batched_log.flush()
        
        # Re-enable controls (Requirement 8.5)
        self.execute_btn.setEnabled(True)
        self.execute_btn.setText("RUN")
        
        # Update status
        self.status_label.setText("Execution cancelled")
        
        # Switch to resume mode to allow resuming from where we left off
        self._switch_to_resume_mode()
    
    def _queue_progress_event(self, *args):
        """
        Queue progress event instead of processing immediately.
        
        This method enqueues progress events for batch processing to prevent
        UI thread blocking during high-frequency progress updates.
        
        Args:
            *args: Variable arguments from progress signal
        """
        try:
            event = {'args': args, 'timestamp': time.time()}
            self._event_queue.enqueue(event)
        except Exception as e:
            logger.error(f"Error queuing progress event: {e}", exc_info=True)
            # Continue processing - don't let one bad event break everything
    
    def _drain_event_queue(self):
        """Apply every progress event still queued, now, ignoring the throttle.

        The run's last events - "[3/3] All wings executed successfully" above
        all - are queued a few ms before the run ends. Completion, failure and
        Stop then stop _processing_timer and empty the queue, so they were
        never shown. Each of those paths drains the queue first."""
        try:
            for _ in range(1000):                   # 30 a batch; never loops forever
                if self._event_queue.size() <= 0:
                    break
                self._process_event_queue(force=True)
        except Exception as e:
            logger.error(f"Error draining the progress event queue: {e}", exc_info=True)

    def _process_event_queue(self, force=False):
        """
        Process batched events from queue.

        This method is called by the processing timer to handle queued progress
        events in batches, applying throttling to limit UI update frequency.
        force=True skips the throttle (_drain_event_queue).
        """
        try:
            queue_size = self._event_queue.size()
            
            # Log queue size for debugging (only when queue has events)
            if queue_size > 0:
                logger.debug(f"Processing event queue: size={queue_size}, dropped={self._event_queue.get_dropped_count()}")
            
            # Adaptive throttling based on queue size
            interval = self._progress_throttler.get_adaptive_interval(queue_size)
            
            if not force and not self._progress_throttler.should_update():
                return

            # Process up to 30 events per iteration (reduced from 50 to minimize UI blocking even further)
            events = self._event_queue.dequeue_batch(max_count=30)
            
            if events:
                # The most recent event of EACH kind: a wing-status event and
                # an anchor event arriving in the same batch used to keep only
                # the last one, so "Executing Wing 1 of 3" never showed.
                #
                # In arrival order, though: an anchor event queued BEFORE the
                # batch's latest wing status belongs to the wing before it -
                # applied after the status, wing N's final 1/1 put the bar at
                # 97% of wing N+1 (D152-CEBAR review). Those are dropped; the
                # status already places the bar where that wing ended.
                latest = {}
                for event in events:
                    if not isinstance(event, dict) or 'args' not in event:
                        logger.error(f"Invalid progress event: {event!r}")
                        continue
                    args = event.get('args', ())
                    if len(args) == 3:
                        latest.pop(2, None)
                    latest[len(args)] = args
                for size in (3, 2):
                    args = latest.get(size)
                    if args is None:
                        continue
                    try:
                        if size == 3:
                            # progress_updated (wing_index, total_wings, status)
                            self._update_progress(*args)
                        else:
                            # anchor_progress_updated (anchor_index, total_anchors)
                            self._update_anchor_progress(*args)
                    except Exception as e:
                        logger.error(f"Error processing progress event: {e}", exc_info=True)
        except Exception as e:
            logger.error(f"Error in event queue processing: {e}", exc_info=True)
            # Continue processing - don't crash the UI thread
    
    def _periodic_trim_check(self):
        """
        Periodically check and trim log output to prevent memory issues.
        
        This method is called by the trimming timer to ensure the log widget
        doesn't grow unbounded during long-running executions.
        """
        try:
            if self._batched_log:
                self._batched_log.trim_to_size(max_lines=10000)
        except Exception as e:
            logger.error(f"Error during periodic trim check: {e}", exc_info=True)
            # Continue processing - don't crash the UI
    
    def _append_to_log(self, message: str):
        """
        Append message to log output with auto-scroll.
        This method handles all progress and log messages.
        
        Args:
            message: Message to append
        """
        # Skip empty or whitespace-only messages to prevent empty lines
        if message and message.strip():
            if not self._run_log_takes(message):
                return
            # Store message in memory-bounded buffer (Task 12)
            if hasattr(self, '_progress_message_buffer'):
                self._progress_message_buffer.add_message(message)
            
            # Through the batched log: an insert, a repaint() and a 10 ms timer for
            # EVERY progress line kept the GUI thread too busy to move the progress
            # bar during a run (2026-11-01).
            batched = getattr(self, '_batched_log', None)
            if batched is not None:
                batched.append_text(message)
                return
            cursor = self.log_output.textCursor()
            cursor.movePosition(cursor.End)
            cursor.insertText(message + '\n')
            self.log_output.setTextCursor(cursor)
            self.log_output.ensureCursorVisible()
    
    def _scroll_to_bottom(self):
        """Scroll the log output to the bottom"""
        # Move cursor to end of document first
        cursor = self.log_output.textCursor()
        cursor.movePosition(cursor.End)
        self.log_output.setTextCursor(cursor)
        
        # Force scroll to bottom using scrollbar
        scrollbar = self.log_output.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        
        # Ensure the cursor is visible
        self.log_output.ensureCursorVisible()
        
        # Force a repaint to ensure scrolling happens immediately
        self.log_output.repaint()
        
        # Additional safety: Use QTimer for a final scroll check
        # This handles edge cases where the scrollbar maximum changes after text insertion
        QTimer.singleShot(10, self._final_scroll_check)
    
    def _final_scroll_check(self):
        """Final scroll check to ensure we're at the bottom"""
        scrollbar = self.log_output.verticalScrollBar()
        if scrollbar.value() < scrollbar.maximum():
            scrollbar.setValue(scrollbar.maximum())
    
    def _load_last_results(self):
        """Load results from database using enhanced loader dialog with robust error handling."""
        self._open_log()
        output_dir = self._output_dir_text()
        
        if not output_dir:
            QMessageBox.warning(
                self,
                "No Output Directory",
                "Please specify an output directory first."
            )
            return
        
        output_path = Path(output_dir)
        
        # Check if output directory exists
        if not output_path.exists():
            QMessageBox.warning(
                self,
                "Directory Not Found",
                f"Output directory does not exist:\n{output_dir}\n\n"
                "Please run a correlation first or select a different output directory."
            )
            return
        
        db_file = output_path / "correlation_results.db"
        
        # Check if database file exists
        if not db_file.exists():
            QMessageBox.warning(
                self,
                "No Database Found",
                f"No results database found in:\n{output_dir}\n\n"
                "Please run a correlation first or select a different output directory."
            )
            return
        
        try:
            # Import and show the enhanced database loader dialog
            from .database_results_loader import DatabaseResultsLoaderDialog
            
            # Verify database is accessible before opening dialog
            try:
                from ..engine.database_persistence import ResultsDatabase
                with ResultsDatabase(str(db_file)) as db:
                    # Quick check to see if database has any executions
                    latest_id = db.get_latest_execution_id()
                    if not latest_id:
                        QMessageBox.information(
                            self,
                            "No Results Found",
                            f"The database exists but contains no execution results:\n{db_file}\n\n"
                            "Please run a correlation first."
                        )
                        return
            except Exception as db_error:
                QMessageBox.critical(
                    self,
                    "Database Error",
                    f"Failed to access database:\n{db_file}\n\n"
                    f"Error: {str(db_error)}\n\n"
                    "The database may be corrupted or in use by another process."
                )
                return
            
            # Database is valid, show the loader dialog
            dialog = DatabaseResultsLoaderDialog(self, str(db_file))
            
            if dialog.exec_() == QDialog.Accepted:
                selected_executions = dialog.get_selected_executions()
                
                if selected_executions:
                    self._batched_log.append_text(f"\nLoading {len(selected_executions)} execution(s)...")
                    
                    for db_path, execution_id, engine_type in selected_executions:
                        self._batched_log.append_text(f" • Execution {execution_id} ({engine_type})")
                    
                    self._batched_log.flush() # Flush immediately for user feedback
                    
                    # Emit signal to load results in main window
                    self.load_results_requested.emit({
                        'selected_executions': selected_executions,
                        'output_dir': output_dir
                    })
                else:
                    self._batched_log.append_text("\n[WARN] No executions selected")
                    self._batched_log.flush()
            
        except ImportError as e:
            QMessageBox.critical(
                self,
                "Import Error",
                f"Failed to import database loader:\n\n{str(e)}\n\n"
                "This may indicate a missing dependency or installation issue."
            )
            import traceback
            traceback.print_exc()
        except Exception as e:
            QMessageBox.critical(
                self,
                "Error Loading Results",
                f"Failed to load results:\n\n{str(e)}\n\n"
                "Check the console for detailed error information."
            )
            import traceback
            traceback.print_exc()
    
    @staticmethod
    def _widest_wing_index(wing_configs) -> int:
        """Which wing starts ticked: the one with the most feathers.

        Ties go to the earlier wing in pipeline order - USB and Lateral
        Movement both declare 8 - so the default is the same every time the
        pipeline is loaded rather than an accident of iteration.

        Returns -1 when there are no wings, which ticks nothing.
        """
        widest_index, widest_count = -1, -1
        for index, wing_config in enumerate(wing_configs or []):
            count = len(getattr(wing_config, 'feathers', None) or [])
            if count > widest_count:
                widest_index, widest_count = index, count
        return widest_index

    _KIND_ROLE = Qt.UserRole + 1

    def _runnable_items(self):
        return [self.wing_list.item(i) for i in range(self.wing_list.count())
                if self.wing_list.item(i).data(self._KIND_ROLE) == 'run']

    def _select_all_wings(self):
        """Select every Wing the selected engine runs"""
        for item in self._runnable_items():
            item.setCheckState(Qt.Checked)
        self._update_selected_count()

    def _deselect_all_wings(self):
        """Deselect all wings"""
        for item in self._runnable_items():
            item.setCheckState(Qt.Unchecked)
        self._update_selected_count()

    def _update_selected_count(self):
        """Update the selected count label (of the Wings this engine runs)"""
        runnable = self._runnable_items()
        selected_count = sum(1 for item in runnable if item.checkState() == Qt.Checked)
        self.selected_count_label.setText(f"{selected_count}/{len(runnable)} selected")

    def _current_engine_type(self):
        engine_type = self.engine_combo.currentData() if hasattr(self, 'engine_combo') else None
        return engine_type or engine_registry.IDENTITY_BASED

    def _populate_wing_list(self, keep_checked=True):
        """Fill the wing list for the selected engine.

        Tickable: the Wings this engine runs. Always listed, not tickable: Wings
        of this engine's category it still refuses (a Time Wing carrying
        advanced rules) and uncategorised Wings, under "Needs a category".
        With Show all: every other Wing, greyed, naming the engine it needs.
        The tooltip of a Wing that will not run is engine_registry's reason,
        the same text the run log and the SKIPPED row carry.
        """
        pipeline = self.current_pipeline
        if pipeline is None or not hasattr(self, 'wing_list'):
            return
        from PyQt5.QtGui import QColor
        from ui.app_theme import STATUS_COLORS

        previously_checked = None
        if keep_checked:
            previously_checked = {
                getattr(item.data(Qt.UserRole), 'wing_id', None)
                for item in self._runnable_items() if item.checkState() == Qt.Checked}

        engine_type = self._current_engine_type()
        spec = engine_registry.get_spec(engine_type)
        runnable, refused, uncategorised, others = [], [], [], []
        for wing_config in pipeline.wing_configs or []:
            ok, reason = engine_registry.check_wing(wing_config, engine_type)
            category = engine_registry.wing_category_of(wing_config)
            if ok:
                runnable.append(wing_config)
            elif category is None:
                uncategorised.append((wing_config, reason))
            elif category == spec.wing_category:
                refused.append((wing_config, reason))
            else:
                others.append((wing_config, reason))

        blocked = self.wing_list.blockSignals(True)
        self.wing_list.clear()
        muted = QColor("#64748B")

        def header(text):
            item = QListWidgetItem(text)
            item.setFlags(Qt.ItemIsEnabled)
            item.setData(self._KIND_ROLE, 'header')
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            item.setForeground(QColor(STATUS_COLORS["warn"]) if 'category' in text
                               else muted)
            self.wing_list.addItem(item)

        def feather_text(wing_config):
            if engine_registry.wing_category_of(wing_config) == WING_CATEGORY_BEHAVIOUR:
                # A Behaviour Wing names no feathers: say what it watches for.
                n = len(getattr(wing_config, 'steps', None) or [])
                if n < 2:
                    return f"{n} step{'s' if n != 1 else ''}"
                order = "in order" if getattr(wing_config, 'ordered', True) else "any order"
                return f"{n} steps, {order}"
            n = len(getattr(wing_config, 'feathers', None) or [])
            return f"{n} feather{'s' if n != 1 else ''}"

        default_index = self._widest_wing_index(runnable)
        if previously_checked is not None and not any(
                getattr(w, 'wing_id', None) in previously_checked for w in runnable):
            # Another engine was chosen: none of the ticked Wings is offered
            # any more, so start again from the widest one.
            previously_checked = None
        for index, wing_config in enumerate(runnable):
            item = QListWidgetItem(f"{engine_registry.wing_display_name(wing_config)} "
                                   f"({feather_text(wing_config)})")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            if previously_checked is not None:
                checked = getattr(wing_config, 'wing_id', None) in previously_checked
            else:
                checked = index == default_index
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            item.setData(Qt.UserRole, wing_config)
            item.setData(self._KIND_ROLE, 'run')
            item.setIcon(wing_icon(wing_config))
            item.setToolTip(f"{wing_category_label(getattr(wing_config, 'wing_category', None))} - "
                            f"runs on the {spec.display_name}")
            self.wing_list.addItem(item)

        for wing_config, reason in refused:
            item = QListWidgetItem(f"{engine_registry.wing_display_name(wing_config)}  -  "
                                   f"cannot run: has advanced rules")
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            item.setForeground(QColor(STATUS_COLORS["warn"]))
            item.setData(Qt.UserRole, wing_config)
            item.setData(self._KIND_ROLE, 'refused')
            item.setIcon(wing_icon(wing_config))
            item.setToolTip(reason)
            self.wing_list.addItem(item)

        if uncategorised:
            header(f"Needs a category ({len(uncategorised)})")
            for wing_config, reason in uncategorised:
                item = QListWidgetItem(f"{engine_registry.wing_display_name(wing_config)}  -  "
                                       f"open in the Wing Creator to choose a category")
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                item.setForeground(QColor(STATUS_COLORS["warn"]))
                item.setIcon(wing_icon(None))  # the wing alone: no engine yet
                item.setData(Qt.UserRole, wing_config)
                item.setData(self._KIND_ROLE, 'needs_category')
                item.setToolTip(reason)
                self.wing_list.addItem(item)

        if others and self.show_all_wings_cb.isChecked():
            header(f"Other engines ({len(others)})")
            for wing_config, reason in others:
                item = QListWidgetItem(f"{engine_registry.wing_display_name(wing_config)}  -  "
                                       f"{engine_registry.needed_engine_label(wing_config)}")
                item.setFlags(Qt.ItemIsSelectable)  # greyed: not enabled, not tickable
                item.setForeground(muted)
                item.setData(Qt.UserRole, wing_config)
                item.setData(self._KIND_ROLE, 'other')
                item.setIcon(wing_icon(wing_config))  # greyed with the row
                item.setToolTip(reason)
                self.wing_list.addItem(item)
        self.wing_list.blockSignals(blocked)

        notes = []
        if uncategorised:
            notes.append(f"{len(uncategorised)} Wing{'s' if len(uncategorised) != 1 else ''} "
                         f"need{'s' if len(uncategorised) == 1 else ''} a category and will not run: "
                         f"select one and Open in Wing Creator.")
        if refused:
            notes.append(f"{len(refused)} Time Wing{'s' if len(refused) != 1 else ''} carr"
                         f"{'ies' if len(refused) == 1 else 'y'} advanced rules and will not run "
                         f"on the {spec.display_name}.")
        if others and not self.show_all_wings_cb.isChecked():
            notes.append(f"{len(others)} Wing{'s' if len(others) != 1 else ''} of other engines "
                         f"hidden (Show all).")
        self.wing_category_note.setText(" ".join(notes))
        self.wing_category_note.setVisible(bool(notes))
        self.execute_btn.setEnabled(bool(runnable))
        self._update_selected_count()
        self._on_wing_item_selected(self.wing_list.currentItem(), None)

    def _on_wing_item_selected(self, current, _previous=None):
        kind = current.data(self._KIND_ROLE) if current is not None else None
        self.open_in_creator_btn.setVisible(kind in ('needs_category', 'refused'))

    def _on_wing_item_double_clicked(self, item):
        if item is not None and item.data(self._KIND_ROLE) in ('needs_category', 'refused'):
            self.open_wing_in_creator_requested.emit(item.data(Qt.UserRole))

    def _open_selected_in_creator(self):
        item = self.wing_list.currentItem()
        if item is not None and item.data(self._KIND_ROLE) in ('needs_category', 'refused'):
            self.open_wing_in_creator_requested.emit(item.data(Qt.UserRole))
    
    def _on_engine_changed(self, index: int):
        """Handle engine selection change with integration features"""
        # a stopped run's Resume belongs to the engine it ran on
        self._drop_resume_plan()
        engine_type = self.engine_combo.itemData(index)
        
        # Update description and recommendations
        from ..engine.engine_selector import EngineSelector
        engines = EngineSelector.get_available_engines()
        
        for engine_data in engines:
            # Handle both old and new format for backward compatibility
            if len(engine_data) >= 7: # New format with integration features
                et, name, desc, complexity, use_cases, supports_id_filter, integration_features = engine_data
            else: # Old format
                et, name, desc, complexity, use_cases, supports_id_filter = engine_data
                integration_features = {}
            
            if et == engine_type:
                self.engine_description.setText(desc)
                # engine_recommendations and integration_features_label are hidden
                
                # Show/hide identity filter based on engine support
                if hasattr(self, 'identity_filter_section'):
                    self.identity_filter_section.setVisible(supports_id_filter)
                break
        
        # Update pipeline config if loaded
        if self.current_pipeline:
            self.current_pipeline.engine_type = engine_type
            augment = getattr(self, 'augment_wings_for_engine', None)
            if callable(augment) and engine_type:
                try:
                    augment(self.current_pipeline, engine_type)
                except Exception as e:
                    logger.warning("[ExecutionControl] Could not add the case Wings "
                                   "for %s: %s", engine_type, e)
            if hasattr(self, 'wing_list') and self.wing_list.count():
                self._populate_wing_list(keep_checked=True)
    
    def _show_integration_features(self):
        """Show integration features dialog for selected engine"""
        engine_type = self.engine_combo.currentData()
        if not engine_type:
            return
        
        from ..engine.engine_selector import EngineSelector
        
        # Get engine metadata with integration features
        engine_metadata = EngineSelector.get_engine_metadata(engine_type)
        if not engine_metadata:
            QMessageBox.information(self, "No Information", "No integration features information available.")
            return
        
        # Handle both old and new format
        if len(engine_metadata) >= 7:
            _, name, desc, complexity, use_cases, supports_id_filter, integration_features = engine_metadata
        else:
            _, name, desc, complexity, use_cases, supports_id_filter = engine_metadata
            integration_features = {}
        
        # Create features dialog
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Integration Features - {name}")
        dialog.setModal(True)
        dialog.resize(600, 500)
        
        layout = QVBoxLayout(dialog)
        
        # Header
        header_label = QLabel(f"<h3>{name}</h3>")
        header_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(header_label)
        
        # Description
        desc_label = QLabel(desc)
        desc_label.setWordWrap(True)
        desc_label.setContentsMargins(10, 10, 10, 10)
        set_role(desc_label, "muted")
        layout.addWidget(desc_label)
        
        # Features list
        features_text = QTextEdit()
        features_text.setReadOnly(True)
        
        features_content = f"<h4>Integration Features ({len(integration_features)} available):</h4>\n\n"
        
        for feature_name, feature_info in integration_features.items():
            supported = feature_info.get('supported', False)
            description = feature_info.get('description', 'No description available')
            feature_list = feature_info.get('features', [])
            
            status_icon = "[OK]" if supported else "[ERROR]"
            features_content += f"<h5>{status_icon} {feature_name.replace('_', ' ').title()}</h5>\n"
            features_content += f"<p><i>{description}</i></p>\n"
            
            if feature_list:
                features_content += "<ul>\n"
                for feature in feature_list:
                    features_content += f"<li>{feature}</li>\n"
                features_content += "</ul>\n"
            
            features_content += "<br>\n"
        
        if not integration_features:
            features_content += "<p><i>No integration features available for this engine.</i></p>\n"
        
        features_text.setHtml(features_content)
        layout.addWidget(features_text)
        
        # Close button
        close_btn = QPushButton("Close")
        close_btn.setIcon(CrowEyeIcons.close())
        close_btn.clicked.connect(dialog.accept)
        layout.addWidget(close_btn)
        
        dialog.exec_()
    
    def _show_engine_comparison(self):
        """Show enhanced engine comparison dialog with integration features"""
        from ..engine.engine_selector import EngineSelector
        
        # Get comprehensive comparison data
        comparison_data = EngineSelector.get_engine_comparison_data()
        
        # Create comparison dialog
        dialog = QDialog(self)
        dialog.setWindowTitle("Correlation Engine Comparison")
        dialog.setModal(True)
        dialog.resize(800, 600)
        
        layout = QVBoxLayout(dialog)
        
        # Header
        header_label = QLabel("<h2>Correlation Engine Comparison</h2>")
        header_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(header_label)
        
        # Comparison content
        comparison_text = QTextEdit()
        comparison_text.setReadOnly(True)
        
        content = ""
        
        # Engine overview
        content += "<h3>Available Engines:</h3>\n"
        for engine_info in comparison_data['engines']:
            engine_type = engine_info['type']
            name = engine_info['name']
            desc = engine_info['description']
            complexity = engine_info['complexity']
            use_cases = engine_info['use_cases']
            supports_id_filter = engine_info['supports_identity_filter']
            integration_features = engine_info['integration_features']
            
            content += f"<h4>{name}</h4>\n"
            content += f"<p><b>Complexity:</b> {complexity}</p>\n"
            content += f"<p><b>Description:</b> {desc}</p>\n"
            content += f"<p><b>Identity Filter Support:</b> {'Yes' if supports_id_filter else 'No'}</p>\n"
            
            content += "<p><b>Best for:</b></p>\n<ul>\n"
            for use_case in use_cases:
                content += f"<li>{use_case}</li>\n"
            content += "</ul>\n"
            
            content += f"<p><b>Integration Features ({len(integration_features)}):</b></p>\n<ul>\n"
            for feature_name, feature_info in integration_features.items():
                supported = feature_info.get('supported', False)
                description = feature_info.get('description', '')
                status_icon = "[OK]" if supported else "[ERROR]"
                content += f"<li>{status_icon} <b>{feature_name.replace('_', ' ').title()}:</b> {description}</li>\n"
            content += "</ul>\n"
            
            content += "<hr>\n"
        
        # Feature matrix
        content += "<h3>Feature Comparison Matrix:</h3>\n"
        content += "<table border='1' cellpadding='5' cellspacing='0'>\n"
        content += "<tr><th>Feature</th>"
        
        # Header row with engine names
        for engine_info in comparison_data['engines']:
            content += f"<th>{engine_info['name']}</th>"
        content += "</tr>\n"
        
        # Feature rows
        for feature_name, feature_data in comparison_data['feature_matrix'].items():
            content += f"<tr><td><b>{feature_name.replace('_', ' ').title()}</b></td>"
            
            for engine_info in comparison_data['engines']:
                engine_type = engine_info['type']
                if engine_type in feature_data:
                    supported = feature_data[engine_type]['supported']
                    status = "[OK] Yes" if supported else "[ERROR] No"
                else:
                    status = "Unknown"
                content += f"<td>{status}</td>"
            
            content += "</tr>\n"
        
        content += "</table>\n"
        
        # Performance comparison
        content += "<h3>Performance Comparison:</h3>\n"
        content += "<table border='1' cellpadding='5' cellspacing='0'>\n"
        content += "<tr><th>Engine</th><th>Complexity</th><th>Memory Efficiency</th><th>Processing Speed</th><th>Scalability</th></tr>\n"
        
        for engine_info in comparison_data['engines']:
            engine_type = engine_info['type']
            name = engine_info['name']
            perf_data = comparison_data['performance_comparison'][engine_type]
            
            content += f"<tr>"
            content += f"<td><b>{name}</b></td>"
            content += f"<td>{perf_data['complexity']}</td>"
            content += f"<td>{perf_data['memory_efficiency']}</td>"
            content += f"<td>{perf_data['processing_speed']}</td>"
            content += f"<td>{perf_data['scalability']}</td>"
            content += "</tr>\n"
        
        content += "</table>\n"
        
        comparison_text.setHtml(content)
        layout.addWidget(comparison_text)
        
        # Close button
        close_btn = QPushButton("Close")
        close_btn.setIcon(CrowEyeIcons.close())
        close_btn.clicked.connect(dialog.accept)
        layout.addWidget(close_btn)
        
        dialog.exec_()
    
    def _get_filter_config(self) -> dict:
        """Get current filter configuration from GUI controls"""
        filters = {}
        
        # Time period filter
        if hasattr(self, 'start_enabled') and self.start_enabled.isChecked():
            filters['time_period_start'] = self.start_datetime.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
        
        if hasattr(self, 'end_enabled') and self.end_enabled.isChecked():
            filters['time_period_end'] = self.end_datetime.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
        
        # Identity filter (if visible)
        if hasattr(self, 'identity_filter_section') and self.identity_filter_section.isVisible():
            identity_text = self.identity_filter_input.toPlainText().strip()
            if identity_text:
                # Split by newlines and filter empty lines
                filters['identity_filters'] = [line.strip() for line in identity_text.split('\n') if line.strip()]
                filters['identity_filter_case_sensitive'] = self.case_sensitive_checkbox.isChecked()
        
        return filters
    
    def _get_selected_wings(self):
        """Get list of selected wing configs"""
        selected_wings = []
        for i in range(self.wing_list.count()):
            item = self.wing_list.item(i)
            if item.checkState() == Qt.Checked:
                wing_config = item.data(Qt.UserRole)
                selected_wings.append(wing_config)
        return selected_wings

    @staticmethod
    def _wing_semantic_rules(wing) -> list:
        """Extract semantic_rules from a wing that may be an object or a dict."""
        if isinstance(wing, dict):
            return wing.get('semantic_rules', []) or []
        return getattr(wing, 'semantic_rules', []) or []

    @classmethod
    def _wing_is_advanced(cls, wing) -> bool:
        """True if a wing (object or dict) contains Identity-engine-only rules."""
        # Prefer the wing's own method when available (WingConfig).
        checker = getattr(wing, 'has_advanced_rules', None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                pass
        from ..config.wing_config import WingConfig
        return WingConfig.semantic_rules_are_advanced(cls._wing_semantic_rules(wing))

    @staticmethod
    def _wing_display_name(wing) -> str:
        """Human-readable wing name for object or dict wings."""
        if isinstance(wing, dict):
            return wing.get('wing_name') or wing.get('config_name') or 'Unnamed Wing'
        return getattr(wing, 'wing_name', None) or getattr(wing, 'config_name', None) or 'Unnamed Wing'

    def _handle_progress_event(self, event):
        """
        Handle progress events and display them in the log output.
        This replaces the progress_display widget functionality.
        Thread-safe: Uses signals to update GUI from worker thread.
        
        Args:
            event: ProgressEvent object with event_type and overall_progress
        """
        # Handle new ProgressEvent objects with ProgressEventType
        if hasattr(event, 'event_type') and hasattr(event, 'overall_progress'):
            # New progress tracking system
            from ..engine.progress_tracking import ProgressEventType
            
            if event.event_type == ProgressEventType.SCANNING_START:
                progress = event.overall_progress
                self.progress_message.emit(f"\n[Correlation] Starting correlation scan...")
                self.progress_message.emit(f"[Correlation] Total windows to process: {progress.total_windows}")
                self.progress_message.emit(f"[Correlation] Processing mode: {progress.processing_mode}")
                if progress.streaming_mode:
                    self.progress_message.emit(f"[Correlation] Streaming mode: enabled")
            
            elif event.event_type == ProgressEventType.WINDOW_START:
                if hasattr(event, 'window_progress') and event.window_progress:
                    wp = event.window_progress
                    self.progress_message.emit(f"[Correlation] Processing window: {wp.window_id}")
            
            elif event.event_type == ProgressEventType.WINDOW_COMPLETE:
                if hasattr(event, 'window_progress') and event.window_progress:
                    wp = event.window_progress
                    self.progress_message.emit(
                        f"[Correlation] Window {wp.window_id} complete: "
                        f"{wp.records_found} records, {wp.matches_created} matches, "
                        f"{wp.processing_time_seconds:.2f}s"
                    )
            
            elif event.event_type == ProgressEventType.WINDOW_PROGRESS:
                # Throttle progress updates to avoid flooding the GUI
                if self._should_throttle_progress():
                    return
                
                progress = event.overall_progress
                percentage = progress.completion_percentage
                time_remaining = ""
                if progress.time_remaining_seconds:
                    remaining_mins = int(progress.time_remaining_seconds / 60)
                    remaining_secs = int(progress.time_remaining_seconds % 60)
                    if remaining_mins > 0:
                        time_remaining = f", ETA: {remaining_mins}m {remaining_secs}s"
                    else:
                        time_remaining = f", ETA: {remaining_secs}s"
                
                rate_info = ""
                if progress.processing_rate_windows_per_second:
                    rate_info = f", {progress.processing_rate_windows_per_second:.1f}/sec"
                
                self.progress_message.emit(
                    f"[Progress] {percentage:.1f}% ({progress.windows_processed}/{progress.total_windows} windows, "
                    f"{progress.matches_found} matches{rate_info}{time_remaining})"
                )
            
            elif event.event_type == ProgressEventType.STREAMING_ENABLED:
                self.progress_message.emit(f"[Correlation] Streaming mode enabled: {event.message}")
            
            elif event.event_type == ProgressEventType.MEMORY_WARNING:
                self.progress_message.emit(f"[Warning] Memory usage high: {event.message}")
            
            elif event.event_type == ProgressEventType.SCANNING_COMPLETE:
                progress = event.overall_progress
                self.progress_message.emit(f"\n[Correlation] Scan complete!")
                self.progress_message.emit(f"[Correlation] Total matches found: {progress.matches_found}")
                self.progress_message.emit(f"[Correlation] Windows processed: {progress.windows_processed}")
            
            elif event.event_type == ProgressEventType.DATABASE_QUERY_START:
                data = event.additional_data
                self.progress_message.emit(f"[Database] Querying {data['total_feathers']} feathers...")
            
            elif event.event_type == ProgressEventType.DATABASE_QUERY_PROGRESS:
                data = event.additional_data
                # Update the same line to show progress without flooding the log
                feather_id = data['feather_id']
                feathers_queried = data['feathers_queried']
                total_feathers = data['total_feathers']
                records_found = data['records_found']
                
                # Show a dynamic progress indicator
                progress_percent = (feathers_queried / total_feathers * 100) if total_feathers > 0 else 0
                self.progress_message.emit(
                    f"[Database] {progress_percent:.0f}% - {feather_id}: {records_found} records "
                    f"({feathers_queried}/{total_feathers})"
                )
            
            elif event.event_type == ProgressEventType.DATABASE_QUERY_COMPLETE:
                data = event.additional_data
                self.progress_message.emit(
                    f"[Database] Query complete: {data['total_records']} records "
                    f"from {data['total_feathers']} feathers ({data['query_time_seconds']:.2f}s)"
                )
            
            elif event.event_type == ProgressEventType.ERROR_OCCURRED:
                self.progress_message.emit(f"[Error] {event.message}")
                if hasattr(event, 'error_details') and event.error_details:
                    self.progress_message.emit(f"[Error Details] {event.error_details}")
        
        # Handle legacy event format (for backward compatibility)
        elif hasattr(event, 'event_type') and hasattr(event, 'data'):
            event_type = event.event_type
            data = event.data
            
            if event_type == "wing_start":
                self.progress_message.emit(f"\n[Correlation] Wing: {data['wing_name']} (ID: {data['wing_id']})")
                self.progress_message.emit(f"[Correlation] Feathers in wing: {data['feather_count']}")
            
            elif event_type == "anchor_collection":
                self.progress_message.emit(
                    f"[Correlation] • {data['feather_id']} "
                    f"({data['artifact_type']}): {data['anchor_count']} anchors"
                )
            
            elif event_type == "correlation_start":
                self.progress_message.emit(f"[Correlation] Total anchors collected: {data['total_anchors']}")
                self.progress_message.emit(f"[Correlation] Time window: {data['time_window']} minutes")
                self.progress_message.emit(f"[Correlation] Minimum matches required: {data['minimum_matches']}")
                self.progress_message.emit("[Correlation] Starting correlation analysis...")
            
            elif event_type == "anchor_progress":
                # Throttle progress updates to avoid flooding the GUI
                if self._should_throttle_progress():
                    return
                
                # Show progress updates
                self.progress_message.emit(
                    f" [Analyzing] Anchor {data['anchor_index']}/{data['total_anchors']} "
                    f"from {data['feather_id']} ({data['artifact_type']}) "
                    f"at {data['timestamp']}"
                )
            
            elif event_type == "summary_progress":
                # Throttle summary progress updates
                if self._should_throttle_progress():
                    return
                
                # Show summary progress
                self.progress_message.emit(
                    f" Progress: {data['anchors_processed']}/{data['total_anchors']} "
                    f"anchors processed, {data['matches_found']} matches found"
                )
    
    def _should_throttle_progress(self) -> bool:
        """
        Check if progress update should be throttled.
        
        Returns:
            True if update should be skipped (throttled)
        """
        now = datetime.now()
        
        if self._last_progress_time is None:
            self._last_progress_time = now
            return False
        
        elapsed = (now - self._last_progress_time).total_seconds()
        
        if elapsed < self._min_progress_interval:
            return True
        
        self._last_progress_time = now
        return False
    
    def _setup_output_redirection(self):
        """Setup stdout/stderr redirection to log output widget"""
        # Create redirectors that write ONLY to the widget (not to original streams)
        # This prevents duplicate output in the terminal
        self.stdout_redirector = OutputRedirector(self.log_output, None)
        self.stderr_redirector = OutputRedirector(self.log_output, None)
        # Debug lines and lines after the run's last one go to the app log
        # (D152-CEBAR3)
        self.stdout_redirector.gate = self._run_log_takes
        self.stderr_redirector.gate = lambda text: self._run_log_takes(text, logging.WARNING)

        # Keep strong references to prevent garbage collection
        self.stdout_redirector.setParent(self)
        self.stderr_redirector.setParent(self)

        # Detach when the widget goes away, not only when the panel is closed.
        # Restoration used to live in closeEvent alone, so a widget destroyed
        # rather than closed left sys.stdout pointing at freed memory and every
        # later print in the process raised.
        try:
            self.log_output.destroyed.connect(self.stdout_redirector.detach)
            self.log_output.destroyed.connect(self.stderr_redirector.detach)
        except Exception:
            # An older Qt without the signal is not a reason to skip redirecting;
            # _append_text still self-heals on the first RuntimeError.
            pass

        # Redirect stdout and stderr
        sys.stdout = self.stdout_redirector
        sys.stderr = self.stderr_redirector
    
    def closeEvent(self, event):
        """Restore stdout/stderr when closing"""
        # Restore original streams
        sys.stdout = self.original_stdout
        sys.stderr = self.original_stderr
        
        # Clean up redirectors
        if self.stdout_redirector:
            self.stdout_redirector.deleteLater()
            self.stdout_redirector = None
        if self.stderr_redirector:
            self.stderr_redirector.deleteLater()
            self.stderr_redirector = None
        
        super().closeEvent(event)