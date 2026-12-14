import sqlite3
import logging
import os
from typing import Any, Dict, List, Optional, Tuple, Union, Iterator
from pathlib import Path
import json
import re
import functools
from dynamic_mapping.enrichment.enrichment_mixin import EnrichmentMixin


@functools.lru_cache(maxsize=64)
def _compiled(pattern):
    return re.compile(pattern)


def _sqlite_regexp(pattern, value):
    """SQLite's `value REGEXP pattern`, which calls regexp(pattern, value).
    SQLite has no REGEXP of its own: without this function the operator is
    an error, and the search's except turns that into zero hits."""
    if value is None:
        return 0
    try:
        return 1 if _compiled(pattern).search(str(value)) else 0
    except re.error:
        return 0


def regex_pattern(term, case_sensitive, exact_match):
    """The pattern REGEXP and value_matcher run: case folded with (?i)
    unless case-sensitive, and the whole value when Exact Match is on."""
    pattern = r"\A(?:%s)\Z" % term if exact_match else term
    return pattern if case_sensitive else "(?i)" + pattern


def escape_glob(term):
    """A literal term inside GLOB: its own wildcards * ? [ each as a
    one-character class. LIKE's escaping (a backslash before % and _) means
    nothing to GLOB, so a case-sensitive search for a term holding a
    backslash, _, % or [ looked for the backslashes and found nothing."""
    return re.sub(r"[\[*?]", lambda m: "[%s]" % m.group(0), term)


def value_matcher(term, case_sensitive=False, exact_match=False, use_regex=False):
    """fn(value) -> bool, the same test search_table writes in SQL, for a
    caller that has the rows already (the time-filtered search)."""
    if use_regex:
        rx = _compiled(regex_pattern(term, case_sensitive, exact_match))
        return lambda v: v is not None and rx.search(str(v)) is not None
    if exact_match:
        if case_sensitive:
            return lambda v: v is not None and str(v) == term
        low = term.lower()
        return lambda v: v is not None and str(v).lower() == low
    if case_sensitive:
        return lambda v: v is not None and term in str(v)
    low = term.lower()
    return lambda v: v is not None and low in str(v).lower()

