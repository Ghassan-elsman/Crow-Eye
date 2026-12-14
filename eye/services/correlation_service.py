"""
CorrelationService - Read-only access to Crow-eye correlation analysis results.

This service provides access to correlation data from the Crow-eye correlation engine,
enabling EYE to query time-based and identity-based correlations conversationally.

The correlation database is located in the case directory and contains:
- Time-based correlations: Events within temporal proximity
- Identity-based correlations: Events linked by user, process, or file
- Pipeline execution metadata and results

"""

import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


def _listed(conn, alias: str = "") -> str:
    """The Correlation Engine's filter for the results a run lists (no
    SKIPPED Wing row, no SUPERSEDED partial run a Resume ran again):
    " AND <alias.>status NOT IN (...)", or "" for a database without the
    status column."""
    from correlation_engine.engine.database_persistence import not_skipped_sql
    return not_skipped_sql(conn, alias)


def _listed_matches(conn, alias: str = "m") -> str:
    """The same filter for a query of the matches table: the result_ids the
    run does not list, read once and written in (listed_matches_sql) - a
    million matches are not each joined through the rule."""
    from correlation_engine.engine.database_persistence import listed_matches_sql
    return listed_matches_sql(conn, alias)


def _excluded(conn):
    from correlation_engine.engine.database_persistence import excluded_result_ids
    return excluded_result_ids(conn)


