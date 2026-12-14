"""
Timeline Bridge — QWebChannel bridge for React ↔ Python communication.

This module provides the TimelineBridge class which exposes forensic database
queries to the React frontend via QWebChannel slots. It handles:
- Universal timestamp parsing (any format → ISO 8601)
- Corruptdata filtering (future/ancient dates discarded)
- All 10 database query methods
- Chunked data loading for large datasets

Author: Crow Eye Development Team
"""

import json
import time
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Any
from concurrent.futures import ThreadPoolExecutor


from PyQt5.QtCore import QObject, pyqtSlot, pyqtSignal, QThread

from timeline.utils.value_parser import parsable_num_adapter
from timeline import case_cache, day_index
from utils.time_utils import get_current_utc, format_forensic_timestamp

logger = logging.getLogger(__name__)

# A lane query that reads one table and selects `rowid AS id` names its
# source row; _query_db stamps each row with it so the event's detail can
# open that row in the main window ("Show in table"). The artifacts lane
# overwrites `id` with its own mark id, so the rowid travels under its own key.
_ROWID_AS_ID = re.compile(r"\browid\s+as\s+id\b", re.I)
_FROM_TABLE = re.compile(r"\bFROM\s+\[?([A-Za-z_][A-Za-z0-9_]*)\]?", re.I)
_JOINED = re.compile(r"\b(JOIN|UNION)\b", re.I)
_ANY_FROM = re.compile(r"\bFROM\b", re.I)
SOURCE_KEYS = ("_src_db", "_src_table", "_src_rowid")


def _single_source_table(sql):
    """The table a `SELECT rowid AS id ... FROM t` query reads, else None."""
    if not _ROWID_AS_ID.search(sql) or _JOINED.search(sql):
        return None
    tables = _FROM_TABLE.findall(sql)
    # one FROM in the whole statement: `FROM (SELECT ...)` numbers its own rows
    if len(tables) != 1 or len(_ANY_FROM.findall(sql)) != 1:
        return None
    return tables[0]


class UniversalTimestampParser:
    """
    Universal timestamp parser that handles any format and converts to ISO 8601.
    
    Parse chain: ISO 8601 → Windows FILETIME → Unix epoch (s) → 
                 Unix epoch (ms) → custom date strings → skip
    
    Dates in the future (> current year + 2) or too old (< year 2000)
    are silently discarded as corrupted data.
    """
    
    # Windows FILETIME epoch: January 1, 1601
    FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
    FILETIME_TICKS_PER_SECOND = 10_000_000  # 100-nanosecond intervals
    
    # Mac/Cocoa Absolute Time epoch: January 1, 2001
    COCOA_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
    
    # OLE Automation Date epoch: December 30, 1899
    OLE_EPOCH = datetime(1899, 12, 30, tzinfo=timezone.utc)
    
    # Validity bounds
    MIN_VALID_YEAR = 2000
    MAX_VALID_YEAR = datetime.now().year + 2
    
    # ISO format patterns to try
    ISO_FORMATS = [
        "%Y-%m-%dT%H:%M:%S.%f%z",      # 2025-09-08T12:23:45.312258+00:00
        "%Y-%m-%dT%H:%M:%S%z",          # 2025-09-08T12:23:45+00:00
        "%Y-%m-%dT%H:%M:%S.%f",         # 2026-02-16T01:48:59.084999
        "%Y-%m-%dT%H:%M:%S",            # 2026-02-05T16:56:00
        "%Y-%m-%d %H:%M:%S.%f",         # 2025-09-08 12:23:45.312258
        "%Y-%m-%d %H:%M:%S",            # 2026-03-31 12:00:00
        "%Y-%m-%d",                      # 2026-03-31
        "%m/%d/%Y %H:%M:%S",            # 03/31/2026 12:00:00
        "%m/%d/%Y",                      # 03/31/2026
        "%d-%b-%Y %H:%M:%S",            # 31-Mar-2026 12:00:00
        "%d-%b-%Y",                      # 31-Mar-2026
    ]
    
    @classmethod
    def parse(cls, value: Any) -> Optional[str]:
        """
        Parse any timestamp value to ISO 8601 string.
        
        Returns None for unparseable or corrupted (out-of-range) values.
        """
        if value is None or value == '' or value == 'N/A':
            return None
        # The stored form already is the answer ('YYYY-MM-DD HH:MM:SS'):
        # checked by fromisoformat and the year bounds, returned as it is.
        # Formatting it again cost 1 s of a 2.4 s parse over 192,000 values.
        if (isinstance(value, str) and len(value) == 19 and value[10] == ' '
                and value[4] == '-'):
            try:
                year = datetime.fromisoformat(value).year
            except ValueError:
                pass
            else:
                return value if cls.MIN_VALID_YEAR <= year <= cls.MAX_VALID_YEAR else None

        dt = None
        
        # If already a datetime
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)):
            dt = cls._parse_numeric(value)
        elif isinstance(value, str):
            value = value.strip()
            if not value or value == 'N/A':
                return None
            dt = cls._parse_string(value)
        
        if dt is None:
            return None

        # An offset is converted to UTC, not dropped: '09:25+03:00' is
        # 06:25 UTC, and strftime alone printed 09:25.
        if getattr(dt, 'tzinfo', None) is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        
        # Validate bounds — silently discard corrupted data
        try:
            if dt.year < cls.MIN_VALID_YEAR or dt.year > cls.MAX_VALID_YEAR:
                return None
        except (AttributeError, ValueError):
            return None
        
        if dt is None:
            return None
            
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    
    @classmethod
    def _parse_string(cls, value: str) -> Optional[datetime]:
        """Try all string parsing strategies."""
        # Fast path: the stored form ('YYYY-MM-DD HH:MM:SS', and the other
        # ISO shapes in ISO_FORMATS) parses in one call. Trying strptime
        # format by format first cost ~6 failed calls per value: 15 of the
        # 18 s of a timeline day click went there.
        if len(value) >= 10 and value[4:5] == '-' and value[7:8] == '-':
            try:
                return datetime.fromisoformat(value.replace('Z', '+00:00'))
            except (ValueError, OverflowError):
                pass
        # Try ISO formats
        for fmt in cls.ISO_FORMATS:
            try:
                return datetime.strptime(value, fmt)
            except (ValueError, OverflowError):
                continue
        
        # Try Python's fromisoformat (handles many ISO variants)
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00'))
        except (ValueError, OverflowError):
            pass
        
        # Try as numeric string
        try:
            num = float(value)
            return cls._parse_numeric(num)
        except (ValueError, OverflowError):
            pass
        
        return None
    
    @classmethod
    def _parse_numeric(cls, value: float) -> Optional[datetime]:
        """Parse numeric timestamps with forensic heuristics."""
        try:
            # 1. Windows FILETIME or high-precision Chromium (17+ digits)
            # e.g. 132600000000000000 (100ns since 1601) or 1326000000000000 (us since 1601)
            if value > 1_000_000_000_000_000:
                if value > 100_000_000_000_000_000: # 100ns
                    seconds = value / 10_000_000
                else: # us (Chromium/Webkit)
                    seconds = value / 1_000_000
                return cls.FILETIME_EPOCH + __import__('datetime').timedelta(seconds=seconds)
            
            # 2. Unix epoch in milliseconds (13 digits)
            if value > 10_000_000_000_00:
                return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
            
            # 3. Unix epoch in seconds (10 digits)
            if 946684800 < value < 2524608000: # 2000 to 2050
                return datetime.fromtimestamp(value, tz=timezone.utc)
            
            # 4. Mac/Cocoa Absolute Time (seconds since 2001)
            # e.g. 631152000 is ~20 years after 2001 (approx 2021)
            #
            # The floor is one day, not zero. A bare number smaller than that
            # is a version fragment, a count or a fraction - never a moment -
            # and reading it as "seconds since 2001" made every one of them
            # land on 2001-01-01. AmCache stores a version string in
            # `link_date` on some rows, one of which is "0.5", and that single
            # value became the left edge of the whole timeline: the case span
            # read 2001 to 2026 on a machine whose oldest real evidence was
            # 2010.
            if 86_400 < value < 1_500_000_000:
                cand = cls.COCOA_EPOCH + __import__('datetime').timedelta(seconds=value)
                if cls.MIN_VALID_YEAR <= cand.year <= cls.MAX_VALID_YEAR:
                    return cand
            
            # 5. OLE Automation Dates (Float days since 1899)
            # 2024 is roughly 45300
            if 36526 < value < 60000: 
                # If it has a decimal, it's likely an OLE date
                if isinstance(value, float) and not value.is_integer():
                    seconds = (value - 25569) * 86400 # 25569 is Unix epoch in OA
                    return datetime.fromtimestamp(seconds, tz=timezone.utc)

        except (OSError, OverflowError, ValueError):
            pass
        
        return None


class UniversalDurationParser:
    """
    Parses human-readable forensic duration strings into numeric seconds.
    Supports: "1.01 hrs", "1.60 min", "4.57 s", "1h 0m 44s", "0.93 ms"
    """
    
    @classmethod
    def parse_to_seconds(cls, value: Any) -> float:
        """Delegates to high-fidelity ValueParser."""
        from timeline.utils.value_parser import ValueParser
        return ValueParser.parse_to_num(value)


try:
    from visualizations.async_bridge import AsyncBridge
except ImportError:                                  # run from its own folder
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
    from visualizations.async_bridge import AsyncBridge


# A missing database is normal: a case holds only the artifacts that were
# parsed. A sparse case logged a WARNING for every query against every absent
# database (372 lines for one opening). Each missing database is now one INFO
# line per session, however many bridges and queries ask for it.
_MISSING_DBS_REPORTED = set()
_MISSING_DBS_LOCK = threading.Lock()


def _report_missing_db(path, db_name):
    key = os.path.normcase(os.path.abspath(path))
    with _MISSING_DBS_LOCK:
        if key in _MISSING_DBS_REPORTED:
            return
        _MISSING_DBS_REPORTED.add(key)
    logger.info("Database not in this case (not parsed): %s", db_name)


