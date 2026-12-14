"""
SQL-Based Semantic Mapper

This module implements semantic mapping using proper regex pattern matching.

Approach:
1. Create semantic_rules table with full regex patterns
2. Load all matches from database
3. Apply regex patterns to matched_application field
4. Update matches with semantic data

Key Fix: Uses proper regex matching instead of substring search to avoid over-matching.
"""

import sqlite3
from correlation_engine.engine.gui_pump import pump_gui
import json
import time
import logging
import os
from typing import Dict, List, Any, Tuple, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

logger = logging.getLogger(__name__)


def _utc_now_text():
    """'YYYY-MM-DD HH:MM:SS' in UTC for the debug log (it wrote local time)."""
    try:
        from utils.time_utils import get_current_forensic_timestamp
        return get_current_forensic_timestamp()
    except Exception:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# Settings -> Semantic Mappings -> "Semantic mapping engine" (GlobalConfig),
# as (global setting, mapper config key, conversion). They win over the JSON
# file: the JSON is the shipped default, the Settings page is the analyst.
_GLOBAL_SETTINGS = (
    ("semantic_worker_count", "worker_count", lambda v: max(1, int(v))),
    ("semantic_fts_skip_coverage", "fts_skip_coverage", lambda v: min(1.0, max(0.0, float(v) / 100.0))),
    ("semantic_candidate_chunk_size", "candidate_chunk_size", lambda v: max(100, int(v))),
    ("semantic_debug_log", "debug_log", bool),
)


def _default_config_path():
    """configs/semantic_mapping_config.json beside the application (not the
    working folder - a frozen build started from elsewhere never found it)."""
    try:
        from utils.path_utils import PathUtils
        path = os.path.join(str(PathUtils.get_app_root()), "configs", "semantic_mapping_config.json")
        if os.path.exists(path):
            return path
    except Exception:
        pass
    return os.path.join("configs", "semantic_mapping_config.json")


_NOT_CACHED = object()


def _is_term_word(word):
    """A word the FTS5 prefilter can search for: 3+ characters, alphanumeric."""
    return len(word) >= 3 and word.replace('_', '').replace('-', '').isalnum()


def _regex_term_alternatives(value):
    """The words of each `|` alternative of a regex, for FTS5 terms.

    Lookarounds and inline flags are dropped (`(?<![A-Za-z0-9])CMD` keeps
    CMD); a group's brackets become spaces, so `(?:MY|FAKE)(?:CHROME|EDGE)`
    gives CHROME and EDGE rather than nothing - deleting `(?:...)` whole lost
    every term of such a rule."""
    import re
    text = re.sub(r'\(\?<?[=!][^)]*\)', ' ', str(value))
    text = re.sub(r'\(\?[a-zA-Z]+\)', ' ', text)
    text = re.sub(r'\(\?(?::|P<\w+>)', '(', text)
    out = []
    for alt in text.split('|'):
        clean = re.sub(r'[\\+*?\[\](){}^$.]', ' ', alt.replace('\\.', ' '))
        out.append([w for w in clean.split() if _is_term_word(w)])
    return out


def _row_holds(condition, record, compiled):
    """One condition on one record, as the SQL path reads a field: name
    without case, value upper-cased; `compiled` is the regex or None."""
    wanted = str(condition.get('field_name')).lower()
    value = next((v for k, v in record.items() if str(k).lower() == wanted), None)
    pattern, op = condition.get('value'), condition.get('operator')
    if pattern is None or pattern == '*' or op == 'wildcard':
        return value is not None and bool(str(value).strip())
    if value is None:
        return False
    text = str(value).upper()
    if op == 'regex':
        return bool(compiled is not None and compiled.search(text))
    if op == 'contains':
        return str(pattern).upper() in text
    if op == 'equals':
        return str(pattern).upper() == text
    return False


def _same_row_ok(conditions, feather_data, get_pattern):
    """True unless two or more conditions name one feather and no single
    row of it holds them all. Conditions on the match itself
    (`_identity`, `matched_application`) take no part."""
    groups = {}
    for c in conditions:
        fid = c.get('feather_id')
        if fid in ('_identity', '', None) or c.get('field_name') in ('matched_application', 'identity_value'):
            continue
        groups.setdefault(str(fid).lower(), []).append(c)
    for fid, conds in groups.items():
        if len(conds) < 2:
            continue
        compiled = [get_pattern(c['value']) if c.get('operator') == 'regex' and c.get('value') not in (None, '*')
                    else None for c in conds]
        rows = [r for name, content in (feather_data or {}).items() if str(name).lower() == fid
                for r in (content if isinstance(content, list) else [content])
                if isinstance(r, dict) and r.get('_table') != 'feather_metadata']
        if not any(all(_row_holds(c, r, rx) for c, rx in zip(conds, compiled)) for r in rows):
            return False
    return True


def _presence_hit(condition, feather_data, matched_application):
    """(field, feather, value) of the first non-empty value of the condition's
    field in the feather it names (any feather for '_identity' or none), or
    None. The match's own application stands for `matched_application` and
    `identity_value`. feather_metadata rows are not evidence."""
    field_name = condition.get('field_name')
    if field_name in ('matched_application', 'identity_value') and matched_application:
        return (field_name, '_match', str(matched_application))
    want = condition.get('feather_id')
    want = None if want in ('_identity', '', None) else str(want).lower()
    wanted_field = str(field_name).lower()
    for fname, content in (feather_data or {}).items():
        if want is not None and str(fname).lower() != want:
            continue
        for record in (content if isinstance(content, list) else [content]):
            if not isinstance(record, dict) or record.get('_table') == 'feather_metadata':
                continue
            # Field names without case and a blank value as empty, as the
            # evaluator's smart lookup reads them.
            for key, value in record.items():
                if str(key).lower() == wanted_field and value is not None and str(value).strip():
                    return (key, fname, str(value))
    return None