class CorrelationService:
    """
    Provides read-only access to correlation analysis results.
    
    This service connects to the correlation database in the case directory
    and provides methods to query time-based and identity-based correlations.
    
    The correlation database is created by Crow-eye's correlation engine and
    contains results from correlation pipeline executions.
    
    Attributes:
        case_directory: Path to the case directory
        correlation_db_path: Path to the correlation_results.db file
        logger: Logger instance for audit trail
    """
    
    def __init__(self, case_directory: Union[str, Path]):
        """
        Initialize the CorrelationService.

        Args:
            case_directory: Path to the case directory containing correlation database
        """
        self.case_directory = Path(case_directory)
        self.correlation_db_path = self._resolve_correlation_db()
        self.logger = logging.getLogger(__name__)

        # Validate correlation database exists
        if not self.correlation_db_path.exists():
            self.logger.warning(
                f"Correlation database does not exist: {self.correlation_db_path}"
            )
        else:
            self.logger.info(f"Correlation database located: {self.correlation_db_path}")

    def _resolve_correlation_db(self) -> Path:
        """Resolve the correlation results DB path across known layouts.

        The Crow-eye Correlation Engine writes results to
        ``<case>/Correlation/output/correlation_results.db`` (the canonical
        location advertised to the model in the case-context prompt). Older
        layouts placed it directly in the case root. We probe, in order:
          1. ``<case>/Correlation/output/correlation_results.db``  (canonical)
          2. ``<case>/correlation_results.db``                      (legacy)
          3. the first ``correlation_results.db`` found anywhere under
             ``<case>/Correlation`` (defensive glob for variant layouts).
        The first existing path wins; if none exist we return the canonical
        path so error messages point at where the engine SHOULD write it.
        """
        canonical = self.case_directory / "Correlation" / "output" / "correlation_results.db"
        legacy = self.case_directory / "correlation_results.db"
        candidates = [canonical, legacy]
        for cand in candidates:
            if cand.exists():
                return cand
        try:
            corr_dir = self.case_directory / "Correlation"
            if corr_dir.exists():
                found = next(corr_dir.rglob("correlation_results.db"), None)
                if found is not None:
                    return found
        except Exception:
            pass
        return canonical
    
    def _get_connection(self) -> Optional[sqlite3.Connection]:
        """
        Get a read-only connection to the correlation database.
        
        Returns:
            Read-only SQLite connection, or None if connection fails
        """
        if not self.correlation_db_path.exists():
            self.logger.error(
                f"Correlation database not found: {self.correlation_db_path}"
            )
            return None
        
        try:

            db_uri = self.correlation_db_path.absolute().as_uri() + "?mode=ro"
            
            # Open in read-only mode using URI
            conn = sqlite3.connect(
                db_uri,
                uri=True,
                timeout=30.0
            )
            # Enable row factory for dict-like access
            conn.row_factory = sqlite3.Row
            return conn
            
        except sqlite3.Error as e:
            self.logger.error(
                f"Failed to connect to correlation database: {e}"
            )
            return None
    
    def query_time_correlations(
        self,
        start_time: str,
        end_time: str,
        time_window_seconds: int = 60
    ) -> Dict[str, Any]:
        """
        Query time-based correlations within a time range.
        
        Returns correlation matches that occurred within temporal proximity,
        where events are grouped based on their timestamps and a time window.
        
        Args:
            start_time: Start timestamp (ISO 8601 format: YYYY-MM-DD HH:MM:SS)
            end_time: End timestamp (ISO 8601 format: YYYY-MM-DD HH:MM:SS)
            time_window_seconds: Maximum time spread for correlations (default 60)
            
        Returns:
            Dictionary containing:
                - success: bool indicating if query succeeded
                - matches: List of correlation matches within the time range
                - match_count: Number of matches found
                - time_range: Dict with start_time and end_time
                - time_window: Time window used for filtering
                - error: Error message if query failed
                
        """
        try:
            conn = self._get_connection()
            if conn is None:
                return {
                    "success": False,
                    "matches": [],
                    "match_count": 0,
                    "time_range": {"start": start_time, "end": end_time},
                    "time_window": time_window_seconds,
                    "error": "Failed to connect to correlation database"
                }
            
            # Query matches within time range and time window
            query = """
                SELECT 
                    m.match_id,
                    m.timestamp,
                    m.match_score,
                    m.confidence_score,
                    m.confidence_category,
                    m.feather_count,
                    m.time_spread_seconds,
                    m.anchor_feather_id,
                    m.anchor_artifact_type,
                    m.matched_application,
                    m.matched_file_path,
                    m.matched_event_id,
                    m.weighted_score_value,
                    m.weighted_score_interpretation,
                    m.feather_records,
                    m.score_breakdown,
                    m.semantic_data,
                    r.wing_id,
                    r.wing_name,
                    e.execution_id,
                    e.pipeline_name,
                    e.execution_time
                FROM matches m
                JOIN results r ON m.result_id = r.result_id
                JOIN executions e ON r.execution_id = e.execution_id
                WHERE m.timestamp BETWEEN ? AND ?
                AND m.time_spread_seconds <= ?""" + _listed_matches(conn, "m") + """
                ORDER BY m.timestamp ASC, m.match_score DESC
                LIMIT ?
            """
            
            cursor = conn.execute(
                query,
                (start_time, end_time, time_window_seconds, 500)
            )
            
            # Convert rows to dictionaries
            matches = []
            for row in cursor.fetchall():
                match_dict = dict(row)
                matches.append(match_dict)
            
            self.logger.info(
                f"Time correlation query: {len(matches)} matches found "
                f"between {start_time} and {end_time} "
                f"(time_window={time_window_seconds}s)"
            )
            
            return {
                "success": True,
                "matches": matches,
                "match_count": len(matches),
                "time_range": {"start": start_time, "end": end_time},
                "time_window": time_window_seconds,
                "error": None
            }
            
        except Exception as e:
            error_msg = f"Time correlation query failed: {str(e)}"
            self.logger.error(error_msg)
            return {
                "success": False,
                "matches": [],
                "match_count": 0,
                "time_range": {"start": start_time, "end": end_time},
                "time_window": time_window_seconds,
                "error": error_msg
            }
        finally:
            if 'conn' in locals() and conn:
                conn.close()
    
    def query_identity_correlations(
        self,
        identity_type: str,
        identity_value: str
    ) -> Dict[str, Any]:
        """
        Query identity-based correlations.
        
        Returns correlation matches linked by specific identities such as
        usernames, process names, file paths, or other identifying attributes.
        
        Args:
            identity_type: Type of identity to search for:
                - 'application': Application/process name
                - 'file': File path
                - 'event': Event ID
                - 'user': Username (from semantic data)
                - 'process': Process name (from semantic data)
            identity_value: Specific identity value to search for
            
        Returns:
            Dictionary containing:
                - success: bool indicating if query succeeded
                - matches: List of correlation matches with the identity
                - match_count: Number of matches found
                - identity: Dict with type and value
                - error: Error message if query failed
                
        """
        try:
            conn = self._get_connection()
            if conn is None:
                return {
                    "success": False,
                    "matches": [],
                    "match_count": 0,
                    "identity": {"type": identity_type, "value": identity_value},
                    "error": "Failed to connect to correlation database"
                }
            
            # Build query based on identity type
            if identity_type == "application":
                where_clause = "m.matched_application = ?"
                query_value = identity_value
            elif identity_type == "file":
                where_clause = "m.matched_file_path = ?"
                query_value = identity_value
            elif identity_type == "event":
                where_clause = "m.matched_event_id = ?"
                query_value = identity_value
            elif identity_type in ("user", "process"):
                # Search in semantic_data JSON field using json_extract for robustness
                where_clause = f"json_extract(m.semantic_data, '$.{identity_type}') = ?"
                query_value = identity_value
            else:
                conn.close()
                return {
                    "success": False,
                    "matches": [],
                    "match_count": 0,
                    "identity": {"type": identity_type, "value": identity_value},
                    "error": f"Unsupported identity type: {identity_type}"
                }
            
            query = f"""
                SELECT 
                    m.match_id,
                    m.timestamp,
                    m.match_score,
                    m.confidence_score,
                    m.confidence_category,
                    m.feather_count,
                    m.time_spread_seconds,
                    m.anchor_feather_id,
                    m.anchor_artifact_type,
                    m.matched_application,
                    m.matched_file_path,
                    m.matched_event_id,
                    m.weighted_score_value,
                    m.weighted_score_interpretation,
                    m.feather_records,
                    m.score_breakdown,
                    m.semantic_data,
                    r.wing_id,
                    r.wing_name,
                    e.execution_id,
                    e.pipeline_name,
                    e.execution_time
                FROM matches m
                JOIN results r ON m.result_id = r.result_id
                JOIN executions e ON r.execution_id = e.execution_id
                WHERE ({where_clause}){_listed_matches(conn, 'm')}
                ORDER BY m.timestamp ASC, m.match_score DESC
                LIMIT ?
            """
            
            cursor = conn.execute(query, (query_value, 500))
            
            # Convert rows to dictionaries
            matches = []
            for row in cursor.fetchall():
                match_dict = dict(row)
                matches.append(match_dict)
            
            self.logger.info(
                f"Identity correlation query: {len(matches)} matches found "
                f"for {identity_type}={identity_value}"
            )
            
            return {
                "success": True,
                "matches": matches,
                "match_count": len(matches),
                "identity": {"type": identity_type, "value": identity_value},
                "error": None
            }
            
        except Exception as e:
            error_msg = f"Identity correlation query failed: {str(e)}"
            self.logger.error(error_msg)
            return {
                "success": False,
                "matches": [],
                "match_count": 0,
                "identity": {"type": identity_type, "value": identity_value},
                "error": error_msg
            }
        finally:
            if 'conn' in locals() and conn:
                conn.close()
    
    def get_recent_executions(
        self,
        limit: int = 10
    ) -> Dict[str, Any]:
        """
        Get recent correlation pipeline executions.
        
        Returns metadata about recent correlation analysis runs, useful for
        understanding what correlation data is available.
        
        Args:
            limit: Maximum number of executions to return (default 10)
            
        Returns:
            Dictionary containing:
                - success: bool indicating if query succeeded
                - executions: List of execution metadata
                - execution_count: Number of executions found
                - error: Error message if query failed
        """
        try:
            conn = self._get_connection()
            if conn is None:
                return {
                    "success": False,
                    "executions": [],
                    "execution_count": 0,
                    "error": "Failed to connect to correlation database"
                }
            
            query = """
                SELECT 
                    execution_id,
                    run_name,
                    pipeline_name,
                    execution_time,
                    execution_duration_seconds,
                    total_wings,
                    total_matches,
                    total_records_scanned,
                    engine_type,
                    time_period_start,
                    time_period_end
                FROM executions
                ORDER BY execution_time DESC
                LIMIT ?
            """
            
            cursor = conn.execute(query, (limit,))
            
            # Convert rows to dictionaries
            executions = []
            for row in cursor.fetchall():
                exec_dict = dict(row)
                executions.append(exec_dict)
            
            self.logger.info(
                f"Retrieved {len(executions)} recent correlation executions"
            )
            
            return {
                "success": True,
                "executions": executions,
                "execution_count": len(executions),
                "error": None
            }
            
        except Exception as e:
            error_msg = f"Failed to retrieve recent executions: {str(e)}"
            self.logger.error(error_msg)
            return {
                "success": False,
                "executions": [],
                "execution_count": 0,
                "error": error_msg
            }
        finally:
            if 'conn' in locals() and conn:
                conn.close()
    
    def get_correlation_statistics(self) -> Dict[str, Any]:
        """
        Get overall statistics about correlation data.
        
        Returns summary statistics about the correlation database, useful for
        providing context to the LLM about available correlation data.
        
        Returns:
            Dictionary containing:
                - success: bool indicating if query succeeded
                - statistics: Dict with various statistics
                - error: Error message if query failed
        """
        try:
            conn = self._get_connection()
            if conn is None:
                return {
                    "success": False,
                    "statistics": {},
                    "error": "Failed to connect to correlation database"
                }
            
            # Get various statistics
            stats = {}
            
            # Total executions
            cursor = conn.execute("SELECT COUNT(*) FROM executions")
            stats["total_executions"] = cursor.fetchone()[0]
            
            # The matches of the results listed: not those of a partial run a
            # Resume ran again (SUPERSEDED), a SKIPPED row or an unfinished run
            # the run does not list. A match with no results row is kept.
            # Every match is counted from the indexes and the excluded rows'
            # matches taken away: joining a million matches through the rule
            # took 10.8 s where the release took 0.67 s (D152-CEBAR3).
            excluded = _excluded(conn)
            marks = ",".join(str(int(i)) for i in excluded)

            # Total matches
            total = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
            if excluded:
                total -= conn.execute(
                    f"SELECT COUNT(*) FROM matches WHERE result_id IN ({marks})").fetchone()[0]
            stats["total_matches"] = total

            # Total results (wings)
            cursor = conn.execute("SELECT COUNT(*) FROM results WHERE 1 = 1" + _listed(conn))
            stats["total_results"] = cursor.fetchone()[0]
            
            # Latest execution
            cursor = conn.execute(
                "SELECT execution_time FROM executions "
                "ORDER BY execution_time DESC LIMIT 1"
            )
            row = cursor.fetchone()
            stats["latest_execution_time"] = row[0] if row else None
            
            # Time range of matches: the first and the last listed match on
            # the timestamp index
            if excluded:
                edge = ("SELECT timestamp FROM matches WHERE timestamp IS NOT NULL "
                        f"AND result_id NOT IN ({marks}) ORDER BY timestamp %s LIMIT 1")
                first = conn.execute(edge % "ASC").fetchone()
                last = conn.execute(edge % "DESC").fetchone()
                row = (first[0] if first else None, last[0] if last else None)
            else:
                row = conn.execute("SELECT MIN(timestamp), MAX(timestamp) FROM matches").fetchone()
            stats["match_time_range"] = {
                "earliest": row[0] if row else None,
                "latest": row[1] if row else None
            }

            # Top applications: every match by application, less the excluded
            # rows' matches
            counts = dict(conn.execute(
                "SELECT matched_application, COUNT(*) FROM matches "
                "WHERE matched_application IS NOT NULL GROUP BY matched_application").fetchall())
            if excluded:
                for app, n in conn.execute(
                        "SELECT matched_application, COUNT(*) FROM matches "
                        f"WHERE result_id IN ({marks}) AND matched_application IS NOT NULL "
                        "GROUP BY matched_application"):
                    counts[app] = counts.get(app, 0) - n
            top = sorted(((n, app) for app, n in counts.items() if n > 0),
                         key=lambda na: (-na[0], str(na[1])))[:5]
            stats["top_applications"] = [
                {"application": app, "count": n}
                for n, app in top
            ]

            self.logger.info("Retrieved correlation statistics")
            
            return {
                "success": True,
                "statistics": stats,
                "error": None
            }
            
        except Exception as e:
            error_msg = f"Failed to retrieve correlation statistics: {str(e)}"
            self.logger.error(error_msg)
            return {
                "success": False,
                "statistics": {},
                "error": error_msg
            }
        finally:
            if 'conn' in locals() and conn:
                conn.close()
    
    def database_exists(self) -> bool:
        """
        Check if the correlation database exists.

        Re-resolves the path if the cached one is absent, so a Correlation Engine
        run that happens AFTER the case was opened in the Eye is still picked up
        without restarting.

        Returns:
            True if correlation database exists, False otherwise
        """
        if self.correlation_db_path.exists():
            return True
        # Cached path gone/empty — re-probe in case the engine wrote results since.
        resolved = self._resolve_correlation_db()
        if resolved.exists():
            self.correlation_db_path = resolved
            return True
        return False
