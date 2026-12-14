"""
Progress Tracking System for Correlation Engines

This module provides comprehensive progress tracking and monitoring capabilities
for both time-window scanning and identity-based correlation engines, including 
event system, time estimation, and cancellation support.
"""

import time
import threading
import weakref
import logging
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, Callable, List
from dataclasses import dataclass, field
from enum import Enum
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)

# ProgressTracker passes at most one WINDOW_PROGRESS event per this many seconds
# to its listeners (the GUI); the rest are dropped, except the last of a run or
# of a phase (_is_phase_end).
WINDOW_PROGRESS_THROTTLE_S = 0.25


def _is_phase_end(event) -> bool:
    """True for a phase event that says the phase is done (done >= total)."""
    phase = (getattr(event, 'additional_data', None) or {}).get('phase_progress')
    if not isinstance(phase, dict):
        return False
    if phase.get('final'):               # a step's end, counted or not (StepProgress)
        return True
    try:
        total = int(phase.get('total') or 0)
        return total > 0 and int(phase.get('done') or 0) >= total
    except (TypeError, ValueError):
        return False


# ------------------------------------------- after the identities (D152-CEBAR3)
# What a wing does once its identities are correlated, and what each step cost
# on a timed test run (EXE build #5, a real test case, Execution Proof
# (Identity): 620,482 identities, 11,785 matches, 39 min 36 s; the times are the
# case's correlation.log): reading and correlating 1,829 s, then the semantic
# phase 66 s, the Wing rule hits 10 s, the behaviour context 20 s and the file
# and program links 449 s. None of them told the bar anything, so it stood at
# 97% for all of it, with no new log line for the 7.5 minutes of the links.
# Each step now has its own share of the wing, sized from these costs, and
# reports n of N (StepProgress).
WING_CORE_COST_S = 1829.0
POST_STEP_COST_S = {"semantic": 66.0, "rule_hits": 10.0, "behaviour": 20.0, "file_links": 449.0}
POST_STEP_ORDER = ("semantic", "rule_hits", "behaviour", "file_links")
POST_STEP_LABELS = {"semantic": "Semantic mapping", "rule_hits": "Wing rule hits",
                    "behaviour": "Behaviour context", "file_links": "File and program links"}
# The matches of the measured run: a step that works match by match is
# expected to take its measured time scaled by the matches it has.
MEASURED_MATCHES = 11785

# A step tells the bar about every STEP_BAR_EVERY_S (just over the tracker's
# throttle, as the loading phase does), writes a log line every
# STEP_LOG_EVERY_S, and when it has said nothing for STEP_IDLE_S its ticker
# (every STEP_TICK_S) moves the bar on by itself: a part of a step that cannot
# count (a commit, the case's volume map) must not leave the bar standing.
STEP_BAR_EVERY_S = WINDOW_PROGRESS_THROTTLE_S + 0.02
STEP_LOG_EVERY_S = 5.0
STEP_IDLE_S = 2.0
STEP_TICK_S = 1.0
# How far an idle tick moves the step's own fraction toward STEP_CAP: a few
# per cent of what is left, so the bar keeps moving but never claims the end.
STEP_IDLE_CREEP = 0.02
STEP_CAP = 0.995
# What a step's count carries it to: its last n of N is not its end (the
# links' rows are read before they are written and committed), so the count
# fills STEP_COUNTED_SHARE of the step and the idle ticks the rest.
STEP_COUNTED_SHARE = 0.9


def _now() -> float:
    """The steps' clock (a test replaces it)."""
    return time.monotonic()


def plan_wing_steps(steps):
    """(core share, {step: (start, share)}) for a wing that runs `steps`
    (names from POST_STEP_ORDER) after its identities: reading and correlating
    get the core share, from 0; each step follows in POST_STEP_ORDER with its
    share of the wing (all sized by WING_CORE_COST_S / POST_STEP_COST_S)."""
    wanted = [s for s in POST_STEP_ORDER if s in set(steps or ())]
    whole = WING_CORE_COST_S + sum(POST_STEP_COST_S[s] for s in wanted)
    core = WING_CORE_COST_S / whole
    slots, start = {}, core
    for step in wanted:
        share = POST_STEP_COST_S[step] / whole
        slots[step] = (start, share)
        start += share
    return core, slots


def expected_step_seconds(step, matches=None):
    """What `step` is expected to take: its measured cost, scaled by the
    matches when the step works match by match."""
    cost = POST_STEP_COST_S.get(step, 10.0)
    if step in ("semantic", "rule_hits", "behaviour") and matches:
        cost = cost * max(1, int(matches)) / float(MEASURED_MATCHES)
    return max(5.0, cost)