# AsyncBridge (a QObject): the page calls its slots through callAsync, off
# the GUI thread, so the window keeps painting while a query runs.
class TimelineBridge(AsyncBridge):
    """
    QWebChannel bridge exposing forensic data to React frontend.
    
    All methods return JSON strings. The React side calls these via
    window.bridge.methodName(args) through QWebChannel.
    """
    
    # Signal emitted when data is ready (for async loading)
    dataReady = pyqtSignal(str, str)  # (method_name, json_data)
    show_event_detail = pyqtSignal(str) # (event_json)
    show_in_table = pyqtSignal(str, str, str)  # (db, table, rowid)

    def __init__(self, case_directory: str, parent=None):
        """
        Initialize the bridge with the path to the case's Target_Artifacts directory.
        
        Args:
            case_directory: Path to Target_Artifacts folder containing all .db files
        """
        super().__init__(parent)
        self.case_dir = case_directory
        self.parser = UniversalTimestampParser()
        self.duration_parser = UniversalDurationParser()
        self._db_cache = {}  # Cache open connections
        logger.info(f"TimelineBridge initialized with case dir: {case_directory}")
    
    def _get_db_path(self, db_name: str) -> Optional[str]:
        """Get full path to a database file, or None if it doesn't exist."""
        path = os.path.join(self.case_dir, db_name)
        if os.path.exists(path):
            return path
        return None
    
    def _table_exists(self, db_name: str, table_name: str) -> bool:
        """Safe helper to verify table existence without external data_manager."""
        try:
            res = self._query_db(db_name, "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
            return len(res) > 0
        except Exception:
            return False
    
    def _query_db(self, db_name: str, sql: str, params: tuple = ()) -> List[Dict]:
        """
        Execute a query and return results as list of dicts.
        
        Args:
            db_name: Database filename (e.g., 'srum_data.db')
            sql: SQL query string
            params: Query parameters
            
        Returns:
            List of row dictionaries
        """
        db_path = self._get_db_path(db_name)
        if not db_path:
            _report_missing_db(os.path.join(self.case_dir, db_name), db_name)
            return []

        retries = 3
        delay = 0.1
        
        for attempt in range(retries):
            conn = None
            try:
                # read-only: viewing never writes to the evidence (D152-PERF2)
                from utils import evidence_db
                conn = evidence_db.connect(db_path)
                # Register the dynamic value parser as a custom SQLite function
                conn.create_function("PARSABLE_NUM", 1, parsable_num_adapter)
                # And the timestamp normaliser. SQLite's own `datetime()`
                # returns NULL for anything it does not recognise - and
                # returning NULL is not an error, so a WHERE clause built on it
                # simply matches nothing. AmCache stores `02/14/2026 00:00:00`
                # and raw Unix epochs, so every AmCache query on this timeline
                # had been returning zero rows for as long as they existed.
                conn.create_function("NORM_TS", 1, self._norm_ts)


                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute(sql, params)
                rows = [dict(row) for row in cursor.fetchall()]
                table = _single_source_table(sql)
                if table:
                    for row in rows:
                        if row.get("id") is not None:
                            row["_src_db"] = db_name
                            row["_src_table"] = table
                            row["_src_rowid"] = row["id"]
                return rows
            except sqlite3.OperationalError as e:
                # Handle busy/locked errors with backoff
                if ("locked" in str(e).lower() or "busy" in str(e).lower()) and attempt < retries - 1:
                    logger.warning(f"Database {db_name} is locked. Retrying in {delay}s (Attempt {attempt+1}/{retries})")
                    time.sleep(delay)
                    delay *= 2
                    continue
                logger.error(f"Query error on {db_name}: {e}")
                return []
            except Exception as e:
                logger.error(f"Critical query failure on {db_name}: {e}")
                return []
            finally:
                # A query that raised left this open, and Windows will not
                # delete or replace an open database until the collector runs.
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return []
    
    def _parse_timestamps_in_rows(self, rows: List[Dict], timestamp_cols: List[str]) -> List[Dict]:
        """Parse and validate timestamps in specified columns, discard rows with no valid timestamp."""
        result = []
        for row in rows:
            has_valid_ts = False
            for col in timestamp_cols:
                if col in row and row[col] is not None:
                    parsed = self.parser.parse(row[col])
                    row[col] = parsed
                    if parsed is not None:
                        has_valid_ts = True
            if has_valid_ts:
                result.append(row)
        return result

    # FIX: Bug 6 - Python Time-Slicing Parameter Injection Vulnerability
    # Uses positional parameter replacement instead of value matching to prevent SQL injection
    # Adds input validation and bounds checking for secure time-sliced queries
    def _substitute_slice_params(self, params: tuple, slice_start: str, slice_end: str, 
                                start_idx: int, end_idx: int) -> tuple:
        """
        Safely substitute slice parameters using positional indices.
        
        CRITICAL: This function prevents SQL injection vulnerabilities by using positional
        parameter replacement instead of value matching. Value matching is fragile and can
        cause incorrect data fetching when start/end timestamps appear multiple times in
        the params tuple or are in unexpected order.
        
        WARNING: Always use this function for parameter substitution in time-sliced queries.
        DO NOT use value matching like: tuple(ss if p == params[0] else se if p == params[1] else p for p in params)
        
        Args:
            params: Original parameter tuple from the SQL query
            slice_start: New start timestamp for this time slice (ISO 8601 format)
            slice_end: New end timestamp for this time slice (ISO 8601 format)
            start_idx: Index of start parameter in params tuple (typically 0)
            end_idx: Index of end parameter in params tuple (typically 1)
            
        Returns:
            New parameter tuple with slice bounds substituted at specified indices
            
        Raises:
            ValueError: If start_idx or end_idx are out of bounds for params length
        
        Example:
            >>> params = ('2024-01-01T00:00:00.000Z', '2024-01-07T23:59:59.999Z', 'user123')
            >>> slice_start = '2024-01-01T00:00:00.000Z'
            >>> slice_end = '2024-01-02T00:00:00.000Z'
            >>> _substitute_slice_params(params, slice_start, slice_end, 0, 1)
            ('2024-01-01T00:00:00.000Z', '2024-01-02T00:00:00.000Z', 'user123')
        """
        if start_idx < 0 or start_idx >= len(params):
            raise ValueError(f"start_idx {start_idx} out of bounds for params length {len(params)}")
        if end_idx < 0 or end_idx >= len(params):
            raise ValueError(f"end_idx {end_idx} out of bounds for params length {len(params)}")
            
        # Convert to list for modification
        params_list = list(params)
        params_list[start_idx] = slice_start
        params_list[end_idx] = slice_end
        
        return tuple(params_list)
    
    def _validate_iso8601_timestamp(self, timestamp: str) -> bool:
        """
        Validate that a timestamp is valid ISO 8601 format.
        
        Used for input validation in time-sliced queries to prevent malformed
        timestamps from causing query errors or security issues.
        
        Accepts formats:
        - 2024-01-01T12:00:00.000Z (with milliseconds and Z suffix)
        - 2024-01-01T12:00:00+00:00 (with timezone offset)
        - 2024-01-01T12:00:00 (without timezone)
        
        Args:
            timestamp: Timestamp string to validate
            
        Returns:
            True if valid ISO 8601 format, False otherwise
        
        Example:
            >>> _validate_iso8601_timestamp('2024-01-01T12:00:00.000Z')
            True
            >>> _validate_iso8601_timestamp('2024-01-01 12:00:00')
            False
            >>> _validate_iso8601_timestamp('invalid')
            False
        """
        try:
            # Try parsing with fromisoformat
            datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
            return True
        except (ValueError, AttributeError):
            return False
    
    def _query_time_sliced(self, db_name: str, sql: str, params: tuple, 
                         ts_col: str, limit_per_slice: int = 1000, 
                         slices: int = 10, start_idx: int = 0, end_idx: int = 1,
                         pairs: int = 1) -> List[Dict]:
        """
        Fetch data in multiple time-slices to ensure even coverage across the time range.
        
        WARNING: Critical time-slicing parameter replacement - Uses positional indices, NOT value matching
        DO NOT replace parameters by value matching (e.g., ss if p == params[0])
        Value matching is fragile and causes incorrect data fetching when:
        - Start/end timestamps appear multiple times in params tuple
        - Parameters are in unexpected order
        - Similar timestamp values exist in params
        Use ONLY positional replacement via _substitute_slice_params(params, ss, se, start_idx, end_idx)
        Incorrect parameter replacement can cause:
        - SQL injection vulnerabilities if user input reaches params
        - Data integrity issues with wrong time slices
        - Unpredictable query results
        
        Uses positional parameter replacement to safely substitute slice bounds without
        value matching, preventing SQL injection and incorrect parameter substitution.
        
        Args:
            db_name: Database filename
            sql: SQL query with parameterized placeholders
            params: Query parameters (start and end timestamps expected at start_idx and end_idx)
            ts_col: Timestamp column name (for reference, not used in current implementation)
            limit_per_slice: Maximum rows per slice
            slices: Number of time slices to divide the range into
            start_idx: Index of start timestamp in params tuple (default: 0)
            end_idx: Index of end timestamp in params tuple (default: 1)
            pairs: How many consecutive (start, end) pairs the WHERE holds -
                a mapped query ORs one BETWEEN per time column. EVERY pair is
                narrowed to the slice: narrowing only the first left the
                other eight at the full window, so all ten slices of the
                MFT/USN lane returned the same first 1,000 rows.
            
        Returns:
            List of row dictionaries with duplicates removed
        """
        results = []
        try:
            # Input validation
            if not params or len(params) < 2:
                logger.warning("_query_time_sliced: Insufficient parameters, falling back to simple query")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            # Validate slice count is reasonable (1-100)
            if slices < 1 or slices > 100:
                logger.warning(f"_query_time_sliced: Invalid slice count {slices}, clamping to [1, 100]")
                slices = max(1, min(100, slices))
            
            # Validate indices
            if start_idx < 0 or start_idx >= len(params):
                logger.error(f"_query_time_sliced: Invalid start_idx {start_idx} for params length {len(params)}")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            if end_idx < 0 or end_idx >= len(params):
                logger.error(f"_query_time_sliced: Invalid end_idx {end_idx} for params length {len(params)}")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            # Log original params for debugging
            logger.debug(f"_query_time_sliced: Original params: {params}")
            
            # Parse start/end from specified indices
            start_param = params[start_idx]
            end_param = params[end_idx]
            
            # Validate timestamps are valid ISO 8601
            if not self._validate_iso8601_timestamp(str(start_param)):
                logger.error(f"_query_time_sliced: Invalid start timestamp format: {start_param}")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            if not self._validate_iso8601_timestamp(str(end_param)):
                logger.error(f"_query_time_sliced: Invalid end timestamp format: {end_param}")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            s_iso = self.parser.parse(start_param)
            e_iso = self.parser.parse(end_param)
            
            if not s_iso or not e_iso:
                logger.warning("_query_time_sliced: Failed to parse timestamps, falling back to simple query")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            s_dt = datetime.fromisoformat(s_iso.replace('Z', '+00:00'))
            e_dt = datetime.fromisoformat(e_iso.replace('Z', '+00:00'))
            
            # Validate start < end
            if s_dt >= e_dt:
                logger.error(f"_query_time_sliced: Start timestamp {s_dt} >= end timestamp {e_dt}")
                return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
            
            # Calculate time delta per slice with bounds checking
            delta = (e_dt - s_dt) / slices
            
            sql_upper = sql.upper()
            order_by_idx = sql_upper.find("ORDER BY")
            
            base_query = sql
            order_clause = ""
            if order_by_idx != -1:
                base_query = sql[:order_by_idx]
                order_clause = sql[order_by_idx:]
            
            slice_sql = f"{base_query} {order_clause} LIMIT {limit_per_slice}"

            for i in range(slices):
                slice_start = s_dt + (delta * i)
                slice_end = s_dt + (delta * (i + 1))
                
                # Ensure slice bounds are within original range
                if slice_start < s_dt:
                    slice_start = s_dt
                if slice_end > e_dt:
                    slice_end = e_dt
                
                ss = slice_start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
                se = slice_end.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
                
                # WARNING: Critical parameter substitution - Use positional replacement ONLY
                # DO NOT use value matching like: tuple(ss if p == params[0] else se if p == params[1] else p for p in params)
                # Value matching fails when start/end appear multiple times or in unexpected order
                # ALWAYS use _substitute_slice_params for safe positional replacement
                # Use positional parameter replacement instead of value matching
                try:
                    slice_params = params
                    for k in range(max(1, pairs)):
                        slice_params = self._substitute_slice_params(
                            slice_params, ss, se, start_idx + 2 * k, end_idx + 2 * k)
                    logger.debug(f"_query_time_sliced: Slice {i+1}/{slices} params: {slice_params}")
                except ValueError as e:
                    logger.error(f"_query_time_sliced: Parameter substitution error: {e}")
                    continue
                
                results.extend(self._query_db(db_name, slice_sql, slice_params))
            
            # Deduplicate results
            unique = {}
            for r in results:
                rid = r.get('id') or r.get('rowid') or hash(frozenset(r.items()))
                unique[rid] = r
            
            logger.debug(f"_query_time_sliced: Returned {len(unique)} unique results from {len(results)} total")
            return list(unique.values())
            
        except Exception as e:
            logger.error(f"Time-sliced query error: {e}", exc_info=True)
            return self._query_db(db_name, sql + f" LIMIT {limit_per_slice * slices}", params)
    
    # ──────────────────────────────────────────────
    # SLOT: Get Time Bounds across all databases
    # ──────────────────────────────────────────────
    
    # Which columns define the case SPAN. Deliberately a short list, and
    # deliberately not "everything the map plots":
    #
    #   * SPEED. Running MIN/MAX over all 71 record-time columns takes 10.7
    #     seconds on this case, most of it the MFT - 205,052 records by four
    #     columns, plus 348,090 $FN rows by four more. The span does not need
    #     them; `mft_usn_correlated.usn_timestamp` already covers file activity.
    #   * NOISE. An MFT full of 1601 sentinels and randomised PE link dates
    #     would stretch the window across centuries with nothing in most of it.
    #
    # Every entry here must still be a column `artifact_map` plots, which
    # `timeline/tests` asserts - that is what catches the next rename. The
    # entry that made this list worth writing down was AmCache's raw
    # `link_date`, which holds version strings ("6.4.7.0", "0.5"): the span
    # read 2000 to 2028 on a machine whose real evidence runs 2010 to 2026.
    _BOUNDS_SOURCES = [
        ("Log_Claw.db", "SystemLogs", "EventTimestampUTC"),
        ("Log_Claw.db", "SecurityLogs", "EventTimestampUTC"),
        ("Log_Claw.db", "ApplicationLogs", "EventTimestampUTC"),
        ("srum_data.db", "srum_application_usage", "timestamp"),
        ("srum_data.db", "srum_network_data_usage", "timestamp"),
        ("mft_usn_correlated_analysis.db", "mft_usn_correlated",
         "usn_timestamp"),
        ("prefetch_data.db", "prefetch_data", "last_executed"),
        # The runs a .pf keeps besides its last (B17, the lead's ruling 6): a
        # JSON list, read entry by entry (artifact_map.LIST_TIME_COLUMNS).
        ("prefetch_data.db", "prefetch_data", "run_times"),
        ("shimcache.db", "shimcache_entries", "last_modified"),
        ("recyclebin_analysis.db", "recycle_bin_entries", "deletion_time"),
        ("LnkDB.db", "LNK_Files", "Time_Access"),
        ("LnkDB.db", "Automatic_JumpLists", "Time_Access"),
        ("LnkDB.db", "Custom_JumpLists", "Time_Access"),
        # The registry was not represented here at all, and it is the largest
        # source of events in most cases. A case parsed with "Parse Registry"
        # alone therefore had no time bounds, and the timeline opened on "No
        # forensic data available" while the bridge held 4,600 plottable rows.
        ("registry_data.db", "ScheduledTasks", "task_registered"),
        ("registry_data.db", "ScheduledTasks", "last_run"),
        ("registry_data.db", "registry_value_changes", "changed_at"),
        ("registry_data.db", "UserAssist", "last_execution"),
        ("registry_data.db", "BAM", "last_execution"),
        ("registry_data.db", "InstalledSoftware", "install_date"),
        ("registry_data.db", "Network_list", "connection_date"),
        ("registry_data.db", "USBStorageDevices", "first_connected"),
        ("registry_data.db", "USBStorageDevices", "last_connected"),
        ("registry_data.db", "Shellbags", "created_date"),
        ("registry_data.db", "Shellbags", "modified_date"),
        ("registry_data.db", "Shellbags", "accessed_date"),
        ("registry_data.db", "ShutdownInfo", "shutdown_time"),
        ("amcache.db", "InventoryApplicationFile", "link_date_utc"),
        ("amcache.db", "InventoryApplication", "install_date_utc"),
        # Browser. Without these a browser-only case reports
        # "No forensic data found" even though the lane has data.
        ("browser_analysis.db", "browser_history", "visit_time"),
        ("browser_analysis.db", "browser_downloads", "start_time"),
        ("browser_analysis.db", "browser_cookies", "creation_time"),
        ("browser_analysis.db", "browser_cache", "response_time"),
        ("browser_analysis.db", "browser_gecko_history", "visit_time"),
        # AI agent steps. A case holding only agent sessions otherwise opens
        # on "No forensic data". MIN/MAX over `datetime(ts)` reads the covering
        # index `ix_ai_agent_steps_ts`, not the table.
        ("ai_agents.db", "ai_agent_steps", "ts"),
        # The live process snapshot (Process_Claw). A case holding only it
        # otherwise opens on "No forensic data", and a process row outside
        # the other sources' span cannot be reached.
        ("processes.db", "processes", "process_create_time"),
        ("processes.db", "process_connections", "connection_create_time"),
    ]

    @pyqtSlot(result=str)
    def getTimeBounds(self) -> str:
        """The earliest and latest EXACT times anywhere in the case, kept
        beside the case until a database changes (timeline/case_cache.py)."""
        answer = self._cached_answer("bounds", self._compute_time_bounds)
        self._day_map_soon()
        return answer

    # Seconds after the timeline opens before the MFT/USN day map is built:
    # the opening's own questions go first, as they would share the disk.
    DAY_MAP_DELAY_SECONDS = 5.0

    def _day_map_soon(self):
        """Start building the MFT/USN lane's day map (timeline/day_index.py)
        shortly after the timeline opens, instead of after the first day
        click's slow scan (D152-PERF: on a fresh case each click scanned the
        3.9 M correlated rows, 12-16 s, until the map was built). Once per
        bridge; build_in_background does nothing when the map is ready, the
        table is small, or a build is running. The build is one SQLite
        statement, which holds no Python lock while it runs.

        The timer is cancelled when the bridge goes (its dialog closes, as a
        case change or a parse closes it), and a timer that fires anyway
        starts nothing once the bridge is gone or points at another case."""
        if getattr(self, "_day_map_started", False):
            return
        self._day_map_started = True
        case = self.case_dir

        def start():
            if self._day_map_timer is None or self.case_dir != case:
                return
            self._day_map_timer = None
            try:
                source = self._get_db_path("mft_usn_correlated_analysis.db")
                if not source:
                    return
                ts_cols = self._mapped_time_columns("MftUsn", "mft_usn_correlated")
                if ts_cols:
                    day_index.build_in_background(self.case_dir, source, "mft_usn_correlated", ts_cols)
            except Exception as exc:     # the click's own build is still there
                logger.info("Timeline day map not started at opening: %s", exc)

        timer = threading.Timer(self.DAY_MAP_DELAY_SECONDS, start)
        timer.daemon = True
        self._day_map_timer = timer
        # Not self: the connection must not keep the bridge alive.
        self.destroyed.connect(lambda *_a, t=timer: t.cancel())
        timer.start()

    def cancel_day_map(self):
        """Drop the opening's day-map build if it has not started yet."""
        timer, self._day_map_timer = getattr(self, "_day_map_timer", None), None
        if timer is not None:
            timer.cancel()

    def _cached_answer(self, key, compute):
        sig = case_cache.signature(self.case_dir)
        held = case_cache.get(self.case_dir, key, sig=sig)   # signed once
        if held is not None:
            return held
        answer = compute()
        case_cache.put(self.case_dir, key, answer, sig=sig)
        return answer

    def _compute_time_bounds(self) -> str:
        all_timestamps = []

        from timeline.data import artifact_map as _am

        for db_name, table, column in self._BOUNDS_SOURCES:
            if _am.list_time_column(table, column)[0]:
                # A JSON list of times: `datetime()` of the list is NULL, so
                # each entry is read out of it (json_each) and compared.
                sql = ('SELECT MIN(datetime(j.value)) as mn, '
                       'MAX(datetime(j.value)) as mx FROM "{t}" AS p, '
                       'json_each(CASE WHEN json_valid(p."{c}") THEN p."{c}" '
                       "ELSE '[]' END) AS j WHERE j.type = 'text' AND "
                       'datetime(j.value) IS NOT NULL'.format(t=table, c=column))
                for row in self._query_db(db_name, sql):
                    for key in ("mn", "mx"):
                        parsed = self.parser.parse(row.get(key))
                        if parsed:
                            all_timestamps.append(parsed)
                continue
            # Order on the normalised value, not the stored string. A
            # `MM/DD/YYYY` column sorts by month, and a column holding a
            # version string on some rows sorts by whatever that is.
            expr = ('datetime(NORM_TS("%s"))' % column
                    if self._needs_normalising(db_name, table, column)
                    else 'datetime("%s")' % column)
            sql = ('SELECT MIN({e}) as mn, MAX({e}) as mx FROM "{t}" '
                   'WHERE {e} IS NOT NULL'.format(e=expr, t=table))
            for row in self._query_db(db_name, sql):
                for key in ("mn", "mx"):
                    parsed = self.parser.parse(row.get(key))
                    if parsed:
                        all_timestamps.append(parsed)

        # Extend bounds with any imported evidence feathers so the case time range
        # covers external data the investigator added (see getImportedData).
        for db_path, table, ts_col, _id_col in self._imported_feather_tables():
            rel = os.path.relpath(db_path, self.case_dir)
            sql = f'SELECT MIN("{ts_col}") as mn, MAX("{ts_col}") as mx FROM "{table}" WHERE "{ts_col}" IS NOT NULL'
            for row in self._query_db(rel, sql):
                for key in ['mn', 'mx']:
                    parsed = self.parser.parse(row.get(key))
                    if parsed:
                        all_timestamps.append(parsed)

        # Nothing in a case happened after the case was collected. A PE link
        # date is routinely randomised into the future - AmCache carries one
        # reading 2027-06-19 here - and one such value stretched the visible
        # window nine months past the end of the evidence, so the timeline
        # opened on a stretch of empty screen.
        horizon = format_forensic_timestamp(get_current_utc())
        real = [t for t in all_timestamps if t <= horizon]
        if real:
            all_timestamps = real

        if not all_timestamps:
            return json.dumps({"start": None, "end": None})

        all_timestamps.sort()
        return json.dumps({
            "start": all_timestamps[0],
            "end": all_timestamps[-1]
        })

    # ──────────────────────────────────────────────
    # Imported evidence (external SQLite / converted CSV·JSON feathers)
    # ──────────────────────────────────────────────

    _IMPORTED_SUBDIR = "Imported_Evidence"
    _TS_NAME_RE = re.compile(
        r"(time|date|timestamp|created|modified|accessed|executed|deleted|"
        r"installed|connected|logon|logoff|start|end|when|_at$|_on$)",
        re.IGNORECASE,
    )
    _ID_NAME_RE = re.compile(r"(name|path|file|host|user|sid|hash|process|image|url|ip)", re.IGNORECASE)

    def _imported_feather_tables(self):
        """Discover imported evidence tables to plot on the timeline.

        Returns a list of ``(db_path, table, timestamp_col, identity_col)``. Works for
        both converted CSV/JSON feathers (which stamp ``feather_metadata`` with the
        primary timestamp) and directly-imported SQLite databases (columns inferred by
        name, validated against real values). Tables without any recognisable timestamp
        are skipped — they can't be placed on a temporal grid.
        """
        import glob
        out = []
        folder = os.path.join(self.case_dir, self._IMPORTED_SUBDIR)
        if not os.path.isdir(folder):
            return out
        for db_path in sorted(glob.glob(os.path.join(folder, "*.db"))):
            rel = os.path.relpath(db_path, self.case_dir)
            # feather_metadata (converted files) declares the primary timestamp directly.
            meta = {}
            try:
                for row in self._query_db(rel, "SELECT key, value FROM feather_metadata WHERE key LIKE 'table:%'"):
                    try:
                        blob = json.loads(row.get("value") or "{}")
                        meta[blob.get("name")] = blob
                    except (json.JSONDecodeError, TypeError):
                        continue
            except Exception:
                meta = {}

            tables = [
                r["name"] for r in self._query_db(
                    rel,
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'feather_%'",
                )
            ]
            for table in tables:
                cols = [r["name"] for r in self._query_db(rel, f'PRAGMA table_info("{table}")')]
                if not cols:
                    continue
                ts_col = None
                id_col = None
                blob = meta.get(table)
                if blob:
                    ts_col = blob.get("primary_timestamp_column")
                    id_cols = blob.get("identity_columns") or []
                    id_col = id_cols[0] if id_cols else None
                if not ts_col:
                    ts_col = self._infer_timestamp_column(rel, table, cols)
                if not id_col:
                    id_col = next((c for c in cols if self._ID_NAME_RE.search(c)), None) or (cols[0] if cols else None)
                if ts_col:
                    out.append((db_path, table, ts_col, id_col))
        return out

    def _infer_timestamp_column(self, rel_db, table, cols):
        """Pick the timestamp column of a metadata-less table by name + value sampling."""
        candidates = [c for c in cols if self._TS_NAME_RE.search(c)] + list(cols)
        for c in candidates:
            try:
                sample = self._query_db(
                    rel_db, f'SELECT "{c}" AS v FROM "{table}" WHERE "{c}" IS NOT NULL LIMIT 20')
            except Exception:
                continue
            vals = [r.get("v") for r in sample if r.get("v") not in (None, "")]
            if not vals:
                continue
            hits = sum(1 for v in vals if self.parser.parse(v))
            if hits and hits >= max(1, int(0.6 * len(vals))):
                return c
        return None

    @pyqtSlot(str, str, result=str)
    def getImportedData(self, start: str, end: str) -> str:
        """Get imported external-evidence events for the 'imported' artifact type.

        Each row is emitted with a normalised ``timestamp`` (so the timeline's generic
        artifact plotter places it) and a ``display_name`` (so identity-based correlation
        links it to native artifacts). Capped per table to keep the payload bounded.
        """
        MAX_PER_TABLE = 5000
        events = []
        for db_path, table, ts_col, id_col in self._imported_feather_tables():
            rel = os.path.relpath(db_path, self.case_dir)
            source_db = os.path.splitext(os.path.basename(db_path))[0]
            sql = (
                f'SELECT * FROM "{table}" '
                f'WHERE datetime("{ts_col}") BETWEEN datetime(?) AND datetime(?) '
                f'ORDER BY "{ts_col}" LIMIT {MAX_PER_TABLE}'
            )
            rows = self._query_db(rel, sql, (start, end))
            for row in rows:
                parsed = self.parser.parse(row.get(ts_col))
                if not parsed:
                    continue
                name = row.get(id_col) if id_col else None
                row["timestamp"] = parsed
                row["display_name"] = str(name) if name not in (None, "") else f"{source_db}:{table}"
                row["artifact_type"] = "imported"
                row["source_db"] = source_db
                row["source_table"] = table
                events.append(row)
        return json.dumps(events)

    # ──────────────────────────────────────────────
    # SLOT: Lane 1 — Sessions / Power / Login
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getSessionData(self, start: str, end: str) -> str:
        """Get power on/off, sleep, login/logout events for session band lane.

        The power bands are the System log's power cycles, read by
        timeline/data/power_cycles.py (the rule table Crow-Eye Sentinel holds
        a generated copy of): sleep, hibernation, Modern Standby, Fast
        Startup and shut-down each a band of its own kind, classified from
        the events' own fields (Kernel-Power 42's TargetState, Kernel-Boot
        27's BootType) with the span from Power-Troubleshooter 1's SleepTime
        and WakeTime. Pairing by event ID alone drew every hibernation as a
        sleep of three to nine seconds (Kernel-Power 107 is stamped before
        the machine goes down), every boot as a hibernation (Kernel-Boot 27)
        and every clock change as a wake (Kernel-General 1)."""
        from timeline.data import power_cycles
        events = []

        # Fetch ALL power events to correctly build bands across time windows
        power_sql = """
            SELECT EventID, EventTimestampUTC, Source, ComputerName,
                   EventType, EventDescription, Keywords, RecordNumber
            FROM SystemLogs
            WHERE EventID IN (1, 12, 13, 27, 41, 42, 107, 109, 506, 507, 6005, 6006, 6008)
            ORDER BY EventTimestampUTC
        """
        power_rows = self._query_db("Log_Claw.db", power_sql)
        cycles = power_cycles.read(power_rows)["cycles"]

        for row in power_rows:
            # Typed by provider and fields: event 1 from Kernel-General is a
            # clock change and from Power-Troubleshooter a wake.
            kind = power_cycles.event_type(row)
            if kind is None:
                continue
            parsed_ts = self.parser.parse(row.get('EventTimestampUTC'))
            if parsed_ts:
                events.append({
                    'timestamp': parsed_ts,
                    'type': kind,
                    'source': 'power',
                    'event_id': row['EventID'],
                    'provider': row.get('Source', ''),
                    'description': row.get('EventDescription', ''),
                    'computer': row.get('ComputerName', ''),
                })
        
        # Fetch ALL Login/Logout events
        login_sql = """
            SELECT EventID, EventTimestampUTC, User, ComputerName,
                   Keywords, TaskCategory, EventDescription, Source
            FROM SecurityLogs
            WHERE EventID IN (4624, 4634, 4800, 4801)
            ORDER BY EventTimestampUTC
        """
        from timeline.data import artifact_map as _am
        # Typed by (provider, ID), as the event labels are: a 4624 another
        # provider wrote is not a logon.
        login_rows = [r for r in self._query_db("Log_Claw.db", login_sql)
                      if _am.event_meaning(r.get("EventID"), r.get("Source"))]

        LOGIN_TYPE_MAP = {
            4624: 'login', 4634: 'logout',
            4800: 'lock', 4801: 'unlock',
        }
        
        for row in login_rows:
            parsed_ts = self.parser.parse(row.get('EventTimestampUTC'))
            if parsed_ts:
                # Extract LogonType from Keywords if EventID is 4624 (Logon)
                logon_type = None
                if row['EventID'] == 4624:
                    keywords = row.get('Keywords', '')
                    # Typically LogonType is the 9th comma-separated field in the Keywords string for Log_Claw.db
                    parts = keywords.split(',')
                    if len(parts) >= 9:
                        logon_type = parts[8].strip()
                
                events.append({
                    'timestamp': parsed_ts,
                    'type': LOGIN_TYPE_MAP.get(row['EventID'], 'unknown'),
                    'source': 'security',
                    'event_id': row['EventID'],
                    'user': row.get('User', ''),
                    'logon_type': logon_type,
                    'description': row.get('EventDescription', ''),
                    'computer': row.get('ComputerName', ''),
                })
        
        # Sort all events by timestamp
        events.sort(key=lambda e: e['timestamp'])
        
        # Logon and lock bands paired here; the power bands are the cycles.
        all_bands = self._build_session_bands(events)
        for band in power_cycles.session_bands(cycles):
            band = dict(band)
            band['start'] = self.parser.parse(power_cycles.iso(band['start']))
            band['end'] = self.parser.parse(power_cycles.iso(band['end']))                 if band.get('end') is not None else None
            if band['start']:
                all_bands.append(band)
        
        # Now filter events and bands to only those intersecting [start, end]
        start_dt = self.parser.parse(start)
        end_dt = self.parser.parse(end)
        
        filtered_events = []
        if start_dt and end_dt:
            for e in events:
                e_dt = self.parser.parse(e['timestamp'])
                if e_dt and start_dt <= e_dt <= end_dt:
                    filtered_events.append(e)
        else:
            filtered_events = events
            
        filtered_bands = []
        if start_dt and end_dt:
            for b in all_bands:
                b_start = self.parser.parse(b['start'])
                b_end = self.parser.parse(b['end']) if b.get('end') else end_dt
                
                # Check intersection
                if b_start and b_end:
                    intersect_start = max(b_start, start_dt)
                    intersect_end = min(b_end, end_dt)
                    if intersect_start <= intersect_end:
                        filtered_bands.append(b)
        else:
            filtered_bands = all_bands
            
        return json.dumps({'events': filtered_events, 'bands': filtered_bands})
    
    def _build_session_bands(self, events: List[Dict]) -> List[Dict]:
        """
        Build paired session bands from sequential events.
        
        Processes login and lock events to create time-span bands. Pairs
        opening events (login, lock) with their closing events (logout,
        unlock); a shut-down, a Fast Startup shut-down or a crash closes
        every one still open. The power, sleep, hibernation, Modern Standby
        and Fast Startup bands are not built here: getSessionData adds them
        from timeline/data/power_cycles.py.
        
        Handles edge cases:
        - Unexpected shutdowns (marked as 'is_dirty')
        - Unclosed sessions (end=None, marked as 'ongoing')
        - Overlapping session types (login and lock tracked separately)
        
        Args:
            events: List of event dictionaries sorted by timestamp, each containing:
                - timestamp: ISO 8601 timestamp string
                - type: Event type (power_on, power_off, login, logout, etc.)
                - source: Event source ('power' or 'security')
                - Other event-specific fields
        
        Returns:
            List of band dictionaries, each containing:
                - start: ISO 8601 timestamp of opening event
                - end: ISO 8601 timestamp of closing event (or None if ongoing)
                - type: Band type ('login', 'lock')
                - start_event: Opening event type
                - end_event: Closing event type (or 'ongoing')
                - is_dirty: True if ended with unexpected_shutdown
        
        Example:
            events = [
                {'timestamp': '2024-01-01T08:05:00.000Z', 'type': 'login'},
                {'timestamp': '2024-01-01T17:00:00.000Z', 'type': 'logout'},
            ]
            
            Returns:
            [
                {
                    'start': '2024-01-01T08:05:00.000Z',
                    'end': '2024-01-01T17:00:00.000Z',
                    'type': 'login',
                    'start_event': 'login',
                    'end_event': 'logout',
                    'is_dirty': False
                }
            ]
        """
        bands = []
        
        # Track open sessions per type. Power, sleep, hibernation, Modern
        # Standby and Fast Startup are not paired here: they are the power
        # cycles of power_cycles.py, added by getSessionData.
        open_sessions = {
            'login': None,      # login waiting for logout
            'lock': None,       # lock waiting for unlock
        }
        
        OPENERS = {'login': 'login', 'lock': 'lock'}
        CLOSERS = {'logout': 'login', 'unlock': 'lock'}
        
        for event in events:
            evt_type = event['type']
            
            if evt_type in OPENERS:
                session_key = OPENERS[evt_type]
                
                # If a session of this type is already open, close it at the new session's start (forensic best-effort)
                if open_sessions[session_key]:
                    bands.append({
                        'start': open_sessions[session_key]['timestamp'],
                        'end': event['timestamp'],
                        'type': session_key,
                        'start_event': open_sessions[session_key]['type'],
                        'end_event': 'superseded',
                        'logon_type': open_sessions[session_key].get('logon_type'),
                        'user': open_sessions[session_key].get('user'),
                        'is_dirty': False
                    })
                
                open_sessions[session_key] = event
            elif evt_type in CLOSERS:
                session_key = CLOSERS[evt_type]
                opener = open_sessions.get(session_key)
                if opener:
                    bands.append({
                        'start': opener['timestamp'],
                        'end': event['timestamp'],
                        'type': session_key,
                        'start_event': opener['type'],
                        'end_event': evt_type,
                        'logon_type': opener.get('logon_type'),
                        'user': opener.get('user'),
                        'is_dirty': False
                    })
                    open_sessions[session_key] = None
                
            # A shut-down (a Fast Startup one too: it signs every user out
            # before it hibernates the kernel) or a crash closes every logon
            # and lock still open.
            if evt_type in ['power_off', 'unexpected_shutdown', 'fast_startup']:
                for key, op in open_sessions.items():
                    if op:
                        bands.append({
                            'start': op['timestamp'],
                            'end': event['timestamp'],
                            'type': key,
                            'start_event': op['type'],
                            'end_event': 'system_shutdown',
                            'logon_type': op.get('logon_type'),
                            'user': op.get('user'),
                            'is_dirty': evt_type == 'unexpected_shutdown'
                        })
                        open_sessions[key] = None
        
        # Close any remaining open sessions with no explicit end
        for key, opener in open_sessions.items():
            if opener:
                bands.append({
                    'start': opener['timestamp'],
                    'end': None,
                    'type': key,
                    'start_event': opener['type'],
                    'end_event': 'ongoing',
                    'logon_type': opener.get('logon_type'),
                    'user': opener.get('user'),
                    'is_dirty': False
                })
        
        return bands
    
    # ──────────────────────────────────────────────
    # SLOT: Lane 2 — SRUM Application Usage
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getSrumAppData(self, start: str, end: str) -> str:
        """Get SRUM application usage data with time-sliced coverage."""
        # Triple-quoted, as every query here: test_bridge_and_map_agree
        # finds the columns a lane reads in these strings.
        select_from = """
            SELECT id, timestamp, app_name,
                   foreground_cycle_time, background_cycle_time, face_time
            FROM srum_application_usage
        """
        rows = self._sliced_rows("srum_data.db", select_from, "timestamp", start, end, 1000)
        rows = self._parse_timestamps_in_rows(rows, ['timestamp'])
        
        # face_time is a time in 100-nanosecond units (an old build's unit
        # string is parsed); the cycle columns are CPU cycle COUNTS, never a
        # time: a count stays a count, an old build's string says only
        # non-zero (round UBA-R4, revision 5, ruling 9)
        for r in rows:
            r['face_time'] = self._srum_face_seconds(r.get('face_time'))
            r['foreground_cycle_time'] = self._srum_cycle_count(r.get('foreground_cycle_time'))
            r['background_cycle_time'] = self._srum_cycle_count(r.get('background_cycle_time'))

        return json.dumps(rows)

    def _srum_face_seconds(self, value):
        """Seconds of a SRUM face_time: a bare number in 100-ns units, or an
        old build's unit string."""
        if value is None or value == '':
            return 0.0
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) / 10000000.0
        text = str(value).strip().replace(',', '')
        if text.isdigit():
            return int(text) / 10000000.0
        return self.duration_parser.parse_to_seconds(value)

    def _srum_cycle_count(self, value):
        """A SRUM CPU cycle count as the count; an old build's string only as
        1 (non-zero) or 0."""
        if value is None or value == '':
            return 0
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
        text = str(value).strip().replace(',', '')
        if text.isdigit():
            return int(text)
        try:
            return 1 if float(self.duration_parser.parse_to_seconds(value) or 0) > 0 else 0
        except (TypeError, ValueError):
            return 0
    
    # ──────────────────────────────────────────────
    # SLOT: Lane 3 — SRUM Network
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getSrumNetData(self, start: str, end: str) -> str:
        """Get SRUM network connectivity and data usage."""
        # Network connectivity
        where, params = self._ts_range("timestamp", start, end)
        if not where:
            return json.dumps({'connectivity': [], 'data_usage': []})
        order = self._ts_order("timestamp")
        conn_sql = """
            SELECT id, timestamp, app_name, connected_time
            FROM srum_network_connectivity
            WHERE {where}
            ORDER BY {order}
            LIMIT 5000
        """.format(where=where, order=order)
        connectivity = self._query_db("srum_data.db", conn_sql, params)
        connectivity = self._parse_timestamps_in_rows(connectivity, ['timestamp'])
        
        for c in connectivity:
            c['connected_time'] = self.duration_parser.parse_to_seconds(c.get('connected_time'))
        
        # Network data usage
        data_sql = """
            SELECT id, timestamp, app_name, bytes_sent, bytes_received
            FROM srum_network_data_usage
            WHERE {where}
            ORDER BY {order}
            LIMIT 5000
        """.format(where=where, order=order)
        data_usage = self._query_db("srum_data.db", data_sql, params)
        data_usage = self._parse_timestamps_in_rows(data_usage, ['timestamp'])
        
        return json.dumps({
            'connectivity': connectivity,
            'data_usage': data_usage
        })
    
    # ──────────────────────────────────────────────
    # SLOT: Lane 4 — MFT/USN Correlated
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getMftUsnData(self, start: str, end: str) -> str:
        """Get MFT/USN correlated file activity with time-sliced coverage.

        The column list comes from `artifact_map` now. It used to name three
        columns of the nine the map plots, so every $FILE_NAME time on 202,729
        correlated records was fetched by nothing at all - and $SI against $FN
        is the comparison an examiner makes to spot a timestomp.
        """
        # The correlator's output is preferred: the same file events, with the
        # MFT record's own times beside each. Where it has not been run, the
        # raw journal is all there is - and until this fallback existed a case
        # with 314,469 USN records and no correlation run showed no file
        # activity at all, because the only query the bridge had named a
        # database that was not there.
        if not self._get_db_path("mft_usn_correlated_analysis.db"):
            return json.dumps(self._mapped_rows(
                "USN_journal.db", "USN", "journal_events", start, end,
                extra_cols=("filename as fn_filename, volume_letter, "
                            "reason as usn_reason,"),
                order_by="timestamp"))

        ts_cols = self._mapped_time_columns("MftUsn", "mft_usn_correlated")
        if not ts_cols:
            return json.dumps([])
        rows = self._window_rows_by_column(
            "mft_usn_correlated_analysis.db", "mft_usn_correlated", ts_cols,
            "fn_filename, reconstructed_path, usn_reason, is_deleted", start, end)
        rows = self._parse_timestamps_in_rows(rows, ts_cols)
        return json.dumps(rows)

    @staticmethod
    def _text_bound(value, upper=False):
        """'2026-10-08T23:59:59.999Z' -> '2026-10-08 23:59:59' (the stored
        form); an upper bound becomes the next second, used with `<`."""
        import datetime as _dt
        text = str(value or "").strip().replace("T", " ").rstrip("Z")
        try:
            when = _dt.datetime.fromisoformat(text[:19])
        except ValueError:
            return None
        if upper:
            when += _dt.timedelta(seconds=1)
        return when.strftime("%Y-%m-%d %H:%M:%S")

    def _ts_range(self, col, start, end):
        """(sql, params): `col` inside [start, end] as raw text, so its index
        serves the range. Both stored shapes are covered: one SRUM table
        holds 258,296 rows written 'YYYY-MM-DD HH:MM:SS' and 30,190 written
        'YYYY-MM-DDTHH:MM:SS', and ' ' sorts below 'T', so a single range
        would silently drop one of them. `datetime(col) BETWEEN` matched
        both and scanned the whole table on every day click (2.5 s of the
        SRUM lane's 2.8 s). (None, ()) for a window that is not a time."""
        lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
        if not lo or not hi:
            return None, ()
        return self._ts_range_sql(col), self._ts_range_params(lo, hi)

    @staticmethod
    def _ts_range_sql(col):
        # Each range keeps to its own shape: '2026-10-31 00:04:00' sorts below
        # '2026-10-31T00:00:00', so the 'T' range alone took the next day's
        # first rows (98 of one day's 161 energy rows were the next day's).
        return ("((\"{c}\" >= ? AND \"{c}\" < ? AND substr(\"{c}\", 11, 1) = ' ')"
                " OR (\"{c}\" >= ? AND \"{c}\" < ? AND substr(\"{c}\", 11, 1) = 'T'))").format(c=col)

    @staticmethod
    def _ts_range_params(lo, hi):
        return (lo, hi, lo.replace(" ", "T"), hi.replace(" ", "T"))

    @staticmethod
    def _ts_order(col):
        """An ORDER BY over both stored shapes, as time order."""
        return "replace(\"%s\", 'T', ' ')" % col

    def _sliced_rows(self, db_name, select_from, col, start, end, per_slice=1000,
                     slices=10, where_extra=""):
        """Up to `per_slice` rows from each of `slices` equal parts of the
        window, each part an indexed range (_ts_range), so a busy hour cannot
        crowd the rest of the day out of the lane."""
        lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
        if not lo or not hi:
            return []
        s_dt, e_dt = datetime.fromisoformat(lo), datetime.fromisoformat(hi)
        step = (e_dt - s_dt) / max(1, slices)
        out, seen = [], set()
        for i in range(max(1, slices)):
            a = (s_dt + step * i).strftime("%Y-%m-%d %H:%M:%S")
            b = (s_dt + step * (i + 1)).strftime("%Y-%m-%d %H:%M:%S")
            if a >= b:
                continue
            # the slice ends are exact text bounds already, end exclusive
            where, params = self._ts_range_sql(col), self._ts_range_params(a, b)
            sql = "%s WHERE %s%s ORDER BY %s LIMIT %d" % (
                select_from, where, (" AND (%s)" % where_extra) if where_extra else "",
                self._ts_order(col), per_slice)
            for r in self._query_db(db_name, sql, params):
                key = r.get("id")
                if key is None or key not in seen:
                    seen.add(key)
                    out.append(r)
        return out

    def _window_rows_by_column(self, db_name, table, ts_cols, extra_cols, start, end,
                               budget=24000, where_extra=""):
        """Records with ANY of their time columns in [start, end], evenly sampled.

        The window used to be one query ORing `datetime(col) BETWEEN ...` over
        nine columns, run as 24 time slices: every slice was a full scan of a
        3.8-million-row table (one day click: 42-70 s). Now each column is a
        plain range on its raw text (stored as 'YYYY-MM-DD HH:MM:SS', so text
        order is time order and an index on the column is used), the matching
        row ids are merged, sampled evenly down to the same 24,000-row budget
        the slices had, and those rows are read by id.
        """
        lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
        if not lo or not hi:
            return []
        source = self._get_db_path(db_name)
        # The day map (timeline/day_index.py): the rows of the window's days
        # by lookup, once it is built for this case. Without it, one pass
        # with every column compared as raw text: 12-14 s over the 3.9 M
        # correlated rows of a real case on every day click.
        # Whole days only (the timeline loads a day at a time): the map
        # answers days, and narrowing a sampled day to part of it would drop
        # rows the scan keeps.
        whole_days = lo[11:] == "00:00:00" and hi[11:] == "00:00:00"
        mapped = bool(source and not where_extra and whole_days and
                      day_index.ready(self.case_dir, source, table, ts_cols))
        if mapped:
            ids = day_index.rowids(self.case_dir, table, day_index.day_number(lo),
                                   day_index.day_number(self._text_bound(end)))
        else:
            where = " OR ".join('("%s" >= ? AND "%s" < ?)' % (c, c) for c in ts_cols)
            if where_extra:
                # `artifact_map.ROW_FILTERS`: which rows of the table are drawn.
                where = "(%s) AND (%s)" % (where, where_extra)
            ids = sorted(r["i"] for r in self._query_db(
                db_name, "SELECT rowid AS i FROM %s WHERE %s" % (table, where),
                tuple(v for _c in ts_cols for v in (lo, hi))))
            if source and not where_extra:
                # After this scan, not beside it: the two would share the disk.
                day_index.build_in_background(self.case_dir, source, table, ts_cols)
        if len(ids) > budget:
            step = len(ids) / float(budget)
            ids = [ids[int(k * step)] for k in range(budget)]
        selected = ", ".join('"%s"' % c for c in ts_cols)
        out = []
        for k in range(0, len(ids), 900):
            chunk = ids[k:k + 900]
            out.extend(self._query_db(
                db_name, "SELECT rowid AS id, %s, %s FROM %s WHERE rowid IN (%s) ORDER BY rowid"
                % (extra_cols, selected, table, ",".join("?" * len(chunk))), tuple(chunk)))
        return out
    
    # ──────────────────────────────────────────────
    # SLOT: Lane 5 — Execution Artifacts
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getPrefetchData(self, start: str, end: str) -> str:
        """Get prefetch execution data."""
        # A row is on a day when its last run OR any run it keeps in
        # `run_times` (a JSON list, up to eight) falls in the window (B17):
        # a program run on Monday and again on Friday is on both days. The
        # list is taken apart with json_each and each entry compared as a
        # time; a text match on the JSON would never decide on its own.
        sql = """
            SELECT filename, executable_name, PARSABLE_NUM(run_count) as run_count,
                   last_executed, run_times,
                   created_on, modified_on, accessed_on
            FROM prefetch_data
            WHERE datetime(last_executed) BETWEEN datetime(?) AND datetime(?)
               OR EXISTS (
                   SELECT 1 FROM json_each(CASE WHEN json_valid(run_times)
                                                THEN run_times ELSE '[]' END) AS j
                   WHERE j.type = 'text'
                     AND datetime(j.value) BETWEEN datetime(?) AND datetime(?))
            ORDER BY last_executed
        """
        rows = self._query_db("prefetch_data.db", sql, (start, end, start, end))
        
        # Parse run_times JSON array
        for row in rows:
            if row.get('run_times'):
                try:
                    run_times_raw = json.loads(row['run_times'])
                    parsed_run_times = []
                    for rt in run_times_raw:
                        parsed = self.parser.parse(rt)
                        if parsed:
                            parsed_run_times.append(parsed)
                    row['run_times_parsed'] = parsed_run_times
                except (json.JSONDecodeError, TypeError):
                    row['run_times_parsed'] = []
        
        rows = self._parse_timestamps_in_rows(rows, ['last_executed', 'created_on', 'modified_on', 'accessed_on'])
        return json.dumps(rows)
    
    @pyqtSlot(str, str, result=str)
    def getLnkData(self, start: str, end: str) -> str:
        """Get LNK/Jump List data from all three tables (LNK_Files, Automatic_JumpLists, Custom_JumpLists)."""
        results = []
        
        # LNK_Files table
        lnk_sql = """
            SELECT rowid as id, Source_Name, Source_Path, Time_Access, Time_Creation, Time_Modification,
                   Local_Path, Common_Path, File_Attributes_Flags AS File_Attributes, 
                   FileSize, Target_Source, LNK_Class_ID, Hot_Key_Value, IconIndex, Description
            FROM LNK_Files
            WHERE (datetime(Time_Access) BETWEEN datetime(?) AND datetime(?))
               OR (datetime(Time_Creation) BETWEEN datetime(?) AND datetime(?))
               OR (datetime(Time_Modification) BETWEEN datetime(?) AND datetime(?))
            ORDER BY COALESCE(Time_Access, Time_Creation, Time_Modification)
        """
        lnk_rows = self._query_db("LnkDB.db", lnk_sql,
                                    (start, end, start, end, start, end))
        for row in lnk_rows:
            row['table_source'] = 'LNK_Files'
        
        # Automatic_JumpLists table
        ajl_sql = """
            SELECT rowid as id, Source_Name, Source_Path, Time_Access, Time_Creation, Time_Modification,
                   AppType, AppID, Target_Source, Local_Path, Common_Path, 
                   File_Attributes_Flags AS File_Attributes, FileSize,
                   DestList_Access_Counter, DestList_Pin_Status, Birth_Volume_ID, Birth_Object_ID,
                   DestList_Total_Current_Entries, DestList_Total_Pinned_Entries
            FROM Automatic_JumpLists
            WHERE (datetime(Time_Access) BETWEEN datetime(?) AND datetime(?))
               OR (datetime(Time_Creation) BETWEEN datetime(?) AND datetime(?))
               OR (datetime(Time_Modification) BETWEEN datetime(?) AND datetime(?))
            ORDER BY COALESCE(Time_Access, Time_Creation, Time_Modification)
        """
        ajl_rows = self._query_db("LnkDB.db", ajl_sql,
                                    (start, end, start, end, start, end))
        for row in ajl_rows:
            row['table_source'] = 'Automatic_JumpLists'
        
        # Custom_JumpLists table 
        cjl_sql = """
            SELECT rowid as id, Source_Name, Source_Path, Time_Access, Time_Creation, Time_Modification,
                   AppType, AppID, Target_Source, Local_Path, FileSize, Category, Footer_Signature_Valid
            FROM Custom_JumpLists
            WHERE (datetime(Time_Access) BETWEEN datetime(?) AND datetime(?))
               OR (datetime(Time_Creation) BETWEEN datetime(?) AND datetime(?))
               OR (datetime(Time_Modification) BETWEEN datetime(?) AND datetime(?))
            ORDER BY COALESCE(Time_Access, Time_Creation, Time_Modification)
        """
        cjl_rows = self._query_db("LnkDB.db", cjl_sql,
                                      (start, end, start, end, start, end))
        for row in cjl_rows:
            row['table_source'] = 'Custom_JumpLists'
        
        all_rows = lnk_rows + ajl_rows + cjl_rows
        all_rows = self._parse_timestamps_in_rows(all_rows, 
                                                    ['Time_Access', 'Time_Creation', 'Time_Modification'])
        return json.dumps(all_rows)
    
    @pyqtSlot(str, str, result=str)
    def getBamData(self, start: str, end: str) -> str:
        """Get BAM (Background Activity Moderator) and DAM data."""
        results = {}
        
        # BAM. It has no run_count and never has - BAM records one last-run
        # time per executable, not a count - so this whole query threw and the
        # panel showed nothing. `app_name` is the decoded program name the
        # parser derives from the value name.
        bam_sql = """
            SELECT process_path, last_execution, sid, app_name
            FROM BAM
            WHERE datetime(last_execution) BETWEEN datetime(?) AND datetime(?)
            ORDER BY last_execution
        """
        results['bam'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", bam_sql, (start, end)), 
            ['last_execution']
        )
        
        # DAM (Desktop Activity Moderator)
        dam_sql = """
            SELECT app_name as process_path, last_execution, 'N/A' as sid
            FROM DAM
            WHERE datetime(last_execution) BETWEEN datetime(?) AND datetime(?)
            ORDER BY last_execution
        """
        results['dam'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", dam_sql, (start, end)), 
            ['last_execution']
        )
        
        return json.dumps(results)
    
    @pyqtSlot(str, str, result=str)
    def getRegistryData(self, start: str, end: str) -> str:
        """Get registry artifact data (OpenSaveMRU, LastSaveMRU, Shellbags, RecentDocs, UserAssist)."""
        result = {}
        
        # OpenSaveMRU
        # An MRU list stores no time per entry, so `access_date` is empty by
        # design and the parser refuses to guess. `key_last_write` is the
        # containing key's own time - it dates the newest entry in the list,
        # and every row carries it. Keyed on access_date this returned nothing
        # from 246 OpenSaveMRU rows and 20 LastSaveMRU rows.
        open_sql = """
            SELECT extension, file_name as filename, file_path,
                   key_last_write as access_date, 1 as bounded_time,
                   'opensavemru' as tsType
            FROM OpenSaveMRU
            WHERE datetime(key_last_write) BETWEEN datetime(?) AND datetime(?)
            ORDER BY key_last_write
        """
        result['open_save_mru'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", open_sql, (start, end)),
            ['access_date']
        )
        
        # LastSaveMRU
        last_sql = """
            SELECT type as extension, folder_name as filename, folder_path,
                   key_last_write as access_date, 1 as bounded_time,
                   application, 'lastsavemru' as tsType
            FROM LastSaveMRU
            WHERE datetime(key_last_write) BETWEEN datetime(?) AND datetime(?)
            ORDER BY key_last_write
        """
        result['last_save_mru'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", last_sql, (start, end)),
            ['access_date']
        )
        
        # Shellbags
        shell_sql = """
            SELECT rowid as id, file_name as path, file_name as name, shell_item_type as shell_type, modified_date, accessed_date, created_date,
                   'shellbags' as tsType
            FROM Shellbags
            WHERE datetime(modified_date) BETWEEN datetime(?) AND datetime(?)
               OR datetime(accessed_date) BETWEEN datetime(?) AND datetime(?)
               OR datetime(created_date) BETWEEN datetime(?) AND datetime(?)
            ORDER BY COALESCE(modified_date, accessed_date, created_date)
        """
        result['shellbags'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", shell_sql, (start, end, start, end, start, end)),
            ['modified_date', 'accessed_date', 'created_date']
        )

        # RecentDocs
        # RecentDocs holds subkey/name/row_data/key_last_write - never
        # file_name, file_path, extension or access_date. This query threw on
        # every case and the panel showed an empty section.
        recent_docs_sql = """
            SELECT rowid as id, row_data as filename, row_data as path,
                   subkey as extension, key_last_write as access_date,
                   'linked' as tsType
            FROM RecentDocs
            WHERE datetime(key_last_write) BETWEEN datetime(?) AND datetime(?)
            ORDER BY key_last_write
        """
        result['recent_docs'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", recent_docs_sql, (start, end)),
            ['access_date']
        )

        # UserAssist
        userassist_sql = """
            SELECT program_path as filename, program_path as path, program_path as name, 
                   last_execution as access_date, PARSABLE_NUM(focus_time) as focus_time, run_count,
                   'executed' as tsType
            FROM UserAssist
            WHERE datetime(last_execution) BETWEEN datetime(?) AND datetime(?)
            ORDER BY last_execution
        """
        result['user_assist'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", userassist_sql, (start, end)),
            ['access_date']
        )

        # BAM
        bam_sql = """
            SELECT rowid as id, process_path as filename, process_path as path, last_execution as access_date, sid,
                   'bam' as tsType
            FROM BAM
            WHERE datetime(last_execution) BETWEEN datetime(?) AND datetime(?)
            ORDER BY last_execution
        """
        result['bam'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", bam_sql, (start, end)),
            ['access_date']
        )
        
        # ComputerNameInfo
        comp_name_sql = """
            SELECT * FROM ComputerNameInfo
            WHERE datetime(installation_date) BETWEEN datetime(?) AND datetime(?)
        """
        result['computer_name'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", comp_name_sql, (start, end)),
            ['installation_date']
        )

        # `Auto` was an abandoned draft of WindowsUpdateInfo and no parser has
        # written it for a long time. The query below it reads the real table.

        # WindowsUpdateInfo
        # `scheduled_install_time` is NOT a time. It holds Windows Update's
        # `ScheduledInstallTime` policy value - the hour of day, an integer
        # 0-23 - and filtering or plotting on it is meaningless.
        winupdate_sql = """
            SELECT * FROM WindowsUpdateInfo
            WHERE datetime(last_check_time) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_install_time) BETWEEN datetime(?) AND datetime(?)
        """
        result['windows_update'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", winupdate_sql, (start, end, start, end)),
            ['last_check_time', 'last_install_time']
        )

        # NetworkInterfacesInfo and NetworkListProfiles are deliberately NOT
        # placed on the timeline.
        #
        # NetworkInterfacesInfo carries no real event time — its only timestamp
        # is the parser-bookkeeping column (now `parsed_at`, formerly
        # `timestamp`). Plotting it rendered "when Crow-Eye ran" as network
        # activity, which is exactly the confusion the parsed_at rename removes.
        # Interface configuration is still available in the Registry tab.
        #
        # NetworkListProfiles was never a table any RegClaw path creates (the
        # real table is Network_list, queried below), so that query only ever
        # returned nothing.

        # USBStorageDevices
        usb_sql = """
            SELECT rowid as id, friendly_name as filename, friendly_name as name, vendor_id, product_id, serial_number,
                   first_connected, last_connected, last_removed,
                   'usb_devices' as tsType
            FROM USBStorageDevices
            WHERE datetime(first_connected) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_connected) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_removed) BETWEEN datetime(?) AND datetime(?)
        """
        result['usb_devices'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", usb_sql, (start, end, start, end, start, end)),
            ['first_connected', 'last_connected', 'last_removed']
        )

        # ShutdownInfo
        shutdown_sql = """
            SELECT * FROM ShutdownInfo
            WHERE datetime(shutdown_time) BETWEEN datetime(?) AND datetime(?)
        """
        result['shutdown_info'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", shutdown_sql, (start, end)),
            ['shutdown_time']
        )

        # InstalledSoftware
        installed_software_sql = """
            SELECT * FROM InstalledSoftware
            WHERE datetime(install_date) BETWEEN datetime(?) AND datetime(?)
        """
        result['installed_software'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", installed_software_sql, (start, end)),
            ['install_date']
        )

        # WordWheelQuery
        wordwheel_sql = """
            SELECT *, key_last_write as access_date, 1 as bounded_time,
                   'wordwheelquery' as tsType FROM WordWheelQuery
            WHERE datetime(key_last_write) BETWEEN datetime(?) AND datetime(?)
        """
        result['wordwheel'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", wordwheel_sql, (start, end)),
            ['access_date']
        )

        # RunMRU
        run_mru_sql = """
            SELECT *, key_last_write as access_date, 1 as bounded_time
            FROM RunMRU
            WHERE datetime(key_last_write) BETWEEN datetime(?) AND datetime(?)
        """
        result['run_mru'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", run_mru_sql, (start, end)),
            ['access_date']
        )

        # Network_list
        netlist_sql = """
            SELECT * FROM Network_list
            WHERE datetime(connection_date) BETWEEN datetime(?) AND datetime(?)
        """
        result['network_list'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", netlist_sql, (start, end)),
            ['connection_date']
        )

        # ---- artifacts the parsers collect that the timeline never plotted --
        #
        # `bounded_time` marks a row whose time is the containing KEY's write
        # time rather than the record's own. The front end draws those hollow
        # and hides them behind a toggle, because a key time is an upper bound
        # on every value under it and a solid marker at a precise point claims
        # more than the evidence does.

        # Scheduled tasks - the scheduler's own per-task times, so NOT bounded.
        tasks_sql = """
            SELECT rowid as id, task_path as filename, task_path as path,
                   command, run_context, task_registered, last_run,
                   last_completed, last_result, 'scheduledtask' as tsType
            FROM ScheduledTasks
            WHERE datetime(task_registered) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_run) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_completed) BETWEEN datetime(?) AND datetime(?)
            ORDER BY COALESCE(task_registered, last_run)
        """
        result['scheduled_tasks'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", tasks_sql,
                           (start, end, start, end, start, end)),
            ['task_registered', 'last_run', 'last_completed']
        )

        # Value changes recovered from the transaction log. `changed_at` is the
        # exact moment that value changed - the one registry time that is not
        # an upper bound.
        changes_sql = """
            SELECT rowid as id, key_path as path, value_name as filename,
                   change_kind, changed_at, hive_name,
                   'registrychange' as tsType
            FROM registry_value_changes
            WHERE changed_at IS NOT NULL AND trim(changed_at) <> ''
              AND datetime(changed_at) BETWEEN datetime(?) AND datetime(?)
            ORDER BY changed_at
        """
        result['registry_changes'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", changes_sql, (start, end)),
            ['changed_at']
        )

        # USB storage. Device property FILETIMEs read from the acquired hive -
        # empty on every live case until the USBSTOR block stopped raising
        # NameError on an unassigned variable.
        usbstor_sql = """
            SELECT rowid as id, friendly_name as filename, serial_number,
                   vendor_id, product_id, first_connected, last_connected,
                   last_removed, 'usbstorage' as tsType
            FROM USBStorageDevices
            WHERE datetime(first_connected) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_connected) BETWEEN datetime(?) AND datetime(?)
               OR datetime(last_removed) BETWEEN datetime(?) AND datetime(?)
            ORDER BY COALESCE(last_connected, first_connected)
        """
        result['usb_storage'] = self._parse_timestamps_in_rows(
            self._query_db("registry_data.db", usbstor_sql,
                           (start, end, start, end, start, end)),
            ['first_connected', 'last_connected', 'last_removed']
        )

        # Network profiles. `date_created` and `date_last_connected` are the
        # profile's OWN times, unlike the `last_written` on the same table -
        # they were mapped and read by nothing, so a wireless network first
        # joined three years ago appeared on the timeline nowhere.
        result['network_profiles'] = self._mapped_rows(
            "registry_data.db", "Registry", "NetworkProfiles", start, end,
            extra_cols=("profile_name as filename, key_path as path, "
                        "description, gateway_mac, category_label, "
                        "'networkprofile' as tsType,"),
            order_by="date_created")

        # SAM accounts. When an account last signed in and when its
        # password was last set - two of the first questions in an intrusion,
        # and neither reached the timeline. They come from `user_identity.py`
        # rather than Regclaw, which is why nothing that reads one file per
        # artifact family ever noticed.
        result['user_accounts'] = self._mapped_rows(
            "registry_data.db", "Registry", "UserAccounts", start, end,
            extra_cols=("username as filename, display_name, user_sid, rid, "
                        "account_type, account_enabled, "
                        "'useraccount' as tsType,"),
            order_by="last_logon")

        # Per-app capability use: microphone, camera, location. The record's
        # own start/stop times, beside the same table's key write time.
        result['app_permissions'] = self._mapped_rows(
            "registry_data.db", "Registry", "app_permissions", start, end,
            extra_cols=("app as filename, key_path as path, capability, "
                        "permission, 'apppermission' as tsType,"),
            order_by="last_used_start")

        # Every remaining registry table whose only time is its key's write
        # time. One query shape, so a table added later is one line here.
        result['key_times'] = (self._registry_key_time_rows(start, end)
                               + self._amcache_key_time_rows(start, end))

        return json.dumps(result)

    # What names an AmCache row, and where it lives, in the order tried: the
    # first column the table has wins.
    _AMCACHE_NAME_COLS = ("name", "shortcut_path", "driver_name", "model",
                          "friendly_name", "inf", "program_id", "driver_id")
    _AMCACHE_PATH_COLS = ("lower_case_long_path", "shortcut_path", "inf")

    def _amcache_key_time_rows(self, start: str, end: str) -> list:
        """AmCache's key write times, as bounded rows beside the registry's.

        AmCache is a registry hive, and `artifact_map` maps every Inventory
        table's `key_last_write` as a key time - but the key-time query read
        registry_data.db alone, so all of them were mapped and none was ever
        drawn (9,521 on InventoryApplicationFile in the test case). They join
        the same `key_times` list, so the Key times pill shows and hides them
        with the rest, drawn hollow as the upper bounds they are.
        """
        from timeline.data import artifact_map as _am

        rows = []
        for entry in _am.TIMESTAMP_MAPPINGS.get("Amcache", []):
            table, column = entry[0], entry[1]
            if not _am.is_key_time(entry) or not self._table_exists("amcache.db", table):
                continue
            cols = self._table_columns("amcache.db", table)
            if column not in cols:
                continue
            name = next((c for c in self._AMCACHE_NAME_COLS if c in cols), None)
            path = next((c for c in self._AMCACHE_PATH_COLS if c in cols), None)
            sql = """
                SELECT rowid as id, {name} as filename, {path} as path,
                       {time} as access_date, 'key upper bound' as time_basis,
                       1 as bounded_time, 'AmCache {table}' as subType,
                       'keytime' as tsType, '{table}' as source_table
                FROM "{table}"
                WHERE {time} IS NOT NULL AND trim({time}) <> ''
                  AND datetime({time}) BETWEEN datetime(?) AND datetime(?)
            """.format(name='"%s"' % name if name else "'%s'" % table,
                       path='"%s"' % path if path else "''",
                       time='"%s"' % column, table=table)
            got = self._query_db("amcache.db", sql, (start, end))
            if got:
                rows.extend(self._parse_timestamps_in_rows(got, ['access_date']))
        return rows

    # Per table: the analyst-facing label, the column naming what the row is
    # about, and the column holding the key path (None where the table has
    # none). The TIME column and whether the table records a `time_basis` come
    # from `artifact_map`, so this cannot drift away from the map that decides
    # what gets plotted - which is how three separate copies of this list came
    # to disagree in the first place.
    #
    # The MRU tables are deliberately absent: they are key times too, but each
    # already has its own query above with the columns an MRU row needs.
    _KEY_TIME_LABELS = {
        "AutoStartPrograms": ("Autostart entry", "program_name", "key_path"),
        "DefenderExclusions": ("Defender exclusion", "value", "key_path"),
        "SecurityPosture": ("Security setting", "setting", "key_path"),
        "file_exts": ("File type handler", "extension", "key_path"),
        "FeatureUsage": ("Feature usage", "program", "key_path"),
        "CompatibilityAssistant": ("Compatibility Assistant", "program_path", "key_path"),
        "ConnectedDevices": ("Connected device", "friendly_name", "key_path"),
        "MountPoints2": ("Volume opened", "mount_id", "key_path"),
        "OfficeDocuments": ("Office document", "document", "key_path"),
        "FirewallRules": ("Firewall rule", "rule_name", "key_path"),
        "app_paths": ("App path", "app_name", "key_path"),
        "shared_dlls": ("Shared DLL", "dll_path", "key_path"),
        "startup_approved": ("Startup approval", "entry_name", "key_path"),
        "explorer_advanced": ("Explorer setting", "setting", "key_path"),
        "windows_script_host": ("Script host setting", "setting", "key_path"),
        "winevt_channels": ("Event log channel", "channel", "key_path"),
        "zone_map": ("Zone policy", "scope", "key_path"),
        "system_configuration": ("System configuration", "setting", "key_path"),
        # SECURITY hive. Small tables, but an audit policy or an LSA secret
        # changing is worth more on a timeline than most of the rows above.
        "audit_policy": ("Audit policy", "name", "key_path"),
        "lsa_policy": ("LSA policy", "name", "key_path"),
        "lsa_secrets": ("LSA secret", "secret_name", "key_path"),
        "local_groups": ("Local group", "group_name", None),
        # Deleted keys recovered by carving - 2,106 dated rows on an ordinary
        # machine, and none of them reached the timeline before.
        "registry_carved_keys": ("Deleted key (carved)", "key_name", "key_path"),
        # bag_last_written = when a folder's Explorer view was configured
        # (displayed). file_name is the folder, parent_path its place in the
        # shell tree. Absent on a case parsed before 0.15.2; the query is then
        # skipped (missing column) rather than failing the lot.
        "Shellbags": ("Folder view (ShellBag)", "file_name", "parent_path"),
    }

    @property
    def _key_time_sources(self):
        """(label, table, name column, time column, path column, basis column).

        Built from `artifact_map`, so a table added to the plotting map and
        given a label here is drawn; one given a label and no map entry is
        not, rather than being drawn under rules nothing else agrees with.
        """
        from timeline.data import artifact_map as _am

        out = []
        for table, column, _kind, basis in _am._KEY_TIME_TABLES:
            meta = self._KEY_TIME_LABELS.get(table)
            if not meta:
                continue
            label, name_col, path_col = meta
            out.append((label, table, name_col, column, path_col, basis))
        return out

    def _registry_key_time_rows(self, start: str, end: str) -> list:
        """Rows whose only time is the containing key's last-write time.

        Every one is an upper bound, so each row is tagged `bounded_time` and
        carries its `time_basis` where the parser records one. A table missing
        from the case, or missing the label column, is skipped rather than
        failing the lot - these tables come and go between parser versions.
        """
        rows = []
        for label, table, name_col, time_col, path_col, basis in self._key_time_sources:
            sql = """
                SELECT rowid as id, {name} as filename, {path} as path,
                       {time} as access_date, {basis} as time_basis,
                       1 as bounded_time, '{label}' as subType,
                       'keytime' as tsType
                FROM {table}
                WHERE {time} IS NOT NULL AND trim({time}) <> ''
                  AND datetime({time}) BETWEEN datetime(?) AND datetime(?)
            """.format(name=name_col, table=table, time=time_col,
                       path=path_col or "''",
                       basis=basis or "'key upper bound'",
                       label=label.replace("'", ""))
            got = self._query_db("registry_data.db", sql, (start, end))
            if got:
                rows.extend(self._parse_timestamps_in_rows(got, ['access_date']))
        return rows

    # ──────────────────────────────────────────────
    # Queries built from the map
    # ──────────────────────────────────────────────

    def _norm_ts(self, value):
        """SQLite `NORM_TS()` - any stored timestamp format to `YYYY-MM-DD ...`.

        Backed by the same `UniversalTimestampParser` that normalises the value
        one step later, so the filter and the display agree by construction.
        """
        try:
            return self.parser.parse(value)
        except Exception:
            return None

    def _needs_normalising(self, db_name: str, table: str, column: str) -> bool:
        """Does SQLite's own `datetime()` understand what this column holds?

        Probed against one real value and cached, rather than assumed. Wrapping
        every column would put a Python call on every row of every query -
        202,729 correlated MFT records times nine columns - to fix three
        AmCache tables.
        """
        key = (db_name, table, column)
        cache = self.__dict__.setdefault("_norm_probe", {})
        if key in cache:
            return cache[key]
        verdict = False
        try:
            rows = self._query_db(
                db_name,
                'SELECT datetime("{c}") as iso, "{c}" as raw FROM "{t}" '
                'WHERE "{c}" IS NOT NULL AND trim("{c}") <> \'\' '
                'LIMIT 1'.format(c=column, t=table))
            if rows and rows[0].get("iso") is None and rows[0].get("raw"):
                verdict = True
        except Exception:
            verdict = False
        cache[key] = verdict
        return verdict

    _PLAIN_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?Z?$")

    def _plain_text_times(self, db_name: str, table: str, column: str) -> bool:
        """Does this column hold only plain UTC times ('YYYY-MM-DD HH:MM:SS',
        a 'T' or not, fractions, a Z), so a raw text range answers the same
        rows as `datetime()` and an index on it is used? Sampled from both
        ends of the table and cached. A value with an offset or any other
        shape keeps the column on `datetime()`, which converts it: a text
        range would read '23:30-02:00' as the wrong day."""
        key = (db_name, table, column)
        cache = self.__dict__.setdefault("_plain_probe", {})
        if key in cache:
            return cache[key]
        verdict = False
        try:
            seen = []
            for order in ("ASC", "DESC"):
                seen += [r.get("v") for r in self._query_db(
                    db_name,
                    'SELECT "{c}" AS v FROM "{t}" WHERE "{c}" IS NOT NULL AND '
                    'trim("{c}") <> \'\' ORDER BY rowid {o} LIMIT 200'.format(
                        c=column, t=table, o=order))]
            verdict = bool(seen) and all(
                isinstance(v, str) and self._PLAIN_TS.match(v) for v in seen)
        except Exception:
            verdict = False
        cache[key] = verdict
        return verdict

    def _mapped_time_columns(self, artifact: str, table: str) -> list:
        """The RECORD time columns `artifact_map` plots for one table.

        Reading them from the map instead of writing them out here is what
        stops a query and the map disagreeing. `getMftUsnData` selected three
        of the nine columns the map names, so six populated time columns -
        every $FN time on 202,729 records - were fetched by nothing.

        Key write times are excluded: they have their own query shape, which
        tags each row `bounded_time` so the front end draws it hollow. Letting
        one through here would put a key upper bound on screen as an exact
        moment - `NetworkProfiles` is the table that would do it, carrying two
        record times and a `last_written` side by side.
        """
        from timeline.data import artifact_map as _am
        return [e[1] for e in _am.TIMESTAMP_MAPPINGS.get(artifact, [])
                if e[0] == table and not _am.is_key_time(e)]

    def _mapped_query(self, artifact: str, table: str, extra_cols: str = "",
                      order_by: str = "", where_extra: str = "",
                      normalise: tuple = (), plain: tuple = ()):
        """(sql, params_needed, time_columns) for one mapped table.

        One row per RECORD carrying all of its times, not one row per time -
        that is the shape the front end already expands with
        `getForensicTimestamps`, and the other shape would turn 202,729
        correlated records into 1.6 million points.

        `params_needed` is how many (start, end) pairs the caller must supply
        when no column is `plain`: the WHERE is an OR across every mapped
        time column, because a record whose only in-window time is its third
        one still belongs on screen. Columns in `plain` (_plain_text_times)
        are indexed text ranges instead, with their params from
        _window_params: a browser day click was 67 full scans under
        datetime(), 1.2 s.
        """
        cols = self._mapped_time_columns(artifact, table)
        if not cols:
            return None, 0, []
        selected = ", ".join('"%s"' % c for c in cols)

        plain = tuple(plain or ())

        def _term(c):
            # A plain text column is an indexed range on its own shape
            # (_ts_range_sql, four params); NORM_TS only where SQLite cannot
            # read the stored format itself; datetime() for the rest.
            if c in plain:
                return self._ts_range_sql(c)
            expr = ('datetime(NORM_TS("%s"))' % c if c in normalise
                    else 'datetime("%s")' % c)
            return '%s BETWEEN datetime(?) AND datetime(?)' % expr

        window = "\n               OR ".join(_term(c) for c in cols)
        sql = """
            SELECT rowid as id, {extra}{selected}
            FROM {table}
            WHERE ({window}){extra_where}
            {order}
        """.format(
            extra=(extra_cols.rstrip().rstrip(",") + ", ") if extra_cols else "",
            selected=selected, table=table, window=window,
            extra_where=(" AND " + where_extra) if where_extra else "",
            order=("ORDER BY " + order_by) if order_by else "",
        )
        return sql, len(cols), cols

    def _window_params(self, columns, start, end, plain):
        """The WHERE params of _mapped_query for these columns, in order."""
        lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
        out = []
        for c in columns:
            if c in plain and lo and hi:
                out.extend(self._ts_range_params(lo, hi))
            else:
                out.extend((start, end))
        return tuple(out)

    def _mapped_rows(self, db_name: str, artifact: str, table: str,
                     start: str, end: str, extra_cols: str = "",
                     order_by: str = "", where_extra: str = "",
                     params_extra: tuple = ()) -> list:
        """Run `_mapped_query` and parse its timestamps."""
        cols_all = self._mapped_time_columns(artifact, table)
        normalise = tuple(c for c in cols_all
                          if self._needs_normalising(db_name, table, c))
        lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
        plain = tuple(c for c in cols_all if lo and hi and c not in normalise
                      and self._plain_text_times(db_name, table, c))
        sql, _n_pairs, cols = self._mapped_query(
            artifact, table, extra_cols, order_by, where_extra, normalise, plain)
        if not sql:
            return []
        params = self._window_params(cols, start, end, plain) + tuple(params_extra)
        return self._parse_timestamps_in_rows(
            self._query_db(db_name, sql, params), cols)

    # ──────────────────────────────────────────────
    # SLOT: Event logs
    # ──────────────────────────────────────────────

    @pyqtSlot(str, str, bool, result=str)
    def getEventLogData(self, start: str, end: str, include_all: bool) -> str:
        """Windows Event Log records for the artifact lane.

        The event log is the largest time source in a case and, until this
        slot existed, 41,109 of 43,802 records on an ordinary machine reached
        the timeline through nothing at all - `getSessionData` reads eighteen
        hard-coded IDs for the session band and no other query touches these
        tables. A service install, a process creation and a cleared log were
        all invisible.

        By default only `SIGNIFICANT_EVENT_IDS` are returned, each carrying its
        meaning in words, because one ID alone (5379, a credential-manager
        read) is 22,012 rows and would bury everything else. `include_all`
        lifts the filter.
        """
        from timeline.data import artifact_map as _am

        rows = []
        for table in _am.EVENT_LOG_TABLES:
            wanted = [str(i) for i, (log, _lab)
                      in _am.SIGNIFICANT_EVENT_IDS.items() if log == table]
            if not include_all and not wanted:
                continue
            where_extra = ("" if include_all
                           else "EventID IN (%s)" % ", ".join(wanted))
            got = self._mapped_rows(
                "Log_Claw.db", "Logs", table, start, end,
                extra_cols=("EventID, Source, EventType, User, ComputerName, "
                            "EventDescription, '%s' as source_log, "
                            "'eventlog' as tsType," % table),
                order_by="EventTimestampUTC",
                where_extra=where_extra)
            for r in got:
                # The marker reads "Service installed", not "7045" - when the
                # event's own provider wrote it. An ID is unique only within
                # its provider (Winlogon's 7001 is not Service Control
                # Manager's), so any other provider's reads "Event 7001".
                meaning = _am.event_meaning(r.get("EventID"), r.get("Source"))
                r["subType"] = meaning[1] if meaning else (
                    "Event %s" % r.get("EventID"))
                r["significant"] = 1 if meaning else 0
                r["filename"] = r["subType"]
            if not include_all:
                # The default view is the curated events only.
                got = [r for r in got if r["significant"]]
            rows.extend(got)
        rows.sort(key=lambda r: r.get("EventTimestampUTC") or "")
        return json.dumps(rows)

    # ──────────────────────────────────────────────
    # SLOT: Lane 6 — AmCache, ShimCache, RecycleBin
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getAmcacheData(self, start: str, end: str) -> str:
        """Get AmCache data — lightweight columns only.

        Keys unchanged: `App.jsx` merges these three by name. Only the SQL
        moved, so the map decides which times are read.
        """
        result = {}

        result['application_files'] = self._mapped_rows(
            "amcache.db", "Amcache", "InventoryApplicationFile", start, end,
            extra_cols="name,")

        result['applications'] = self._mapped_rows(
            "amcache.db", "Amcache", "InventoryApplication", start, end,
            extra_cols="name,")
        
        result['drivers'] = self._mapped_rows(
            "amcache.db", "Amcache", "InventoryDriverBinary", start, end,
            extra_cols="driver_name,")

        # Device and driver-package installation. When a piece of hardware or
        # a driver first appeared on this machine is asked in most USB and
        # rogue-device investigations, and AmCache records it - three dates on
        # InventoryDevicePnp alone, none of them previously read.
        result['devices'] = self._mapped_rows(
            "amcache.db", "Amcache", "InventoryDevicePnp", start, end,
            extra_cols=("model as filename, manufacturer, driver_name, "
                        "class, service, 'amcachedevice' as tsType,"))
        result['driver_packages'] = self._mapped_rows(
            "amcache.db", "Amcache", "InventoryDriverPackage", start, end,
            extra_cols=("inf as filename, provider, class, version, "
                        "'amcachedriverpkg' as tsType,"))

        return json.dumps(result)
    
    @pyqtSlot(str, str, result=str)
    def getShimcacheData(self, start: str, end: str) -> str:
        """Get ShimCache entries. Time columns from `artifact_map`."""
        return json.dumps(self._mapped_rows(
            "shimcache.db", "Shimcache", "shimcache_entries", start, end,
            extra_cols=("filename, path, last_modified_readable, data_size, "
                        "entry_size, cache_entry_position,"),
            order_by="last_modified"))

    @pyqtSlot(str, str, result=str)
    def getRecyclebinData(self, start: str, end: str) -> str:
        """Get Recycle Bin entries. Time columns from `artifact_map`."""
        return json.dumps(self._mapped_rows(
            "recyclebin_analysis.db", "RecycleBin", "recycle_bin_entries",
            start, end,
            extra_cols=("original_filename, original_path, "
                        "PARSABLE_NUM(formatted_file_size) as file_size_raw, "
                        "formatted_file_size, user_sid, file_signature, "
                        "recovery_status,"),
            order_by="deletion_time"))

    # ──────────────────────────────────────────────
    # SLOT: Lane 7 — Browser activity
    # ──────────────────────────────────────────────

    # table -> the non-time columns worth carrying to the front end, as the
    # label under the dot and the tooltip. Kept deliberately narrow: the
    # double-click detail dialog fetches the whole row through getEventDetail,
    # so nothing here needs to be exhaustive - and nothing here may be a
    # secret. `username_value`, cookie `value`, autofill `value` and every
    # `*_encrypted_b64` column are omitted on purpose; the parser preserves
    # them rather than decrypting, and a timeline label must not undo that.
    _BROWSER_LABEL_COLS = {
        "browser_history": "url, title, transition, typed_count,",
        "browser_shortcuts": "text, url, number_of_hits,",
        "browser_downloads": "target_path, source_url, danger_type, mime_type,",
        "browser_cookies": "host_key, name, is_secure, is_persistent,",
        "browser_cache": "url, http_status, content_type, cache_format,",
        "browser_service_worker": "resource_url, scope, http_status, content_type,",
        "browser_credentials": "origin_url, signon_realm, times_used,",
        "browser_autofill": "field_name, count,",
        "browser_addresses": "guid, city, country,",
        "browser_payments": "kind, network, last_four,",
        "browser_extensions": "name, extension_id, from_webstore, state,",
        "browser_search_engines": "short_name, keyword, url, is_default,",
        "browser_bookmarks": "name, url, folder,",
        "browser_reading_list": "title, url, read_status,",
        "browser_favicons": "page_url, icon_domain,",
        "browser_media_history": "origin, url, watch_time_seconds,",
        "browser_media_router": "device_name, device_type, model_name,",
        "browser_dips": "site,",
        "browser_files": "artifact, original_path, size,",
        "browser_gecko_history": "url, title, visit_type, typed,",
        "browser_gecko_downloads": "url, target_path, state,",
        "browser_gecko_cookies": "host, name, is_secure,",
        "browser_gecko_credentials": "hostname, times_used,",
        "browser_gecko_formhistory": "field_name, times_used,",
        "browser_gecko_bookmarks": "title, url, folder,",
    }

    @pyqtSlot(str, str, result=str)
    def getBrowserData(self, start: str, end: str) -> str:
        """Browser activity across every table `artifact_map` plots.

        Driven entirely by `TIMESTAMP_MAPPINGS["Browser"]` - the table list is
        derived from the map rather than written out here, so a column added to
        the map is fetched without touching this slot and the two cannot drift.

        Each row carries `bsource`, the table it came from, so the front end can
        label and group without a second round trip.
        """
        from timeline.data import artifact_map as _am

        artifact = "Browser"
        db = _am.ARTIFACT_DB_MAPPING.get(artifact, "browser_analysis.db")
        tables = []
        for entry in _am.TIMESTAMP_MAPPINGS.get(artifact, []):
            if entry[0] not in tables:
                tables.append(entry[0])

        rows = []
        for table in tables:
            extra = self._BROWSER_LABEL_COLS.get(table, "")
            # The source table travels with the row; SQLite has no column for
            # it and the front end has no other way to tell a visit from a
            # cookie once the rows are merged into one list.
            extra = "%s '%s' as bsource," % (extra, table)
            try:
                rows.extend(self._mapped_rows(db, artifact, table, start, end,
                                              extra_cols=extra))
            except Exception as exc:        # a table absent from an older case
                logger.debug("browser table %s skipped: %s", table, exc)
        return json.dumps(rows)

    # ──────────────────────────────────────────────
    # SLOT: AI agents lane
    # ──────────────────────────────────────────────

    # What each kind of step is, in words. Keyed (role, kind): a command with
    # role `user` is one the PERSON typed into the session with `!`, which is
    # a different actor from the agent running one.
    _AI_STEP_MEANING = {
        ("assistant", "command"): "Agent ran a command",
        ("user", "command"): "Person ran a command (!)",
        ("assistant", "file_write"): "Agent wrote a file",
        ("assistant", "file_edit"): "Agent edited a file",
        ("user", "prompt"): "Person's prompt",
        ("system", "prompt"): "Prompt not from the person",
        ("agent", "prompt"): "Another agent session's message",
        ("assistant", "browser"): "Agent drove the browser",
        ("assistant", "computer"): "Agent drove the screen",
        ("assistant", "screenshot"): "Agent's screenshot of a page",
    }

    # `cd "<project>" && <the command>` - 72,000 of 88,000 agent commands on
    # one machine open this way, so a label taken from the front read "cd"
    # on four marks in five. The label skips it; `command` keeps it whole.
    _CD_PREFIX = re.compile(
        r"""^\s*(?:cd|pushd|Set-Location|sl)\s+(?:"[^"]*"|'[^']*'|[^\s;&|]+)\s*(?:&&|;)\s*""",
        re.I)

    @staticmethod
    def _one_line(value, limit):
        """First non-empty line of `value`, cut to `limit` characters."""
        text = str(value or "").strip()
        for line in text.splitlines():
            if line.strip():
                text = line.strip()
                break
        return text if len(text) <= limit else text[:limit - 3] + "..."

    @staticmethod
    def _ai_origin_words(origin: str) -> str:
        """A prompt the person did not type, named by who sent it."""
        o = origin.lower()
        if o.startswith("scheduled task"):
            return "Scheduled task's prompt"
        if o.startswith("another agent session"):
            return "Another agent session's message"
        if o.startswith("a program"):
            return "Prompt from a program (claude -p)"
        if o.startswith("automatic continuation"):
            return "Agent resumed on its own"
        return "Prompt not from the person"

    def _table_columns(self, db: str, table: str) -> set:
        """The columns `table` has in the case's `db` (empty when unreadable)."""
        path = self._get_db_path(db)
        if not path:
            return set()
        try:
            from utils import evidence_db
            conn = evidence_db.connect(path)      # read-only (D152-PERF2)
            try:
                return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
            finally:
                conn.close()
        except sqlite3.Error:
            return set()

    @pyqtSlot(str, str, result=str)
    def getAiAgentData(self, start: str, end: str) -> str:
        """Steps AI agents took in the window: commands, file writes and edits,
        and the person's prompts.

        The time column comes from `artifact_map` and the row filter from
        `artifact_map.ROW_FILTERS` - the same filter Eye's `query_timeline`
        applies - so a machine's ~265,000 steps are cut to the ~103,000 that
        place an actor at a moment IN SQL, and the 122,000 tool results never
        leave the database. The window is a plain range on the raw `ts` text,
        which `ix_ai_agent_steps_ts` serves; `datetime(ts)` would read all of a
        560 MB database on every day click.

        Each row carries `db`, `table` and `row_id`, so "Open Original" can
        read the full step - its whole `text` - which the lane does not ship.
        """
        from timeline.data import artifact_map as _am

        artifact, table = "AIAgents", "ai_agent_steps"
        db = _am.ARTIFACT_DB_MAPPING.get(artifact, "ai_agents.db")
        if not self._get_db_path(db):
            return json.dumps([])
        # Named literally, not through `artifact, table`: the map/bridge check
        # finds a map-driven table by this call.
        ts_cols = self._mapped_time_columns("AIAgents", "ai_agent_steps")
        if not ts_cols:
            return json.dumps([])
        # What the agent's own record adds to each step, when the case's
        # database is new enough to hold it: the programs a command started,
        # its exit code and duration, the head of what it answered, who let it
        # run and who sent the prompt. A case parsed by an older release has
        # none of these columns and its lane still loads.
        have = self._table_columns(db, table)
        extra = "".join(", " + c for c in ("program", "exit_code", "duration_ms", "approval", "origin",
                                           "seq", "turn", "ordered_by", "session_name")
                        if c in have)
        if "instruction" in have:
            # The instruction this step answers: the order behind the command.
            extra += ", substr(instruction, 1, 300) AS instruction"
        if "output" in have:
            extra += ", substr(output, 1, 600) AS output, length(output) AS output_length"
        rows = self._window_rows_by_column(
            db, table, ts_cols,
            # A command is cut at 1,000 characters here (the longest is
            # 27,000); `command_length` says when it was, and "Open Original"
            # reads it whole.
            "agent, user_name, session_id, step_id, role, kind, tool, "
            "substr(command, 1, 1000) AS command, length(command) AS command_length, "
            "target, cwd, status, is_sidechain, text_length, "
            # The prompt's opening words for the tooltip; a command's or a
            # file's `text` is the tool call's arguments and is left in the
            # database.
            "CASE WHEN kind = 'prompt' THEN substr(text, 1, 300) END "
            "AS prompt_preview" + extra,
            start, end, where_extra=_am.ROW_FILTERS.get(table, ""))
        for r in rows:
            role, kind = r.get("role") or "", r.get("kind") or ""
            r["db"], r["table"], r["row_id"] = db, table, r.get("id")
            r["ai_what"] = self._AI_STEP_MEANING.get(
                (role, kind), "%s %s" % (role, kind.replace("_", " ")))
            origin = str(r.get("origin") or "")
            if kind == "prompt" and role != "user" and origin:
                # Who sent it, in words: "Scheduled task's prompt" ...
                r["ai_what"] = self._ai_origin_words(origin)
            # The marker's label: what was run, the file written, or what
            # the person asked. (The front end shows the same subject in full
            # from these columns; it is not shipped a second time.)
            if kind == "command":
                subject = r.get("command") or ""
            elif kind == "prompt":
                subject = r.get("prompt_preview") or ""
            else:
                subject = r.get("target") or ""
            if kind in ("file_write", "file_edit"):
                label = re.split(r"[\\/]", subject.rstrip("\\/"))[-1] or subject
            elif kind == "command":
                label = subject
                while True:
                    m = self._CD_PREFIX.match(label)
                    if not m or not label[m.end():].strip():
                        break
                    label = label[m.end():]
            else:
                label = subject
            r["ai_label"] = self._one_line(label, 40) or r["ai_what"]
        rows = self._parse_timestamps_in_rows(rows, ts_cols)
        rows.sort(key=lambda r: r.get(ts_cols[0]) or "")
        return json.dumps(rows)

    # ──────────────────────────────────────────────
    # SLOT: SRUM Energy (supplementary)
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getSrumEnergyData(self, start: str, end: str) -> str:
        """Get SRUM energy usage data."""
        where, params = self._ts_range("timestamp", start, end)
        if not where:
            return json.dumps([])
        sql = """
            SELECT id, timestamp, app_name, user_name,
                   event_timestamp, state_transition, charge_level, cycle_count
            FROM srum_energy_usage
            WHERE {where}
            ORDER BY {order}
        """.format(where=where, order=self._ts_order("timestamp"))
        rows = self._query_db("srum_data.db", sql, params)
        rows = self._parse_timestamps_in_rows(rows, ['timestamp', 'event_timestamp'])
        return json.dumps(rows)

    # ──────────────────────────────────────────────
    # SLOT: The live process snapshot (Process_Claw)
    # ──────────────────────────────────────────────

    # Addresses a socket listens on rather than talks to: no remote end.
    _NO_REMOTE = ("", "0.0.0.0", "::", "*", "0")

    @staticmethod
    def _endpoint(address, port) -> str:
        """`address:port`, an IPv6 address in brackets so its own colons do
        not read as the port's."""
        address = str(address or "")
        if ":" in address:
            address = "[%s]" % address
        return "%s:%s" % (address, port) if port not in (None, "") else address

    @pyqtSlot(str, str, result=str)
    def getProcessData(self, start: str, end: str) -> str:
        """The live process snapshot `Artifacts_Collectors/Process_Claw.py`
        writes into processes.db: when each running process started, and when
        each of its connections opened, in the window.

        Both times are the map's (`artifact_map` "Processes"), read through
        `_mapped_rows` like every other family, so a column added to the map
        is fetched without touching this slot. Each row carries `db`, `table`
        and `row_id`, so "Open Original" reads that very row - every column -
        and "Show in table" selects it in its tab.

        The label under a process start is the image name (the path when the
        name was not read); under a connection, the protocol and the remote
        address:port (the local one, "listening", for a socket with no remote
        end), with the owning process's image name beside it.
        """
        from timeline.data import artifact_map as _am

        db = _am.ARTIFACT_DB_MAPPING.get("Processes", "processes.db")
        result = {"processes": [], "connections": []}
        if not self._get_db_path(db):
            return json.dumps(result)

        # Named literally, not through variables: the map/bridge check finds a
        # map-driven table by these calls.
        started = self._mapped_rows(
            "processes.db", "Processes", "processes", start, end,
            extra_cols=("pid, ppid, image_name, image_path, "
                        "substr(command_line, 1, 1000) AS command_line, "
                        "length(command_line) AS command_line_length, "
                        "user_name, integrity_level, elevated, session_id, "
                        "'processes.db' AS db, 'processes' AS \"table\", "
                        "rowid AS row_id,"),
            order_by="process_create_time")
        for r in started:
            name = r.get("image_name") or r.get("image_path")
            r["filename"] = name or ("pid %s" % r.get("pid"))
            r["subType"] = "Process started"

        connections = self._mapped_rows(
            "processes.db", "Processes", "process_connections", start, end,
            # The owner's start is carried under another name: as
            # `process_create_time` it would be plotted a second time, at the
            # process's start, on every one of its connections.
            extra_cols=("pid, process_create_time AS owner_started, protocol, "
                        "local_address, local_port, remote_address, remote_port, "
                        "state, 'processes.db' AS db, "
                        "'process_connections' AS \"table\", rowid AS row_id,"),
            order_by="connection_create_time")
        if connections:
            owners = {}
            for o in self._query_db(
                    db, "SELECT pid, process_create_time, image_name, image_path "
                        "FROM processes"):
                owners[(o.get("pid"), o.get("process_create_time"))] = \
                    o.get("image_name") or o.get("image_path")
        for r in connections:
            protocol = str(r.get("protocol") or "").upper()
            remote = str(r.get("remote_address") or "").strip()
            if remote in self._NO_REMOTE:
                where = "%s (listening)" % self._endpoint(
                    r.get("local_address"), r.get("local_port"))
            else:
                where = self._endpoint(remote, r.get("remote_port"))
            # Keyed on pid AND start, so a reused pid names the right owner.
            owner = owners.get((r.get("pid"), r.get("owner_started")))
            r["owner_image"] = owner
            label = ("%s %s" % (protocol, where)).strip()
            # The image's name, not its path: the lane shows a label's last
            # path segment, which would drop the address.
            owner_name = re.split(r"[\\/]", str(owner or "").strip())[-1]
            r["filename"] = ("%s · %s" % (label, owner_name)
                             if owner_name else label)
            r["subType"] = "Connection opened"

        result["processes"] = started
        result["connections"] = connections
        return json.dumps(result)

    # ──────────────────────────────────────────────
    # SLOT: Event Detail (double-click)
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, str, result=str)
    def getEventDetail(self, db_name: str, table_name: str, row_id: str) -> str:
        """Get full row detail for a specific event (on double-click).

        The allow-list is derived from `artifact_map`, not written out. It was
        a fourth hand-maintained copy of the same table list and it had gone
        stale in the worst possible way: it named none of the tables added
        recently - ScheduledTasks, registry_value_changes, registry_carved_keys,
        the SECURITY-hive tables, all 26 key-time tables, mft_records,
        journal_events - so double-clicking any of those rows returned
        `Table not allowed` and `EventDetailModal` fell back to the summary
        row. The modal opened, showed six fields instead of thirty, and said
        nothing about why.

        Still an allow-list, and still a fixed one: the caller cannot widen it,
        it just no longer has to be remembered.
        """
        from timeline.data import artifact_map as _am

        allowed = set()
        for entries in _am.TIMESTAMP_MAPPINGS.values():
            allowed.update(e[0] for e in entries)
        allowed.update(t for t, _c, _k, _b in _am._KEY_TIME_TABLES)
        # Tables the timeline shows but does not plot a time from.
        allowed.update((
            "USBDevices", "NetworkListProfiles", "NetworkInterfacesInfo",
            "srum_app_timeline", "DAM",
        ))

        if table_name not in allowed:
            return json.dumps({'error': f'Table not allowed: {table_name}'})

        # Which column identifies a row. `id` where the parser writes one,
        # `rowid` otherwise - and getting this wrong returns "Not found"
        # rather than an error.
        id_col = 'rowid'
        try:
            cols = {r['name'] for r in self._query_db(
                db_name, f'PRAGMA table_info("{table_name}")')}
            if 'id' in cols:
                id_col = 'id'
        except Exception:
            pass

        sql = f"SELECT * FROM [{table_name}] WHERE {id_col} = ? LIMIT 1"
        rows = self._query_db(db_name, sql, (row_id,))
        
        if rows:
            return json.dumps(rows[0])
        return json.dumps({'error': 'Not found'})
    
    # ──────────────────────────────────────────────
    # SLOT: Aggregated counts (for week/heatmap views)
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str, str, result=str)
    def getAggregatedCounts(self, start: str, end: str) -> str:
        """Activity per day in [start, end], kept beside the case until a
        database changes (timeline/case_cache.py)."""
        return self._cached_answer("counts|%s|%s" % (start, end),
                                   lambda: self._compute_aggregated_counts(start, end))

    def _compute_aggregated_counts(self, start: str, end: str) -> str:
        """
        Get per-day event counts for each data source.
        Used by WeekView and HeatmapView for aggregated rendering.
        """
        result = {}
        
        def fetch_system():
            return self._query_db("Log_Claw.db", """
                SELECT DATE(EventTimestampUTC) as day, STRFTIME('%H', EventTimestampUTC) as hour, COUNT(*) as count
                FROM [SystemLogs]
                WHERE datetime(EventTimestampUTC) BETWEEN datetime(?) AND datetime(?)
                GROUP BY DATE(EventTimestampUTC), STRFTIME('%H', EventTimestampUTC) ORDER BY day
            """, (start, end))

        def fetch_app():
            return self._query_db("Log_Claw.db", """
                SELECT DATE(EventTimestampUTC) as day, STRFTIME('%H', EventTimestampUTC) as hour, COUNT(*) as count
                FROM [ApplicationLogs]
                WHERE datetime(EventTimestampUTC) BETWEEN datetime(?) AND datetime(?)
                GROUP BY DATE(EventTimestampUTC), STRFTIME('%H', EventTimestampUTC) ORDER BY day
            """, (start, end))

        def fetch_sec():
            return self._query_db("Log_Claw.db", """
                SELECT DATE(EventTimestampUTC) as day, STRFTIME('%H', EventTimestampUTC) as hour, COUNT(*) as count
                FROM [SecurityLogs]
                WHERE datetime(EventTimestampUTC) BETWEEN datetime(?) AND datetime(?)
                GROUP BY DATE(EventTimestampUTC), STRFTIME('%H', EventTimestampUTC) ORDER BY day
            """, (start, end))
            
        def fetch_srum_app():
            return self._query_db("srum_data.db", """
                SELECT DATE(timestamp) as day, STRFTIME('%H', timestamp) as hour, COUNT(*) as count
                FROM srum_application_usage
                WHERE datetime(timestamp) BETWEEN datetime(?) AND datetime(?)
                GROUP BY DATE(timestamp), STRFTIME('%H', timestamp) ORDER BY day
            """, (start, end))
            
        def fetch_srum_net():
            return self._query_db("srum_data.db", """
                SELECT DATE(timestamp) as day, STRFTIME('%H', timestamp) as hour, COUNT(*) as count,
                       SUM(PARSABLE_NUM(bytes_sent)) as total_sent, SUM(PARSABLE_NUM(bytes_received)) as total_received
                FROM srum_network_data_usage
                WHERE datetime(timestamp) BETWEEN datetime(?) AND datetime(?)
                GROUP BY DATE(timestamp), STRFTIME('%H', timestamp) ORDER BY day
            """, (start, end))
            
        def fetch_mft():
            return self._query_db("mft_usn_correlated_analysis.db", """
                SELECT DATE(COALESCE(usn_timestamp, si_modification_time)) as day, STRFTIME('%H', COALESCE(usn_timestamp, si_modification_time)) as hour, COUNT(*) as count
                FROM mft_usn_correlated
                WHERE (datetime(usn_timestamp) BETWEEN datetime(?) AND datetime(?)) OR (datetime(si_modification_time) BETWEEN datetime(?) AND datetime(?))
                GROUP BY day, hour ORDER BY day
            """, (start, end, start, end))
        def fetch_prefetch():
            # Each run counts once in its own day and hour (B17): the last
            # run, and every run the file keeps in `run_times`. A real .pf
            # lists its last run first in `run_times`; UNION (not UNION ALL)
            # over (row, time) makes that the one run it is.
            return self._query_db("prefetch_data.db", """
                SELECT DATE(t) as day, STRFTIME('%H', t) as hour, COUNT(*) as count
                FROM (
                    SELECT rowid AS rid, datetime(last_executed) AS t FROM prefetch_data
                    UNION
                    SELECT p.rowid AS rid, datetime(j.value) AS t
                    FROM prefetch_data AS p,
                         json_each(CASE WHEN json_valid(p.run_times)
                                        THEN p.run_times ELSE '[]' END) AS j
                    WHERE j.type = 'text'
                )
                WHERE t BETWEEN datetime(?) AND datetime(?)
                GROUP BY day, hour ORDER BY day
            """, (start, end))

        def fetch_shimcache():
            return self._query_db("shimcache.db", """
                SELECT DATE(last_modified) as day, STRFTIME('%H', last_modified) as hour, COUNT(*) as count
                FROM shimcache_entries WHERE datetime(last_modified) BETWEEN datetime(?) AND datetime(?)
                GROUP BY day, hour ORDER BY day
            """, (start, end))

        def fetch_amcache():
            return self._query_db("amcache.db", """
                SELECT day, hour, SUM(c) as count FROM (
                    SELECT DATE(link_date_utc) as day, STRFTIME('%H', link_date_utc) as hour, COUNT(*) as c FROM InventoryApplicationFile GROUP BY day, hour
                    UNION ALL
                    SELECT DATE(install_date_utc) as day, STRFTIME('%H', install_date_utc) as hour, COUNT(*) as c FROM InventoryApplication GROUP BY day, hour
                ) WHERE day BETWEEN DATE(?) AND DATE(?) GROUP BY day, hour ORDER BY day
            """, (start, end))

        def fetch_recycle():
            return self._query_db("recyclebin_analysis.db", """
                SELECT DATE(deletion_time) as day, STRFTIME('%H', deletion_time) as hour, COUNT(*) as count
                FROM recycle_bin_entries WHERE datetime(deletion_time) BETWEEN datetime(?) AND datetime(?)
                GROUP BY day, hour ORDER BY day
            """, (start, end))

        def fetch_lnk():
            # Robust dynamic union to skip missing tables
            query_parts = []
            if self._table_exists("LnkDB.db", "LNK_Files"):
                query_parts.append("SELECT DATE(Time_Access) as day, STRFTIME('%H', Time_Access) as hour, COUNT(*) as c FROM LNK_Files GROUP BY day, hour")
                query_parts.append("SELECT DATE(Time_Creation) as day, STRFTIME('%H', Time_Creation) as hour, COUNT(*) as c FROM LNK_Files GROUP BY day, hour")
                query_parts.append("SELECT DATE(Time_Modification) as day, STRFTIME('%H', Time_Modification) as hour, COUNT(*) as c FROM LNK_Files GROUP BY day, hour")
            if self._table_exists("LnkDB.db", "Automatic_JumpLists"):
                query_parts.append("SELECT DATE(Time_Access) as day, STRFTIME('%H', Time_Access) as hour, COUNT(*) as c FROM Automatic_JumpLists GROUP BY day, hour")
                query_parts.append("SELECT DATE(Time_Creation) as day, STRFTIME('%H', Time_Creation) as hour, COUNT(*) as c FROM Automatic_JumpLists GROUP BY day, hour")
                query_parts.append("SELECT DATE(Time_Modification) as day, STRFTIME('%H', Time_Modification) as hour, COUNT(*) as c FROM Automatic_JumpLists GROUP BY day, hour")
            if self._table_exists("LnkDB.db", "Custom_JumpLists"):
                query_parts.append("SELECT DATE(Time_Access) as day, STRFTIME('%H', Time_Access) as hour, COUNT(*) as c FROM Custom_JumpLists GROUP BY day, hour")
                query_parts.append("SELECT DATE(Time_Creation) as day, STRFTIME('%H', Time_Creation) as hour, COUNT(*) as c FROM Custom_JumpLists GROUP BY day, hour")
                query_parts.append("SELECT DATE(Time_Modification) as day, STRFTIME('%H', Time_Modification) as hour, COUNT(*) as c FROM Custom_JumpLists GROUP BY day, hour")
            
            if not query_parts: return []
            union_sql = f"SELECT day, hour, SUM(c) as count FROM ({' UNION ALL '.join(query_parts)}) WHERE day BETWEEN DATE(?) AND DATE(?) GROUP BY day, hour ORDER BY day"
            return self._query_db("LnkDB.db", union_sql, (start, end))

        def fetch_artifacts_registry():
            """Per-day registry counts for the heatmap and week views.

            The (table, column) list used to be written out here by hand, and
            it was the THIRD copy of that list in the codebase. It had drifted
            the same way the other two had: the four MRU tables keyed on
            `access_date`, which the MRU parser leaves empty by design;
            `UserAssist.focus_time`, which is a duration stored as "0.00s";
            `NetworkListProfiles`, `Registry_Run`, `JumpList` and
            `AppX_Execution`, none of which exist. Nine of eighteen entries
            counted nothing, and the heatmap simply showed fewer days.

            Now derived from `artifact_map`, so a parser change reaches the
            heatmap the same way it reaches everything else.

            RECORD times only. The 2,161 key write times are an upper bound
            apiece, most of them stamped on install day, and pouring them into
            a per-day heatmap would put one enormous block where the machine
            was built and read as activity.
            """
            from timeline.data import artifact_map as _am

            tables = []
            for artifact, entries in _am.TIMESTAMP_MAPPINGS.items():
                if _am.ARTIFACT_DB_MAPPING.get(artifact) != "registry_data.db":
                    continue
                for entry in entries:
                    if _am.is_key_time(entry):
                        continue
                    tables.append((entry[0], entry[1]))

            query_parts = []
            for table, date_col in tables:
                if self._table_exists("registry_data.db", table):
                    # Robust SQL: Filter out 'N/A' or empty dates at the database level to prevent NULL days
                    query_parts.append(f"""
                        SELECT DATE({date_col}) as day, STRFTIME('%H', {date_col}) as hour, COUNT(*) as c 
                        FROM {table} 
                        WHERE {date_col} IS NOT NULL AND {date_col} NOT IN ('', 'N/A', '0s')
                        GROUP BY day, hour
                    """)
            
            if not query_parts: return []
            
            union_sql = f"SELECT day, hour, SUM(c) as count FROM ({' UNION ALL '.join(query_parts)}) WHERE day BETWEEN DATE(?) AND DATE(?) GROUP BY day, hour ORDER BY day"
            return self._query_db("registry_data.db", union_sql, (start, end))

        def fetch_browser():
            """Per-day browser counts for the heatmap and week views.

            Derived from `artifact_map` for the same reason the registry
            fetcher is: a hand-written (table, column) list here would be a
            second copy of the map, and the last two copies both drifted.
            """
            from timeline.data import artifact_map as _am

            db = _am.ARTIFACT_DB_MAPPING.get("Browser", "browser_analysis.db")
            pairs = []
            for entry in _am.TIMESTAMP_MAPPINGS.get("Browser", []):
                if _am.is_key_time(entry):
                    continue
                if (entry[0], entry[1]) not in pairs:
                    pairs.append((entry[0], entry[1]))

            query_parts = []
            for table, date_col in pairs:
                if self._table_exists(db, table):
                    query_parts.append(f"""
                        SELECT DATE({date_col}) as day, STRFTIME('%H', {date_col}) as hour, COUNT(*) as c
                        FROM {table}
                        WHERE {date_col} IS NOT NULL AND {date_col} NOT IN ('', 'N/A', '0s')
                        GROUP BY day, hour
                    """)

            if not query_parts:
                return []

            union_sql = f"SELECT day, hour, SUM(c) as count FROM ({' UNION ALL '.join(query_parts)}) WHERE day BETWEEN DATE(?) AND DATE(?) GROUP BY day, hour ORDER BY day"
            return self._query_db(db, union_sql, (start, end))

        def fetch_ai_agents():
            """Per-day AI agent steps, the same rows the lane draws.

            The row filter is `artifact_map.ROW_FILTERS`, so the heatmap and
            the week view count commands, file writes and edits and the
            person's prompts - not the 122,000 tool results beside them.
            """
            from timeline.data import artifact_map as _am

            db = _am.ARTIFACT_DB_MAPPING.get("AIAgents", "ai_agents.db")
            if not self._get_db_path(db):
                return []
            lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
            if not lo or not hi:
                return []
            row_filter = _am.ROW_FILTERS.get("ai_agent_steps") or "1"
            # `+ts` keeps SQLite off `ix_ai_agent_steps_ts` on purpose. This is
            # the whole case's range, and the row filter needs `kind` and
            # `role`, so the index turns every one of ~265,000 entries into a
            # random page read of a 560 MB file: 8.0 s, against 1.0-2.5 s for
            # one sequential pass. (The lane's one-day window is the opposite
            # case and does use the index.)
            return self._query_db(db, f"""
                SELECT DATE(ts) as day, STRFTIME('%H', ts) as hour, COUNT(*) as count
                FROM ai_agent_steps
                WHERE +ts >= ? AND +ts < ? AND {row_filter}
                GROUP BY day, hour ORDER BY day
            """, (lo, hi))

        def fetch_process_table(table):
            """Per-day counts of one table of the live process snapshot, at
            the time `artifact_map` plots for it, as the lane draws them.
            Process starts and connection openings are kept apart: the Week
            view counts "processes" as executions, and a connection opening
            is not one."""
            from timeline.data import artifact_map as _am

            db = _am.ARTIFACT_DB_MAPPING.get("Processes", "processes.db")
            if not self._get_db_path(db) or not self._table_exists(db, table):
                return []
            query_parts = []
            for entry in _am.TIMESTAMP_MAPPINGS.get("Processes", []):
                if entry[0] != table or _am.is_key_time(entry):
                    continue
                query_parts.append(f"""
                    SELECT DATE({entry[1]}) as day, STRFTIME('%H', {entry[1]}) as hour, COUNT(*) as c
                    FROM {entry[0]}
                    WHERE {entry[1]} IS NOT NULL AND {entry[1]} NOT IN ('', 'N/A', '0s')
                    GROUP BY day, hour
                """)
            if not query_parts:
                return []
            union_sql = f"SELECT day, hour, SUM(c) as count FROM ({' UNION ALL '.join(query_parts)}) WHERE day BETWEEN DATE(?) AND DATE(?) GROUP BY day, hour ORDER BY day"
            return self._query_db(db, union_sql, (start, end))

        def fetch_imported():
            """Per-day counts of imported evidence, at the time column the
            Imported Evidence lane plots (`_imported_feather_tables`), so Day
            Details lists the marks the day has."""
            counts = {}
            for db_path, table, ts_col, _id in self._imported_feather_tables():
                rel = os.path.relpath(db_path, self.case_dir)
                for r in self._query_db(rel, f"""
                    SELECT DATE("{ts_col}") as day, STRFTIME('%H', "{ts_col}") as hour, COUNT(*) as count
                    FROM "{table}"
                    WHERE datetime("{ts_col}") BETWEEN datetime(?) AND datetime(?)
                    GROUP BY day, hour
                """, (start, end)):
                    key = (r.get("day"), r.get("hour"))
                    if key[0]:
                        counts[key] = counts.get(key, 0) + int(r.get("count") or 0)
            return [{"day": d, "hour": h, "count": n}
                    for (d, h), n in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))]

        with ThreadPoolExecutor(max_workers=12) as executor:
            fut_sys = executor.submit(fetch_system)
            fut_app = executor.submit(fetch_app)
            fut_sec = executor.submit(fetch_sec)
            fut_sap = executor.submit(fetch_srum_app)
            fut_snt = executor.submit(fetch_srum_net)
            fut_mft = executor.submit(fetch_mft)
            fut_pref = executor.submit(fetch_prefetch)
            fut_shim = executor.submit(fetch_shimcache)
            fut_amc = executor.submit(fetch_amcache)
            fut_recy = executor.submit(fetch_recycle)
            fut_lnk = executor.submit(fetch_lnk)
            fut_reg = executor.submit(fetch_artifacts_registry)
            fut_brow = executor.submit(fetch_browser)
            fut_ai = executor.submit(fetch_ai_agents)
            fut_proc = executor.submit(fetch_process_table, "processes")
            fut_conn = executor.submit(fetch_process_table, "process_connections")
            fut_imp = executor.submit(fetch_imported)

            # Consolidate results
            result['SystemLogs'] = fut_sys.result()
            result['ApplicationLogs'] = fut_app.result()
            result['SecurityLogs'] = fut_sec.result()
            result['srum_app'] = fut_sap.result()
            result['srum_net'] = fut_snt.result()
            result['mft_usn'] = fut_mft.result()
            
            # Individual Forensic Keys
            result['prefetch'] = fut_pref.result()
            result['shimcache'] = fut_shim.result()
            result['amcache'] = fut_amc.result()
            result['recyclebin'] = fut_recy.result()
            result['lnk'] = fut_lnk.result()
            result['registry_others'] = fut_reg.result()
            result['browser'] = fut_brow.result()
            result['ai_agents'] = fut_ai.result()
            result['processes'] = fut_proc.result()
            result['process_connections'] = fut_conn.result()
            result['imported'] = fut_imp.result()

        return json.dumps(result)
    
    # ──────────────────────────────────────────────
    # SLOT: Available databases check
    # ──────────────────────────────────────────────
    
    @pyqtSlot(str)
    def openEventDetailDialog(self, event_json: str):
        """Slot to open the native Python QDialog for event details."""
        self.show_event_detail.emit(event_json)

    # ──────────────────────────────────────────────
    # SLOT: what Windows recorded of what an AI agent did
    # ──────────────────────────────────────────────
    @pyqtSlot(str, str, result=str)
    def getAiLinks(self, start: str, end: str) -> str:
        """Each AI step in the window beside the Windows records of the same
        act (data/ai_agent_links: Prefetch, BAM, 4688, SRUM, USN, browser
        history), each link naming its rule. The lane marks a Windows mark
        that has one with the AI badge."""
        try:
            from data.ai_agent_links import AiLinks
            links = AiLinks(self.case_dir)
            lo, hi = self._text_bound(start), self._text_bound(end, upper=True)
            if not lo or not hi:
                return "[]"
            steps = links.steps("ts >= ? AND ts < ?", (lo, hi), limit=20000)
            out = links.links_for(steps)
            text_of = {s["rowid"]: (s.get("command") or s.get("target") or "") for s in steps}
            for l in out:
                l["ai_text"] = self._one_line(text_of.get(l["ai_rowid"], ""), 160)
            return json.dumps(out, default=str)
        except Exception as e:
            logger.error("AI links failed: %s", e)
            return "[]"

    @pyqtSlot(str, str, str)
    def showInTable(self, db_name: str, table: str, row_id: str):
        """Open a row in its main-window tab (the dialog's show_in_table)."""
        self.show_in_table.emit(db_name, table, row_id)

    @pyqtSlot(result=str)
    def getAvailableDatabases(self) -> str:
        """Check which databases exist in the case directory."""
        dbs = [
            'Log_Claw.db', 'srum_data.db', 'mft_usn_correlated_analysis.db',
            'mft_claw_analysis.db', 'prefetch_data.db', 'LnkDB.db',
            'registry_data.db', 'shimcache.db', 'amcache.db',
            'recyclebin_analysis.db', 'USN_journal.db',
            'browser_analysis.db', 'ai_agents.db', 'processes.db'
        ]
        available = {}
        for db in dbs:
            path = self._get_db_path(db)
            available[db] = path is not None
        return json.dumps(available)