class BaseDataLoader(EnrichmentMixin):
    """
    Base class for data loading operations with common database functionality.
    Handles database connections, query execution, and error handling.
    Now with 20% more intelligence thanks to EnrichmentMixin!

    **One loader per thread.** `connect()` stores a `sqlite3.Connection` on the
    instance, and a connection may only be used by the thread that opened it -
    so a loader must be built and connected on the thread that will query it,
    never created on the GUI thread and handed to a worker. Both threaded
    callers already do this: `data/search_engine.py:368` builds a fresh loader
    inside its worker, and `data/unified_search_engine.py` connects and
    disconnects around each search. Sharing one instead raises
    `sqlite3.ProgrammingError: SQLite objects created in a thread can only be
    used in that same thread` - the fault that crashed UBA. Guarded by
    `correlation_engine/tests/test_sqlite_connections_stay_on_their_thread.py`.
    """
    
    def __init__(self, db_path: Optional[Union[str, Path]] = None):
        """
        Initialize the data loader with an optional database path.
        
        Args:
            db_path: Path to the SQLite database file. If None, must be set later.
        """
        EnrichmentMixin.__init__(self)
        self.db_path = Path(db_path) if db_path else None
        self.connection = None
        self.logger = logging.getLogger(__name__)
        
        # Check if we have a brain nearby
        self._detect_intelligence()
        
    def connect(self, db_path: Optional[Union[str, Path]] = None, *, read_only: bool = True, timeout: float = 30.0, pragmas: Optional[Dict[str, Union[str, int]]] = None) -> bool:
        """
        Establish a connection to the database with optional optimizations.

        Args:
            db_path: Optional path to override the instance db_path.
            read_only: Open the database in read-only mode to avoid write locks.
            timeout: Connection timeout in seconds.
            pragmas: Optional PRAGMA settings to apply after connecting.

        Returns:
            bool: True if connection was successful, False otherwise.
        """
        if db_path:
            self.db_path = Path(db_path)

        if not self.db_path or not self.db_path.exists():
            self.logger.error(f"Database file not found: {self.db_path}")
            return False

        try:
            # Use read-only URI to prevent accidental locks when just reading
            if read_only:
                # plain mode=ro: a loader keeps its connection, so it is never
                # immutable (utils/evidence_db, D152-PERF2 N3)
                from utils.evidence_db import uri as _evidence_uri
                uri = _evidence_uri(str(self.db_path))
                self.connection = sqlite3.connect(uri, uri=True, timeout=timeout)
            else:
                self.connection = sqlite3.connect(str(self.db_path), timeout=timeout)

            # Return rows as dictionaries
            self.connection.row_factory = sqlite3.Row

            # If we found a brain, hook it up!
            if self.get_intelligence_db_path():
                cursor = self.connection.cursor()
                self.attach_intelligence_db(cursor)
                self.logger.info("BaseDataLoader: Intelligence attached. We are now self-aware.")

            # Apply PRAGMAs for performance with large datasets
            self.apply_pragmas(pragmas)

            try:
                self.connection.execute("PRAGMA cache_spill=0")
                self.connection.execute("PRAGMA shrink_memory")
            except sqlite3.Error:
                pass

            self.logger.debug(f"Connected to database: {self.db_path} (read_only={read_only})")
            return True
        except sqlite3.Error as e:
            self.logger.error(f"Error connecting to database {self.db_path}: {str(e)}")
            return False
            
    def interrupt(self):
        """Stop whatever this connection is running, from any thread, on
        purpose: Database Search stops a slice of a table once the slices
        before it hold the table's cap (unified_search_engine). Every query
        then fails with "interrupted"; the search path logs that at debug,
        since nothing went wrong (_log_error)."""
        self._interrupted = True
        conn = self.connection
        if conn is not None:
            try:
                conn.interrupt()
            except Exception:
                pass

    def _log_error(self, message):
        """logger.error, or logger.debug once interrupt() stopped this loader."""
        if getattr(self, "_interrupted", False):
            self.logger.debug("(interrupted) %s", message)
        else:
            self.logger.error(message)

    def disconnect(self):
        """Close the database connection if it's open."""
        if self.connection:
            self.connection.close()
            self.connection = None
            self.logger.debug("Database connection closed")
            
    def apply_pragmas(self, pragmas: Optional[Dict[str, Union[str, int]]] = None) -> None:
        """
        Apply PRAGMA settings to optimize SQLite for large read workloads.

        Args:
            pragmas: Optional dictionary of PRAGMA settings to apply.
        """
        if not self.connection:
            return

        # Default PRAGMAs tuned for fast, read-heavy operations
        default_pragmas: Dict[str, Union[str, int]] = {
            # 64 MB page cache (negative values mean KB). It only fills as pages
            # are read; 10 MB was a fraction of one index on an MFT table of
            # 12M rows, so every page walk went back to the file.
            "cache_size": -65536,
            "temp_store": "MEMORY",
            "busy_timeout": 30000,  # milliseconds
        }
        settings = {**default_pragmas, **(pragmas or {})}

        cursor = self.connection.cursor()
        try:
            # Apply each PRAGMA safely
            for key, value in settings.items():
                try:
                    # Use string formatting for all PRAGMAs (parameterized queries don't work with PRAGMA)
                    if isinstance(value, str):
                        cursor.execute(f"PRAGMA {key} = {value}")
                    else:
                        cursor.execute(f"PRAGMA {key} = {int(value)}")
                except sqlite3.Error as e:
                    # Silently skip PRAGMAs that fail (e.g., on read-only databases)
                    self.logger.debug(f"Skipped PRAGMA {key}: {e}")
        except sqlite3.Error as e:
            self.logger.warning(f"Failed to apply PRAGMA settings: {e}")
            
    def get_row_count(self, table_name: str) -> int:
        """Return total row count for a table, or 0 on error."""
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return 0
        try:
            cursor = self.connection.cursor()
            cursor.execute(f"SELECT COUNT(*) FROM {table_name}")
            result = cursor.fetchone()
            return int(result[0]) if result else 0
        except sqlite3.Error as e:
            self.logger.error(f"Error counting rows in table '{table_name}': {e}")
            return 0
            
    def estimate_row_count(self, table_name: str) -> int:
        """Rows by the rowid range: two index seeks, no scan, 0 when empty.

        Exact when the rowids have no gaps - the case for the parsers'
        insert-only tables - and an upper bound otherwise; COUNT(*) is the
        exact answer. (MIN(rowid), MAX(rowid) in ONE query is not a seek: it
        scanned 12M rows, 8 s.)
        """
        if not self.connection:
            return 0
        try:
            lo = self.connection.execute(
                f"SELECT rowid FROM {table_name} ORDER BY rowid ASC LIMIT 1").fetchone()
            if lo is None:
                return 0
            hi = self.connection.execute(
                f"SELECT rowid FROM {table_name} ORDER BY rowid DESC LIMIT 1").fetchone()
            return int(hi[0]) - int(lo[0]) + 1
        except sqlite3.Error as e:
            self.logger.error(f"Error estimating rows in table '{table_name}': {e}")
            return 0

    def execute_query(self, query: str, params: Tuple = (), fetch: bool = True) -> List[Dict[str, Any]]:
        """
        Execute a SQL query and return the results.
        
        Args:
            query: SQL query to execute
            params: Parameters for the query
            fetch: Whether to fetch results (True for SELECT, False for INSERT/UPDATE)
            
        Returns:
            List of dictionaries representing the query results
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return []
            
        try:
            cursor = self.connection.cursor()
            try:
                cursor.execute(query, params)
                if fetch:
                    columns = [column[0] for column in cursor.description] if cursor.description else []
                    return [dict(zip(columns, row)) for row in cursor.fetchall()]
                else:
                    self.connection.commit()
                    return []
            finally:
                try:
                    cursor.close()
                except Exception:
                    pass
        except sqlite3.Error as e:
            self._log_error(f"Error executing query: {str(e)}\nQuery: {query}")
            return []
            
    def get_table_names(self) -> List[str]:
        """Get a list of all tables in the database."""
        if not self.connection:
            return []
            
        try:
            cursor = self.connection.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
            return [row[0] for row in cursor.fetchall()]
        except sqlite3.Error as e:
            self.logger.error(f"Error getting table names: {str(e)}")
            return []
            
    def _rowid_select(self, table_name: str) -> str:
        """`rowid as _rowid_`, or `NULL as _rowid_` for a WITHOUT ROWID table.

        A WITHOUT ROWID table has no rowid to select, and asking for one made
        every read of it an error ("no such column: rowid") that searches
        reported as no matches. Its rows are still read; a row found in one
        is then shown by its values (show_row's QTableWidget path), never by
        a rowid it does not have."""
        cache = self.__dict__.setdefault("_no_rowid", {})
        if table_name not in cache:
            try:
                row = self.connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                    (table_name,)).fetchone()
                cache[table_name] = bool(row and row[0] and re.search(
                    r"\)\s*WITHOUT\s+ROWID\b", row[0], re.IGNORECASE))
            except sqlite3.Error:
                cache[table_name] = False
        return "NULL as _rowid_" if cache[table_name] else "rowid as _rowid_"

    def table_exists(self, table_name: str) -> bool:
        """Check if a table exists in the database."""
        if not self.connection:
            return False
            
        try:
            cursor = self.connection.cursor()
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table_name,)
            )
            return cursor.fetchone() is not None
        except sqlite3.Error as e:
            self._log_error(f"Error checking if table exists: {str(e)}")
            return False

    def iterate_query(self, query: str, params: Tuple = (), page_size: int = 5000) -> Iterator[Dict[str, Any]]:
        """
        Stream results from a SELECT query in pages to minimize memory usage.

        Args:
            query: SQL SELECT query to execute.
            params: Parameters for the query.
            page_size: Number of rows to fetch per page.

        Yields:
            Dict rows representing each record.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return iter(())
        try:
            cursor = self.connection.cursor()
            cursor.execute(query, params)
            columns = [column[0] for column in cursor.description]

            while True:
                rows = cursor.fetchmany(page_size)
                if not rows:
                    break
                for row in rows:
                    yield {col: row[idx] for idx, col in enumerate(columns)}
        except sqlite3.Error as e:
            self.logger.error(f"Error streaming query: {str(e)}\nQuery: {query}")
            return iter(())
            
    def export_query_to_json(self, output_path: Union[str, Path], query: str, params: Tuple = (), page_size: int = 5000) -> bool:
        """
        Export a SELECT query to a JSON file using streaming to avoid high memory usage.

        Args:
            output_path: Destination JSON path.
            query: SQL SELECT query to execute.
            params: Parameters for the query.
            page_size: Number of rows to fetch per page.

        Returns:
            True on success, False otherwise.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return False
        output_path = Path(output_path)
        try:
            cursor = self.connection.cursor()
            cursor.execute(query, params)
            columns = [column[0] for column in cursor.description]

            with output_path.open("w", encoding="utf-8") as f:
                f.write("[")
                first = True
                while True:
                    rows = cursor.fetchmany(page_size)
                    if not rows:
                        break
                    for row in rows:
                        obj = {col: row[idx] for idx, col in enumerate(columns)}
                        if not first:
                            f.write(",")
                        f.write(json.dumps(obj, ensure_ascii=False))
                        first = False
                f.write("]")
            return True
        except sqlite3.Error as e:
            self.logger.error(f"Error exporting query to JSON: {str(e)}\nQuery: {query}")
            return False
        except OSError as e:
            self.logger.error(f"Filesystem error writing JSON: {e}")
            return False
            
    def verify_tables(self, required_tables: List[str]) -> Dict[str, bool]:
        """
        Verify presence of required tables in the database.

        Args:
            required_tables: List of table names to verify.

        Returns:
            Dict mapping table name to existence boolean.
        """
        presence: Dict[str, bool] = {}
        for t in required_tables:
            presence[t] = self.table_exists(t)
            if not presence[t]:
                self.logger.warning(f"Required table missing: {t}")
        return presence

    def __enter__(self):
        """Context manager entry."""
        self.connect()
        return self
        
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - ensure connection is closed."""
        self.disconnect()

    def get_columns(self, table_name: str) -> List[str]:
        """
        Return column names for a given table using PRAGMA table_info.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return []
        try:
            cursor = self.connection.cursor()
            cursor.execute(f"PRAGMA table_info({table_name})")
            return [row[1] for row in cursor.fetchall()]  # name is at index 1
        except sqlite3.Error as e:
            self._log_error(f"Error getting columns for table '{table_name}': {e}")
            return []

    def index_exists(self, index_name: str) -> bool:
        """
        Check if an index exists in the database.
        """
        if not self.connection:
            return False
        try:
            cursor = self.connection.cursor()
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
                (index_name,)
            )
            return cursor.fetchone() is not None
        except sqlite3.Error as e:
            self.logger.error(f"Error checking if index exists: {e}")
            return False

    def create_index_if_missing(self, table_name: str, columns: List[str], index_name: Optional[str] = None, unique: bool = False) -> bool:
        """
        Create an index on table(columns) if it doesn't already exist.

        Args:
            table_name: Name of the table.
            columns: List of column names to include in the index.
            index_name: Optional explicit index name. If None, generate one.
            unique: Whether to create a UNIQUE index.

        Returns:
            True if index exists or was created successfully, False otherwise.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return False
        cols_key = "_".join(columns)
        index_name = index_name or f"idx_{table_name}_{cols_key}"
        try:
            if self.index_exists(index_name):
                return True
            # Never on evidence: only a parse writes a database in
            # Target_Artifacts (round D152-PERF2, review F3). Nothing calls
            # this today.
            from utils.evidence_db import is_evidence
            if self.db_path is not None and is_evidence(str(self.db_path)):
                self.logger.warning("Not indexing %s: it is evidence (Target_Artifacts)",
                                    self.db_path.name)
                return False
            cursor = self.connection.cursor()
            unique_sql = "UNIQUE " if unique else ""
            cursor.execute(f"CREATE {unique_sql}INDEX IF NOT EXISTS {index_name} ON {table_name} ({', '.join(columns)})")
            self.connection.commit()
            self.logger.debug(f"Ensured index {index_name} on {table_name}({cols_key})")
            return True
        except sqlite3.Error as e:
            self.logger.error(f"Error creating index {index_name} on {table_name}: {e}")
            return False

    def ensure_default_indexes(self) -> List[str]:
        """
        Ensure recommended indexes exist for MFT/USN/correlated datasets.
        This does not modify data; it only creates non-unique indexes to speed lookups.

        Returns:
            List of index names that were ensured (exist or created).
        """
        ensured: List[str] = []
        # Recommended indexes based on common query patterns
        index_specs = [
            # MFT databases
            {"table": "mft_records", "columns": ["record_number"], "name": "idx_mft_records_record_number"},
            {"table": "mft_standard_info", "columns": ["record_number"], "name": "idx_mft_si_record_number"},
            {"table": "mft_file_names", "columns": ["record_number"], "name": "idx_mft_fn_record_number"},
            {"table": "mft_file_names", "columns": ["parent_record_number"], "name": "idx_mft_fn_parent_record_number"},
            {"table": "mft_data_attributes", "columns": ["record_number"], "name": "idx_mft_da_record_number"},
            # USN journal
            {"table": "journal_events", "columns": ["usn"], "name": "idx_usn_usn"},
            {"table": "journal_events", "columns": ["frn"], "name": "idx_usn_frn"},
            {"table": "journal_events", "columns": ["parent_frn"], "name": "idx_usn_parent_frn"},
            {"table": "journal_events", "columns": ["timestamp"], "name": "idx_usn_timestamp"},
            # Correlated database
            {"table": "mft_usn_correlated", "columns": ["mft_record_number"], "name": "idx_corr_mft_record_number"},
            {"table": "mft_usn_correlated", "columns": ["usn_event_id"], "name": "idx_corr_usn_event_id"},
            {"table": "mft_usn_correlated", "columns": ["reconstructed_path"], "name": "idx_corr_reconstructed_path"},
        ]
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return ensured
        available_tables = set(self.get_table_names())
        for spec in index_specs:
            table = spec["table"]
            if table in available_tables:
                name = spec["name"]
                cols = spec["columns"]
                if self.create_index_if_missing(table, cols, index_name=name):
                    ensured.append(name)
        return ensured

    def recommend_sizes(self, total_rows: int) -> Tuple[int, int]:
        """
        Recommend (page_size, batch_size) heuristics based on dataset size.
        """
        if total_rows >= 500_000:
            return (10000, 500)
        if total_rows >= 200_000:
            return (5000, 500)
        if total_rows >= 50_000:
            return (3000, 300)
        return (1000, 200)

    def stream_table(self, table_name: str, columns: Optional[List[str]] = None, where: Optional[str] = None, params: Tuple = (), order_by: Optional[str] = None, page_size: int = 5000) -> Iterator[Dict[str, Any]]:
        """
        Stream a table with optional WHERE and ORDER BY clauses.
        """
        select_cols = ", ".join(columns) if columns else "*"
        query = f"SELECT {select_cols} FROM {table_name}"
        if where:
            query += f" WHERE {where}"
        if order_by:
            query += f" ORDER BY {order_by}"
        return self.iterate_query(query, params, page_size=page_size)

    def stream_query_with_progress(self, query: str, params: Tuple = (), total_rows: Optional[int] = None, page_size: int = 5000, progress_callback: Optional[Any] = None, progress_label: str = "") -> Iterator[Dict[str, Any]]:
        """
        Stream a query and periodically invoke a progress callback.

        Args:
            query: SQL SELECT query.
            params: Parameters.
            total_rows: If known, used for percentage calculation.
            page_size: Rows per fetch.
            progress_callback: Callable(text_message) to report progress.
            progress_label: Optional label included in progress messages.
        """
        processed = 0
        for row in self.iterate_query(query, params, page_size):
            processed += 1
            if progress_callback and processed % (page_size) == 0:
                if total_rows:
                    pct = (processed / total_rows) * 100
                    progress_callback(f"{progress_label} {processed:,}/{total_rows:,} ({pct:0.1f}%)")
                else:
                    progress_callback(f"{progress_label} {processed:,} rows processed")
            yield row
        if progress_callback:
            if total_rows:
                progress_callback(f"{progress_label} Completed {processed:,}/{total_rows:,} (100.0%)")
            else:
                progress_callback(f"{progress_label} Completed {processed:,} rows")

    def count_query(self, query: str, params: Tuple = ()) -> int:
        """
        Execute a COUNT(*) style query and return integer count.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return 0
        try:
            cursor = self.connection.cursor()
            cursor.execute(query, params)
            row = cursor.fetchone()
            return int(row[0]) if row and row[0] is not None else 0
        except sqlite3.Error as e:
            self._log_error(f"Error executing count query: {e}\nQuery: {query}")
            return 0

    def attach_database(self, alias: str, db_path: Union[str, Path]) -> bool:
        """
        ATTACH an external database to the current connection with an alias.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return False
        try:
            cursor = self.connection.cursor()
            cursor.execute("ATTACH DATABASE ? AS "+alias, (str(db_path),))
            self.logger.debug(f"Attached database '{db_path}' AS {alias}")
            return True
        except sqlite3.Error as e:
            self.logger.error(f"Error attaching database {db_path} as {alias}: {e}")
            return False

    def detach_database(self, alias: str) -> bool:
        """
        DETACH a previously attached database.
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return False
        try:
            cursor = self.connection.cursor()
            cursor.execute("DETACH DATABASE "+alias)
            self.logger.debug(f"Detached database alias {alias}")
            return True
        except sqlite3.Error as e:
            self.logger.error(f"Error detaching database alias {alias}: {e}")
            return False

    def execute_many_in_batches(self, sql: str, rows: List[Tuple], batch_size: int = 1000) -> int:
        """
        Execute executemany in batches to avoid large transaction overhead.

        Returns:
            Total number of rows inserted/updated (best-effort).
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return 0
        total = 0
        try:
            cursor = self.connection.cursor()
            for i in range(0, len(rows), batch_size):
                chunk = rows[i:i+batch_size]
                cursor.executemany(sql, chunk)
                total += len(chunk)
            self.connection.commit()
            return total
        except sqlite3.Error as e:
            self.logger.error(f"Error executing batched operation: {e}")
            return total

    def fetch_paginated(
        self,
        table_name: str,
        page: int = 1,
        page_size: int = 1000,
        columns: Optional[List[str]] = None,
        where: Optional[str] = None,
        where_params: Tuple = (),
        order_by: Optional[str] = None,
        count_only_past_page: bool = False,
        rowid_range: Optional[Tuple[int, int]] = None,
        exact_total: bool = True
    ) -> Dict[str, Any]:
        """
        Fetch paginated results from a table.

        `rowid_range` (lo, hi): only rows whose rowid is in it, inclusive -
        one slice of a large table, so Database Search reads the slices of
        one table on several threads (unified_search_engine). `exact_total`
        False (with count_only_past_page): when the page overflows, the
        total is reported as page_size + 1, a lower bound, instead of a
        second full scan to count it; a caller that only asks "any match?"
        never reads more than that.

        `count_only_past_page` (a search's first page): skip the separate
        COUNT(*) and read one row more than the page; the total is then
        counted only when that extra row exists. A search WHERE is an OR of
        LIKEs over every column, so the count was a second full scan of the
        table, half of every table's search time.
        
        Args:
            table_name: Name of the table to query
            page: Page number (1-indexed)
            page_size: Number of records per page
            columns: List of column names to select (None for all columns)
            where: Optional WHERE clause (without the WHERE keyword)
            where_params: Parameters for the WHERE clause
            order_by: Optional ORDER BY clause (without ORDER BY keyword)
            
        Returns:
            Dictionary containing:
            - 'data': List of dictionaries representing records
            - 'total_count': Total number of records matching the query
            - 'page': Current page number
            - 'page_size': Records per page
            - 'total_pages': Total number of pages
            - 'has_next': Whether there's a next page
            - 'has_prev': Whether there's a previous page
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return {
                'data': [],
                'total_count': 0,
                'page': page,
                'page_size': page_size,
                'total_pages': 0,
                'has_next': False,
                'has_prev': False
            }
        
        # Validate page number
        if page < 1:
            page = 1
            
        try:
            # Build count query
            range_sql = ""
            if rowid_range is not None and where:
                # The search WHERE is an OR of LIKEs: unbracketed, the slice
                # would bind to its last LIKE alone.
                where = "(%s)" % where
            count_query = f"SELECT COUNT(*) FROM {table_name}"
            if where:
                count_query += f" WHERE {where}"
            if rowid_range is not None:
                range_sql = "BETWEEN %d AND %d" % (int(rowid_range[0]), int(rowid_range[1]))
                count_query += (" AND " if where else " WHERE ") + "rowid " + range_sql
            
            lazy_total = bool(count_only_past_page and page == 1)
            # Get total count (later, and only if needed, when lazy)
            total_count = 0 if lazy_total else self.count_query(count_query, where_params)
            
            # Calculate pagination metadata
            total_pages = (total_count + page_size - 1) // page_size if total_count > 0 else 0
            has_next = page < total_pages
            has_prev = page > 1
            
            # Build data query
            # We use quotes for table names to handle identifiers with spaces
            select_cols = ", ".join(columns) if columns else "*"
            
            # Ensure we have the intelligence DB path detected
            if not self.get_intelligence_db_path():
                self._detect_intelligence()
            
            # --- Enrichment Step: Check for mappings ---
            enrichment_col = self._get_best_enrichment_column(table_name, columns)
            
            if self.get_intelligence_db_path() and enrichment_col:
                # Ensure the database is attached to the current connection
                # (It might have been created after we first connected)
                cursor = self.connection.cursor()
                self.attach_intelligence_db(cursor)
                
                # Use the magic query from EnrichmentMixin
                base_select = f'SELECT {self._rowid_select(table_name)}, {select_cols} FROM "{table_name}"'
                data_query = self.get_enrichment_query(base_select, table_name, enrichment_col)
                
                # Diagnostic: Let the user know we're looking
                # (This will be followed by the verification log if anything is found)
                print(f"[Verification] Data Layer | Table: {table_name} | Checking for intelligence on column: {enrichment_col}")
                
                # Append WHERE and ORDER BY to the enriched query
                # Prefix bare column names with the table alias to avoid
                # ambiguity with Intel.Mapping columns (e.g. 'source').
                import re
                alias = f"{table_name[:3]}_tbl"
                if where:
                    prefixed_where = where
                    search_cols = columns if columns else self.get_columns(table_name)
                    if search_cols:
                        for col in search_cols:
                            # A column may arrive quoted ("exists" is a
                            # keyword) or bare; either way it leaves quoted.
                            prefixed_where = re.sub(
                                rf'"?\b{re.escape(col)}\b"?',
                                f'"{alias}"."{col}"',
                                prefixed_where
                            )
                    data_query += f" WHERE {prefixed_where}"
                if range_sql:
                    # The enriched query joins Intel.Mapping: the slice is
                    # the artifact table's own rowid, named by its alias.
                    data_query += (" AND " if where else " WHERE ") + f'"{alias}".rowid ' + range_sql
                if order_by:
                    prefixed_order = order_by
                    search_cols = columns if columns else self.get_columns(table_name)
                    if search_cols:
                        for col in search_cols:
                            prefixed_order = re.sub(
                                rf'"?\b{re.escape(col)}\b"?',
                                f'"{alias}"."{col}"',
                                prefixed_order
                            )
                    data_query += f" ORDER BY {prefixed_order}"
            else:
                # Default data retrieval query
                data_query = f'SELECT {self._rowid_select(table_name)}, {select_cols} FROM "{table_name}"'
                if where:
                    data_query += f" WHERE {where}"
                if range_sql:
                    data_query += (" AND " if where else " WHERE ") + "rowid " + range_sql
                if order_by:
                    data_query += f" ORDER BY {order_by}"
            
            # Calculate offset
            offset = (page - 1) * page_size
            data_query += f" LIMIT {page_size + 1 if lazy_total else page_size} OFFSET {offset}"
            
            # Execute data query
            data = self.execute_query(data_query, where_params)
            if lazy_total:
                if len(data) > page_size:
                    data = data[:page_size]
                    total_count = (self.count_query(count_query, where_params)
                                   if exact_total else page_size + 1)
                else:
                    total_count = len(data)
                total_pages = (total_count + page_size - 1) // page_size if total_count > 0 else 0
                has_next = page < total_pages
                has_prev = page > 1
            
            # --- Verification Logging: Report exactly what was enriched ---
            if data:
                enriched_count = 0
                for row in data:
                    if row.get('Dynamic_Key'):
                        enriched_count += 1
                
                if enriched_count > 0:
                    print(f"[Verification] Data Layer | Table: {table_name} | Enriched Records: {enriched_count}/{len(data)}")
            
            return {
                'data': data,
                'total_count': total_count,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages,
                'has_next': has_next,
                'has_prev': has_prev
            }
            
        except sqlite3.Error as e:
            self._log_error(f"Error fetching paginated data from '{table_name}': {e}")
            return {
                'data': [],
                'total_count': 0,
                'page': page,
                'page_size': page_size,
                'total_pages': 0,
                'has_next': False,
                'has_prev': False
            }

    def get_table_statistics(self, table_name: str) -> Dict[str, Any]:
        """
        Get statistics and metadata about a table.
        
        Args:
            table_name: Name of the table
            
        Returns:
            Dictionary containing:
            - 'row_count': Total number of rows
            - 'column_count': Number of columns
            - 'columns': List of column names
            - 'indexes': List of index names on this table
            - 'table_exists': Whether the table exists
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return {
                'row_count': 0,
                'column_count': 0,
                'columns': [],
                'indexes': [],
                'table_exists': False
            }
        
        # Check if table exists
        if not self.table_exists(table_name):
            self.logger.warning(f"Table '{table_name}' does not exist")
            return {
                'row_count': 0,
                'column_count': 0,
                'columns': [],
                'indexes': [],
                'table_exists': False
            }
        
        try:
            # Get row count
            row_count = self.get_row_count(table_name)
            
            # Get columns
            columns = self.get_columns(table_name)
            column_count = len(columns)
            
            # Get indexes for this table
            cursor = self.connection.cursor()
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?",
                (table_name,)
            )
            indexes = [row[0] for row in cursor.fetchall()]
            
            return {
                'row_count': row_count,
                'column_count': column_count,
                'columns': columns,
                'indexes': indexes,
                'table_exists': True
            }
            
        except sqlite3.Error as e:
            self.logger.error(f"Error getting statistics for table '{table_name}': {e}")
            return {
                'row_count': 0,
                'column_count': 0,
                'columns': [],
                'indexes': [],
                'table_exists': True
            }

    def _escape_like_pattern(self, pattern: str) -> str:
        """
        Escape special SQL LIKE characters to prevent injection and ensure literal matching.
        
        Args:
            pattern: The search pattern to escape
            
        Returns:
            Escaped pattern safe for use in LIKE queries
        """
        # Escape special LIKE characters: % _ [ ]
        pattern = pattern.replace('\\', '\\\\')  # Escape backslash first
        pattern = pattern.replace('%', '\\%')
        pattern = pattern.replace('_', '\\_')
        pattern = pattern.replace('[', '\\[')
        pattern = pattern.replace(']', '\\]')
        return pattern

    def match_where(self, columns, search_term, case_sensitive=False,
                    exact_match=False, use_regex=False):
        """(where, params): any of `columns` matching the term, the one
        definition both searches use. Columns are quoted here: AmCache alone
        has columns named `exists`, `value`, `class` and `state`, and one
        unquoted keyword made the whole table's search a syntax error -
        silently, zero hits."""
        cols = ['"%s"' % str(c).replace('"', '""') for c in columns]
        if use_regex:
            if self.connection is not None:
                self.connection.create_function("REGEXP", 2, _sqlite_regexp,
                                                deterministic=True)
            pattern = regex_pattern(search_term, case_sensitive, exact_match)
            return (" OR ".join("%s REGEXP ?" % c for c in cols),
                    tuple([pattern] * len(cols)))
        if exact_match:
            # NOCASE folds ASCII exactly as LOWER() does, without a function
            # call on every value of every row.
            how = "COLLATE BINARY" if case_sensitive else "COLLATE NOCASE"
            return (" OR ".join("%s = ? %s" % (c, how) for c in cols),
                    tuple([search_term] * len(cols)))
        if case_sensitive:
            value = "*%s*" % escape_glob(search_term)
            return (" OR ".join("%s GLOB ?" % c for c in cols),
                    tuple([value] * len(cols)))
        # SQLite's LIKE already ignores ASCII case, which is all LOWER()
        # changed: the same rows, without two function calls per value
        # (3.6 s -> 1.5 s over 690,000 USN rows).
        value = "%%%s%%" % self._escape_like_pattern(search_term)
        return (" OR ".join("%s LIKE ? ESCAPE '\\'" % c for c in cols),
                tuple([value] * len(cols)))

    def search_table(
        self,
        table_name: str,
        search_term: str,
        columns: Optional[List[str]] = None,
        case_sensitive: bool = False,
        exact_match: bool = False,
        page: int = 1,
        page_size: int = 1000,
        rowid_range: Optional[Tuple[int, int]] = None,
        exact_total: bool = True,
        use_regex: bool = False
    ) -> Dict[str, Any]:
        """
        Search within a table and return paginated results.

        `rowid_range` and `exact_total` as fetch_paginated takes them: one
        slice of the table, and a total that may be a lower bound once the
        page overflows.
        
        Args:
            table_name: Name of the table to search
            search_term: The term to search for
            columns: List of column names to search in (None for all text columns)
            case_sensitive: Whether to perform case-sensitive search
            exact_match: Whether to match the exact term (no wildcards)
            page: Page number (1-indexed)
            page_size: Number of records per page
            
        Returns:
            Dictionary containing:
            - 'data': List of dictionaries representing matching records
            - 'total_count': Total number of matching records
            - 'page': Current page number
            - 'page_size': Records per page
            - 'total_pages': Total number of pages
            - 'has_next': Whether there's a next page
            - 'has_prev': Whether there's a previous page
            - 'search_term': The search term used
            - 'table_name': The table searched
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return {
                'data': [],
                'total_count': 0,
                'page': page,
                'page_size': page_size,
                'total_pages': 0,
                'has_next': False,
                'has_prev': False,
                'search_term': search_term,
                'table_name': table_name
            }
        
        # Check if table exists
        if not self.table_exists(table_name):
            self._log_error(f"Table '{table_name}' does not exist")
            return {
                'data': [],
                'total_count': 0,
                'page': page,
                'page_size': page_size,
                'total_pages': 0,
                'has_next': False,
                'has_prev': False,
                'search_term': search_term,
                'table_name': table_name
            }
        
        try:
            # Get columns to search if not specified
            if columns is None:
                columns = self.get_columns(table_name)
            
            if not columns:
                self._log_error(f"No columns found for table '{table_name}'")
                return {
                    'data': [],
                    'total_count': 0,
                    'page': page,
                    'page_size': page_size,
                    'total_pages': 0,
                    'has_next': False,
                    'has_prev': False,
                    'search_term': search_term,
                    'table_name': table_name
                }
            
            where_clause, search_params = self.match_where(
                columns, search_term, case_sensitive, exact_match, use_regex)
            
            # Use fetch_paginated with the search WHERE clause
            result = self.fetch_paginated(
                table_name=table_name,
                page=page,
                page_size=page_size,
                where=where_clause,
                where_params=search_params,
                count_only_past_page=True,
                rowid_range=rowid_range,
                exact_total=exact_total
            )
            
            # Add search metadata
            result['search_term'] = search_term
            result['table_name'] = table_name
            
            return result
            
        except sqlite3.Error as e:
            self._log_error(f"Error searching table '{table_name}': {e}")
            return {
                'data': [],
                'total_count': 0,
                'page': page,
                'page_size': page_size,
                'total_pages': 0,
                'has_next': False,
                'has_prev': False,
                'search_term': search_term,
                'table_name': table_name
            }

    def search_multiple_tables(
        self,
        table_names: List[str],
        search_term: str,
        columns_per_table: Optional[Dict[str, List[str]]] = None,
        case_sensitive: bool = False,
        exact_match: bool = False,
        max_results_per_table: int = 100
    ) -> Dict[str, Any]:
        """
        Search across multiple tables in parallel.
        
        Args:
            table_names: List of table names to search
            search_term: The term to search for
            columns_per_table: Optional dict mapping table names to column lists
            case_sensitive: Whether to perform case-sensitive search
            exact_match: Whether to match the exact term (no wildcards)
            max_results_per_table: Maximum results to return per table
            
        Returns:
            Dictionary containing:
            - 'results': Dict mapping table names to their search results
            - 'total_matches': Total number of matches across all tables
            - 'search_term': The search term used
            - 'tables_searched': Number of tables searched
            - 'tables_with_results': Number of tables with matches
        """
        if not self.connection:
            self.logger.error("No database connection. Call connect() first.")
            return {
                'results': {},
                'total_matches': 0,
                'search_term': search_term,
                'tables_searched': 0,
                'tables_with_results': 0
            }
        
        results = {}
        total_matches = 0
        tables_with_results = 0
        
        for table_name in table_names:
            # Skip non-existent tables
            if not self.table_exists(table_name):
                self.logger.warning(f"Skipping non-existent table: {table_name}")
                continue
            
            # Get columns for this table
            columns = None
            if columns_per_table and table_name in columns_per_table:
                columns = columns_per_table[table_name]
            
            # Search the table
            search_result = self.search_table(
                table_name=table_name,
                search_term=search_term,
                columns=columns,
                case_sensitive=case_sensitive,
                exact_match=exact_match,
                page=1,
                page_size=max_results_per_table
            )
            
            # Add table identifier to each result record
            for record in search_result['data']:
                record['_source_table'] = table_name
            
            results[table_name] = {
                'data': search_result['data'],
                'total_count': search_result['total_count'],
                'truncated': search_result['total_count'] > max_results_per_table
            }
            
            total_matches += search_result['total_count']
            if search_result['total_count'] > 0:
                tables_with_results += 1
        
        return {
            'results': results,
            'total_matches': total_matches,
            'search_term': search_term,
            'tables_searched': len(table_names),
            'tables_with_results': tables_with_results
        }

    def _detect_intelligence(self):
        """
        Try to find Crow_Intelligence.db near the artifact database.

        The file structure is:
            <case_root>/
                Crow_Intelligence.db          ← what we need
                Target_Artifacts/
                    registry_data.db          ← self.db_path
                    amcache.db
                    ...

        So we need to search ONE level above the artifact DB's directory
        (i.e., the case root), not in the same folder as the DB.
        """
        try:
            if not self.db_path:
                return

            db_dir = os.path.dirname(str(self.db_path))

            # Check the same directory first (covers edge cases where DBs are at root)
            for candidate_dir in [db_dir, os.path.dirname(db_dir)]:
                intel_path = os.path.join(candidate_dir, "Crow_Intelligence.db")
                if os.path.exists(intel_path):
                    self.set_intelligence_db_path(candidate_dir)
                    self.logger.debug(
                        f"BaseDataLoader: Detected intelligence at {intel_path}"
                    )
                    return
        except Exception:
            pass


    def _get_best_enrichment_column(self, table_name: str, current_columns: Optional[List[str]] = None) -> Optional[str]:
        """
        Select the optimal column for intelligence enrichment based on forensic priority.
        """
        # Get actual columns if not provided
        cols = current_columns if current_columns else self.get_columns(table_name)
        
        # Forensic column candidates ordered by relevance
        target_candidates = [
            'user_sid', 'SID', 'profile_path', 'target_path', 'Local_Path', 
            'mac_address', 'MAC_Address', 'gateway_mac', 'ip_address', 'IP_Address',
            'Source_Name', 'executable_path', 'key_path', 'Value', 'Name', 
            'Filename', 'filename', 'path', 'service_name', 'process_id', 'volume_guid',
            'event_id', 'clsid', 'appid', 'serial_number'
        ]
        
        for candidate in target_candidates:
            if candidate in cols:
                return candidate
                
        # If no candidates, but we have columns, pick the first text one
        if cols:
            return cols[0]
            
        return None