def format_seconds(seconds) -> str:
    """'45 s', '7 min 29 s', '1 h 02 min'."""
    s = int(max(0, round(float(seconds or 0))))
    if s < 60:
        return "%d s" % s
    if s < 3600:
        return "%d min %02d s" % (s // 60, s % 60)
    return "%d h %02d min" % (s // 3600, (s % 3600) // 60)


# The steps whose ticker is running: a run killed by terminate() never
# finishes them, so the window stops them (stop_step_tickers) - the ticker
# would go on sending the bar a dead run's progress (the review's F7).
_LIVE_STEPS = weakref.WeakSet()
_LIVE_STEPS_LOCK = threading.Lock()


def stop_step_tickers():
    """Stop every running step's ticker, at once and for good: the step says
    nothing more (no bar event, no log line). The number stopped.

    It takes no lock: it runs on the window's thread after a terminate(),
    which may have killed the worker while it held _LIVE_STEPS_LOCK or a
    step's own lock - waiting for either would hang the window."""
    steps = []
    for _ in range(5):
        try:
            steps = list(_LIVE_STEPS)
            break
        except RuntimeError:                    # the set changed while read: again
            continue
    for step in steps:
        step.halt()
    return len(steps)


class StepProgress(object):
    """One step after a wing's identities, on the run's bar and in the log.

    `emit(phase)` gets the phase events the run's bar reads ({'label', 'done',
    'total', 'unit', 'wing_fraction', 'placed'}); `slot` is (start, share) of
    the wing (plan_wing_steps), or None when the wing has no plan - then only
    the log hears of it. `log(text)` writes the step's lines: "started", n of N
    every STEP_LOG_EVERY_S, and the end with its time.

    update(done, total) reports what the step can count; what it cannot is
    covered by the ticker (a daemon thread, every STEP_TICK_S): a step that has
    said nothing for STEP_IDLE_S moves on by itself - by its expected time while
    it has counted nothing (`expected_s`), else a little toward the end of its
    slot - so the bar never stands still while the step works. A step that has
    counted nothing is shown as time: done = seconds so far, total = 0."""

    def __init__(self, emit, label, slot=None, expected_s=None, log=None, prefix="[Pipeline]",
                 ticker=True):
        self._emit = emit
        self.label = label
        self.slot = slot
        self.expected_s = max(1.0, float(expected_s or 30.0))
        self._log = log
        self.prefix = prefix
        self._use_ticker = ticker
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self.done = 0
        self.total = 0
        self.unit = "items"
        self.fraction = 0.0              # how far through the step the bar is (0-1)
        self._count_base = None          # the fraction when the step first counted
        self.started_at = None
        self._last_said = None           # the last update() or emitted tick
        self._last_bar = None
        self._last_log = None
        self.events = 0
        self.finished = False
        self._halted = False             # stopped by stop_step_tickers: says nothing more

    # -------------------------------------------------------------- public
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.finish(failed=exc_type is not None)
        return False

    def start(self):
        now = _now()
        with self._lock:
            self.started_at = now
            self._last_said = now
            self._last_log = now
        self._say("%s %s: started" % (self.prefix, self.label))
        self._send(force=True)
        if self._use_ticker:
            with _LIVE_STEPS_LOCK:
                _LIVE_STEPS.add(self)
            self._thread = threading.Thread(target=self._run_ticker, name="step-progress", daemon=True)
            self._thread.start()
        return self

    def halt(self):
        """Stop the ticker and say nothing more - not even the end (the run
        it belonged to is gone). Never waits, and takes no lock (a killed
        worker may hold one): plain assignments and an Event."""
        self._halted = True
        self.finished = True
        self._stop.set()
        try:
            _LIVE_STEPS.discard(self)
        except Exception:
            pass

    def update(self, done, total, unit=None):
        """n of N: the bar every STEP_BAR_EVERY_S (and the last one), a log
        line every STEP_LOG_EVERY_S."""
        now = _now()
        with self._lock:
            if self.finished:
                return
            self.done, self.total = int(done), int(total)
            if unit:
                self.unit = unit
            self._last_said = now
            if self.total > 0:
                # The count fills what is left of the step from where its
                # time had already carried the bar, so every count moves it.
                if self._count_base is None:
                    self._count_base = min(self.fraction, STEP_COUNTED_SHARE)
                ratio = min(max(self.done, 0) / float(self.total), 1.0)
                base = self._count_base
                self.fraction = max(self.fraction, base + (STEP_COUNTED_SHARE - base) * ratio)
            last_step = self.total > 0 and self.done >= self.total
            bar_due = last_step or self._last_bar is None or now - self._last_bar >= STEP_BAR_EVERY_S
            log_due = now - (self._last_log if self._last_log is not None else now) >= STEP_LOG_EVERY_S
        if bar_due:
            self._send()
        if log_due:
            self._log_progress(now)

    def tick(self):
        """The ticker's turn: after STEP_IDLE_S of silence, move on by itself.
        True when it told the bar something."""
        now = _now()
        with self._lock:
            if self.finished or self.started_at is None:
                return False
            if now - (self._last_said if self._last_said is not None else now) < STEP_IDLE_S:
                return False
            creep = self.fraction + (STEP_CAP - self.fraction) * STEP_IDLE_CREEP
            if self.total > 0:
                self.fraction = max(self.fraction, creep)
            else:
                # by its expected time, and never less than the creep
                import math
                elapsed = now - self.started_at
                self.fraction = max(self.fraction, creep,
                                    STEP_CAP * (1.0 - math.exp(-elapsed / self.expected_s)))
            log_due = now - (self._last_log if self._last_log is not None else now) >= STEP_LOG_EVERY_S
        self._send(force=True)
        if log_due:
            self._log_progress(now)
        return True

    def finish(self, note=None, failed=False):
        with self._lock:
            if self.finished:
                return
            self.finished = True
            self.fraction = 1.0
            elapsed = _now() - (self.started_at if self.started_at is not None else _now())
        self._stop.set()
        with _LIVE_STEPS_LOCK:
            _LIVE_STEPS.discard(self)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        if self.total > 0:
            self.done = max(self.done, self.total)
        self._send(force=True, final=True)
        if failed:
            self._say("%s %s: stopped after %s" % (self.prefix, self.label, format_seconds(elapsed)))
        else:
            self._say("%s %s: done in %s%s" % (self.prefix, self.label, format_seconds(elapsed),
                                               (" (%s)" % note) if note else ""))

    # ------------------------------------------------------------- inside
    def _run_ticker(self):
        while not self._stop.wait(STEP_TICK_S):
            try:
                self.tick()
            except Exception as e:                      # never let the ticker break a run
                logger.debug("step ticker: %s", e)

    def phase(self):
        """The phase event as it stands now."""
        with self._lock:
            if self.total > 0:
                done, total, unit = self.done, self.total, self.unit
            else:
                done, total, unit = int(_now() - (self.started_at if self.started_at is not None else _now())), 0, "s"
            phase = {'label': self.label, 'done': done, 'total': total, 'unit': unit, 'placed': True}
            if self.slot is not None:
                start, share = self.slot
                phase['wing_fraction'] = float(start) + float(share) * min(max(self.fraction, 0.0), 1.0)
            return phase

    def _send(self, force=False, final=False):
        if self._emit is None or self._halted:
            return
        phase = self.phase()
        if final:
            phase['final'] = True
        if self.slot is None and phase['total'] <= 0:
            return                       # no plan and nothing counted: the log carries it
        with self._lock:
            self._last_bar = _now()
            self.events += 1
            if force:
                self._last_said = self._last_bar
        try:
            self._emit(phase)
        except Exception as e:
            logger.debug("step progress not emitted: %s", e)

    def _log_progress(self, now):
        with self._lock:
            self._last_log = now
            if self.total > 0:
                pct = self.done / float(self.total) * 100.0
                text = "%s %s: %s/%s %s (%.0f%%)" % (self.prefix, self.label, format(self.done, ","),
                                                    format(self.total, ","), self.unit, pct)
            else:
                text = "%s %s: %s so far" % (self.prefix, self.label,
                                             format_seconds(now - (self.started_at if self.started_at is not None else now)))
        self._say(text)

    def _say(self, text):
        if self._log is None or self._halted:
            return
        try:
            self._log(text)
        except Exception as e:
            logger.debug("step log line not written: %s", e)


class ProgressTerminology:
    """
    Engine-specific terminology for progress messages.
    
    Provides consistent terminology based on the correlation engine type.
    """
    
    TIME_WINDOW = {
        "unit": "windows",
        "unit_singular": "window",
        "processing_verb": "scanning",
        "item_description": "time window",
        "progress_format": "{processed}/{total} windows processed",
        "rate_format": "{rate:.1f} windows/sec",
        "current_item_format": "Processing window {start} - {end}",
        "completion_format": "Scanned {total} windows, found {matches} matches"
    }
    
    IDENTITY_BASED = {
        "unit": "identities",
        "unit_singular": "identity",
        "processing_verb": "correlating",
        "item_description": "identity",
        "progress_format": "{processed}/{total} identities processed",
        "rate_format": "{rate:.1f} identities/sec",
        "current_item_format": "Processing identity: {value}",
        "completion_format": "Correlated {total} identities, found {matches} matches"
    }
    
    @classmethod
    def get_terminology(cls, engine_type: str) -> Dict[str, str]:
        """
        Get terminology dictionary for the specified engine type.
        
        Args:
            engine_type: Either "time_window", "time_based", "time_window_scanning", or "identity_based"
            
        Returns:
            Dictionary with terminology strings
        """
        if engine_type in ("identity_based",):
            return cls.IDENTITY_BASED
        else:
            # Default to time window for any unrecognized type
            return cls.TIME_WINDOW


class ProgressEventType(Enum):
    """Types of progress events that can be emitted"""
    SCANNING_START = "scanning_start"
    WINDOW_START = "window_start"
    WINDOW_COMPLETE = "window_complete"
    WINDOW_PROGRESS = "window_progress"
    BATCH_COMPLETE = "batch_complete"
    STREAMING_ENABLED = "streaming_enabled"
    MEMORY_WARNING = "memory_warning"
    CANCELLATION_REQUESTED = "cancellation_requested"
    SCANNING_COMPLETE = "scanning_complete"
    ERROR_OCCURRED = "error_occurred"
    # New database operation events
    DATABASE_QUERY_START = "database_query_start"
    DATABASE_QUERY_PROGRESS = "database_query_progress"
    DATABASE_QUERY_COMPLETE = "database_query_complete"


@dataclass
class WindowProgressData:
    """Progress data for individual window processing"""
    window_id: str
    window_start_time: datetime
    window_end_time: datetime
    records_found: int
    matches_created: int
    processing_time_seconds: float
    feathers_with_records: List[str] = field(default_factory=list)
    memory_usage_mb: Optional[float] = None


@dataclass
class OverallProgressData:
    """Overall progress data for the entire scanning operation"""
    windows_processed: int
    total_windows: int
    matches_found: int
    current_window_time: Optional[datetime] = None
    estimated_completion_time: Optional[datetime] = None
    time_remaining_seconds: Optional[float] = None
    processing_rate_windows_per_second: Optional[float] = None
    memory_usage_mb: Optional[float] = None
    streaming_mode: bool = False
    processing_mode: str = "sequential" # "sequential" or "parallel"
    # Enhanced window statistics
    windows_with_data: int = 0
    empty_windows_skipped: int = 0
    skip_rate_percentage: float = 0.0
    time_saved_by_skipping_seconds: float = 0.0
    
    @property
    def completion_percentage(self) -> float:
        """Calculate completion percentage"""
        if self.total_windows == 0:
            return 100.0
        return (self.windows_processed / self.total_windows) * 100.0


@dataclass
class ProgressEvent:
    """A progress event emitted during correlation processing"""
    event_type: ProgressEventType
    timestamp: datetime
    overall_progress: OverallProgressData
    window_progress: Optional[WindowProgressData] = None
    message: Optional[str] = None
    error_details: Optional[str] = None
    additional_data: Dict[str, Any] = field(default_factory=dict)


class ProgressListener(ABC):
    """Abstract base class for progress listeners"""
    
    @abstractmethod
    def on_progress_event(self, event: ProgressEvent):
        """
        Handle a progress event.
        
        Args:
            event: ProgressEvent containing progress information
        """
        pass


class ConsoleProgressListener(ProgressListener):
    """Simple console-based progress listener for debugging"""
    
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.last_percentage = -1
    
    def on_progress_event(self, event: ProgressEvent):
        """Print progress to console with enhanced statistics"""
        progress = event.overall_progress
        
        # Only print percentage updates for major milestones
        current_percentage = int(progress.completion_percentage)
        
        if event.event_type == ProgressEventType.SCANNING_START:
            logger.info(f"[Progress] Starting time-window scanning: {progress.total_windows} windows")
        
        elif event.event_type == ProgressEventType.WINDOW_PROGRESS:
            if current_percentage != self.last_percentage and current_percentage % 10 == 0:
                # Build progress message with enhanced statistics
                msg_parts = [
                    f"[Progress] {current_percentage}% complete",
                    f"({progress.windows_processed}/{progress.total_windows} windows",
                    f"{progress.matches_found} matches)"
                ]
                
                # Add empty window statistics if significant
                if progress.empty_windows_skipped > 0:
                    msg_parts.append(
                        f"| Skipped: {progress.empty_windows_skipped} empty ({progress.skip_rate_percentage:.1f}%)"
                    )
                
                # Add time saved if significant
                if progress.time_saved_by_skipping_seconds > 1.0:
                    msg_parts.append(f"| Time saved: ~{progress.time_saved_by_skipping_seconds:.1f}s")
                
                # Add time remaining estimate
                if progress.time_remaining_seconds:
                    remaining = timedelta(seconds=progress.time_remaining_seconds)
                    msg_parts.append(f"| ETA: {remaining}")
                
                # Add processing rate
                if progress.processing_rate_windows_per_second:
                    msg_parts.append(f"| Rate: {progress.processing_rate_windows_per_second:.1f} win/s")
                
                logger.info(" ".join(msg_parts))
                self.last_percentage = current_percentage
        
        elif event.event_type == ProgressEventType.STREAMING_ENABLED:
            logger.info(f"[Progress] Streaming mode enabled: {event.message}")
        
        elif event.event_type == ProgressEventType.SCANNING_COMPLETE:
            # Enhanced completion message with statistics
            msg_parts = [
                f"[Progress] Scanning complete: {progress.matches_found} matches found",
                f"in {progress.windows_processed} windows"
            ]
            
            if progress.empty_windows_skipped > 0:
                msg_parts.append(
                    f"(skipped {progress.empty_windows_skipped} empty windows, "
                    f"saved ~{progress.time_saved_by_skipping_seconds:.1f}s)"
                )
            
            logger.info(" ".join(msg_parts))
        
        elif event.event_type == ProgressEventType.ERROR_OCCURRED:
            logger.info(f"[Progress] Error: {event.message}")
        
        # Verbose mode: print all events
        if self.verbose:
            if event.window_progress:
                wp = event.window_progress
                logger.info(f"[Progress] Window {wp.window_id}: {wp.records_found} records, "
                      f"{wp.matches_created} matches, {wp.processing_time_seconds:.3f}s")


class TimeEstimator:
    """Estimates completion time based on processing history"""
    
    def __init__(self, window_size: int = 50):
        """
        Initialize time estimator.
        
        Args:
            window_size: Number of recent measurements to use for estimation
        """
        self.window_size = window_size
        self.processing_times: List[float] = []
        self.start_time: Optional[datetime] = None
        self.last_update_time: Optional[datetime] = None
    
    def start_estimation(self):
        """Start time estimation tracking"""
        self.start_time = datetime.now()
        self.last_update_time = self.start_time
        self.processing_times.clear()
    
    def record_window_processing(self, processing_time_seconds: float):
        """
        Record processing time for a window.
        
        Args:
            processing_time_seconds: Time taken to process the window
        """
        self.processing_times.append(processing_time_seconds)
        
        # Keep only recent measurements
        if len(self.processing_times) > self.window_size:
            self.processing_times.pop(0)
        
        self.last_update_time = datetime.now()
    
    def estimate_completion_time(self, windows_processed: int, total_windows: int) -> Optional[datetime]:
        """
        Estimate completion time based on current progress.
        
        Uses actual elapsed time divided by windows processed to get a more accurate
        estimate that accounts for both empty and non-empty windows.
        
        Args:
            windows_processed: Number of windows already processed
            total_windows: Total number of windows to process
            
        Returns:
            Estimated completion datetime or None if insufficient data
        """
        if windows_processed == 0 or windows_processed >= total_windows:
            return None
        
        if not self.start_time:
            return None
        
        # Calculate actual elapsed time
        elapsed_seconds = (datetime.now() - self.start_time).total_seconds()
        
        # Calculate average time per window (including empty windows)
        avg_time_per_window = elapsed_seconds / windows_processed
        
        # Estimate remaining time
        remaining_windows = total_windows - windows_processed
        estimated_remaining_seconds = remaining_windows * avg_time_per_window
        
        # Add current time
        return datetime.now() + timedelta(seconds=estimated_remaining_seconds)
    
    def get_processing_rate(self) -> Optional[float]:
        """
        Get current processing rate in windows per second.
        
        Uses actual elapsed time to calculate rate, accounting for both
        empty and non-empty windows.
        
        Returns:
            Processing rate or None if insufficient data
        """
        if not self.start_time or not self.last_update_time:
            return None
        
        # Calculate elapsed time
        elapsed_seconds = (self.last_update_time - self.start_time).total_seconds()
        
        if elapsed_seconds <= 0:
            return None
        
        # Use the number of processing times recorded as a proxy for windows processed
        # This gives us the rate of actual window processing
        windows_count = len(self.processing_times)
        
        if windows_count > 0:
            return windows_count / elapsed_seconds
        
        return None
    
    def get_time_remaining(self, windows_processed: int, total_windows: int) -> Optional[float]:
        """
        Get estimated time remaining in seconds.
        
        Uses actual elapsed time to provide accurate estimates that account for
        both empty and non-empty windows.
        
        Args:
            windows_processed: Number of windows already processed
            total_windows: Total number of windows to process
            
        Returns:
            Estimated remaining seconds or None if insufficient data
        """
        if windows_processed == 0 or windows_processed >= total_windows:
            return None
        
        if not self.start_time:
            return None
        
        # Calculate actual elapsed time
        elapsed_seconds = (datetime.now() - self.start_time).total_seconds()
        
        # Calculate average time per window (including empty windows)
        avg_time_per_window = elapsed_seconds / windows_processed
        
        # Estimate remaining time
        remaining_windows = total_windows - windows_processed
        estimated_remaining_seconds = remaining_windows * avg_time_per_window
        
        return max(0, estimated_remaining_seconds)


class CancellationToken:
    """Thread-safe cancellation token for graceful shutdown"""
    
    def __init__(self):
        self._cancelled = False
        self._lock = threading.Lock()
        self._callbacks: List[Callable[[], None]] = []
    
    def request_cancellation(self):
        """Request cancellation of the operation"""
        with self._lock:
            if not self._cancelled:
                self._cancelled = True
                # Execute all registered callbacks
                for callback in self._callbacks:
                    try:
                        callback()
                    except Exception as e:
                        logger.info(f"[Cancellation] Error in callback: {e}")
    
    def is_cancelled(self) -> bool:
        """Check if cancellation has been requested"""
        with self._lock:
            return self._cancelled
    
    def register_callback(self, callback: Callable[[], None]):
        """
        Register a callback to be called when cancellation is requested.
        
        Args:
            callback: Function to call on cancellation
        """
        with self._lock:
            self._callbacks.append(callback)
    
    def check_cancellation(self):
        """
        Check for cancellation and raise exception if cancelled.
        
        Raises:
            OperationCancelledException: If operation was cancelled
        """
        if self.is_cancelled():
            raise OperationCancelledException("Operation was cancelled")


class OperationCancelledException(Exception):
    """Exception raised when an operation is cancelled"""
    pass


class CorrelationStallMonitor:
    """
    Monitors correlation progress to detect stalls with comprehensive diagnostics.
    
    A stall is detected when:
    - No progress updates for extended period
    - Processing rate drops to zero
    - Infinite loop detected
    
    This monitor now uses StallDiagnosticsLogger for enhanced diagnostic logging
    including operation history, state tracking, and health check commands.
    
    Requirements: 12.4 - Enhanced stall diagnostics logging
    """
    
    def __init__(self, stall_timeout_seconds: int = 300, debug_mode: bool = False):
        """
        Initialize stall monitor with enhanced diagnostics.
        
        Args:
            stall_timeout_seconds: Seconds without progress before declaring stall (default: 300 = 5 minutes)
            debug_mode: Enable debug logging for diagnostics
        """
        self.stall_timeout = stall_timeout_seconds
        self.last_progress_time = time.time()
        self.last_processed_count = 0
        self.stall_detected = False
        self.current_stage = "initialization"
        self.last_successful_operation = "monitor_initialized"
        
        # StallDiagnosticsLogger is not yet implemented, using basic diagnostics
        self.diagnostics_logger = None
        self._has_diagnostics = False
    
    def update_progress(self, processed_count: int, current_stage: str = None, 
                       last_operation: str = None, **additional_info):
        """
        Update progress tracking with enhanced diagnostics.
        
        Args:
            processed_count: Total items processed so far
            current_stage: Current processing stage (optional)
            last_operation: Description of last successful operation (optional)
            **additional_info: Additional information to record in diagnostics
        
        Requirements: 12.4 - Log last successful operation, log current state
        """
        # Always update stage and operation if provided
        if current_stage:
            self.current_stage = current_stage
        if last_operation:
            self.last_successful_operation = last_operation
        
        # Reset stall timer if progress was made OR if this is an explicit update
        if processed_count > self.last_processed_count or (current_stage or last_operation):
            # Progress made or explicit update, reset stall detection
            self.last_progress_time = time.time()
            self.last_processed_count = processed_count
            self.stall_detected = False
            
            # Record operation in diagnostics logger
            if self._has_diagnostics and last_operation:
                self.diagnostics_logger.record_operation(
                    operation_name=last_operation,
                    processed_count=processed_count,
                    stage=current_stage or self.current_stage,
                    **additional_info
                )
            
            # Update state in diagnostics logger
            if self._has_diagnostics and additional_info:
                self.diagnostics_logger.update_state(**additional_info)
    
    def set_total_items(self, total: int):
        """
        Set total number of items to process.
        
        Args:
            total: Total item count
        """
        if self._has_diagnostics:
            self.diagnostics_logger.set_total_items(total)
    
    def add_error(self, error_message: str):
        """
        Add an error message to diagnostics.
        
        Args:
            error_message: Error message to record
        """
        if self._has_diagnostics:
            self.diagnostics_logger.add_error_message(error_message)
    
    def check_for_stall(self) -> bool:
        """
        Check if correlation has stalled with comprehensive diagnostics logging.
        
        Returns:
            True if stall detected
        
        Requirements: 12.4 - Log stall detection diagnostics
        """
        time_since_progress = time.time() - self.last_progress_time
        
        if time_since_progress > self.stall_timeout:
            self.stall_detected = True
            
            # Use enhanced diagnostics logger if available
            if self._has_diagnostics:
                # The diagnostics logger will log comprehensive diagnostics
                self.diagnostics_logger.check_for_stall()
            else:
                # Fallback to basic logging
                logger.error(f"Correlation stall detected: No progress for {time_since_progress:.1f} seconds")
                logger.error(f"Last successful operation: {self.last_successful_operation}")
                logger.error(f"Current stage: {self.current_stage}")
            
            return True
        
        return False
    
    def get_stall_diagnostics(self) -> Dict[str, Any]:
        """
        Get diagnostic information about potential stall.
        
        Returns:
            Dictionary with stall diagnostic data
        
        Requirements: 12.4 - Provide diagnostic commands for health checks
        """
        if self._has_diagnostics:
            # Use comprehensive diagnostics from logger
            return self.diagnostics_logger.get_diagnostics_report()
        else:
            # Fallback to basic diagnostics
            return {
                'stall_detected': self.stall_detected,
                'time_since_last_progress': time.time() - self.last_progress_time,
                'last_processed_count': self.last_processed_count,
                'stall_timeout': self.stall_timeout,
                'current_stage': self.current_stage,
                'last_successful_operation': self.last_successful_operation
            }
    
    def get_health_status(self) -> Dict[str, Any]:
        """
        Get current health status.
        
        Returns:
            Dictionary with health status information
        
        Requirements: 12.4 - Provide diagnostic commands for health checks
        """
        if self._has_diagnostics:
            return self.diagnostics_logger.get_health_status()
        else:
            # Fallback to basic health status
            time_since_progress = time.time() - self.last_progress_time
            if self.stall_detected:
                status = "stalled"
            elif time_since_progress > self.stall_timeout * 0.8:
                status = "warning"
            else:
                status = "healthy"
            
            return {
                'status': status,
                'stall_detected': self.stall_detected,
                'time_since_progress': time_since_progress,
                'current_stage': self.current_stage,
                'last_operation': self.last_successful_operation
            }
    
    def get_operation_history(self) -> List[Dict[str, Any]]:
        """
        Get operation history.
        
        Returns:
            List of operation records
        
        Requirements: 12.4 - Provide diagnostic commands for health checks
        """
        if self._has_diagnostics:
            return self.diagnostics_logger.get_operation_history()
        else:
            return []
    
    def get_current_state(self) -> Dict[str, Any]:
        """
        Get current state information.
        
        Returns:
            Dictionary with current state
        
        Requirements: 12.4 - Log current state
        """
        if self._has_diagnostics:
            return self.diagnostics_logger.get_current_state()
        else:
            return {
                'stage': self.current_stage,
                'processed_items': self.last_processed_count,
                'time_since_progress': time.time() - self.last_progress_time
            }
    
    def reset(self):
        """Reset the stall monitor for a new operation."""
        self.last_progress_time = time.time()
        self.last_processed_count = 0
        self.stall_detected = False
        self.current_stage = "initialization"
        self.last_successful_operation = "monitor_reset"
        
        # Reset diagnostics logger if available
        if self._has_diagnostics:
            self.diagnostics_logger.reset()


class CorrelationStallException(Exception):
    """Exception raised when correlation stalls."""
    pass


class CorrelationProgressReporter:
    """
    Manages progress reporting for correlation engines and semantic matching.
    
    Reports progress every 10% for correlation.
    Reports progress every 10% for semantic matching (Identity Semantic Phase).
    
    This class provides a simple, focused progress reporting mechanism that:
    - Reports at percentage intervals (default: 10%)
    - Logs progress to console and logger
    - Supports GUI progress callbacks
    - Tracks processing rate and timing
    """
    
    def __init__(self, total_items: int, report_percentage_interval: float = 10.0, 
                 phase_name: str = "Processing"):
        """
        Initialize progress reporter.
        
        Args:
            total_items: Total number of items to process
            report_percentage_interval: Percentage interval for progress reports (default: 10%)
            phase_name: Name of the processing phase (e.g., "Correlation", "Semantic Matching")
        """
        self.total_items = total_items
        self.processed_items = 0
        self.report_percentage_interval = report_percentage_interval
        self.last_reported_percentage = 0.0
        self.start_time = time.time()
        self.phase_name = phase_name
        self.progress_callback = None
    
    def set_progress_callback(self, callback: Callable[[float, int, int], None]):
        """
        Set a callback function for GUI progress updates.
        
        Args:
            callback: Function that takes (percentage, processed, total) as arguments
        """
        self.progress_callback = callback
    
    def update(self, items_processed: int = 1):
        """
        Update progress and report if percentage threshold crossed.
        
        Args:
            items_processed: Number of items processed since last update
        """
        # Don't update if we've been stopped (cancelled)
        if self.processed_items >= self.total_items:
            return
            
        self.processed_items += items_processed
        
        # Calculate current percentage
        current_percentage = (self.processed_items / self.total_items * 100) if self.total_items > 0 else 0
        
        # Report if we've crossed a percentage threshold or processing complete
        percentage_increase = current_percentage - self.last_reported_percentage
        
        if percentage_increase >= self.report_percentage_interval or self.processed_items >= self.total_items:
            self._report_progress()
            self.last_reported_percentage = current_percentage
    
    def _report_progress(self):
        """Report current progress to logs and GUI."""
        percentage = (self.processed_items / self.total_items * 100) if self.total_items > 0 else 0
        elapsed = time.time() - self.start_time
        rate = self.processed_items / elapsed if elapsed > 0 else 0
        
        # Use logger.info instead of print() to reduce GUI log widget updates
        # logger.info() causes immediate stdout redirection which floods the event queue
        # logger.info is more efficient and can be throttled by the logging system
        item_name = "windows" if "window" in self.phase_name.lower() else "items"
        print(f"{self.phase_name} Progress: {percentage:.1f}% ({self.processed_items}/{self.total_items}) - {rate:.1f} {item_name}/sec")
        
        # Update GUI progress bar if available
        if self.progress_callback:
            try:
                self.progress_callback(percentage, self.processed_items, self.total_items)
            except Exception as e:
                logger.warning(f"Progress callback failed: {e}")
            # Force GUI repaint so the progress bar updates visually
            from correlation_engine.engine.gui_pump import pump_gui
            pump_gui()  # GUI thread only; a worker must not run GUI events
    
    def force_report(self):
        """Force immediate progress report regardless of percentage threshold."""
        self._report_progress()
        current_percentage = (self.processed_items / self.total_items * 100) if self.total_items > 0 else 0
        self.last_reported_percentage = current_percentage
    
    def stop(self):
        """Stop progress reporting (for cancellation)."""
        # Mark as complete to stop further updates
        self.processed_items = self.total_items
        current_percentage = 100.0
        self.last_reported_percentage = current_percentage
    
    def get_elapsed_time(self) -> float:
        """Get elapsed time in seconds since start."""
        return time.time() - self.start_time
    
    def get_processing_rate(self) -> float:
        """Get current processing rate (items per second)."""
        elapsed = time.time() - self.start_time
        return self.processed_items / elapsed if elapsed > 0 else 0.0
    
    def get_percentage(self) -> float:
        """Get current completion percentage."""
        return (self.processed_items / self.total_items * 100) if self.total_items > 0 else 0.0


class ProgressTracker:
    """
    Main progress tracking coordinator for correlation engines.
    
    Manages progress events, time estimation, and cancellation support.
    Supports both time-window scanning and identity-based engines.
    """
    
    def __init__(self, debug_mode: bool = False):
        """
        Initialize progress tracker.
        
        Args:
            debug_mode: Enable debug logging
        """
        self.debug_mode = debug_mode
        self.listeners: List[ProgressListener] = []
        self.time_estimator = TimeEstimator()
        self.cancellation_token = CancellationToken()
        
        # Engine type and terminology
        self.engine_type = "time_window"
        self._terminology = ProgressTerminology.TIME_WINDOW
        
        # Progress state
        self.total_windows = 0
        self.windows_processed = 0
        self.matches_found = 0
        self.current_window_time: Optional[datetime] = None
        self.streaming_mode = False
        self.processing_mode = "sequential"
        self.memory_usage_mb: Optional[float] = None
        
        # Enhanced window statistics
        self.windows_with_data = 0
        self.empty_windows_skipped = 0
        self.skip_rate_percentage = 0.0
        self.time_saved_by_skipping_seconds = 0.0
        
        # Timing
        self.operation_start_time: Optional[datetime] = None
        self.last_window_start_time: Optional[datetime] = None
        
        # Performance optimization: Cache overall progress data
        self._last_overall_progress_cache: Optional[OverallProgressData] = None
        self._last_overall_progress_time: float = 0.0
        self._overall_progress_cache_duration: float = 0.25 # Cache for 250ms
        
        # Track actual processing rate (windows per second including empty windows)
        self._actual_windows_processed_for_rate = 0
        
        # Add console listener in debug mode - DISABLED to reduce console output
        # if debug_mode:
        # self.add_listener(ConsoleProgressListener(verbose=False))
    
    def set_engine_type(self, engine_type: str):
        """
        Set the engine type and update terminology.
        
        Args:
            engine_type: Either "time_window", "time_based", "time_window_scanning", or "identity_based"
        """
        self.engine_type = engine_type
        self._terminology = ProgressTerminology.get_terminology(engine_type)
    
    def get_progress_unit(self) -> str:
        """
        Get the progress unit name based on engine type.
        
        Returns:
            "windows" for time-window engine, "identities" for identity-based engine
        """
        return self._terminology["unit"]
    
    def format_progress_message(self, processed: int, total: int, matches: int = 0, 
                               rate: Optional[float] = None) -> str:
        """
        Format a progress message using engine-specific terminology.
        
        Args:
            processed: Number of items processed
            total: Total number of items
            matches: Number of matches found
            rate: Processing rate (items per second)
            
        Returns:
            Formatted progress message
        """
        message = self._terminology["progress_format"].format(
            processed=processed, 
            total=total
        )
        
        if matches > 0:
            message += f", {matches} matches found"
        
        if rate is not None and rate > 0:
            rate_str = self._terminology["rate_format"].format(rate=rate)
            message += f" ({rate_str})"
        
        return message
    
    def add_listener(self, listener: ProgressListener):
        """
        Add a progress listener.
        
        Args:
            listener: ProgressListener to receive events
        """
        self.listeners.append(listener)
    
    def remove_listener(self, listener: ProgressListener):
        """
        Remove a progress listener.
        
        Args:
            listener: ProgressListener to remove
        """
        if listener in self.listeners:
            self.listeners.remove(listener)
    
    def start_scanning(self, total_windows: int, window_size_minutes: int, 
                      time_range_start: datetime, time_range_end: datetime,
                      parallel_processing: bool = False, max_workers: int = 1):
        """
        Start progress tracking for scanning operation.
        
        Args:
            total_windows: Total number of windows to process
            window_size_minutes: Size of each window in minutes
            time_range_start: Start of time range being scanned
            time_range_end: End of time range being scanned
            parallel_processing: Whether parallel processing is enabled
            max_workers: Number of worker threads (if parallel)
        """
        self.total_windows = total_windows
        self.windows_processed = 0
        self.matches_found = 0
        self.operation_start_time = datetime.now()
        self.processing_mode = "parallel" if parallel_processing else "sequential"
        
        # Start time estimation
        self.time_estimator.start_estimation()
        
        # Emit start event
        event = ProgressEvent(
            event_type=ProgressEventType.SCANNING_START,
            timestamp=self.operation_start_time,
            overall_progress=self._create_overall_progress(),
            message=f"Starting {self.processing_mode} scanning of {total_windows} windows",
            additional_data={
                'window_size_minutes': window_size_minutes,
                'time_range_start': time_range_start.isoformat(),
                'time_range_end': time_range_end.isoformat(),
                'parallel_processing': parallel_processing,
                'max_workers': max_workers
            }
        )
        self._emit_event(event)
    
    def start_window(self, window_id: str, window_start_time: datetime, window_end_time: datetime):
        """
        Record the start of window processing.
        
        Args:
            window_id: Unique identifier for the window
            window_start_time: Start time of the window
            window_end_time: End time of the window
        """
        self.current_window_time = window_start_time
        self.last_window_start_time = datetime.now()
        
        # Check for cancellation
        self.cancellation_token.check_cancellation()
        
        # Emit window start event (only in verbose mode)
        if self.debug_mode:
            event = ProgressEvent(
                event_type=ProgressEventType.WINDOW_START,
                timestamp=datetime.now(),
                overall_progress=self._create_overall_progress(),
                window_progress=WindowProgressData(
                    window_id=window_id,
                    window_start_time=window_start_time,
                    window_end_time=window_end_time,
                    records_found=0,
                    matches_created=0,
                    processing_time_seconds=0.0
                )
            )
            self._emit_event(event)
    
    def complete_window(self, window_id: str, window_start_time: datetime, window_end_time: datetime,
                       records_found: int, matches_created: int, feathers_with_records: List[str],
                       memory_usage_mb: Optional[float] = None, is_empty_window: bool = False):
        """
        Record the completion of window processing.
        
        Args:
            window_id: Unique identifier for the window
            window_start_time: Start time of the window
            window_end_time: End time of the window
            records_found: Number of records found in the window
            matches_created: Number of matches created from the window
            feathers_with_records: List of feather IDs that had records
            memory_usage_mb: Current memory usage in MB
            is_empty_window: Whether this window was empty (skipped)
        """
        # Calculate processing time
        processing_time = 0.0
        if self.last_window_start_time:
            processing_time = (datetime.now() - self.last_window_start_time).total_seconds()
        
        # Update counters
        self.windows_processed += 1
        self.matches_found += matches_created
        self.memory_usage_mb = memory_usage_mb
        
        # Update empty window statistics
        if is_empty_window:
            self.empty_windows_skipped += 1
        else:
            self.windows_with_data += 1
        
        # Calculate efficiency metrics
        if self.windows_processed > 0:
            self.skip_rate_percentage = (self.empty_windows_skipped / self.windows_processed) * 100
        
        # Estimate time saved: assume each empty window would have taken 50ms if fully processed
        # vs <1ms with quick check
        estimated_full_processing_time_per_window = 0.050 # 50ms
        actual_quick_check_time_per_window = 0.001 # 1ms
        time_saved_per_empty_window = estimated_full_processing_time_per_window - actual_quick_check_time_per_window
        self.time_saved_by_skipping_seconds = self.empty_windows_skipped * time_saved_per_empty_window
        
        # Record processing time for estimation (only for non-empty windows for accurate estimates)
        if not is_empty_window:
            self.time_estimator.record_window_processing(processing_time)
        
        # Create window progress data
        window_progress = WindowProgressData(
            window_id=window_id,
            window_start_time=window_start_time,
            window_end_time=window_end_time,
            records_found=records_found,
            matches_created=matches_created,
            processing_time_seconds=processing_time,
            feathers_with_records=feathers_with_records,
            memory_usage_mb=memory_usage_mb
        )
        
        # Emit completion event
        event = ProgressEvent(
            event_type=ProgressEventType.WINDOW_COMPLETE,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            window_progress=window_progress
        )
        self._emit_event(event)
        
        # Emit progress update on every window completion
        # The terminal logger handles throttling to prevent flooding
        self._emit_progress_update()
    
    def report_batch_complete(self, batch_size: int, batch_matches: int, 
                            additional_data: Optional[Dict[str, Any]] = None):
        """
        Report completion of a batch of windows (for parallel processing).
        
        Args:
            batch_size: Number of windows in the batch
            batch_matches: Number of matches found in the batch
            additional_data: Additional batch-specific data
        """
        event = ProgressEvent(
            event_type=ProgressEventType.BATCH_COMPLETE,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=f"Batch complete: {batch_size} windows, {batch_matches} matches",
            additional_data=additional_data or {}
        )
        self._emit_event(event)
    
    def report_streaming_enabled(self, reason: str, database_path: str):
        """
        Report that streaming mode has been enabled.
        
        Args:
            reason: Reason why streaming was enabled
            database_path: Path to streaming database
        """
        self.streaming_mode = True
        
        event = ProgressEvent(
            event_type=ProgressEventType.STREAMING_ENABLED,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=f"Streaming enabled: {reason}",
            additional_data={
                'reason': reason,
                'database_path': database_path
            }
        )
        self._emit_event(event)
    
    def report_memory_warning(self, current_usage_mb: float, limit_mb: float, message: str):
        """
        Report a memory usage warning.
        
        Args:
            current_usage_mb: Current memory usage in MB
            limit_mb: Memory limit in MB
            message: Warning message
        """
        self.memory_usage_mb = current_usage_mb
        
        event = ProgressEvent(
            event_type=ProgressEventType.MEMORY_WARNING,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=message,
            additional_data={
                'current_usage_mb': current_usage_mb,
                'limit_mb': limit_mb,
                'usage_percentage': (current_usage_mb / limit_mb) * 100
            }
        )
        self._emit_event(event)
    
    def report_error(self, error_message: str, error_details: Optional[str] = None):
        """
        Report an error during processing.
        
        Args:
            error_message: Brief error description
            error_details: Detailed error information (e.g., stack trace)
        """
        event = ProgressEvent(
            event_type=ProgressEventType.ERROR_OCCURRED,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=error_message,
            error_details=error_details
        )
        self._emit_event(event)
    
    def complete_scanning(self):
        """Mark scanning as complete"""
        event = ProgressEvent(
            event_type=ProgressEventType.SCANNING_COMPLETE,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=f"Scanning complete: {self.matches_found} matches in {self.windows_processed} windows"
        )
        self._emit_event(event)
    
    def report_database_query_start(self, window_id: str, total_feathers: int):
        """
        Report the start of database querying for a window.
        
        Args:
            window_id: Unique identifier for the window
            total_feathers: Total number of feathers to query
        """
        event = ProgressEvent(
            event_type=ProgressEventType.DATABASE_QUERY_START,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=f"Querying {total_feathers} feathers for window {window_id}",
            additional_data={
                'window_id': window_id,
                'total_feathers': total_feathers,
                'feathers_queried': 0
            }
        )
        self._emit_event(event)
    
    def report_database_query_progress(self, window_id: str, feather_id: str, 
                                     feathers_queried: int, total_feathers: int, 
                                     records_found: int):
        """
        Report progress during database querying.
        
        Args:
            window_id: Unique identifier for the window
            feather_id: ID of the feather being queried
            feathers_queried: Number of feathers already queried
            total_feathers: Total number of feathers to query
            records_found: Number of records found in this feather
        """
        event = ProgressEvent(
            event_type=ProgressEventType.DATABASE_QUERY_PROGRESS,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=f"Querying {feather_id}: {records_found} records ({feathers_queried}/{total_feathers})",
            additional_data={
                'window_id': window_id,
                'feather_id': feather_id,
                'feathers_queried': feathers_queried,
                'total_feathers': total_feathers,
                'records_found': records_found
            }
        )
        self._emit_event(event)
    
    def report_database_query_complete(self, window_id: str, total_feathers: int, 
                                     total_records: int, query_time_seconds: float):
        """
        Report completion of database querying for a window.
        
        Args:
            window_id: Unique identifier for the window
            total_feathers: Total number of feathers queried
            total_records: Total number of records found
            query_time_seconds: Time taken for all queries
        """
        event = ProgressEvent(
            event_type=ProgressEventType.DATABASE_QUERY_COMPLETE,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message=f"Query complete: {total_records} records from {total_feathers} feathers ({query_time_seconds:.2f}s)",
            additional_data={
                'window_id': window_id,
                'total_feathers': total_feathers,
                'total_records': total_records,
                'query_time_seconds': query_time_seconds
            }
        )
        self._emit_event(event)
    
    def request_cancellation(self):
        """Request cancellation of the scanning operation"""
        self.cancellation_token.request_cancellation()
        
        event = ProgressEvent(
            event_type=ProgressEventType.CANCELLATION_REQUESTED,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress(),
            message="Cancellation requested"
        )
        self._emit_event(event)
    
    def is_cancelled(self) -> bool:
        """Check if cancellation has been requested"""
        return self.cancellation_token.is_cancelled()
    
    def check_cancellation(self):
        """Check for cancellation and raise exception if cancelled"""
        self.cancellation_token.check_cancellation()
    
    def register_cancellation_callback(self, callback: Callable[[], None]):
        """Register a callback for when cancellation is requested"""
        self.cancellation_token.register_callback(callback)
    
    def _create_overall_progress(self) -> OverallProgressData:
        """
        Create overall progress data snapshot with accurate time estimates.
        
        OPTIMIZATION: Caches result for a short duration to prevent redundant
        expensive calculations during high-frequency events.
        """
        import time
        current_time_float = time.time()
        
        # Check cache (Requirement 6.3 - Performance optimization)
        if (self._last_overall_progress_cache and 
            (current_time_float - self._last_overall_progress_time) < self._overall_progress_cache_duration):
            # Update frequently changing fields in the cached object 
            # as these are cheap to update and might have changed
            self._last_overall_progress_cache.windows_processed = self.windows_processed
            self._last_overall_progress_cache.matches_found = self.matches_found
            self._last_overall_progress_cache.current_window_time = self.current_window_time
            # Update empty window statistics (Requirements 3.3)
            self._last_overall_progress_cache.windows_with_data = self.windows_with_data
            self._last_overall_progress_cache.empty_windows_skipped = self.empty_windows_skipped
            self._last_overall_progress_cache.skip_rate_percentage = self.skip_rate_percentage
            self._last_overall_progress_cache.time_saved_by_skipping_seconds = self.time_saved_by_skipping_seconds
            return self._last_overall_progress_cache
            
        # Calculate processing rate based on actual elapsed time
        processing_rate = None
        if self.operation_start_time and self.windows_processed > 0:
            elapsed_seconds = (datetime.now() - self.operation_start_time).total_seconds()
            if elapsed_seconds > 0:
                processing_rate = self.windows_processed / elapsed_seconds
        
        # Calculate new snapshot (expensive)
        new_progress = OverallProgressData(
            windows_processed=self.windows_processed,
            total_windows=self.total_windows,
            matches_found=self.matches_found,
            current_window_time=self.current_window_time,
            estimated_completion_time=self.time_estimator.estimate_completion_time(
                self.windows_processed, self.total_windows
            ),
            time_remaining_seconds=self.time_estimator.get_time_remaining(
                self.windows_processed, self.total_windows
            ),
            processing_rate_windows_per_second=processing_rate,
            memory_usage_mb=self.memory_usage_mb,
            streaming_mode=self.streaming_mode,
            processing_mode=self.processing_mode,
            windows_with_data=self.windows_with_data,
            empty_windows_skipped=self.empty_windows_skipped,
            skip_rate_percentage=self.skip_rate_percentage,
            time_saved_by_skipping_seconds=self.time_saved_by_skipping_seconds
        )
        
        # Update cache
        self._last_overall_progress_cache = new_progress
        self._last_overall_progress_time = current_time_float
        
        return new_progress
    
    def _emit_progress_update(self):
        """Emit a general progress update event"""
        event = ProgressEvent(
            event_type=ProgressEventType.WINDOW_PROGRESS,
            timestamp=datetime.now(),
            overall_progress=self._create_overall_progress()
        )
        self._emit_event(event)
    
    def _emit_event(self, event: ProgressEvent):
        """
        Emit a progress event to all listeners.
        
        OPTIMIZATION: Throttles high-frequency events to maintain engine performance.
        
        Args:
            event: ProgressEvent to emit
        """
        import time
        current_time = time.time()
        
        # Initialize throttling state if needed
        if not hasattr(self, '_last_event_times'):
            self._last_event_times = {}
        
        # Determine throttle duration based on event type
        throttle_duration = 0.0
        if event.event_type == ProgressEventType.DATABASE_QUERY_PROGRESS:
            throttle_duration = 0.5 # 500ms for database queries (very frequent)
        elif event.event_type == ProgressEventType.WINDOW_PROGRESS:
            throttle_duration = WINDOW_PROGRESS_THROTTLE_S # 250ms for progress updates
        elif event.event_type == ProgressEventType.WINDOW_COMPLETE:
            # Always throttle window completion to 250ms to prevent GUI flooding when processing empty windows rapidly
            if self.windows_processed < self.total_windows:
                throttle_duration = 0.25

        # Apply throttling
        if throttle_duration > 0:
            last_time = self._last_event_times.get(event.event_type, 0.0)
            if (current_time - last_time) < throttle_duration:
                # Still within throttle window, skip unless it's the very last item
                # - of the run, or of a phase: a phase's final N/N was dropped
                # whenever it came within 250 ms of the one before, so the bar
                # and status line never showed the phase finished (D152-CEBAR).
                if self.windows_processed < self.total_windows and not _is_phase_end(event):
                    return
        
        # Update last event time
        self._last_event_times[event.event_type] = current_time
        
        for listener in self.listeners:
            try:
                listener.on_progress_event(event)
            except Exception as e:
                if self.debug_mode:
                    # logger.info(f"[Progress] Error in listener {type(listener).__name__}: {e}")
                    pass