class SQLSemanticMapper:
    """
    SQL-based semantic mapper that uses proper regex pattern matching.
    
    This fixes the over-matching issue by:
    - Keeping full regex patterns intact (not splitting into terms)
    - Using re.search() for proper regex matching
    - Matching against the actual field value (matched_application)
    - Not using substring search which caused false positives
    """
    
    def __init__(self, database_path: str, execution_id: int, config: Dict[str, Any] = None, config_path: Optional[str] = None,
                 cancel_check=None):
        """
        Initialize SQL semantic mapper.

        Args:
            database_path: Path to correlation database
            execution_id: Execution ID to process
            config: Optional configuration dictionary (takes precedence over config_path)
            config_path: Optional path to configuration JSON file
            cancel_check: Optional callable, True once the run was asked to
                stop. Checked between candidate chunks: the phase ran for most
                of an hour on a large case and never looked at the flag, so
                Stop waited 15 s and then killed the thread - no results row,
                no statistics, no log line.
        """
        self.database_path = database_path
        self.execution_id = execution_id
        self.conn = None
        self.cursor = None
        self._cancel_check = cancel_check
        self.cancelled = False
        
        # Load configuration from file or use provided config
        self._config_file = None
        self._from_settings = {}
        if config is not None:
            self.config = config
        else:
            self.config = self._load_config(config_path)
            self._apply_global_settings()
        
        # Validate configuration and log warnings
        warnings = self._validate_config(self.config)
        for warning in warnings:
            logger.warning(f"Configuration validation warning: {warning}")
        
        # Pattern caching for performance (thread-safe OrderedDict LRU)
        from collections import OrderedDict
        import threading
        self._pattern_cache = OrderedDict() # pattern_str -> compiled re.Pattern
        self._pattern_cache_lock = threading.Lock()
        self._pattern_cache_max_size = self.config.get('pattern_cache_size', 10000)
        
        # Debug logging for false positive debugging
        self._debug_log_file = None
        self._init_debug_logging()
    
    def connect(self):
        """Connect to database with timeout."""
        # Use a longer timeout to avoid lock issues
        self.conn = sqlite3.connect(self.database_path, timeout=30.0)
        self.cursor = self.conn.cursor()
        
        # Enable WAL mode for better concurrency
        self.cursor.execute("PRAGMA journal_mode=WAL")
        
        # Optimize for bulk operations
        self.cursor.execute("PRAGMA synchronous=NORMAL")
        self.cursor.execute("PRAGMA cache_size=10000")
    
    def _stop_requested(self) -> bool:
        """True once the run was asked to stop (remembered in self.cancelled)."""
        if self.cancelled:
            return True
        if self._cancel_check is None:
            return False
        try:
            self.cancelled = bool(self._cancel_check())
        except Exception:
            return False
        return self.cancelled

    def close(self):
        """Close database connection and debug log file."""
        if self.conn:
            self.conn.close()
        self._close_debug_log()
    
    def _load_config(self, config_path: Optional[str] = None) -> Dict[str, Any]:
        """
        Load configuration from JSON file with defaults.
        
        Args:
            config_path: Optional path to configuration JSON file.
                        If None, uses default path: configs/semantic_mapping_config.json
        
        Returns:
            Configuration dictionary with defaults applied
        """
        # Default configuration values
        default_config = {
            'batch_size': 1000,
            'worker_count': 4,
            'min_indicators_default': 1,
            'pattern_cache_size': 10000,
            'max_pattern_matches': 100,
            'debug_mode': False,
            'log_file_path': 'correlation_engine/semantic_mapping_debug.log'
        }
        
        # If no config path provided, use default
        if config_path is None:
            config_path = _default_config_path()
        if os.path.exists(config_path):
            self._config_file = os.path.abspath(config_path)

        # Try to load configuration from file
        if os.path.exists(config_path):
            try:
                with open(config_path, 'r') as f:
                    loaded_config = json.load(f)
                    # Merge with defaults (loaded values take precedence)
                    config = {**default_config, **loaded_config}
                    logger.info(f"Loaded configuration from {config_path}")
                    return config
            except json.JSONDecodeError as e:
                logger.warning(f"Failed to parse configuration file {config_path}: {e}. Using defaults.")
                return default_config
            except Exception as e:
                logger.warning(f"Failed to load configuration file {config_path}: {e}. Using defaults.")
                return default_config
        else:
            logger.info(f"Configuration file {config_path} not found. Using defaults.")
            return default_config
    
    def _apply_global_settings(self):
        """Overlay the Settings page's semantic-mapping options on the file's.

        Through read_global_setting - the one place Settings are written
        (CaseHistoryManager); a value not saved there leaves the file's."""
        try:
            from config.case_history_manager import read_global_setting
        except Exception:
            return
        for setting, key, convert in _GLOBAL_SETTINGS:
            value = read_global_setting(setting, None)
            if value is None:
                continue
            try:
                self.config[key] = convert(value)
                self._from_settings[key] = self.config[key]
            except (TypeError, ValueError):
                logger.warning(f"[SQL Semantic] Ignoring setting {setting}={value!r}")

    def log_settings_in_force(self, rules_indexed=None, rules_total=None, rules_disabled=None):
        """The settings this run uses, once, at the start of the phase - so the
        case log says how a run was configured, not only what it found."""
        c = self.config
        src = lambda key: "Settings" if key in self._from_settings else "default"
        logger.info("[SQL Semantic] Settings in force:")
        logger.info(f"[SQL Semantic]   options file: {self._config_file or '(none - built-in defaults)'}")
        for rules_file in (getattr(self, 'rules_files', None) or []):
            logger.info(f"[SQL Semantic]   rules file: {rules_file}")
        if rules_total is not None:
            logger.info(f"[SQL Semantic]   rules: {rules_total} loaded, {rules_indexed} indexed, "
                        f"{rules_disabled or 0} disabled")
        logger.info(f"[SQL Semantic]   worker threads: {c.get('worker_count', 4)} ({src('worker_count')})")
        logger.info(f"[SQL Semantic]   FTS5 prefilter skipped above {c.get('fts_skip_coverage', 0.5):.0%} "
                    f"coverage ({src('fts_skip_coverage')}), sampled only from "
                    f"{c.get('fts_min_matches', 20000):,} matches")
        logger.info(f"[SQL Semantic]   candidates per chunk: {c.get('candidate_chunk_size', 20000):,} "
                    f"({src('candidate_chunk_size')})")
        logger.info(f"[SQL Semantic]   detailed debug log: "
                    f"{'on - ' + self._debug_log_path if self._debug_log_file else 'off'} ({src('debug_log')})")

    def _validate_config(self, config: Dict[str, Any]) -> List[str]:
        """
        Validate configuration values and return list of warnings.
        
        Args:
            config: Configuration dictionary to validate
        
        Returns:
            List of warning messages for invalid values
        """
        warnings = []
        
        # Validate batch_size
        if config.get('batch_size', 1) < 1:
            warnings.append("batch_size must be >= 1, using default: 1000")
            config['batch_size'] = 1000
        
        # Validate worker_count
        if config.get('worker_count', 1) < 1:
            warnings.append("worker_count must be >= 1, using default: 4")
            config['worker_count'] = 4
        
        # Validate min_indicators_default
        if config.get('min_indicators_default', 1) < 1:
            warnings.append("min_indicators_default must be >= 1, using default: 1")
            config['min_indicators_default'] = 1
        
        # Validate pattern_cache_size
        if config.get('pattern_cache_size', 1) < 1:
            warnings.append("pattern_cache_size must be >= 1, using default: 10000")
            config['pattern_cache_size'] = 10000
        
        # Validate max_pattern_matches
        if config.get('max_pattern_matches', 1) < 1:
            warnings.append("max_pattern_matches must be >= 1, using default: 100")
            config['max_pattern_matches'] = 100
        
        # Validate debug_mode
        if not isinstance(config.get('debug_mode', False), bool):
            warnings.append("debug_mode must be a boolean, using default: False")
            config['debug_mode'] = False
        
        # Apply debug mode settings
        if config.get('debug_mode', False):
            logger.info("Debug mode enabled: setting batch_size=1 and worker_count=1")
            config['batch_size'] = 1
            config['worker_count'] = 1
        
        return warnings
    
    def _get_cached_pattern(self, pattern_str: str, rule_id: str = None):
        """
        Get compiled regex pattern from cache, compiling if needed.
        
        Implements LRU eviction when cache exceeds max size.
        Flags generic patterns during compilation.
        
        Args:
            pattern_str: Regex pattern string to compile
            rule_id: Optional rule identifier for logging warnings
            
        Returns:
            Compiled re.Pattern object, or None if pattern is invalid
        """
        import re

        # Read without the lock: a dict read is atomic, and the lock on every
        # lookup - each condition of each rule on each match, from four worker
        # threads - was 55% of the identity run's samples on 76,000 matches.
        # The lock still guards the insert and eviction below; a hit no longer
        # refreshes LRU order, which only decides which of a few hundred
        # patterns is compiled again first. A cached None is an invalid
        # pattern, so a miss is told apart by the sentinel.
        cached = self._pattern_cache.get(pattern_str, _NOT_CACHED)
        if cached is not _NOT_CACHED:
            return cached

        # Compile outside lock to avoid holding it during re.compile
        try:
            compiled_pattern = re.compile(pattern_str, re.IGNORECASE)

            if rule_id and self._is_generic_pattern(pattern_str):
                logger.debug(
                    f"[Pattern Cache] Generic pattern detected in rule {rule_id}: {pattern_str[:100]}. "
                    f"Consider enabling multi-indicator validation."
                )
        except re.error as e:
            error_message = str(e)
            logger.warning(f"[Pattern Cache] Invalid regex pattern: {pattern_str[:100]} - {error_message}")
            if rule_id:
                self._log_compilation_error(rule_id, pattern_str, error_message)
            compiled_pattern = None

        with self._pattern_cache_lock:
            # Double-check: may have been added by another thread
            if pattern_str in self._pattern_cache:
                return self._pattern_cache[pattern_str]

            if len(self._pattern_cache) >= self._pattern_cache_max_size:
                self._pattern_cache.popitem(last=False)

            self._pattern_cache[pattern_str] = compiled_pattern

        return compiled_pattern

    def _clear_pattern_cache(self):
        """Clear all cached patterns."""
        with self._pattern_cache_lock:
            self._pattern_cache.clear()
    
    def _init_debug_logging(self):
        """
        Initialize the detailed debug log, when the setting asks for it.

        Creates a log file at: {case_directory}/logs/semantic_mapping_debug.log
        
        Handles file I/O errors gracefully by logging warnings and continuing without debug logging.
        """
        self._debug_log_path = None
        # Only when asked for (Settings -> Semantic Mappings -> "Detailed
        # debug log"): one line per rule match, which on a large run is a
        # large file. It used to be opened on every run, outside the case's
        # logs folder (<case>/Correlation/correlation_engine/), where neither
        # Settings -> Logs nor anyone looking for a log would find it.
        if not self.config.get('debug_log', False):
            return
        try:
            # <case>/logs - the open case's logs folder, else the one beside
            # this results database (<case>/Correlation/output/...).
            logs_dir = None
            try:
                from utils.logging_setup import current_logs_dir
                logs_dir = current_logs_dir()
            except Exception:
                logs_dir = None
            if not logs_dir:
                case_directory = os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.abspath(self.database_path))))
                logs_dir = os.path.join(case_directory, "logs")
            full_log_path = os.path.join(logs_dir, "semantic_mapping_debug.log")
            self._debug_log_path = full_log_path

            # Create directory if it doesn't exist
            log_dir = os.path.dirname(full_log_path)
            os.makedirs(log_dir, exist_ok=True)
            
            # Open log file in append mode
            self._debug_log_file = open(full_log_path, 'a', encoding='utf-8')
            
            # Write header with timestamp
            from datetime import datetime
            timestamp = _utc_now_text()
            self._debug_log_file.write(f"\n{'='*80}\n")
            self._debug_log_file.write(f"[{timestamp}] Semantic Mapping Debug Log - Execution ID: {self.execution_id}\n")
            self._debug_log_file.write(f"{'='*80}\n")
            self._debug_log_file.flush()
            
            logger.info(f"Debug logging initialized: {full_log_path}")
            
        except Exception as e:
            logger.warning(f"Failed to initialize debug logging: {e}. Continuing without debug log file.")
            self._debug_log_file = None
    
    def _log_rule_match(
        self, 
        rule_id: str, 
        matched_conditions: List[str],
        matched_feathers: List[str],
        confidence: float
    ):
        """
        Log successful rule match to debug file.
        
        Args:
            rule_id: Rule identifier
            matched_conditions: List of condition names that matched
            matched_feathers: List of feather names that matched
            confidence: Confidence score for the match
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            # Format matched conditions and feathers
            conditions_str = ",".join(matched_conditions) if matched_conditions else "none"
            feathers_str = ",".join(matched_feathers) if matched_feathers else "none"
            
            log_entry = (
                f"[{timestamp}] MATCH | "
                f"rule_id={rule_id} | "
                f"conditions={len(matched_conditions)} | "
                f"condition_names=[{conditions_str}] | "
                f"feathers=[{feathers_str}] | "
                f"confidence={confidence:.2f}\n"
            )
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write rule match to debug log: {e}")
    
    def _log_compilation_error(self, rule_id: str, pattern: str, error_message: str):
        """
        Log regex compilation error to debug file.
        
        Args:
            rule_id: Rule identifier
            pattern: Pattern string that failed to compile
            error_message: Error message from regex compiler
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            # Truncate pattern if too long
            pattern_display = pattern[:100] + "..." if len(pattern) > 100 else pattern
            
            log_entry = (
                f"[{timestamp}] COMPILATION_ERROR | "
                f"rule_id={rule_id} | "
                f"pattern={pattern_display} | "
                f"error={error_message}\n"
            )
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write compilation error to debug log: {e}")
    
    def _log_fts5_unavailable(self, error_message: str):
        """
        Log FTS5 unavailability warning to debug file.
        
        Args:
            error_message: Error message from FTS5 initialization
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            log_entry = (
                f"[{timestamp}] FTS5_UNAVAILABLE | "
                f"error={error_message} | "
                f"fallback=regex_only_matching\n"
            )
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write FTS5 unavailable warning to debug log: {e}")
    
    def _log_fts5_zero_results(self, term_count: int):
        """
        Log FTS5 zero results fallback to debug file.
        
        Args:
            term_count: Number of FTS5 terms that were used in the query
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            log_entry = (
                f"[{timestamp}] FTS5_ZERO_RESULTS | "
                f"terms={term_count} | "
                f"fallback=process_all_matches\n"
            )
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write FTS5 zero results warning to debug log: {e}")
    
    def _log_database_error(self, operation: str, batch_num: int, error_message: str):
        """
        Log database operation error to debug file.
        
        Args:
            operation: Operation that failed (e.g., "batch_update", "commit", "rollback")
            batch_num: Batch number where error occurred
            error_message: Error message from database
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            log_entry = (
                f"[{timestamp}] DATABASE_ERROR | "
                f"operation={operation} | "
                f"batch={batch_num} | "
                f"error={error_message}\n"
            )
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write database error to debug log: {e}")
    
    def _log_worker_error(self, worker_id: int, error_message: str):
        """
        Log worker thread error to debug file.
        
        Args:
            worker_id: Worker thread identifier
            error_message: Error message from worker
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            log_entry = (
                f"[{timestamp}] WORKER_ERROR | "
                f"worker_id={worker_id} | "
                f"error={error_message}\n"
            )
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write worker error to debug log: {e}")
    
    def _log_summary(self, stats: Dict[str, Any]):
        """
        Log summary statistics to debug file.
        
        Args:
            stats: Dictionary containing summary statistics:
                - rules_evaluated: Number of rules evaluated
                - matches_found: Number of matches found
                - processing_time: Processing time in seconds
                - throughput: Matches per second
                - validation_failures: Number of multi-indicator validation failures
                - pattern_warnings: Number of pattern warnings
                - compilation_errors: Number of compilation errors
        """
        if self._debug_log_file is None:
            return
        
        try:
            from datetime import datetime
            timestamp = _utc_now_text()
            
            log_entry = (
                f"[{timestamp}] SUMMARY | "
                f"rules_evaluated={stats.get('rules_evaluated', 0)} | "
                f"matches_found={stats.get('matches_found', 0)} | "
                f"time={stats.get('processing_time', 0):.2f}s | "
                f"throughput={stats.get('throughput', 0):.1f}/s"
            )
            
            # Add optional statistics if present
            if 'validation_failures' in stats:
                log_entry += f" | validation_failures={stats['validation_failures']}"
            if 'pattern_warnings' in stats:
                log_entry += f" | pattern_warnings={stats['pattern_warnings']}"
            if 'compilation_errors' in stats:
                log_entry += f" | compilation_errors={stats['compilation_errors']}"
            
            log_entry += "\n"
            
            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()
            
        except Exception as e:
            logger.warning(f"Failed to write summary to debug log: {e}")

    def _log_batch_progress(self, batch_num: int, total_batches: int, batch_size: int, total_updated: int):
        """
        Log batch processing progress to debug file.

        Args:
            batch_num: Current batch number (1-indexed)
            total_batches: Total number of batches
            batch_size: Number of records in this batch
            total_updated: Total number of records updated so far
        """
        if self._debug_log_file is None:
            return

        try:
            from datetime import datetime
            timestamp = _utc_now_text()

            log_entry = (
                f"[{timestamp}] BATCH_PROGRESS | "
                f"batch={batch_num}/{total_batches} | "
                f"batch_size={batch_size} | "
                f"total_updated={total_updated}\n"
            )

            self._debug_log_file.write(log_entry)
            self._debug_log_file.flush()

        except Exception as e:
            logger.warning(f"Failed to write batch progress to debug log: {e}")

    
    def _close_debug_log(self):
        """Close debug log file."""
        if self._debug_log_file is not None:
            try:
                from datetime import datetime
                timestamp = _utc_now_text()
                self._debug_log_file.write(f"[{timestamp}] Debug logging session ended\n")
                self._debug_log_file.write(f"{'='*80}\n\n")
                self._debug_log_file.close()
                self._debug_log_file = None
            except Exception as e:
                logger.warning(f"Failed to close debug log file: {e}")
        logger.info("[Pattern Cache] Cache cleared")

    def _validate_multi_indicator_rule(self, rule: Dict[str, Any], matched_conditions_count: int) -> Tuple[bool, str]:
        """
        Validate that rule has sufficient indicators.

        This method enforces multi-indicator validation for rules that require
        multiple independent indicators to match before triggering an alert.

        Args:
            rule: Dictionary containing rule data with fields:
                  - rule_id: Rule identifier
                  - _requires_multi_indicator: Boolean flag (optional, default: False)
                  - _min_indicators: Minimum required indicators (optional, default: 1)
                  - conditions_json: JSON string of conditions
            matched_conditions_count: Number of conditions that matched

        Returns:
            Tuple of (is_valid, reason):
                - is_valid: True if rule passes validation, False otherwise
                - reason: String explaining validation result
        """
        # Extract rule fields
        rule_id = rule.get('rule_id', 'unknown')
        requires_multi = rule.get('_requires_multi_indicator', False)
        # A rule saved with "_min_indicators": null (or text) is read as the
        # default: comparing None raised TypeError, which escaped to the
        # per-match handler and dropped every rule's labels for that match.
        try:
            min_indicators = max(1, int(rule.get('_min_indicators')))
        except (TypeError, ValueError):
            try:
                min_indicators = max(1, int(self.config.get('min_indicators_default', 1) or 1))
            except (TypeError, ValueError):
                min_indicators = 1

        # Backward compatibility: if _requires_multi_indicator is not set, allow single-indicator matching
        if not requires_multi:
            return (True, "Single-indicator matching (backward compatibility)")

        # Parse conditions to get total count
        try:
            conditions = json.loads(rule.get('conditions_json', '[]'))
            total_conditions = len(conditions)
        except (json.JSONDecodeError, TypeError):
            logger.warning(f"[Multi-Indicator] Rule {rule_id}: Failed to parse conditions_json")
            return (False, "Failed to parse conditions")

        # Edge case: _min_indicators > total conditions
        if min_indicators > total_conditions:
            logger.warning(
                f"[Multi-Indicator] Rule {rule_id}: _min_indicators ({min_indicators}) "
                f"> total conditions ({total_conditions}). Rule is unmatchable."
            )
            return (False, f"Unmatchable: requires {min_indicators} indicators but only has {total_conditions} conditions")

        # Validate threshold
        if matched_conditions_count >= min_indicators:
            return (True, f"Matched {matched_conditions_count}/{min_indicators} required indicators")
        else:
            # Log validation failure
            self._log_validation_failure(rule_id, matched_conditions_count, min_indicators)
            return (False, f"Insufficient indicators: {matched_conditions_count}/{min_indicators}")

    def _log_validation_failure(self, rule_id: str, matched_count: int, required_count: int):
        """
        Log multi-indicator validation failure.

        Args:
            rule_id: Rule identifier
            matched_count: Number of indicators that matched
            required_count: Number of indicators required
        """
        logger.info(
            f"[Multi-Indicator] VALIDATION_FAIL | rule_id={rule_id} | "
            f"matched={matched_count} | required={required_count}"
        )
        
        # Also write to debug log file
        if self._debug_log_file is not None:
            try:
                from datetime import datetime
                timestamp = _utc_now_text()
                
                log_entry = (
                    f"[{timestamp}] VALIDATION_FAIL | "
                    f"rule_id={rule_id} | "
                    f"matched={matched_count} | "
                    f"required={required_count}\n"
                )
                
                self._debug_log_file.write(log_entry)
                self._debug_log_file.flush()
                
            except Exception as e:
                logger.warning(f"Failed to write validation failure to debug log: {e}")

    def _is_generic_pattern(self, pattern_str: str) -> bool:
        """
        Detect if a regex pattern is overly generic.

        Generic patterns are those that match very broadly and should require
        multi-indicator validation to avoid false positives.

        Examples of generic patterns:
        - ".*" - matches anything
        - ".+" - matches any non-empty string
        - "\\w+" - matches any word
        - ".*CHROME.*" - matches anything containing CHROME

        Args:
            pattern_str: Regex pattern string to check

        Returns:
            True if pattern is generic, False otherwise
        """
        import re

        # Patterns that are purely generic
        purely_generic = [
            r'^\.[\*\+]$', # .* or .+
            r'^\\w[\*\+]$', # \w* or \w+
            r'^\\d[\*\+]$', # \d* or \d+
            r'^\\s[\*\+]$', # \s* or \s+
            r'^\.\*$', # .*
            r'^\.\+$', # .+
        ]

        for generic_pattern in purely_generic:
            if re.match(generic_pattern, pattern_str):
                return True

        # Patterns that start and end with .* or .+ (e.g., ".*CHROME.*")
        if re.match(r'^\.\*.*\.\*$', pattern_str) or re.match(r'^\.\+.*\.\+$', pattern_str):
            return True

        # Count the ratio of specific characters to wildcards
        # If more than 50% of the pattern is wildcards, it's generic
        wildcard_chars = pattern_str.count('.*') + pattern_str.count('.+') + pattern_str.count('\\w+') + pattern_str.count('\\d+')
        total_length = len(pattern_str)

        if total_length > 0 and (wildcard_chars * 2) / total_length > 0.5:
            return True

        return False

    def _validate_pattern_specificity(self, operator: str, value: str, rule_id: str) -> bool:
        """
        Validate pattern specificity and log warnings for overly broad patterns.

        Checks:
        - For "contains" operator: string should be at least 3 characters
        - For "regex" operator: pattern should not be purely generic

        Args:
            operator: Condition operator (regex, contains, equals)
            value: Pattern or string value
            rule_id: Rule identifier for logging

        Returns:
            True if pattern passes validation, False if warning was logged
        """
        has_warning = False

        # Check "contains" operator for short strings
        if operator == "contains":
            if len(value) < 3:
                logger.warning(
                    f"[Pattern Validation] Rule {rule_id}: 'contains' operator with short string "
                    f"(length={len(value)}). This may cause false positives. "
                    f"Consider using longer strings (>= 3 characters)."
                )
                has_warning = True

        # Check "regex" operator for generic patterns
        elif operator == "regex":
            if self._is_generic_pattern(value):
                logger.warning(
                    f"[Pattern Validation] Rule {rule_id}: Generic regex pattern detected: {value[:100]}. "
                    f"Consider enabling multi-indicator validation for this rule."
                )
                has_warning = True

        return not has_warning

    def _log_pattern_warning(self, rule_id: str, pattern: str, match_count: int):
        """
        Log warning for patterns that match too many identities.

        This helps identify overly generic patterns that may cause false positives.

        Args:
            rule_id: Rule identifier
            pattern: Pattern string that matched too broadly
            match_count: Number of distinct identities matched
        """
        max_matches = self.config.get('max_pattern_matches', 100)

        logger.warning(
            f"[Pattern Validation] PATTERN_WARNING | rule_id={rule_id} | "
            f"pattern={pattern[:100]} | matches={match_count} | "
            f"threshold={max_matches} | "
            f"This pattern matches too many identities and may cause false positives."
        )
        
        # Also write to debug log file
        if self._debug_log_file is not None:
            try:
                from datetime import datetime
                timestamp = _utc_now_text()
                
                # Truncate pattern if too long
                pattern_display = pattern[:100] + "..." if len(pattern) > 100 else pattern
                
                log_entry = (
                    f"[{timestamp}] PATTERN_WARNING | "
                    f"rule_id={rule_id} | "
                    f"pattern={pattern_display} | "
                    f"matches={match_count} | "
                    f"threshold={max_matches}\n"
                )
                
                self._debug_log_file.write(log_entry)
                self._debug_log_file.flush()
                
            except Exception as e:
                logger.warning(f"Failed to write pattern warning to debug log: {e}")

    def _process_match_batch(
        self,
        matches_batch: List[Tuple],
        rules: List[Tuple],
        worker_id: int,
        progress_callback=None
    ) -> Tuple[List[Tuple[str, str]], int, Dict[str, set]]:
        """
        Process a batch of matches in a worker thread.
        Called by ThreadPoolExecutor workers.
        
        Args:
            matches_batch: List of (match_id, feather_records, matched_application) tuples
            rules: List of rule tuples (rule_id, logic_operator, conditions_json, requires_multi_indicator, min_indicators)
            worker_id: Worker thread identifier for logging
            progress_callback: Optional callback function to report progress
            
        Returns:
            Tuple of (results, errors, pattern_match_counts) where:
            - results: List of (match_id, matched_rule_ids) tuples
            - errors: Number of errors encountered
            - pattern_match_counts: Dict of pattern -> set of match_ids
        """
        import re
        
        # Each worker needs its own database connection for thread safety
        worker_conn = sqlite3.connect(self.database_path, timeout=30.0)
        worker_cursor = worker_conn.cursor()
        
        # Enable WAL mode for better concurrency
        worker_cursor.execute("PRAGMA journal_mode=WAL")
        worker_cursor.execute("PRAGMA synchronous=NORMAL")
        
        results = []
        errors = 0
        pattern_match_counts = {}

        # Pre-parse all rules' conditions_json once (not per-match)
        parsed_rules = []
        for rule_id, logic_operator, conditions_json, requires_multi_indicator, min_indicators in rules:
            try:
                conditions = json.loads(conditions_json)
            except (json.JSONDecodeError, Exception) as e:
                logger.error(f"[Worker {worker_id}] Error parsing rule {rule_id}: {e}")
                errors += 1
                continue
            # Normalize logic_operator to "AND"/"OR" — guard against NULL or lowercase from DB
            normalized_op = (logic_operator or "AND").upper()
            if normalized_op not in ("AND", "OR"):
                normalized_op = "AND"
            if conditions:
                parsed_rules.append((rule_id, normalized_op, conditions, conditions_json, requires_multi_indicator, min_indicators))

        # Progress reporting interval (every 100 matches for consistent reporting)
        batch_size = len(matches_batch)
        progress_interval = 100
        last_reported_idx = 0

        try:
            for idx, (match_id, feather_records, matched_application) in enumerate(matches_batch):
                # Stop inside a chunk too: a chunk takes several seconds, and the
                # window kills a thread that has not stopped after its wait.
                if idx and idx % 500 == 0 and self._stop_requested():
                    break
                try:
                    if not feather_records:
                        continue

                    # Report progress periodically
                    if progress_callback and (idx + 1) % progress_interval == 0:
                        increment = (idx + 1) - last_reported_idx
                        progress_callback(worker_id, increment)
                        last_reported_idx = idx + 1

                    # Parse feather_records JSON
                    try:
                        feather_data = json.loads(feather_records)
                    except json.JSONDecodeError as e:
                        logger.warning(f"[Worker {worker_id}] Malformed JSON in match {match_id}: {e}")
                        errors += 1
                        continue
                    except Exception as e:
                        logger.warning(f"[Worker {worker_id}] Error parsing JSON in match {match_id}: {e}")
                        errors += 1
                        continue

                    if not isinstance(feather_data, dict):
                        logger.warning(f"[Worker {worker_id}] Non-dict feather_records in match {match_id}: {type(feather_data)}")
                        errors += 1
                        continue

                    # Every value of this match by lower-cased field name, in
                    # feather / record / key order - built on first use and
                    # shared by all rules. Strategy 3 used to walk every key
                    # of every record per rule and condition (387M str.lower
                    # calls for one wing).
                    field_index = None

                    # Find matching rules
                    matched_rules = set()
                    # rule_id -> [{field, feather, value}] for the
                    # conditions that were satisfied. Only kept for rules
                    # that go on to match.
                    rule_hits = {}

                    for rule_id, logic_operator, conditions, conditions_json, requires_multi_indicator, min_indicators in parsed_rules:
                        all_conditions_met = True
                        matched_conditions_count = 0

                        for condition in conditions:
                            try:
                                field_name = condition['field_name']
                                pattern = condition['value']
                                operator = condition['operator']

                                if pattern is None or pattern == "*" or operator == "wildcard":
                                    # A presence condition: the field is there
                                    # and not empty, in the feather it names -
                                    # what config/semantic_mapping reads it as.
                                    # This path skipped it, so a rule of only
                                    # presence conditions never fired here and
                                    # `X AND B.*` never asked whether B existed.
                                    hit = _presence_hit(condition, feather_data, matched_application)
                                    if hit is None:
                                        all_conditions_met = False
                                        if logic_operator == "AND":
                                            break
                                    else:
                                        matched_conditions_count += 1
                                        rule_hits.setdefault(rule_id, []).append({
                                            'field': hit[0], 'feather': hit[1], 'value': hit[2][:200]})
                                    continue

                                condition_met = False
                                # What actually satisfied this condition, so the
                                # stored evidence can name the value an analyst
                                # saw rather than echoing the rule's own regex.
                                cond_hit = None

                                # STRATEGY 1: Check matched_application column directly
                                # identity_value is the match's own identity:
                                # the Identity phase writes it into the records,
                                # a Time run never does, so a rule on it
                                # (identity-generic-executable) could not fire
                                # there. The match's application is the same value.
                                if field_name in ('matched_application', 'identity_value') and matched_application:
                                    matched_app_upper = str(matched_application).upper()

                                    if operator == "regex":
                                        compiled_pattern = self._get_cached_pattern(pattern, rule_id)
                                        if compiled_pattern:
                                            try:
                                                if compiled_pattern.search(matched_app_upper):
                                                    condition_met = True
                                            except Exception as e:
                                                logger.warning(f"[Worker {worker_id}] Error matching pattern in rule {rule_id}: {e}")

                                    elif operator == "contains":
                                        if pattern.upper() in matched_app_upper:
                                            condition_met = True

                                    elif operator == "equals":
                                        if pattern.upper() == matched_app_upper:
                                            condition_met = True

                                    if condition_met:
                                        cond_hit = (field_name, '_match',
                                                    str(matched_application))

                                # The feather this condition names, if any.
                                # '_identity' is the pseudo-feather meaning the
                                # match's own anchor value (strategy 1), not a
                                # source to search.
                                want_feather = condition.get('feather_id')
                                if want_feather in ('_identity', '', None):
                                    want_feather = None

                                def _in_scope(name):
                                    if want_feather is None:
                                        return True
                                    return str(name).lower() == str(want_feather).lower()

                                # STRATEGY 2: Check the specific field in feather_records
                                if not condition_met:
                                    field_value = None
                                    hit_feather = None
                                    for feather_name, feather_content in feather_data.items():
                                        if not _in_scope(feather_name):
                                            continue
                                        if isinstance(feather_content, list):
                                            for record in feather_content:
                                                if isinstance(record, dict) and field_name in record:
                                                    field_value = record[field_name]
                                                    hit_feather = feather_name
                                                    break
                                            if field_value is not None:
                                                break

                                    if field_value is not None:
                                        field_value_str = str(field_value).upper()

                                        if operator == "regex":
                                            compiled_pattern = self._get_cached_pattern(pattern, rule_id)
                                            if compiled_pattern:
                                                try:
                                                    if compiled_pattern.search(field_value_str):
                                                        condition_met = True
                                                except Exception as e:
                                                    logger.warning(f"[Worker {worker_id}] Error matching pattern in rule {rule_id}: {e}")

                                        elif operator == "contains":
                                            if pattern.upper() in field_value_str:
                                                condition_met = True

                                        elif operator == "equals":
                                            if pattern.upper() == field_value_str:
                                                condition_met = True

                                        if condition_met:
                                            cond_hit = (field_name, hit_feather,
                                                        str(field_value))

                                # STRATEGY 3: Case-insensitive field name search across feather_records
                                #
                                # Strategy 2 stops at the FIRST record carrying the
                                # field, so a match holding 50 WinLog rows is judged
                                # on row one. This pass reads every value, and keeps
                                # the one that actually matched.
                                if not condition_met:
                                    field_name_lower = field_name.lower()
                                    if field_index is None:
                                        field_index = {}
                                        for feather_name, feather_content in feather_data.items():
                                            if isinstance(feather_content, list):
                                                for record in feather_content:
                                                    if isinstance(record, dict):
                                                        for key, value in record.items():
                                                            if value is not None:
                                                                field_index.setdefault(key.lower(), []).append(
                                                                    (feather_name, value))

                                    def _iter_field_values(_values=field_index.get(field_name_lower, ())):
                                        for feather_name, value in _values:
                                            if _in_scope(feather_name):
                                                yield feather_name, str(value)

                                    if operator == "regex":
                                        compiled_pattern = self._get_cached_pattern(pattern, rule_id)
                                        if compiled_pattern:
                                            try:
                                                for fname, raw in _iter_field_values():
                                                    if compiled_pattern.search(raw.upper()):
                                                        condition_met = True
                                                        cond_hit = (field_name, fname, raw)
                                                        break
                                            except Exception as e:
                                                logger.warning(f"[Worker {worker_id}] Error matching pattern in rule {rule_id}: {e}")

                                    elif operator == "contains":
                                        pattern_upper = pattern.upper()
                                        for fname, raw in _iter_field_values():
                                            if pattern_upper in raw.upper():
                                                condition_met = True
                                                cond_hit = (field_name, fname, raw)
                                                break

                                    elif operator == "equals":
                                        pattern_upper = pattern.upper()
                                        for fname, raw in _iter_field_values():
                                            if pattern_upper == raw.upper():
                                                condition_met = True
                                                cond_hit = (field_name, fname, raw)
                                                break

                                if condition_met and cond_hit is not None:
                                    rule_hits.setdefault(rule_id, []).append({
                                        'field': cond_hit[0],
                                        'feather': cond_hit[1],
                                        'value': cond_hit[2][:200],
                                    })

                                # Handle AND vs OR logic for condition evaluation
                                if not condition_met:
                                    all_conditions_met = False
                                    if logic_operator == "AND":
                                        break
                                else:
                                    matched_conditions_count += 1

                                    if operator == "regex":
                                        if pattern not in pattern_match_counts:
                                            pattern_match_counts[pattern] = set()
                                        pattern_match_counts[pattern].add(match_id)

                            except KeyError as e:
                                logger.warning(f"[Worker {worker_id}] Missing key in condition for rule {rule_id}: {e}")
                                errors += 1
                                all_conditions_met = False
                                if logic_operator == "AND":
                                    break
                            except Exception as e:
                                logger.warning(f"[Worker {worker_id}] Error evaluating condition in rule {rule_id}: {e}")
                                errors += 1
                                all_conditions_met = False
                                if logic_operator == "AND":
                                    break

                        # Determine if rule matched based on logic_operator
                        # A presence condition counts like any other now, so
                        # a rule no longer needs a non-presence one to fire.
                        if logic_operator == "OR":
                            rule_matched = matched_conditions_count > 0
                        else:
                            rule_matched = all_conditions_met and bool(conditions)
                            # Conditions on one feather hold on one row of it.
                            if rule_matched and not _same_row_ok(
                                    conditions, feather_data,
                                    lambda p, _r=rule_id: self._get_cached_pattern(p, _r)):
                                rule_matched = False

                        if rule_matched:
                            rule_dict = {
                                'rule_id': rule_id,
                                '_requires_multi_indicator': bool(requires_multi_indicator),
                                '_min_indicators': min_indicators,
                                'conditions_json': conditions_json
                            }
                            is_valid, reason = self._validate_multi_indicator_rule(rule_dict, matched_conditions_count)

                            if is_valid:
                                matched_rules.add(rule_id)
                    
                    if matched_rules:
                        sorted_rules = sorted(matched_rules)
                        evidence = {r: rule_hits.get(r, [])
                                    for r in sorted_rules}
                        results.append((match_id, ','.join(sorted_rules),
                                        json.dumps(evidence)))
                        
                except Exception as e:
                    errors += 1
                    logger.error(f"[Worker {worker_id}] Error processing match {match_id}: {e}")
                    if errors <= 5:
                        logger.info(f"[Worker {worker_id}] ERROR processing match {match_id}: {e}")
        
        finally:
            # Report final progress for any remaining matches
            if progress_callback and last_reported_idx < batch_size:
                final_increment = batch_size - last_reported_idx
                progress_callback(worker_id, final_increment)
            
            # Close worker's database connection
            worker_conn.close()
        
        return results, errors, pattern_match_counts

    def _process_matches_parallel(
        self,
        candidate_matches: List[Tuple],
        rules: List[Tuple],
        quiet: bool = False
    ) -> Tuple[List[Tuple[str, str]], int, Dict[str, set]]:
        """
        Process matches in parallel across worker threads.
        
        Args:
            candidate_matches: List of (match_id, feather_records, matched_application) tuples
            rules: List of rule tuples
            
        Returns:
            Tuple of (results, total_errors, pattern_match_counts) where:
            - results: List of (match_id, matched_rule_ids) tuples
            - total_errors: Total number of errors across all workers
            - pattern_match_counts: Aggregated pattern match counts
        """
        # Handle empty matches early
        if not candidate_matches:
            if not quiet:
                logger.info("[SQL Semantic] No candidate matches to process")
            return [], 0, {}
        # One chunk of a streamed scan (quiet): the scan logs its own progress,
        # so the per-worker lines would repeat for every chunk.
        _info = logger.debug if quiet else logger.info
        
        worker_count = self.config.get('worker_count', 4)
        
        # If worker_count is 1, process sequentially (no parallelization)
        if worker_count == 1:
            _info("[SQL Semantic] Processing sequentially (worker_count=1)")
            
            # Create progress tracking for sequential mode
            from threading import Lock
            import time as time_module
            progress_lock = Lock()
            processed_count = [0]
            last_report_pct = [0]
            last_report_time = [time_module.time()]
            total_matches_to_process = len(candidate_matches)
            
            def sequential_progress_callback(worker_id, count_increment):
                """Progress callback for sequential processing."""
                with progress_lock:
                    processed_count[0] += count_increment
                    current_pct = (processed_count[0] / total_matches_to_process) * 100
                    current_time = time_module.time()
                    time_since_last = current_time - last_report_time[0]
                    
                    # Report every 5% OR every 5 minutes
                    should_report = False
                    if current_pct - last_report_pct[0] >= 5:
                        should_report = True
                    elif time_since_last >= 300: # 5 minutes
                        should_report = True
                    
                    if should_report and not quiet and processed_count[0] < total_matches_to_process:
                        print(f"[SQL Semantic] Progress: {current_pct:.0f}% ({processed_count[0]:,}/{total_matches_to_process:,} matches processed)")
                        print(f"[SQL Semantic] Progress: {current_pct:.0f}% - {processed_count[0]} matches processed")
                        
                        # Force GUI update to prevent freezing
                        pump_gui()  # GUI thread only; a worker must not run GUI events
                        
                        last_report_pct[0] = current_pct
                        last_report_time[0] = current_time
            
            results, errors, pattern_match_counts = self._process_match_batch(
                candidate_matches, rules, worker_id=0, progress_callback=sequential_progress_callback
            )
            return results, errors, pattern_match_counts
        
        # Distribute matches across workers
        batch_size = max(1, len(candidate_matches) // worker_count)
        batches = []
        
        for i in range(worker_count):
            start_idx = i * batch_size
            if i == worker_count - 1:
                # Last worker gets remaining matches
                end_idx = len(candidate_matches)
            else:
                end_idx = start_idx + batch_size
            
            if start_idx < len(candidate_matches):
                batches.append(candidate_matches[start_idx:end_idx])
        
        _info(f"[SQL Semantic] Processing with {len(batches)} workers ({batch_size} matches per worker)")
        
        # Calculate total matches for progress tracking
        total_matches_to_process = len(candidate_matches)
        
        # Process batches in parallel with progress tracking
        all_results = []
        total_errors = 0
        aggregated_pattern_counts = {}
        
        # Shared progress tracking using a simple counter
        from threading import Lock
        import time as time_module
        progress_lock = Lock()
        processed_count = [0] # Use list to allow modification in nested function
        last_report_pct = [0] # Track last reported percentage
        last_report_time = [time_module.time()] # Track last report time
        
        def worker_progress_callback(worker_id, count_increment):
            """Called by workers to report progress incrementally."""
            with progress_lock:
                processed_count[0] += count_increment
                current_pct = (processed_count[0] / total_matches_to_process) * 100
                current_time = time_module.time()
                time_since_last = current_time - last_report_time[0]
                
                # Report every 5% OR every 5 minutes
                should_report = False
                if current_pct - last_report_pct[0] >= 5:
                    should_report = True
                elif time_since_last >= 300: # 5 minutes
                    should_report = True
                
                if should_report and not quiet and processed_count[0] < total_matches_to_process:
                    print(f"[SQL Semantic] Worker progress: {current_pct:.0f}% ({processed_count[0]:,}/{total_matches_to_process:,} matches processed)")
                    print(f"[SQL Semantic] Worker progress: {current_pct:.0f}% - {processed_count[0]} matches processed")
                    
                    # Force GUI update to prevent freezing
                    pump_gui()  # GUI thread only; a worker must not run GUI events
                    
                    last_report_pct[0] = current_pct
                    last_report_time[0] = current_time
        
        # No need for separate monitoring thread since workers report directly
        
        try:
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                # Submit all batches to workers with progress callback
                future_to_worker = {}
                for worker_id, batch in enumerate(batches):
                    future = executor.submit(self._process_match_batch, batch, rules, worker_id, worker_progress_callback)
                    future_to_worker[future] = worker_id
                
                # Collect results in batch order, not as workers finish: the
                # order the four threads happened to finish in reached the
                # stored semantic data, so two runs of the same case differed.
                completed_workers = 0
                for future in list(future_to_worker):
                    worker_id = future_to_worker[future]
                    try:
                        results, errors, pattern_counts = future.result()
                        all_results.extend(results)
                        total_errors += errors
                        
                        # Aggregate pattern match counts
                        for pattern, match_ids in pattern_counts.items():
                            if pattern not in aggregated_pattern_counts:
                                aggregated_pattern_counts[pattern] = set()
                            aggregated_pattern_counts[pattern].update(match_ids)
                        
                        # Worker completed - show completion message
                        completed_workers += 1
                        with progress_lock:
                            final_pct = (processed_count[0] / total_matches_to_process) * 100
                        
                        _info(f"[SQL Semantic] Worker {worker_id} completed ({completed_workers}/{len(batches)}) - "
                              f"Found {len(results):,} matches - Overall: {final_pct:.0f}%")
                        
                    except Exception as e:
                        # Requirement 8.4: Graceful handling of worker thread failures
                        # Log error with context and continue with remaining workers
                        error_msg = str(e)
                        logger.error(f"[SQL Semantic] Worker {worker_id} failed with error: {error_msg}", exc_info=True)
                        logger.info(f"[SQL Semantic] ERROR: Worker {worker_id} failed: {error_msg}")
                        self._log_worker_error(worker_id, error_msg)
                        total_errors += 1
                        # Continue processing with remaining workers (Requirement 8.4)
        finally:
            # No monitoring thread to stop
            pass
        
        _info(f"[SQL Semantic] All workers completed - Total matches: {len(all_results):,}")
        
        return all_results, total_errors, aggregated_pattern_counts

    
    def create_semantic_rules_table(self, rules: List[Any]) -> int:
        """
        Create and populate semantic_rules table with full rule data including ALL conditions.
        
        Args:
            rules: List of semantic rules
            
        Returns:
            Number of rules indexed
        """
        logger.info("[SQL Semantic] Creating semantic_rules index table...")
        
        # Drop existing table if it exists (with retry logic)
        max_retries = 3
        for attempt in range(max_retries):
            try:
                self.cursor.execute("DROP TABLE IF EXISTS semantic_rules")
                self.conn.commit()
                break
            except sqlite3.OperationalError as e:
                if attempt < max_retries - 1:
                    logger.info(f"[SQL Semantic] Retry {attempt + 1}/{max_retries}: {e}")
                    time.sleep(1)
                else:
                    raise
        
        # Create table to store full rule data with ALL conditions as JSON
        self.cursor.execute("""
            CREATE TABLE semantic_rules (
                rule_id TEXT PRIMARY KEY,
                semantic_value TEXT NOT NULL,
                rule_name TEXT,
                category TEXT,
                severity TEXT,
                confidence REAL,
                logic_operator TEXT,
                conditions_json TEXT NOT NULL,
                _requires_multi_indicator INTEGER DEFAULT 0,
                _min_indicators INTEGER DEFAULT 1,
                technique_id TEXT,
                tactic TEXT,
                rule_type TEXT
            )
        """)
        
        self.conn.commit()
        
        logger.info("[SQL Semantic] Extracting rule patterns...")
        
        # Extract rule patterns (keep ALL conditions)
        rules_data = []
        
        for rule in rules:
            # Skip disabled rules
            if hasattr(rule, 'disabled') and rule.disabled:
                continue
            
            if not rule.conditions:
                continue
            
            # Store ALL conditions as JSON
            conditions = []
            for cond in rule.conditions:
                conditions.append({
                    'field_name': cond.field_name,
                    'value': cond.value,
                    'operator': cond.operator,
                    # Kept so the matcher can scope the condition to the
                    # source the rule names, instead of accepting the field
                    # from any feather in the match.
                    'feather_id': getattr(cond, 'feather_id', None)
                })
            
            rules_data.append((
                rule.rule_id,
                rule.semantic_value,
                rule.name,
                rule.category,
                rule.severity,
                rule.confidence,
                rule.logic_operator,
                json.dumps(conditions),
                1 if getattr(rule, '_requires_multi_indicator', False) else 0,
                getattr(rule, '_min_indicators', 1),
                json.dumps(list(getattr(rule, 'technique_id', []) or [])),
                json.dumps(list(getattr(rule, 'tactic', []) or [])),
                getattr(rule, 'rule_type', 'match') or 'match'
            ))

        logger.info(f"[SQL Semantic] Inserting {len(rules_data):,} rules...")

        # Insert all rules
        self.cursor.executemany("""
            INSERT OR IGNORE INTO semantic_rules
            (rule_id, semantic_value, rule_name, category, severity, confidence, logic_operator, conditions_json, _requires_multi_indicator, _min_indicators, technique_id, tactic, rule_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rules_data)
        
        self.conn.commit()
        
        # Get rule count
        self.cursor.execute("SELECT COUNT(*) FROM semantic_rules")
        rule_count = self.cursor.fetchone()[0]
        
        logger.info(f"[SQL Semantic] Indexed {rule_count:,} rules")
        logger.info("")
        
        return rule_count
    
    def _add_app_name_candidates(self, candidate_matches, rules):
        """Add matches whose `matched_application` satisfies a rule pattern.

        Returns `candidate_matches` plus any match the FTS5 prefilter missed.
        Never removes a candidate. Failures here are non-fatal: the prefilter's
        result is returned unchanged rather than losing the run.
        """
        known = {row[0] for row in candidate_matches}
        candidate_matches.extend(self._app_name_extra_candidates(rules, known))
        return candidate_matches

    def _app_name_extra_candidates(self, rules, known):
        """The matches whose `matched_application` satisfies a rule pattern and
        whose id is not in `known` (the candidates already scanned). Takes ids,
        not rows, so the streamed scan never has to hold its candidates."""
        candidate_matches = []
        known = set(known)
        try:
            patterns = []
            for rule_row in rules:
                try:
                    conditions = json.loads(rule_row[2])
                except Exception:
                    continue
                for cond in conditions:
                    if cond.get('field_name') != 'matched_application':
                        continue
                    if cond.get('operator') != 'regex' or cond.get('value') in (None, '*'):
                        continue
                    compiled = self._get_cached_pattern(cond['value'], rule_row[0])
                    if compiled is not None:
                        patterns.append(compiled)
            if not patterns:
                return candidate_matches

            self.cursor.execute("""
                SELECT DISTINCT m.matched_application
                FROM matches m
                INNER JOIN results r ON m.result_id = r.result_id
                WHERE r.execution_id = ?
                  AND m.matched_application IS NOT NULL
                  AND m.matched_application != ''
            """, (self.execution_id,))
            names = [row[0] for row in self.cursor.fetchall()]

            wanted = [n for n in names
                      if any(p.search(str(n).upper()) for p in patterns)]
            if not wanted:
                return candidate_matches

            added = 0
            chunk = 400
            for i in range(0, len(wanted), chunk):
                part = wanted[i:i + chunk]
                placeholders = ','.join('?' * len(part))
                self.cursor.execute("""
                    SELECT m.match_id, m.feather_records, m.matched_application
                    FROM matches m
                    INNER JOIN results r ON m.result_id = r.result_id
                    WHERE r.execution_id = ?
                      AND m.matched_application IN (%s)
                """ % placeholders, [self.execution_id] + part)
                for row in self.cursor.fetchall():
                    if row[0] not in known:
                        known.add(row[0])
                        candidate_matches.append(row)
                        added += 1

            if added:
                logger.info(
                    "[SQL Semantic] Added %d candidate(s) by app name that the "
                    "FTS5 prefilter could not reach", added)
            return candidate_matches
        except Exception as e:
            logger.warning(
                "[SQL Semantic] App-name candidate pass failed (%s); "
                "continuing with the FTS5 candidates only", e)
            return []

    @staticmethod
    def _extract_fts_terms(rules) -> set:
        """The FTS5 search terms of the rules' regex / contains conditions."""
        import re
        fts_terms = set()
        for rule_id, logic_operator, conditions_json, requires_multi_indicator, min_indicators in rules:
            try:
                conditions = json.loads(conditions_json)
                for cond in conditions:
                    if cond['operator'] == 'regex' and cond['value'] != '*':
                        # Terms are what put a match in the candidate set, so
                        # a term lost here silently drops matches from the scan.
                        for words in _regex_term_alternatives(cond['value']):
                            fts_terms.update(w.lower() for w in words)
                    elif cond['operator'] == 'equals' and cond['value'] != '*':
                        # A whole value of one word (an EventID, a setting
                        # name) is its own term.
                        value = str(cond['value']).strip()
                        if _is_term_word(value):
                            fts_terms.add(value.lower())
                    elif cond['operator'] == 'contains' and cond['value'] != '*':
                        # Also extract terms from 'contains' operators
                        value = cond['value'].strip()
                        if len(value) >= 3:
                            fts_terms.add(value.lower())
            except Exception as e:
                logger.debug(f"[FTS5] Error extracting terms from rule {rule_id}: {e}")
                continue
        return fts_terms

    @staticmethod
    def _terms_miss_a_condition(rules) -> Optional[str]:
        """The first condition the FTS5 terms cannot find, or None.

        A candidate reaches the rules only if one of its terms is in the
        match. A regex alternative with no 3-character word (`\\.JS$`) or an
        `equals` condition adds no term, so a match that only such a condition
        would label was never a candidate. On `matched_application` the
        app-name pass re-adds those (_app_name_extra_candidates); on any other
        field the scan must read every match.

        An AND rule needs only one condition with a term: whatever it labels
        holds that condition, so it is a candidate. An OR rule needs a term in
        every condition. A presence condition (wildcard) never has one."""
        for rule_id, _logic, conditions_json, _multi, _min in rules:
            try:
                conditions = json.loads(conditions_json)
            except Exception:
                continue
            misses = []
            for cond in conditions:
                op, value = cond.get('operator'), cond.get('value')
                field = cond.get('field_name')
                if value in (None, '*') or op == 'wildcard':
                    misses.append(f"a presence condition ({field})")
                elif field in ('matched_application', 'identity_value'):
                    continue
                elif op == 'equals':
                    if not _is_term_word(str(value).strip()):
                        misses.append(f"{field} equals {value!r}")
                elif op == 'regex':
                    if not all(_regex_term_alternatives(value)):
                        misses.append(f"{field} ~ {value!r}")
                elif op == 'contains' and len(str(value).strip()) < 3:
                    misses.append(f"{field} contains {value!r}")
            if not misses:
                continue
            if str(_logic).upper() == 'OR' or len(misses) == len(conditions):
                return f"{rule_id}: {misses[0]}"
        return None

    def _estimate_term_coverage(self, fts_terms, total_matches, sample_size=None):
        """Share (0..1) of this execution's matches the FTS5 prefilter would
        keep, from an even sample; None when the run is small (the prefilter
        costs little there) or nothing could be sampled.

        Whole-token test without stemming, so it can only UNDER-estimate what
        porter-stemmed FTS5 would keep - the error side is "build the index
        anyway", never "skip it wrongly"."""
        import re
        if total_matches < self.config.get('fts_min_matches', 20000):
            return None
        sample_size = sample_size or self.config.get('fts_sample_size', 2000)
        try:
            self.cursor.execute("SELECT result_id FROM results WHERE execution_id = ?",
                                (self.execution_id,))
            result_ids = [r[0] for r in self.cursor.fetchall()]
            if not result_ids:
                return None
            marks = ",".join("?" * len(result_ids))
            self.cursor.execute("SELECT MIN(rowid), MAX(rowid) FROM matches WHERE result_id IN (%s)"
                                % marks, result_ids)
            lo, hi = self.cursor.fetchone()
            if lo is None:
                return None
            step = max(1, (hi - lo) // sample_size)
            plain = {t for t in fts_terms if t.isalnum()}
            joined = [t for t in fts_terms if not t.isalnum()]
            token_re = re.compile(r"[^\W_]+", re.UNICODE)
            seen = hits = 0
            for rowid in range(lo, hi + 1, step):
                self.cursor.execute(
                    "SELECT feather_records FROM matches WHERE rowid >= ? AND result_id IN (%s) "
                    "ORDER BY rowid LIMIT 1" % marks, [rowid] + result_ids)
                row = self.cursor.fetchone()
                if row is None:
                    continue
                text = (row[0] or "").lower()
                seen += 1
                if (plain and not plain.isdisjoint(token_re.findall(text))) or \
                        any(t in text for t in joined):
                    hits += 1
                if seen >= sample_size:
                    break
            return (hits / seen) if seen else None
        except Exception as e:
            logger.debug(f"[SQL Semantic] Coverage sample failed: {e}")
            return None

    def _match_streamed(self, sql, params, rules, total_matches):
        """Run the rules over the candidates `sql` returns, a chunk at a time.

        Returns (results, errors, pattern_match_counts, seen_match_ids). Stops
        between chunks once the run is asked to stop, keeping what it found."""
        chunk_size = self.config.get('candidate_chunk_size', 20000)
        cur = self.conn.cursor()      # its own: other queries must not reset it
        cur.execute(sql, params)
        results, errors, counts, seen = [], 0, {}, set()
        done = 0
        try:
            while True:
                if self._stop_requested():
                    break
                chunk = cur.fetchmany(chunk_size)
                if not chunk:
                    break
                found, chunk_errors, chunk_counts = self._process_matches_parallel(chunk, rules, quiet=True)
                results.extend(found)
                errors += chunk_errors
                for pattern, match_ids in chunk_counts.items():
                    counts.setdefault(pattern, set()).update(match_ids)
                seen.update(row[0] for row in chunk)
                done += len(chunk)
                logger.info(f"[SQL Semantic] Semantic mapping: {done:,} / {total_matches:,} matches scanned, "
                            f"{len(results):,} labelled")
        finally:
            cur.close()
        return results, errors, counts, seen

    def find_matches_with_semantic_rules(self) -> List[Tuple[str, str, str]]:
        """
        Use FTS5 + proper regex matching to find all matches that satisfy semantic rules.
        
        Step 1: Use FTS5 to quickly filter candidates
        Step 2: Apply full regex matching with AND logic on candidates
        
        Returns:
            List of (match_id, matched_rule_ids) tuples
        """
        logger.info("[SQL Semantic] Finding matches using FTS5 + regex pattern matching...")
        logger.info("[SQL Semantic] Starting semantic rule matching")
        
        start_time = time.time()
        
        # Track pattern match counts for validation (pattern -> set of match_ids)
        pattern_match_counts = {}
        
        # Load all rules with their conditions
        self.cursor.execute("""
            SELECT rule_id, logic_operator, conditions_json, _requires_multi_indicator, _min_indicators
            FROM semantic_rules
        """)
        rules = self.cursor.fetchall()
        
        logger.info(f"[SQL Semantic] Loaded {len(rules):,} semantic rules")
        logger.info(f"[SQL Semantic] Loaded {len(rules)} semantic rules")
        
        # Check if we have any rules
        if not rules:
            logger.info("[SQL Semantic] [ERROR] ERROR: No semantic rules found!")
            logger.error("[SQL Semantic] No semantic rules found - cannot perform semantic mapping")
            return []
        
        # Get total match count for progress reporting
        self.cursor.execute("""
            SELECT COUNT(*)
            FROM matches m
            INNER JOIN results r ON m.result_id = r.result_id
            WHERE r.execution_id = ?
        """, (self.execution_id,))
        total_matches = self.cursor.fetchone()[0]
        
        logger.info(f"[SQL Semantic] Total matches to process: {total_matches:,}")
        logger.info(f"[SQL Semantic] Total matches in database: {total_matches}")
        logger.info("")
        
        # The search terms come first: they decide whether the FTS5 prefilter
        # is worth building at all.
        fts_terms = self._extract_fts_terms(rules)

        # On a large run the prefilter filtered nothing and cost most of the
        # phase: a large test case (842,334 matches) spent 10 min building the index
        # and 33 min in one MATCH query that kept 99.8% of the matches, then
        # 11 min on the rules themselves. A sample says beforehand whether it
        # can help. Skipping it only ever ADDS candidates - the rule regexes
        # below still decide every label.
        use_fts = bool(fts_terms)
        missed = self._terms_miss_a_condition(rules) if use_fts else None
        if missed:
            logger.info(f"[SQL Semantic] FTS5 prefilter skipped: a condition has no search term "
                        f"({missed}), so every match is scanned")
            use_fts = False
        if use_fts:
            share = self._estimate_term_coverage(fts_terms, total_matches)
            threshold = self.config.get('fts_skip_coverage', 0.5)
            if share is not None and share >= threshold:
                logger.info(f"[SQL Semantic] FTS5 prefilter skipped: a sample puts {share:.0%} "
                            f"of the matches in its candidates, so every match is scanned")
                use_fts = False
            elif share is not None:
                logger.info(f"[SQL Semantic] FTS5 prefilter used: a sample puts {share:.0%} "
                            f"of the matches in its candidates (below {threshold:.0%})")
            else:
                logger.info("[SQL Semantic] FTS5 prefilter used (run too small to need a sample)")

        # STEP 1: Build FTS5 index for fast filtering
        fts_available = False
        if use_fts and self._stop_requested():
            use_fts = False
        if use_fts:
            logger.info("[SQL Semantic] Step 1/2: Building FTS5 index...")
            try:
                # Built for THIS execution every time. An index left by an
                # earlier run was reused as it stood: it held none of this
                # run's matches, so the MATCH found nothing and the phase fell
                # back to scanning every match - after paying for the query.
                self.cursor.execute("DROP TABLE IF EXISTS matches_fts")
                # Create new FTS5 index with porter stemmer and unicode61 tokenizer (Requirement 6.1)
                self.cursor.execute("""
                    CREATE VIRTUAL TABLE matches_fts USING fts5(
                        match_id UNINDEXED,
                        feather_records,
                        tokenize='porter unicode61 remove_diacritics 1'
                    )
                """)

                self.cursor.execute("""
                    INSERT INTO matches_fts(match_id, feather_records)
                    SELECT m.match_id, m.feather_records
                    FROM matches m
                    INNER JOIN results r ON m.result_id = r.result_id
                    WHERE r.execution_id = ?
                """, (self.execution_id,))

                fts_count = self.cursor.rowcount
                self.conn.commit()
                logger.info(f"[SQL Semantic] FTS5 index built with {fts_count:,} matches")
                fts_available = True

            except Exception as e:
                # FTS5 not available - log warning and fall back to regex matching (Requirement 6.3)
                logger.info("[SQL Semantic] Falling back to regex-only matching (slower)")
                logger.warning(f"[SQL Semantic] FTS5 not available: {str(e)} - falling back to regex matching")
                self._log_fts5_unavailable(str(e))
        else:
            logger.info("[SQL Semantic] Step 1/2: FTS5 prefilter not used")

        logger.info("")

        # STEP 2: the candidates, streamed in chunks. They used to come back in
        # one fetchall() carrying every match's feather_records - gigabytes on a
        # large case - before the first rule ran.
        logger.info("[SQL Semantic] Step 2/2: Matching rules with FTS5 + regex...")
        if fts_terms:
            logger.info(f"[SQL Semantic] Extracted {len(fts_terms)} FTS5 search terms")
            logger.debug(f"[SQL Semantic] Sample FTS5 terms: {', '.join(list(fts_terms)[:10])}")
        else:
            logger.info("[SQL Semantic] WARNING: No FTS terms extracted, processing all matches")

        all_sql = """
            SELECT m.match_id, m.feather_records, m.matched_application
            FROM matches m
            INNER JOIN results r ON m.result_id = r.result_id
            WHERE r.execution_id = ?
        """
        if fts_available:
            # Requirement 6.4: limit to 1000 terms
            # Sorted before the cut: a set's order changes in every process,
            # so which terms survived the 1000-term limit did too.
            fts_query = " OR ".join(f'"{term}"' for term in sorted(fts_terms)[:1000])
            if len(fts_terms) > 1000:
                logger.warning(f"[SQL Semantic] FTS5 query limited to 1000 terms from {len(fts_terms)} total terms")
            results, errors, pattern_match_counts, seen = self._match_streamed("""
                SELECT m.match_id, m.feather_records, m.matched_application
                FROM matches_fts mf
                INNER JOIN matches m ON mf.match_id = m.match_id
                INNER JOIN results r ON m.result_id = r.result_id
                WHERE r.execution_id = ?
                  AND mf.feather_records MATCH ?
            """, (self.execution_id, fts_query), rules, total_matches)

            # Requirement 6.5: Fallback to all matches if FTS5 returns zero candidates
            if not seen and total_matches > 0 and not self.cancelled:
                logger.warning("[SQL Semantic] FTS5 returned zero candidates - falling back to processing all matches")
                self._log_fts5_zero_results(len(fts_terms))
                results, errors, pattern_match_counts, seen = self._match_streamed(
                    all_sql, (self.execution_id,), rules, total_matches)
        else:
            if not fts_terms:
                logger.warning("[SQL Semantic] No FTS terms extracted from rules")
            results, errors, pattern_match_counts, seen = self._match_streamed(
                all_sql, (self.execution_id,), rules, total_matches)

        # The FTS5 prefilter matches whole tokens in feather_records, so a
        # concatenated app name is unreachable through it. matched_application
        # is one indexed column with a few hundred distinct values per case -
        # test it directly and add anything the prefilter could not see.
        candidates = len(seen)
        if not self.cancelled:
            extra = self._app_name_extra_candidates(rules, seen)
            if extra:
                candidates += len(extra)
                more, more_errors, more_counts = self._process_matches_parallel(extra, rules, quiet=True)
                results.extend(more)
                errors += more_errors
                for pattern, match_ids in more_counts.items():
                    pattern_match_counts.setdefault(pattern, set()).update(match_ids)

        coverage_pct = (candidates / total_matches * 100) if total_matches > 0 else 0
        logger.info(f"[SQL Semantic] FTS5 filtered to {candidates:,} candidates ({coverage_pct:.1f}%)")
        if self.cancelled:
            logger.info("[SQL Semantic] Stopped on request - keeping the labels found so far")
        logger.info("")

        elapsed = time.time() - start_time
        
        logger.info("")
        logger.info(f"[SQL Semantic] Rule matching complete in {elapsed:.2f}s")
        logger.info(f"[SQL Semantic] Found {len(results):,} matches with semantic data")
        coverage_pct = (len(results)/total_matches*100) if total_matches > 0 else 0
        logger.info(f"[SQL Semantic] Coverage: {coverage_pct:.1f}%")
        
        if errors > 0:
            logger.info(f"[SQL Semantic] WARNING: {errors} errors occurred during matching")
            logger.warning(f"[SQL Semantic] {errors} errors occurred during matching")
        
        # Validate pattern match counts and log warnings for overly generic patterns
        max_pattern_matches = self.config.get('max_pattern_matches', 100)
        generic_patterns_found = 0
        
        for pattern, match_ids in pattern_match_counts.items():
            match_count = len(match_ids)
            if match_count > max_pattern_matches:
                # Find which rule(s) use this pattern
                for rule_id, logic_operator, conditions_json, requires_multi_indicator, min_indicators in rules:
                    try:
                        conditions = json.loads(conditions_json)
                        for cond in conditions:
                            if cond.get('operator') == 'regex' and cond.get('value') == pattern:
                                self._log_pattern_warning(rule_id, pattern, match_count)
                                generic_patterns_found += 1
                                break
                    except Exception as e:
                        continue
        
        if generic_patterns_found > 0:
            logger.info(f"[SQL Semantic] WARNING: {generic_patterns_found} patterns exceeded match threshold ({max_pattern_matches})")
            logger.warning(f"[SQL Semantic] {generic_patterns_found} patterns exceeded match threshold")
        
        logger.info(f"[SQL Semantic] Matching complete: {len(results)} matches with semantic data")
        
        return results
    
    def build_and_update_semantic_data(self, matches_with_rules: List[Tuple[str, str, str]]) -> int:
        """
        Build semantic data and update matches in bulk.
        
        Args:
            matches_with_rules: List of (match_id, matched_rule_ids,
                evidence_json) tuples. evidence_json maps each rule_id to
                the field/feather/value that satisfied it.
            
        Returns:
            Number of matches updated
        """
        logger.info("")
        logger.info("[SQL Semantic] Building semantic data...")
        logger.info("[SQL Semantic] Starting semantic data building")
        
        start_time = time.time()
        
        # Get rule metadata (incl. ATT&CK tags + rule_type so advanced-rule
        # hits carry them into the stored semantic_data for the viewers)
        self.cursor.execute("""
            SELECT rule_id, semantic_value, rule_name, category, severity, confidence, conditions_json,
                   technique_id, tactic, rule_type
            FROM semantic_rules
        """)

        rule_metadata = {}
        for row in self.cursor.fetchall():
            (rule_id, semantic_value, rule_name, category, severity, confidence, conditions_json,
             technique_id_json, tactic_json, rule_type) = row
            
            # Extract the main pattern from conditions for display
            try:
                conditions = json.loads(conditions_json)
                # The rule's own pattern, kept whole and under a name that
                # says what it is - NOT the evidence, see below.
                rule_pattern = ""
                for cond in conditions:
                    if cond['field_name'] in ('matched_application', 'identity_value'):
                        rule_pattern = cond['value']
                        break
                if not rule_pattern and conditions:
                    # Behaviour and evasion rules condition on executable_name
                    # or EventID, never on matched_application, so the loop
                    # above leaves them blank. Show their first pattern rather
                    # than nothing.
                    rule_pattern = conditions[0].get('value', '') or ''
            except Exception as e:
                rule_pattern = ""
            
            try:
                technique_id = json.loads(technique_id_json) if technique_id_json else []
            except Exception:
                technique_id = []
            try:
                tactic = json.loads(tactic_json) if tactic_json else []
            except Exception:
                tactic = []

            rule_metadata[rule_id] = {
                'semantic_value': semantic_value,
                'rule_name': rule_name,
                'category': category,
                'severity': severity,
                'confidence': confidence,
                'rule_pattern': rule_pattern,
                'technique_id': technique_id,
                'tactic': tactic,
                'rule_type': rule_type or 'match',
            }
        
        logger.info(f"[SQL Semantic] Loaded metadata for {len(rule_metadata):,} rules")
        logger.info(f"[SQL Semantic] Loaded metadata for {len(rule_metadata)} rules")
        
        # Build semantic data for each match with progress reporting
        logger.info("[SQL Semantic] Building semantic data...")
        
        update_data = []
        build_errors = 0
        total_matches = len(matches_with_rules)
        
        # Guard against empty matches.
        #
        # Returns 0, not a dict. This guard and the one below used to return
        # apply_semantic_mapping's result shape - copied inward from the caller -
        # while this function is declared `-> int` and its normal path returns
        # `successful_updates`. The caller then formatted it as `{value:,}`,
        # which raises TypeError on a dict, and the whole post-processing phase
        # is wrapped in `except Exception`. So on any run where either guard
        # fired, every semantic value was silently discarded and the pipeline
        # still reported success.
        if total_matches == 0:
            logger.info("[SQL Semantic] No matches to process")
            return 0
        
        progress_interval = max(1, total_matches // 20) # 5% increments (100% / 20 = 5%)
        
        for idx, row in enumerate(matches_with_rules):
            try:
                match_id, matched_rules_str = row[0], row[1]
                evidence_json = row[2] if len(row) > 2 else None
                if not matched_rules_str:
                    continue
                try:
                    rule_evidence = json.loads(evidence_json) if evidence_json else {}
                except Exception:
                    rule_evidence = {}
                
                matched_rules = matched_rules_str.split(',')
                
                # Build semantic data JSON
                semantic_data = {}
                
                for rule_id in matched_rules:
                    if rule_id not in rule_metadata:
                        logger.warning(f"[SQL Semantic] Rule {rule_id} not found in metadata")
                        continue
                    
                    meta = rule_metadata[rule_id]
                    semantic_value_key = f"{meta['semantic_value']}_{rule_id}"

                    # What this rule actually matched on this match. The
                    # matcher records the field, the feather it came from and
                    # the value, for every condition it satisfied. Before this,
                    # `identity_value` and `technical_value` both held the
                    # rule's regex truncated to 100 characters, and
                    # `matched_feathers` was the constant '_identity' - so a
                    # finding named neither what matched nor where it came
                    # from.
                    hits = rule_evidence.get(rule_id) or []
                    matched_values = []
                    matched_feathers = []
                    for hit in hits:
                        if not isinstance(hit, dict):
                            continue
                        val = hit.get('value')
                        if val and val not in matched_values:
                            matched_values.append(val)
                        fth = hit.get('feather')
                        if fth and fth not in matched_feathers:
                            matched_feathers.append(fth)

                    # An empty string is more honest than regex dressed up as
                    # evidence, so there is deliberately no fallback to the
                    # pattern here.
                    matched_value = matched_values[0] if matched_values else ''
                    if not matched_feathers:
                        matched_feathers = ['_identity']

                    semantic_data[semantic_value_key] = {
                        'identity_value': matched_value,
                        'identity_type': meta['category'] or 'unknown',
                        'rule_type': meta.get('rule_type', 'match'),
                        'technique_id': meta.get('technique_id', []),
                        'tactic': meta.get('tactic', []),
                        'matched_fields': hits,
                        'rule_pattern': meta['rule_pattern'],
                        'semantic_mappings': [{
                            'semantic_value': meta['semantic_value'],
                            'technical_value': matched_value,
                            'matched_values': matched_values,
                            'rule_pattern': meta['rule_pattern'],
                            'rule_name': meta['rule_name'],
                            'category': meta['category'],
                            'severity': meta['severity'],
                            'confidence': meta['confidence'],
                            'rule_id': rule_id,
                            'rule_type': meta.get('rule_type', 'match'),
                            'technique_id': meta.get('technique_id', []),
                            'tactic': meta.get('tactic', []),
                            'matched_feathers': matched_feathers
                        }],
                        'feather_id': matched_feathers[0]
                    }
                
                if semantic_data:
                    update_data.append((json.dumps(semantic_data), match_id))
                    
            except Exception as e:
                build_errors += 1
                logger.error(f"[SQL Semantic] Error building data for match {match_id}: {e}")
                if build_errors <= 5:
                    logger.info(f"[SQL Semantic] ERROR building data for match {match_id}: {e}")
            
            # Progress reporting every 5%
            if (idx + 1) % progress_interval == 0 or idx == total_matches - 1:
                progress_pct = ((idx + 1) / total_matches) * 100
                print(f"[SQL Semantic] Building progress: {progress_pct:.0f}% ({idx + 1:,}/{total_matches:,} processed, {len(update_data):,} with semantic data)")
                print(f"[SQL Semantic] Build progress: {progress_pct:.0f}% - {len(update_data)} matches with semantic data")
                
                # Force GUI update to prevent freezing
                pump_gui()  # GUI thread only; a worker must not run GUI events
        
        if build_errors > 0:
            logger.info(f"[SQL Semantic] WARNING: {build_errors} errors occurred during data building")
            logger.warning(f"[SQL Semantic] {build_errors} errors during data building")
        
        logger.info("")
        logger.info(f"[SQL Semantic] Built semantic data for {len(update_data):,} matches")
        logger.info(f"[SQL Semantic] Built semantic data for {len(update_data)} matches")
        logger.info(f"[SQL Semantic] Updating database...")
        
        # Update in batches with progress reporting and error handling
        # Commit per batch for better error recovery and memory management (Requirement 4.2)
        
        # Guard against empty update_data. Returns 0 for the same reason as the
        # guard above - this is the one that actually fires in practice, because
        # a case with no matching semantic rules produces matches but no data to
        # write, and that is an ordinary outcome rather than an error.
        if not update_data:
            logger.info("[SQL Semantic] No semantic data to update (%d build error(s))",
                        build_errors)
            return 0
        
        batch_size = self.config.get('batch_size', 1000)
        total_batches = (len(update_data) + batch_size - 1) // batch_size
        update_errors = 0
        successful_updates = 0
        progress_interval = max(1, total_batches // 20) # 5% increments (100% / 20 = 5%)
        
        for i in range(0, len(update_data), batch_size):
            batch_num = i // batch_size + 1
            try:
                batch = update_data[i:i + batch_size]
                
                # Execute batch update (Requirement 8.5: Graceful handling of database failures)
                try:
                    self.cursor.executemany("""
                        UPDATE matches 
                        SET semantic_data = ? 
                        WHERE match_id = ?
                    """, batch)
                    
                    # Commit after each batch (Requirement 4.2)
                    self.conn.commit()
                    
                    successful_updates += len(batch)
                    
                    # Log batch completion
                    self._log_batch_progress(batch_num, total_batches, len(batch), successful_updates)
                    
                    # Progress reporting every 5%
                    if batch_num % progress_interval == 0 or batch_num == total_batches:
                        progress_pct = (successful_updates / len(update_data)) * 100
                        print(f"[SQL Semantic] Database update progress: {progress_pct:.0f}% ({successful_updates:,}/{len(update_data):,} records updated)")
                        print(f"[SQL Semantic] Update progress: {progress_pct:.0f}% - {successful_updates} records updated")
                        
                        # Force GUI update to prevent freezing
                        pump_gui()  # GUI thread only; a worker must not run GUI events
                
                except sqlite3.OperationalError as e:
                    # Database lock or operational error (Requirement 8.5)
                    update_errors += 1
                    error_msg = str(e)
                    logger.error(f"[SQL Semantic] Database operational error in batch {batch_num}/{total_batches}: {error_msg}")
                    logger.info(f"[SQL Semantic] ERROR: Database operational error in batch {batch_num}/{total_batches}: {error_msg}")
                    self._log_database_error("batch_update", batch_num, error_msg)
                    
                    # Rollback failed batch (Requirement 8.5)
                    try:
                        self.conn.rollback()
                        logger.info(f"[SQL Semantic] Rolled back batch {batch_num}")
                    except Exception as rollback_error:
                        logger.error(f"[SQL Semantic] Error rolling back batch {batch_num}: {rollback_error}")
                        self._log_database_error("rollback", batch_num, str(rollback_error))
                    
                    # Continue with next batch (Requirement 8.5)
                    continue
                
                except sqlite3.IntegrityError as e:
                    # Integrity constraint violation (Requirement 8.5)
                    update_errors += 1
                    error_msg = str(e)
                    logger.error(f"[SQL Semantic] Integrity error in batch {batch_num}/{total_batches}: {error_msg}")
                    logger.info(f"[SQL Semantic] ERROR: Integrity error in batch {batch_num}/{total_batches}: {error_msg}")
                    self._log_database_error("batch_update", batch_num, error_msg)
                    
                    # Rollback failed batch (Requirement 8.5)
                    try:
                        self.conn.rollback()
                        logger.info(f"[SQL Semantic] Rolled back batch {batch_num}")
                    except Exception as rollback_error:
                        logger.error(f"[SQL Semantic] Error rolling back batch {batch_num}: {rollback_error}")
                        self._log_database_error("rollback", batch_num, str(rollback_error))
                    
                    # Continue with next batch (Requirement 8.5)
                    continue
                
                except sqlite3.DatabaseError as e:
                    # General database error (Requirement 8.5)
                    update_errors += 1
                    error_msg = str(e)
                    logger.error(f"[SQL Semantic] Database error in batch {batch_num}/{total_batches}: {error_msg}")
                    logger.info(f"[SQL Semantic] ERROR: Database error in batch {batch_num}/{total_batches}: {error_msg}")
                    self._log_database_error("batch_update", batch_num, error_msg)
                    
                    # Rollback failed batch (Requirement 8.5)
                    try:
                        self.conn.rollback()
                        logger.info(f"[SQL Semantic] Rolled back batch {batch_num}")
                    except Exception as rollback_error:
                        logger.error(f"[SQL Semantic] Error rolling back batch {batch_num}: {rollback_error}")
                        self._log_database_error("rollback", batch_num, str(rollback_error))
                    
                    # Continue with next batch (Requirement 8.5)
                    continue
                    
            except Exception as e:
                # Catch any other unexpected errors (Requirement 8.5)
                update_errors += 1
                error_msg = str(e)
                logger.error(f"[SQL Semantic] Unexpected error updating batch {batch_num}/{total_batches}: {error_msg}", exc_info=True)
                logger.info(f"[SQL Semantic] ERROR: Unexpected error in batch {batch_num}/{total_batches}: {error_msg}")
                self._log_database_error("batch_update", batch_num, error_msg)
                
                # Rollback failed batch (Requirement 8.5)
                try:
                    self.conn.rollback()
                    logger.info(f"[SQL Semantic] Rolled back batch {batch_num}")
                except Exception as rollback_error:
                    logger.error(f"[SQL Semantic] Error rolling back batch {batch_num}: {rollback_error}")
                    self._log_database_error("rollback", batch_num, str(rollback_error))
                
                # Continue with next batch (Requirement 8.5)
                continue
        
        # Final commit to ensure all successful batches are saved
        try:
            self.conn.commit()
            logger.info(f"[SQL Semantic] Final commit completed")
        except Exception as e:
            logger.error(f"[SQL Semantic] Error during final commit: {e}")
        
        elapsed = time.time() - start_time
        
        logger.info("")
        logger.info(f"[SQL Semantic] Database update complete in {elapsed:.2f} seconds")
        logger.info(f"[SQL Semantic] Successfully updated {successful_updates:,} matches with semantic data")
        
        if update_errors > 0:
            logger.info(f"[SQL Semantic] WARNING: {update_errors} batch errors occurred during database update")
            logger.warning(f"[SQL Semantic] {update_errors} batch errors during database update")
        
        logger.info(f"[SQL Semantic] Database update complete: {successful_updates} matches updated in {elapsed:.2f}s")
        
        return successful_updates
    
    def apply_semantic_mapping(self, rules: List[Any]) -> Dict[str, Any]:
        """
        Apply semantic mapping using SQL-based approach with proper regex matching.
        
        Args:
            rules: List of semantic rules
            
        Returns:
            Statistics dictionary
        """
        total_start = time.time()
        
        try:
            self.connect()
            
            # Get total match count for statistics
            self.cursor.execute("""
                SELECT COUNT(*)
                FROM matches m
                INNER JOIN results r ON m.result_id = r.result_id
                WHERE r.execution_id = ?
            """, (self.execution_id,))
            total_matches = self.cursor.fetchone()[0]
            
            # Step 1: Create semantic rules table
            rule_count = self.create_semantic_rules_table(rules)
            self.log_settings_in_force(
                rules_indexed=rule_count, rules_total=len(rules),
                rules_disabled=sum(1 for r in rules if getattr(r, 'disabled', False)))

            # Step 2: Find matches using proper regex matching
            matches_with_rules = self.find_matches_with_semantic_rules()
            
            # Step 3: Build and update semantic data
            matches_updated = self.build_and_update_semantic_data(matches_with_rules)
            # Belt and braces. Every line below formats this with `{:,}` or
            # divides by it, and this whole method runs inside the caller's
            # `except Exception` - so a non-int here does not produce a bad
            # number, it silently throws away the entire semantic phase. Losing
            # a count is recoverable; losing the phase is not visible at all.
            if not isinstance(matches_updated, int) or isinstance(matches_updated, bool):
                logger.warning(
                    "[SQL Semantic] build_and_update_semantic_data returned %s, "
                    "expected int - treating as 0 so the phase still completes",
                    type(matches_updated).__name__)
                matches_updated = 0
            
            total_time = time.time() - total_start
            
            logger.info(f"\n{'='*80}")
            logger.info(f"[SQL Semantic] COMPLETE in {total_time:.2f} seconds")
            logger.info(f"{'='*80}")
            # Both divisors can legitimately be zero, and neither was guarded.
            # `total_matches` is 0 whenever nothing matched - an ordinary
            # outcome - and this whole method runs inside the caller's
            # `except Exception`, so the ZeroDivisionError discarded the entire
            # semantic phase to print one summary line. The return value below
            # already guarded `total_matches`; the log line it was copied from
            # did not.
            coverage = (matches_updated / total_matches * 100) if total_matches else 0.0
            throughput = (matches_updated / total_time) if total_time > 0 else 0.0
            logger.info(f" Rules indexed: {rule_count:,}")
            logger.info(f" Total matches: {total_matches:,}")
            logger.info(f" Matches with semantic data: {matches_updated:,}")
            logger.info(f" Semantic coverage: {coverage:.1f}%")
            logger.info(f" Matches without semantic data: {total_matches - matches_updated:,}")
            logger.info(f" Processing time: {total_time:.2f} seconds")
            logger.info(f" Throughput: {throughput:.0f} matches/second")
            logger.info(f"{'='*80}\n")
            
            # Log summary statistics to debug file
            summary_stats = {
                'rules_evaluated': rule_count,
                'matches_found': matches_updated,
                'processing_time': total_time,
                'throughput': matches_updated/total_time if total_time > 0 else 0
            }
            self._log_summary(summary_stats)
            
            return {
                'identities_processed': matches_updated,
                'mappings_applied': matches_updated,
                'matches_updated': matches_updated,
                'processing_time': total_time,
                'rules_indexed': rule_count,
                'total_matches': total_matches,
                'semantic_coverage_percent': matches_updated/total_matches*100 if total_matches > 0 else 0
            }
            
        finally:
            self.close()
