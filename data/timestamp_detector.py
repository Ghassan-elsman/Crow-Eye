"""
Timestamp detection module for identifying timestamp columns in database tables.

This module provides the TimestampDetector class for automatically detecting
timestamp columns based on column names and data sampling.
"""

import json
import re
import sqlite3
from pathlib import Path
from typing import List, Dict, Any, Optional
from data.timestamp_parser import TimestampParser


class TimestampDetector:
    """
    Detects and identifies timestamp columns in database tables.
    
    Uses a combination of column name pattern matching and data sampling
    to identify columns that contain timestamp information.
    """
    
    # Common timestamp column name patterns (case-insensitive)
    # More specific patterns to avoid false positives
    TIMESTAMP_PATTERNS = [
        r'^.*timestamp.*$',
        r'^.*_time$',
        r'^.*_date$',
        r'^time_.*$',
        r'^date_.*$',
        r'^.*created.*$',
        r'^.*modified.*$',
        r'^.*accessed.*$',
        r'^.*updated.*$',
        r'^last_.*$',
        r'^first_.*$',
        r'^.*_when$',
        r'^when_.*$',
        r'^.*expire.*$',
        r'^.*birth.*$',
        r'^.*_start$',
        r'^start_.*$',
        r'^.*_end$',
        r'^end_.*$',
        r'^.*write_time.*$',
        r'^.*read_time.*$',
        r'^.*change_time.*$',
    ]
    
    # Patterns to exclude (columns that contain time-related words but aren't timestamps)
    EXCLUDE_PATTERNS = [
        r'.*cycle_time.*',  # CPU cycle time (numeric)
        r'.*execution_time.*',  # Execution duration (numeric)
        r'.*duration.*',  # Duration values (numeric)
        r'.*elapsed.*',  # Elapsed time (numeric)
        r'.*timeout.*',  # Timeout values (numeric)
        r'.*lifetime.*',  # Lifetime values (numeric)
        r'.*uptime.*',  # Uptime values (numeric)
        r'.*bytes.*',  # Byte counts
        r'.*num_.*',  # Numeric counters
        # Counters. Bounded on a word edge, because `.*count.*` also matched
        # `account_expires` and `account_created` - real times excluded from
        # every time-filtered search because "account" contains "count".
        r'.*\bcount\b.*',
        r'.*operations.*',  # Operation counts
    ]
    
    def __init__(self):
        """Initialize the timestamp detector with a parser instance."""
        self.parser = TimestampParser()
        self._compiled_patterns = [
            re.compile(pattern, re.IGNORECASE) for pattern in self.TIMESTAMP_PATTERNS
        ]
        self._exclude_patterns = [
            re.compile(pattern, re.IGNORECASE) for pattern in self.EXCLUDE_PATTERNS
        ]
    
    # ------------------------------------------------------------------
    #  What the timestamp map already knows
    # ------------------------------------------------------------------

    _MAP_CACHE = None

    @classmethod
    def _map_columns(cls):
        """`{table: {column: exactness}}` from `timeline/data/artifact_map.py`.

        The map names every time the parsers write, per table, with whether it
        is exact or a key upper bound. It is guarded by `timeline/tests` and is
        already what the timeline and Eye's `query_timeline` read - so a
        seventh hand-maintained list of column names here would only be one
        more thing to drift.

        Returns `{}` if the map cannot be imported, which leaves the pattern
        matching below exactly as it was.
        """
        if cls._MAP_CACHE is None:
            out = {}
            lists = {}
            try:
                import os
                import sys
                root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if root not in sys.path:
                    sys.path.insert(0, root)
                from timeline.data import artifact_map as amap
                for entries in amap.TIMESTAMP_MAPPINGS.values():
                    for entry in entries:
                        out.setdefault(entry[0], {})[entry[1]] = (
                            "key upper bound" if amap.is_key_time(entry)
                            else "exact")
                lists = dict(getattr(amap, "LIST_TIME_COLUMNS", {}) or {})
            except Exception:
                out, lists = {}, {}
            cls._LIST_CACHE = lists
            cls._MAP_CACHE = out
        return cls._MAP_CACHE

    # The format given a column that holds a JSON LIST of times (a .pf's
    # `run_times`, up to eight runs) instead of one time.
    LIST_FORMAT = "json_list"
    _LIST_CACHE = None

    @classmethod
    def list_time_column(cls, table_name: str, column_name: str):
        """(True, the column of the same row whose time the list may repeat,
        or None) for a mapped JSON-list time column (artifact_map
        LIST_TIME_COLUMNS); (False, None) for any other column.

        `datetime()` of the list, or a parse of it as one time, is nothing:
        a reader takes the list apart and compares each entry on its own, as
        the timeline (B17) and Eye's query_timeline do (D152-FIX2 L7)."""
        cls._map_columns()
        key = (table_name, column_name)
        if key in (cls._LIST_CACHE or {}):
            return True, cls._LIST_CACHE[key]
        return False, None

    # Columns whose NAME reads like a time and whose VALUE is not one. The
    # pattern matching accepted every one of these, so a time filter could key
    # on a duration, a label or an hour-of-day and match nothing at all.
    NOT_TIMESTAMPS = frozenset((
        "parsed_at",                 # when the parser ran, not when it happened
        "analyzing_date",            # the same, under an older name
        "time_basis",                # a label: "key upper bound"
        "focus_time",                # a duration, stored as "0.00s"
        "scheduled_install_time",    # Windows Update's policy HOUR, 0-23
        "start_type", "start_type_text",   # a service start mode
        "time_zone_name", "timezone",
        "first_network",             # a flag on a network profile
        "last_result", "last_result_text",  # a task's exit code
        "run_count", "modified_count",
    ))

    def detect_timestamp_columns(
        self,
        table_name: str,
        columns: List[str]
    ) -> List[str]:
        """
        Identify timestamp columns for a table.

        The timestamp map is asked first. It knows this table's real time
        columns, and the pattern matching got nine of them wrong - among them
        `changed_at` (the transaction log's value changes, the one exact
        registry time), `key_last_write` (every MRU table and the carved keys)
        and all five AmCache `_utc` columns, which are the only AmCache dates
        that parse. A missed column means the table is silently dropped from
        every time-filtered search.

        A table the map does not know - every imported-evidence and custom
        database - falls through to the patterns unchanged.

        Args:
            table_name: Name of the database table
            columns: List of column names in the table

        Returns:
            List of column names that likely contain timestamps
        """
        known = self._map_columns().get(table_name, {})

        # Union, not replacement. The map says what the TIMELINE plots, which
        # is not everything a table times: `UserAccounts.account_expires` and
        # `last_incorrect_password` are real times the map has no reason to
        # draw, and search should still filter on them. So the map ADDS what
        # the patterns miss and never takes anything away.
        timestamp_columns = []
        for column in columns:
            if column in known or self._matches_timestamp_pattern(column):
                timestamp_columns.append(column)

        return timestamp_columns

    def exactness(self, table_name: str, column_name: str) -> str:
        """`"exact"`, `"key upper bound"`, or `""` when the map does not say.

        A key write time belongs to every value under that key and dates none
        of them, so a result row carrying one must not be read as a moment.
        """
        return self._map_columns().get(table_name, {}).get(column_name, "")
    
    def _matches_timestamp_pattern(self, column_name: str) -> bool:
        """
        Check if a column name matches any timestamp pattern.
        
        Args:
            column_name: Name of the column
            
        Returns:
            True if the column name matches a timestamp pattern
        """
        # Named non-timestamps first. These read like times and are not, and
        # a time filter keyed on one silently matches nothing.
        if column_name.lower() in self.NOT_TIMESTAMPS:
            return False

        # Then the exclude patterns
        for pattern in self._exclude_patterns:
            if pattern.match(column_name):
                return False
        
        # Then check if it matches a timestamp pattern
        for pattern in self._compiled_patterns:
            if pattern.match(column_name):
                return True
        return False
    
    def analyze_column_data(
        self,
        db_path: str,
        table_name: str,
        column_name: str,
        sample_size: int = 100
    ) -> Dict[str, Any]:
        """
        Analyze sample data to determine timestamp format and validity.
        
        Samples data from the specified column and attempts to parse it
        to determine if it contains valid timestamp data and what format.
        
        Args:
            db_path: Path to the SQLite database file
            table_name: Name of the table
            column_name: Name of the column to analyze
            sample_size: Number of rows to sample (default: 100)
            
        Returns:
            Dictionary containing:
                - 'is_timestamp': bool (True if column contains valid timestamps)
                - 'format': str (detected format: 'iso8601', 'unix', 'filetime', 'datetime', 'mixed', etc.)
                - 'sample_values': List[str] (sample of original values)
                - 'parse_success_rate': float (percentage of successfully parsed values)
                - 'parsed_samples': List[datetime] (successfully parsed datetime objects)
        """
        result = {
            'is_timestamp': False,
            'format': None,
            'sample_values': [],
            'parse_success_rate': 0.0,
            'parsed_samples': []
        }
        
        try:
            # Connect to database and sample data
            from utils.evidence_db import connect as _evidence_connect   # read-only (D152-PERF2)
            conn = _evidence_connect(db_path)
            cursor = conn.cursor()
            
            # Get sample data (skip NULL values)
            query = f"""
                SELECT "{column_name}"
                FROM "{table_name}"
                WHERE "{column_name}" IS NOT NULL
                LIMIT {sample_size}
            """
            
            cursor.execute(query)
            rows = cursor.fetchall()
            conn.close()
            
            if not rows:
                return result
            
            # Extract values.
            #
            # Blank is MISSING, not unparseable, and the two must not be scored
            # together. `registry_value_changes.changed_at` carries an exact
            # time on the 552 values recovered from the transaction log and is
            # empty on the other 491 - a 66% "parse rate" that fell under the
            # 80% bar below, so the whole table was dropped from every
            # time-filtered search. Half a column of real timestamps is a
            # timestamp column with gaps, which is the normal shape of
            # forensic evidence.
            sample_values = [row[0] for row in rows
                             if row[0] is not None and str(row[0]).strip() != ""]
            result['sample_values'] = [str(v)[:100] for v in sample_values[:10]]  # Store first 10 for reference
            result['blank_samples'] = len(rows) - len(sample_values)

            if not sample_values:
                return result
            
            # Try parsing each value
            parsed_count = 0
            parsed_samples = []
            format_counts = {}
            
            # Additional validation: check if values look like reasonable timestamps
            min_reasonable_year = 1990
            max_reasonable_year = 2100
            
            for value in sample_values:
                parsed = self.parser.parse_timestamp(value)
                if parsed:
                    # Validate that the parsed timestamp is reasonable
                    if min_reasonable_year <= parsed.year <= max_reasonable_year:
                        parsed_count += 1
                        parsed_samples.append(parsed)
                        
                        # Track format distribution
                        fmt = self.parser.detect_format(value)
                        if fmt:
                            format_counts[fmt] = format_counts.get(fmt, 0) + 1
            
            # Calculate success rate
            total_samples = len(sample_values)
            success_rate = (parsed_count / total_samples) * 100 if total_samples > 0 else 0.0
            
            result['parse_success_rate'] = success_rate
            result['parsed_samples'] = parsed_samples[:10]  # Store first 10 parsed samples
            
            # Determine if this is a timestamp column (>= 80% success rate)
            if success_rate >= 80.0:
                result['is_timestamp'] = True
                
                # Determine primary format
                if format_counts:
                    primary_format = max(format_counts, key=format_counts.get)
                    
                    # Check if mixed formats
                    if len(format_counts) > 1:
                        # If multiple formats but one is dominant (>80%), use that
                        dominant_count = format_counts[primary_format]
                        if (dominant_count / parsed_count) >= 0.8:
                            result['format'] = primary_format
                        else:
                            result['format'] = 'mixed'
                    else:
                        result['format'] = primary_format
        
        except sqlite3.Error as e:
            # Database error - log but don't fail
            result['error'] = str(e)
        except Exception as e:
            # Other errors
            result['error'] = str(e)
        
        return result
    
    @staticmethod
    def list_entries(value) -> List[Any]:
        """The entries of a JSON-list time value, or [] when it is not a
        list (blank, malformed, a single value): a bad list breaks nothing."""
        if isinstance(value, (bytes, bytearray)):
            try:
                value = value.decode("utf-8")
            except UnicodeDecodeError:
                return []
        if not isinstance(value, str) or not value.strip().startswith("["):
            return []
        try:
            entries = json.loads(value)
        except ValueError:
            return []
        return [e for e in entries if e not in (None, "")] \
            if isinstance(entries, list) else []

    def analyze_list_column_data(
        self,
        db_path: str,
        table_name: str,
        column_name: str,
        sample_size: int = 100
    ) -> Dict[str, Any]:
        """analyze_column_data for a mapped JSON-list time column: a sampled
        value is a list, each entry parsed on its own. A value that is not a
        list is skipped like a blank one - one malformed row must not drop
        the column (and every run it holds) from the time filter. The column
        is a time column when 80% of the lists sampled hold an entry that
        parses as a reasonable time; its format is LIST_FORMAT."""
        result = {
            'is_timestamp': False,
            'format': None,
            'sample_values': [],
            'parse_success_rate': 0.0,
            'parsed_samples': []
        }
        try:
            from utils.evidence_db import connect as _evidence_connect   # read-only (D152-PERF2)
            conn = _evidence_connect(db_path)
            try:
                rows = conn.execute(
                    f'SELECT "{column_name}" FROM "{table_name}" '
                    f'WHERE "{column_name}" IS NOT NULL LIMIT {int(sample_size)}'
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error as e:
            result['error'] = str(e)
            return result
        lists = [self.list_entries(r[0]) for r in rows]
        lists = [entries for entries in lists if entries]
        result['sample_values'] = [json.dumps(e)[:100] for e in lists[:10]]
        if not lists:
            return result
        good = 0
        for entries in lists:
            parsed = [self.parser.parse_timestamp(e) for e in entries]
            parsed = [p for p in parsed if p and 1990 <= p.year <= 2100]
            if parsed:
                good += 1
                result['parsed_samples'].extend(parsed[:2])
        result['parsed_samples'] = result['parsed_samples'][:10]
        result['parse_success_rate'] = good * 100.0 / len(lists)
        if result['parse_success_rate'] >= 80.0:
            result['is_timestamp'] = True
            result['format'] = self.LIST_FORMAT
        return result

    def detect_all_timestamp_columns(
        self,
        db_path: str,
        table_name: str,
        verify_data: bool = True,
        sample_size: int = 100
    ) -> List[Dict[str, Any]]:
        """
        Detect all timestamp columns in a table with optional data verification.
        
        Args:
            db_path: Path to the SQLite database file
            table_name: Name of the table
            verify_data: Whether to verify by sampling data (default: True)
            sample_size: Number of rows to sample for verification
            
        Returns:
            List of dictionaries containing timestamp column information:
                - 'column_name': str
                - 'is_timestamp': bool
                - 'format': str
                - 'parse_success_rate': float
                - 'sample_values': List[str]
        """
        timestamp_columns = []
        
        try:
            # Connect to database and get column names
            from utils.evidence_db import connect as _evidence_connect   # read-only (D152-PERF2)
            conn = _evidence_connect(db_path)
            cursor = conn.cursor()
            
            # Get table schema
            cursor.execute(f'PRAGMA table_info("{table_name}")')
            columns_info = cursor.fetchall()
            conn.close()
            
            if not columns_info:
                return timestamp_columns
            
            # Extract column names
            column_names = [col[1] for col in columns_info]
            
            # Detect timestamp columns by name
            candidate_columns = self.detect_timestamp_columns(table_name, column_names)
            
            # Verify with data sampling if requested
            if verify_data and candidate_columns:
                for column_name in candidate_columns:
                    if self.list_time_column(table_name, column_name)[0]:
                        # A JSON list of times does not parse as one time,
                        # so the check below dropped it - and with it every
                        # run but the last (D152-FIX2 L7).
                        analysis = self.analyze_list_column_data(
                            db_path, table_name, column_name, sample_size)
                    else:
                        analysis = self.analyze_column_data(
                            db_path,
                            table_name,
                            column_name,
                            sample_size
                        )
                    
                    if analysis['is_timestamp']:
                        timestamp_columns.append({
                            'column_name': column_name,
                            'is_timestamp': True,
                            'format': analysis['format'],
                            'parse_success_rate': analysis['parse_success_rate'],
                            'sample_values': analysis['sample_values']
                        })
            else:
                # Just return candidates without verification
                for column_name in candidate_columns:
                    is_list = self.list_time_column(table_name, column_name)[0]
                    timestamp_columns.append({
                        'column_name': column_name,
                        'is_timestamp': True,  # Assumed based on name
                        'format': self.LIST_FORMAT if is_list else 'unknown',
                        'parse_success_rate': None,
                        'sample_values': []
                    })
        
        except sqlite3.Error as e:
            # Database error - return empty list
            pass
        except Exception as e:
            # Other errors - return empty list
            pass
        
        return timestamp_columns
    
    def get_table_columns(self, db_path: str, table_name: str) -> List[str]:
        """
        Get all column names for a table.
        
        Args:
            db_path: Path to the SQLite database file
            table_name: Name of the table
            
        Returns:
            List of column names
        """
        try:
            from utils.evidence_db import connect as _evidence_connect   # read-only (D152-PERF2)
            conn = _evidence_connect(db_path)
            cursor = conn.cursor()
            cursor.execute(f'PRAGMA table_info("{table_name}")')
            columns_info = cursor.fetchall()
            conn.close()
            
            return [col[1] for col in columns_info]
        except Exception:
            return []
    
    def get_all_tables(self, db_path: str) -> List[str]:
        """
        Get all table names in a database.
        
        Args:
            db_path: Path to the SQLite database file
            
        Returns:
            List of table names
        """
        try:
            from utils.evidence_db import connect as _evidence_connect   # read-only (D152-PERF2)
            conn = _evidence_connect(db_path)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
            tables = [row[0] for row in cursor.fetchall()]
            conn.close()
            
            return tables
        except Exception:
            return []
    
    def analyze_database(
        self,
        db_path: str,
        verify_data: bool = True,
        sample_size: int = 100
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Analyze all tables in a database for timestamp columns.
        
        Args:
            db_path: Path to the SQLite database file
            verify_data: Whether to verify by sampling data
            sample_size: Number of rows to sample for verification
            
        Returns:
            Dictionary mapping table names to lists of timestamp column info
        """
        result = {}
        
        tables = self.get_all_tables(db_path)
        
        for table_name in tables:
            timestamp_columns = self.detect_all_timestamp_columns(
                db_path,
                table_name,
                verify_data,
                sample_size
            )
            
            if timestamp_columns:
                result[table_name] = timestamp_columns
        
        return result


# Example usage
if __name__ == "__main__":
    import sys
    
    if len(sys.argv) < 2:
        print("Usage: python timestamp_detector.py <database_path>")
        sys.exit(1)
    
    db_path = sys.argv[1]
    
    detector = TimestampDetector()
    
    print(f"Analyzing database: {db_path}\n")
    
    results = detector.analyze_database(db_path, verify_data=True, sample_size=50)
    
    if not results:
        print("No timestamp columns detected.")
    else:
        for table_name, columns in results.items():
            print(f"\nTable: {table_name}")
            print("-" * 60)
            
            for col_info in columns:
                print(f"  Column: {col_info['column_name']}")
                print(f"    Format: {col_info['format']}")
                print(f"    Success Rate: {col_info['parse_success_rate']:.1f}%")
                
                if col_info['sample_values']:
                    print(f"    Sample: {col_info['sample_values'][0]}")
                print()
