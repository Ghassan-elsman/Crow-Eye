"""
Forensic Tool Handlers for EYE AI Assistant.

This module contains the implementation of core forensic tools:
- Database querying (with TOON compression)
- Schema discovery
- Artifact searching
- Correlation analysis
- Case file navigation
- Internet forensic research
- Live Forensic Intelligence (LOLBAS, LOLDrivers, etc.)
"""

import json
import logging
from pathlib import Path
from datetime import datetime


def _utc_now_text():
    try:
        from utils.time_utils import get_current_forensic_timestamp
        return get_current_forensic_timestamp()
    except Exception:                                   # pragma: no cover
        return None
from typing import Dict, Any, List, Optional
import urllib.request
import urllib.parse
import requests

class ForensicHandlers:
    """
    Implementation of forensic investigative tools.
    """
    
    def __init__(self, context_manager):
        self.cm = context_manager
        self.logger = logging.getLogger(__name__)
        # Session-level intelligence cache to avoid repeated downloads
        self._intel_cache: Dict[str, List[Dict]] = {}
        self._intel_cache_time: Dict[str, float] = {}
        self._intel_urls = {
            "loldrivers": "https://www.loldrivers.io/api/drivers.json",
            "bootloaders": "https://www.bootloaders.io/api/bootloaders.json",
            "lolbas": "https://lolbas-project.github.io/api/lolbas.json",
            "lofl": "https://lofl-project.github.io/api/loflcab.json"
        }
        self._fetching_thread = None

    def handle_query_database(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Execute SQL SELECT query against forensic database."""
        db = params.get("database_name")
        sql = params.get("sql_query")

        if not db or not sql:
            return {"success": False, "error": "Missing database_name or sql_query"}

        # Reuse a prior identical result when available (case DBs are read-only
        # and static, so the result is guaranteed identical). Only fully-captured
        # results are served from cache; large results fall through to a fresh run
        # so the TOON/map-reduce paths still govern big data.
        cache = getattr(self.cm, "result_cache", None)
        if cache is not None:
            hit = cache.get(db, sql)
            if isinstance(hit, dict) and hit.get("full"):
                res = {
                    "success": True,
                    "columns": hit.get("columns", []),
                    "data": hit.get("data", []),
                    "row_count": hit.get("row_count", len(hit.get("data", []))),
                    "cached": True,
                }
                if res["row_count"] > 200:
                    out = self._apply_toon_compression(res)
                    out["cached"] = True
                    return out
                return res

        res = self.cm.database_service.execute_query(db, sql)

        # Persist successful results for reuse within the case.
        if cache is not None and res.get("success"):
            cache.put(db, sql, res)

        # Compress only when the result is large enough to threaten the context
        # window. Below this, the model sees EVERY row so its chat answer is
        # complete (the system-prompt TOON docs document this same threshold).
        if res.get("row_count", 0) > 200:
            return self._apply_toon_compression(res)
        return res

    def _apply_toon_compression(self, results: Dict[str, Any]) -> Dict[str, Any]:
        """Compress large results for LLM consumption while keeping full data for UI."""
        full_rows = results.get("data", []) or results.get("rows", [])
        

        # AI sees first 10 and last 10
        sample_rows = full_rows[:10] + full_rows[-10:] if len(full_rows) > 20 else full_rows
        

        # but apply a safe hard limit for the AI's "back-of-napkin" memory if needed
        return {
            # Preserve success so the pipeline's status step (result.get("success"))
            # does not mislabel a successful large query as an "error".
            "success": results.get("success", True),
            "columns": results.get("columns", []),
            "rows": sample_rows,             # The AI sees this in context
            "full_rows": full_rows,          # The UI Data Viewer (bridge) sees this
            "row_count": results.get("row_count"),
            "compressed": True,
            "toon_summary": (
                f"COMPRESSED RESULT — this is a SAMPLE, not the full data. "
                f"Total rows: {results.get('row_count')}; only the first 10 and last 10 are shown here. "
                f"Do NOT present this sample as the complete result. For any answer that needs ALL rows "
                f"(enumeration, per-category counts, a full timeline), call analyze_large_dataset (map-reduce "
                f"over the whole result), or report_add_data_table (persists the FULL result to the report), "
                f"or re-query with a tighter WHERE/LIMIT. Always state the true total row count."
            )
        }

    def handle_analyze_large_dataset(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Map-Reduce analysis over a WHOLE large artifact (no silent truncation)."""
        db = params.get("database_name")
        sql = params.get("sql_query")
        instruction = params.get("instruction")
        if not db or not sql or not instruction:
            return {"success": False, "error": "Missing database_name, sql_query, or instruction."}
        from eye.services.map_reduce_service import MapReduceService
        try:
            budget = int(params.get("chunk_token_budget", 3000) or 3000)
        except (TypeError, ValueError):
            budget = 3000
        return MapReduceService(self.cm).analyze(db, sql, instruction, chunk_token_budget=budget)

    def handle_get_schema(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get table schema information for database discovery."""
        db = params.get("database_name")
        table = params.get("table_name")
        return self.cm.database_service.get_schema(db, table)

    def handle_search_artifacts(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Search across all forensic databases using text or regex.

        ``SearchResults.results`` is ``Dict[str, List[SearchResult]]`` where
        ``SearchResult`` is a dataclass (NOT JSON-serializable). We flatten it
        into plain dicts using the real field names and cap by total match ROWS
        (not by table count) so a successful search can never crash the turn or
        blow the context window.
        """
        term = params.get("search_term")
        use_regex = params.get("use_regex", False)

        if not term:
            return {"success": False, "error": "Missing search_term parameter."}

        # Through the case's data source (case_data_source.CaseDataSource).
        found = self.cm.database_service.text_search(term, use_regex=use_regex, max_results=50)
        flattened: List[Dict[str, Any]] = list(found.get("results") or [])
        total = found.get("total_matches", len(flattened))
        return {
            "success": True,
            "results": flattened,
            "total_matches": total,
            "note": (f"Showing {len(flattened)} of {total} matches (capped for context efficiency)."
                     if total > len(flattened) else ""),
        }

    def handle_query_correlation_results(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Query the Crow-eye Correlation Engine output."""
        ds = self.cm.database_service
        if not ds.correlation("exists").get("exists"):
            return {
                "success": False,
                "error": "Correlation database not found. Run the Correlation Engine in Crow-eye first."
            }
        qtype = params.get("query_type")
        if qtype in ("statistics", "time", "identity"):
            return ds.correlation(qtype, start_time=params.get("start_time"),
                                  end_time=params.get("end_time"),
                                  identity_type=params.get("identity_type"),
                                  identity_value=params.get("identity_value"))
        return {"success": False, "error": f"Unsupported correlation query type: {qtype}"}

    def handle_correlate_imported_evidence(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Tool entry: check whether imported external evidence correlates with native artifacts."""
        try:
            max_values = int(params.get("max_values", 25) or 25)
        except (TypeError, ValueError):
            max_values = 25
        try:
            window = int(params.get("time_window_minutes", 60) or 60)
        except (TypeError, ValueError):
            window = 60
        return self.correlate_imported_evidence_core(
            database=params.get("database"),
            max_values=max(1, min(max_values, 200)),
            time_window_minutes=max(1, window),
        )

    # Timestamp-ish column names looked at when extracting a time from a native hit.
    _NATIVE_TS_FIELDS = (
        "timestamp", "last_executed", "last_execution", "created_on", "modified_on",
        "accessed_on", "Time_Creation", "Time_Modification", "Time_Access",
        "deletion_time", "last_modified", "install_date", "event_time",
        "EventTimestampUTC", "created_time", "modified_time", "usn_timestamp",
    )

    def correlate_imported_evidence_core(self, database: Optional[str] = None,
                                         max_values: int = 25,
                                         time_window_minutes: int = 60,
                                         max_matches: int = 40) -> Dict[str, Any]:
        """Cross-reference imported evidence against native artifacts.

        Extracts identity values (filenames/users/IPs/hashes) from imported-evidence
        databases and searches native artifact tables (their identity-ish columns) for
        the same values via read-only SQL, returning whether correlations exist plus
        concrete native matches (database:table:rowid). Self-contained (uses
        database_service.execute_query only). Reused by the tool AND case-open triage.
        """
        ds = getattr(self.cm, "database_service", None)
        if ds is None:
            return {"success": False, "error": "Database service unavailable."}

        try:
            dbs = ds.discover_databases()
        except Exception as e:
            return {"success": False, "error": f"Database discovery failed: {e}"}

        imported = [d for d in dbs if d.get("category") == "Imported Evidence" and d.get("accessible")]
        if database:
            want = database.lower()
            imported = [d for d in imported
                        if (d.get("name") or "").lower() == want
                        or Path(d.get("path") or "").name.lower() == want]
        if not imported:
            return {
                "success": True, "correlation_found": False, "imported_databases": [],
                "identity_matches": [], "time_overlap": None,
                "summary": ("No imported-evidence databases found in this case."
                            if not database else f"No imported database named '{database}'."),
            }

        imported_tables = {t for d in imported for t in (d.get("tables") or [])}

        # 1) Collect distinct identity values (+ their imported timestamp/source) to test.
        #    Search terms are capped to keep the cross-DB scan bounded.
        value_ts: Dict[str, Optional[str]] = {}
        value_source: Dict[str, str] = {}
        tables_meta: List[Dict[str, Any]] = []
        for d in imported:
            dbname = d.get("name")
            for table in (d.get("tables") or []):
                id_cols, ts_col = self._imported_table_columns(dbname, table)
                tables_meta.append({"database": dbname, "table": table,
                                    "identity_columns": id_cols, "timestamp_column": ts_col})
                if not id_cols:
                    continue
                for val, vts in self._sample_identity_values(dbname, table, id_cols, ts_col, max_values):
                    if val not in value_ts:
                        value_ts[val] = vts
                        value_source[val] = f"{dbname}:{table}"

        # Cap the number of search terms actually run against native tables (perf guard).
        search_values = list(value_ts.items())[: min(max_matches, 20)]

        # 2) Build native search targets (identity-ish columns of non-imported tables).
        targets = self._native_targets(dbs, imported_tables)

        # 3) One bounded OR-LIKE scan per native table for the whole batch of values.
        matches_by_value = self._find_native_matches(targets, search_values, time_window_minutes)

        identity_matches: List[Dict[str, Any]] = []
        for val, _vts in search_values:
            hits = matches_by_value.get(val)
            if hits:
                identity_matches.append({
                    "value": val,
                    "imported_source": value_source.get(val),
                    "imported_timestamp": value_ts.get(val),
                    "native_hits": hits[:8],
                })

        correlation_found = bool(identity_matches)
        temporal_hits = sum(1 for m in identity_matches for h in m["native_hits"] if h.get("temporal_match"))

        # Consult the Correlation Engine's own output if it exists (separate subsystem).
        note = None
        try:
            ds = getattr(self.cm, "database_service", None)
            if ds is not None and ds.correlation("exists").get("exists"):
                note = ("The Crow-Eye Correlation Engine output is also available — use "
                        "`query_correlation_results` for its precomputed native-artifact correlations.")
        except Exception:
            pass

        if correlation_found:
            summary = (f"Imported evidence CORRELATES with native artifacts: "
                       f"{len(identity_matches)} shared identity value(s) found across "
                       f"{len({d.get('name') for d in imported})} imported database(s)"
                       + (f", {temporal_hits} within {time_window_minutes} min of a native event." if temporal_hits
                          else "."))
        else:
            summary = ("No shared identities found between the imported evidence and native "
                       "artifacts (checked filenames/users/IPs/hashes). The imported data may be "
                       "independent, or use identifiers not present in native artifacts.")

        return {
            "success": True,
            "correlation_found": correlation_found,
            "imported_databases": sorted({d.get("name") for d in imported}),
            "imported_tables": tables_meta,
            "identity_matches": identity_matches,
            "temporal_matches": temporal_hits,
            "time_window_minutes": time_window_minutes,
            "summary": summary,
            "note": note,
        }

    def _imported_table_columns(self, dbname: str, table: str):
        """Return (identity_columns, primary_timestamp_column) for an imported table.

        Prefers the feather_metadata stamped by FeatherImporter/FeatherWriter; falls back
        to column-name heuristics for directly-imported (metadata-less) SQLite files."""
        import re as _re
        ds = self.cm.database_service
        id_cols: List[str] = []
        ts_col = None
        # 1. feather_metadata (converted CSV/JSON imports declare these explicitly)
        try:
            res = ds.execute_query(dbname, f"SELECT value FROM feather_metadata WHERE key = 'table:{table}'")
            if res.get("success") and res.get("data"):
                blob = json.loads(res["data"][0].get("value") or "{}")
                id_cols = list(blob.get("identity_columns") or [])
                ts_col = blob.get("primary_timestamp_column")
        except Exception:
            pass
        # 2. Fall back to name heuristics over the real columns
        try:
            cols = list(ds.table_columns(dbname, table))
        except Exception:
            cols = []
        id_cols = [c for c in id_cols if c in cols]  # keep only real columns
        if not id_cols and cols:
            id_re = _re.compile(r"(name|path|file|host|user|sid|hash|process|image|url|ip|account|email|domain)", _re.I)
            id_cols = [c for c in cols if id_re.search(c)]
        if not ts_col and cols:
            ts_re = _re.compile(r"(time|date|timestamp|created|modified|accessed|executed)", _re.I)
            ts_col = next((c for c in cols if ts_re.search(c)), None)
        return id_cols, ts_col

    def _sample_identity_values(self, dbname: str, table: str, id_cols: List[str],
                                ts_col: Optional[str], max_values: int):
        """Yield up to max_values distinct (value, timestamp) pairs from the imported table."""
        out = []
        seen = set()
        for id_col in id_cols[:3]:  # a couple of identity columns is plenty
            if len(out) >= max_values:
                break
            select_ts = f', "{ts_col}" AS ts' if ts_col else ""
            sql = (f'SELECT DISTINCT "{id_col}" AS v{select_ts} FROM "{table}" '
                   f'WHERE "{id_col}" IS NOT NULL LIMIT {max_values * 2}')
            try:
                res = self.cm.database_service.execute_query(dbname, sql)
            except Exception:
                continue
            if not res.get("success"):
                continue
            for row in (res.get("data") or []):
                v = row.get("v")
                if v is None:
                    continue
                sval = str(v).strip()
                # Skip empty / very short / purely-numeric-tiny / generic values to avoid noise.
                if len(sval) < 3 or sval.lower() in seen:
                    continue
                seen.add(sval.lower())
                out.append((sval, row.get("ts") if ts_col else None))
                if len(out) >= max_values:
                    break
        return out

    # Column-name hint for identity-bearing columns (native + imported).
    import re as _re_mod
    _IDENTITY_RE = _re_mod.compile(
        r"(name|path|file|host|user|sid|hash|process|image|url|ip|account|email|domain|exe|command)",
        _re_mod.I,
    )

    def _native_targets(self, dbs, imported_tables, max_tables: int = 40, max_cols: int = 6):
        """Build (dbname, table, [identity-ish columns]) for non-imported tables.

        Restricting to identity-ish columns keeps the OR-LIKE scan cheap and semantically
        aligned with 'shared identity' correlation. Falls back to a few text columns."""
        targets = []
        for d in dbs:
            if d.get("category") == "Imported Evidence" or not d.get("accessible"):
                continue
            dbname = d.get("name")
            for table in (d.get("tables") or []):
                if table in imported_tables:
                    continue
                cols = self._table_columns(dbname, table)
                if not cols:
                    continue
                id_cols = [c for c in cols if self._IDENTITY_RE.search(c)]
                use = (id_cols or cols)[:max_cols]
                targets.append((dbname, table, use))
                if len(targets) >= max_tables:
                    return targets
        return targets

    def _table_columns(self, dbname: str, table: str) -> List[str]:
        try:
            return list(self.cm.database_service.table_columns(dbname, table))
        except Exception:
            return []

    def _find_native_matches(self, targets, search_values, window_minutes):
        """One bounded OR-LIKE query per native target; return {value: [hit, ...]}."""
        from collections import defaultdict
        out = defaultdict(list)
        if not search_values:
            return out
        vals = [v for v, _ in search_values]
        ts_map = {v: t for v, t in search_values}
        for dbname, table, cols in targets:
            terms, params = [], []
            for c in cols:
                for v in vals:
                    terms.append(f'"{c}" LIKE ?')
                    params.append(f"%{v}%")
            if not terms:
                continue
            sql = (f'SELECT rowid AS __rid, * FROM "{table}" '
                   f'WHERE {" OR ".join(terms)} LIMIT 100')
            try:
                res = self.cm.database_service.execute_query(dbname, sql, params)
            except TypeError:
                # execute_query without param support — inline is unsafe, so skip.
                continue
            except Exception:
                continue
            if not res.get("success"):
                continue
            for row in (res.get("data") or []):
                rid = row.get("__rid")
                native_ts = self._extract_native_ts(row)
                # Determine which value(s) this row actually matched.
                lowered = {k: str(v).lower() for k, v in row.items() if v is not None}
                for v in vals:
                    vl = v.lower()
                    mcols = [c for c in cols if c in lowered and vl in lowered[c]]
                    if mcols:
                        out[v].append({
                            "database": dbname, "table": table, "row_id": rid,
                            "matched_columns": mcols, "timestamp": native_ts,
                            "temporal_match": self._within_window(ts_map.get(v), native_ts, window_minutes),
                        })
        return out

    def _extract_native_ts(self, record: Dict[str, Any]) -> Optional[str]:
        for f in self._NATIVE_TS_FIELDS:
            v = record.get(f)
            if v:
                return str(v)
        return None

    @staticmethod
    def _parse_dt(value):
        if value in (None, ""):
            return None
        s = str(value).strip().replace("Z", "").replace("z", "")
        if " " in s and "T" not in s:
            s = s.replace(" ", "T", 1)
        try:
            return datetime.fromisoformat(s)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d",
                        "%m/%d/%Y %H:%M:%S", "%m/%d/%Y"):
                try:
                    return datetime.strptime(str(value).strip(), fmt)
                except ValueError:
                    continue
        return None

    def _within_window(self, ts1, ts2, minutes) -> bool:
        d1, d2 = self._parse_dt(ts1), self._parse_dt(ts2)
        if not d1 or not d2:
            return False
        return abs((d1 - d2).total_seconds()) <= minutes * 60

    # ------------------------------------------------------------------
    #  query_timeline - "what happened at 14:30?"
    # ------------------------------------------------------------------

    # Which column names a row, in the order a person would read them. Same
    # idea as the timeline's own name resolution: the first one the table
    # actually has wins, and a row that has none is still returned with its
    # table and rowid so it can be looked up.
    _NAME_COLUMNS = (
        "fn_filename", "filename", "file_name", "original_filename",
        "executable_name", "program_name", "program_path", "app_name",
        "name", "task_path", "rule_name", "friendly_name", "driver_name",
        "profile_name", "value_name", "search_term", "command", "setting",
        "extension", "document", "key_name", "secret_name", "group_name",
        "entry_name", "channel", "scope", "program", "dll_path", "value",
        "path", "full_path", "reconstructed_path", "key_path",
    )
    # Columns that say what KIND of thing the row is, beyond its name.
    _DETAIL_COLUMNS = (
        "EventID", "EventDescription", "Source", "User", "usn_reason",
        "change_kind", "run_context", "record_state", "recovery_status",
        "startup_state", "decoded", "meaning", "category_label",
    )
    _MAX_ROWS = 300

    def handle_query_timeline(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Everything that happened in a window, across every artifact.

        This is the tool for "what happened around 14:30 on the 12th". Without
        it a time question means guessing which of eleven databases to open and
        issuing `query_database` against each in turn - and any database the
        model does not think of is simply missing from the answer, silently.

        Reads `timeline/data/artifact_map.py`, the same map the timeline plots
        from, so what this returns and what the analyst sees on the timeline
        are the same set of times by construction.

        Rows come back as CANDIDATES with `database`, `table` and `rowid`:
        confirm any of them with `query_database` before quoting it, the way
        `semantic_search_artifacts` is confirmed. Every row says whether its
        time is exact or a key upper bound - a registry key's write time
        belongs to every value under that key and dates none of them, so a
        bounded row can never be the sole support for "X happened at T".
        """
        from datetime import timedelta

        try:
            from timeline.data import artifact_map as amap
        except Exception as exc:                       # pragma: no cover
            return {"success": False,
                    "error": f"Timestamp map unavailable: {exc}"}

        db_service = getattr(self.cm, "database_service", None)
        if db_service is None:
            return {"success": False, "error": "No case database service."}

        start, end, err = self._timeline_window(params)
        if err:
            return {"success": False, "error": err}

        include_bounded = bool(params.get("include_bounded", False))

        # Event log records worth reading by default. Same curated set the
        # timeline draws, so the tool and the screen agree about what counts.
        routine_ids = None
        if not params.get("include_routine_events", False):
            routine_ids = [str(i) for i in amap.SIGNIFICANT_EVENT_IDS]
        wanted = params.get("artifact_types")
        if isinstance(wanted, str):
            wanted = [w.strip() for w in wanted.split(",") if w.strip()]
        wanted = set(wanted) if wanted else None
        try:
            limit = int(params.get("limit", self._MAX_ROWS) or self._MAX_ROWS)
        except (TypeError, ValueError):
            limit = self._MAX_ROWS
        limit = max(1, min(self._MAX_ROWS, limit))

        rows: List[Dict[str, Any]] = []
        searched, skipped, total = [], [], 0
        not_applied: List[str] = []         # tables whose row filter the source could not run
        lists_not_split: List[str] = []     # JSON-list time columns the source could not read

        for artifact, entries in amap.TIMESTAMP_MAPPINGS.items():
            if wanted and artifact not in wanted:
                continue
            db_name = amap.ARTIFACT_DB_MAPPING.get(artifact)
            if not db_name:
                continue
            try:
                present = set(db_service.list_tables(db_name))
            except Exception:
                present = set()
            if not present:
                skipped.append(db_name)
                continue
            searched.append(artifact)
            for entry in entries:
                table, column = entry[0], entry[1]
                bounded = amap.is_key_time(entry)
                if bounded and not include_bounded:
                    continue
                if table not in present:
                    continue
                got, n = self._timeline_rows(
                    db_service, db_name, artifact, table, column, entry,
                    bounded, start, end, limit, routine_ids, not_applied,
                    lists_not_split)
                total += n
                rows.extend(got)

        rows.sort(key=lambda r: r.get("timestamp") or "")
        shown = rows[:limit]

        note = ""
        if total > len(shown):
            note = (f"Showing {len(shown)} of {total} events in this window. "
                    f"Narrow the window, or pass artifact_types, for the rest.")
        if not include_bounded:
            note += (" Registry key write times are excluded; pass "
                     "include_bounded=true to add them, and treat each as an "
                     "upper bound rather than a moment.")
        if routine_ids is not None:
            note += (" Event log records are limited to the "
                     f"{len(routine_ids)} IDs worth reading (logon, process "
                     "creation, service install, log cleared, account change "
                     "and the rest); pass include_routine_events=true for "
                     "every record.")

        if not_applied:
            note += (" The row filter of %s could not be run by this data source, so "
                     "those tables are shown without it (more rows than on the desktop)."
                     % ", ".join(sorted(not_applied)))
        if lists_not_split:
            note += (" The times held as a list in %s could not be taken apart by this data "
                     "source, so those events are missing here (each row's last run is "
                     "still shown)." % ", ".join(sorted(lists_not_split)))
        out = {
            "success": True,
            "window": {"start": start, "end": end},
            "events": shown,
            "total_in_window": total,
            "artifacts_searched": sorted(set(searched)),
            "databases_absent": sorted(set(skipped)),
            "note": note.strip(),
        }
        if not_applied:
            out["row_filters_not_applied"] = sorted(not_applied)
        if lists_not_split:
            out["list_times_not_split"] = sorted(lists_not_split)
        return out

    # ------------------------------------------------------------------ #
    # User Behavior Analytics as a tool
    # ------------------------------------------------------------------ #
    _UBA_MAX_ROWS = 300

    def _uba_engine(self):
        """(engine, error, ran_now) - the case's one stored behaviour analysis.

        Reads <case>/UBA/uba_events.db - the same stored answer the User
        Behavior window shows - through BehaviorEngine.run_or_load(): reused
        while its stamp (rules file, engine code, every evidence database's
        size and mtime, the rules turned off in Settings) still matches the
        case, otherwise run once (a few seconds to a minute on a large case)
        and stored for both. The loaded copy is kept on the ContextManager and
        reused until the case changes or ``engine.is_current()`` says the
        stamp moved (a re-parse, a rule switched). ``ran_now`` is true only
        when this call ran the analysis rather than loading it.
        """
        store = getattr(self.cm, "behavior_store", None)
        if store is not None:
            # A store the host supplies (case_data_source.BehaviorStore): a
            # server's own behaviour analysis for this scope.
            return store.engine()
        import threading
        case = getattr(self.cm, "case_directory", None)
        if not case:
            return None, "No case is open.", False
        artifacts = Path(case) / "Target_Artifacts"
        if not artifacts.is_dir():
            artifacts = Path(case)

        lock = getattr(self.cm, "_uba_lock", None)
        if lock is None:
            lock = self.cm._uba_lock = threading.Lock()
        with lock:
            cache = getattr(self.cm, "_uba_cache", None) or {}
            engine = cache.get("engine")
            if engine is not None and cache.get("case") == str(artifacts):
                try:
                    if engine.is_current():
                        return engine, None, False
                except Exception:
                    pass
            try:
                from uba.engine.behavior_engine import BehaviorEngine
            except Exception as exc:                      # pragma: no cover
                return None, "UBA is not available: %s" % exc, False
            if engine is not None:
                try:
                    engine.close()
                except Exception:
                    pass
            engine = BehaviorEngine(str(artifacts))
            try:
                self.logger.info("Eye: reading the behaviour analysis of %s", artifacts)
                engine.run_or_load()
            except Exception as exc:
                self.logger.error("Eye: behaviour analysis failed: %s", exc, exc_info=True)
                return None, "The behaviour analysis failed: %s" % exc, False
            finally:
                # Eye answers each question on a new QThread: this thread's
                # connections go with it (the queries below only touch the
                # in-memory event store).
                try:
                    engine.db_pool.cleanup_thread_connections()
                except Exception:
                    pass
            ran_now = not engine.loaded_from_store
            self.cm._uba_cache = {"engine": engine, "case": str(artifacts),
                                  "ran_at": engine.built_at_utc or _utc_now_text()}
            return engine, None, ran_now

    def handle_query_user_behavior(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """What the people on this computer did - as behaviour, not rows.

        Runs Crow-Eye's User Behavior Analytics (the same 81 rules as the UBA
        window: sign-ins, programs run, files opened / created / deleted,
        downloads, USB, persistence, log clearing...) once per case, then
        answers from its event store: any day, any range, any user. Each event
        is a sentence with an actor, a severity, a confidence, a caveat when
        the artifact cannot prove who did it, and evidence pointers
        (database, table, rowids) to confirm with query_database before a
        claim rests on it.
        """
        engine, err, ran_now = self._uba_engine()
        if err:
            return {"success": False, "error": err}
        store = engine.store
        if store is None:
            return {"success": False, "error": "The behaviour analysis produced no store."}

        # Window: a calendar day, an explicit range, or `around`; none = all time.
        start = end = None
        day = params.get("day")
        if day:
            d = self._parse_dt(str(day)[:10] + " 00:00:00")
            if d is None:
                return {"success": False, "error": "day must be 'YYYY-MM-DD'."}
            start, end = str(day)[:10] + " 00:00:00", str(day)[:10] + " 23:59:59"
        elif params.get("start_time") or params.get("end_time") or params.get("around"):
            start, end, werr = self._timeline_window(params)
            if werr:
                return {"success": False, "error": werr}

        def _list(name):
            v = params.get(name)
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            return list(v) if v else None

        filters = {"order": "asc" if str(params.get("order", "asc")).lower() == "asc" else "desc"}
        if start:
            filters["start"] = start.replace(" ", "T") if "T" in (self._uba_ts_sample(store) or "") else start
        if end:
            filters["end"] = end.replace(" ", "T") if "T" in (self._uba_ts_sample(store) or "") else end
        for key, name in (("actors", "users"), ("activities", "activities"),
                          ("severities", "severities"), ("rules", "rules"),
                          ("classes", "classes")):
            got = _list(name)
            if got:
                filters[key] = got
        if filters.get("actors") and params.get("include_signed_in", True):
            # Also what happened while that person was signed in (a label,
            # never attribution - each event says which it is).
            filters["include_session_user"] = True
        if params.get("search"):
            filters["search"] = str(params["search"])

        try:
            limit = int(params.get("limit", 100) or 100)
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(self._UBA_MAX_ROWS, limit))

        summary = store.summary(filters)
        out = {
            "success": True,
            "window": {"start": start, "end": end} if (start or end) else "all time",
            # What was asked of the store - also what the sealed record keeps.
            "filters": {k: v for k, v in filters.items() if k not in ("start", "end")},
            "analysis": {"ran_now": ran_now,
                         "ran_at_utc": (getattr(self.cm, "_uba_cache", {}) or {}).get("ran_at"),
                         "stored_analysis": getattr(engine, "store_path", None),
                         "loaded_from_store": bool(getattr(engine, "loaded_from_store", False)),
                         "computer": getattr(engine, "host", "") or None,
                         "events_in_case": engine.stats.get("total_events"),
                         "elapsed_seconds": engine.stats.get("elapsed_seconds")},
            "summary": {
                # the rows by lane (round UA, round 7): the lanes the analysis
                # stored (the slim edition's two: 'ai' and 'other')
                "by_lane": [{"lane": r.get("actor") or "undecided", "events": r.get("events"),
                             "records": r.get("records")} for r in summary.get("by_lane") or []],
                "by_activity": summary["by_activity"][:25],
                "by_actor": summary["by_actor"][:15],
                "by_severity": summary["by_severity"],
                "by_class": summary["by_class"],
                "time_span": summary["time_span"],
                "events_without_time": summary["timeless_count"],
            },
        }
        unavailable = [r for r in (engine.coverage_report or {}).get("rules", [])
                       if r.get("status") == "unavailable"]
        if unavailable:
            out["rules_unavailable"] = {
                "count": len(unavailable),
                "examples": [{"rule": r.get("rule_id"), "why": r.get("note") or r.get("reason")}
                             for r in unavailable[:8]],
                "meaning": "These behaviours could not be looked for (their artifact was not "
                           "parsed): absence of such events is not evidence of absence."}
        turned_off = [r for r in (engine.coverage_report or {}).get("rules", [])
                      if r.get("status") == "off"]
        if turned_off:
            out["rules_turned_off"] = {
                "count": len(turned_off),
                "rules": [{"rule": r.get("rule_id"), "title": r.get("title")}
                          for r in turned_off],
                "meaning": "Turned off in Settings by an administrator, so never looked for: "
                           "turned off - absence is not evidence. Do not report that any of "
                           "these behaviours did not happen."}
        if params.get("summary_only"):
            out["note"] = ("Summary only. Ask again without summary_only (and with day / users / "
                           "activities) for the events themselves.")
            return out

        page = store.query_events(filters, page_size=limit)

        # UBA names databases logically ("registry", "logs"); query_database
        # needs the file in Target_Artifacts that the analysis actually read.
        import os
        from uba.utils import db_access as _dba
        _files = {}

        def _db_file(logical):
            if logical not in _files:
                path = None
                try:
                    path = _dba.resolve_db_path(engine.artifacts_dir, logical)
                except Exception:
                    path = None
                _files[logical] = os.path.relpath(path, engine.artifacts_dir) if path else logical
            return _files[logical]
        # The slim edition (uba/edition.py) has two lanes, the AI agent's own
        # records and the others, and no verdict of who did it
        from uba import edition as _edition
        slim = _edition.is_slim()
        events = []
        for e in page["events"]:
            lane = (_edition.lane_of(e) if slim else (e.get("actor") or "undecided"))
            events.append({
                "event_id": e.get("event_id"),
                # who it was (round UA, round 7): the row's one lane, its label
                # and what that label rests on (the full edition's)
                "lane": lane,
                **({} if slim else {"own_kind": e.get("own_kind") or "", "own_basis": e.get("own_basis") or ""}),
                **({"person_activity": True} if lane == "person" and not slim else {}),
                "time": e.get("ts_start"), "end": e.get("ts_end"),
                "what": e.get("description"), "activity": e.get("activity"),
                "rule": e.get("rule_id"), "class": e.get("behavior_class"),
                "actor": e.get("actor_name") or "(unattributed)",
                "actor_sid": e.get("actor_sid") or None,
                "actor_basis": e.get("actor_basis"),
                "signed_in_user": e.get("session_user"),
                "app": e.get("app_name"), "severity": e.get("severity"),
                "confidence": e.get("confidence"), "caveat": e.get("caveat"),
                "occurrences": e.get("aggregate_count"),
                # Who drove it (the full edition's), with the facts behind it.
                **({"driven_by": e.get("operator"),
                    "driven_by_kind": e.get("operator_kind") or None,
                    "driven_by_basis": e.get("operator_basis") or None}
                   if e.get("operator") and e.get("operator") != "unknown" and not slim else {}),
                # Was the program the window in front, or running behind, then.
                **({"program_state": e.get("app_state"),
                    "program_state_basis": e.get("app_state_basis") or None}
                   if e.get("app_state") else {}),
                # An analyst-created behaviour rule (uba_user_rules.json), not a
                # built-in one: say so when citing it.
                **({"user_rule": True} if e.get("user_rule") else {}),
                "evidence": [{"database": _db_file(ev.get("db")), "table": ev.get("table"),
                              "role": ev.get("role"),
                              "rowids": (ev.get("rowids") or [])[:10],
                              "rowid_range": ev.get("rowid_range"),
                              "rows": ev.get("count") or len(ev.get("rowids") or [])}
                             for ev in (e.get("evidence") or [])[:4]],
            })
        out["events"] = events
        out["total_matching"] = page["total"]
        note = ""
        if page["total"] > len(events):
            note = ("Showing %d of %d matching events (oldest first). Narrow with day, users, "
                    "activities or severities for the rest." % (len(events), page["total"]))
        if slim:
            note += (" 'lane' is 'ai' for an AI agent's own session records (what the agent ran, "
                     "asked and changed) and 'other' for every other activity.")
            note += (" Each event is an interpretation of artifact rows: confirm a claim against its "
                     "evidence rows with query_database before stating it as fact; 'actor' is the "
                     "account the record names, 'actor_basis' how that account was read, and "
                     "'signed_in_user' only who was signed in.")
            out["note"] = note.strip()
            return out
        # The full edition's lanes and its driver, in its own words where the
        # copy holds them (eye_overlay.py); else, or when the overlay cannot
        # be read, a plain note on the fields
        plain = (" 'lane' is the row's lane as the analysis stored it; an account name is not a lane."
                 " Each event is an interpretation of artifact rows: confirm a claim against its "
                 "evidence rows with query_database before stating it as fact; 'actor_basis' says "
                 "how the account was read, and 'signed_in_user' is only who was signed in.")
        try:
            from eye.services import eye_overlay
            note += eye_overlay.note("query_user_behavior_lanes", plain)
        except Exception:
            note += plain
        out["note"] = note.strip()
        return out

    @staticmethod
    def _uba_ts_sample(store):
        """One stored ts_start, to match its 'T' or ' ' separator in filters."""
        try:
            row = store.conn.execute(
                "SELECT ts_start FROM events WHERE ts_start IS NOT NULL LIMIT 1").fetchone()
            return row[0] if row else None
        except Exception:
            return None

    def _timeline_window(self, params):
        """(start, end, error) from either an explicit range or `around`."""
        from datetime import timedelta

        start = params.get("start_time")
        end = params.get("end_time")
        around = params.get("around") or params.get("around_time")

        if around:
            centre = self._parse_dt(around)
            if centre is None:
                return None, None, (f"Could not read a time from "
                                    f"around='{around}'. Use "
                                    f"'YYYY-MM-DD HH:MM:SS'.")
            try:
                minutes = int(params.get("window_minutes", 30) or 30)
            except (TypeError, ValueError):
                minutes = 30
            minutes = max(1, min(60 * 24 * 7, minutes))
            lo = centre - timedelta(minutes=minutes)
            hi = centre + timedelta(minutes=minutes)
            fmt = "%Y-%m-%d %H:%M:%S"
            return lo.strftime(fmt), hi.strftime(fmt), None

        if not start or not end:
            return None, None, ("Give either start_time and end_time, or "
                                "around plus window_minutes.")
        if self._parse_dt(start) is None or self._parse_dt(end) is None:
            return None, None, ("start_time and end_time must be "
                                "'YYYY-MM-DD HH:MM:SS'.")
        return str(start), str(end), None

    def _timeline_rows(self, ds, db_name, artifact, table, column, entry,
                       bounded, start, end, limit, routine_ids=None, not_applied=None,
                       lists_not_split=None):
        """Rows from one (table, column), and how many there were in total.

        The count is taken separately from the rows so `total_in_window` is
        honest about what the cap hid - reporting `len(rows)` as the total
        would tell the model it had seen everything.
        """
        cols = list(ds.table_columns(db_name, table))
        if not cols or column not in cols:
            return [], 0

        name_col = next((c for c in self._NAME_COLUMNS if c in cols), None)
        details = [c for c in self._DETAIL_COLUMNS if c in cols][:3]
        ai_steps = (table == "ai_agent_steps"
                    and {"command", "target", "kind"} <= set(cols))
        if ai_steps:
            # An AI agent step: who took it, and (as `step_kind`, since the
            # row's own `kind` is the map's) what it was. Its name is the
            # command it ran, or the file it wrote or edited - `command` alone
            # names nothing on a file step.
            # Then what the record adds, where the case has it: the programs
            # a command started, its exit code, who let it run and who sent a
            # prompt - so Eye can say "the agent ran X; it failed; the person
            # approved it" without a second query.
            details = [c for c in ("agent", "role", "program", "exit_code", "approval", "origin",
                                   "session_name", "turn", "ordered_by") if c in cols]

        # The row's own `kind` is returned as `step_kind`: `kind` is the map's.
        columns = list(details) + (["kind"] if ai_steps else [])
        name_from = ("command", "target") if ai_steps else ((name_col,) if name_col else ())
        # An AI step's `ts` is stored 'YYYY-MM-DD HH:MM:SS', so the raw text
        # orders as time and `ix_ai_agent_steps_ts` serves the window. Wrapped
        # in datetime() it was a pass over all of a 560 MB database (4.3 s for
        # one hour). The event log is mostly routine. On this machine one ID
        # alone - 5379, the credential manager reading its own store - is
        # 22,012 records, and 4798 another 4,077. Returned unfiltered they crowd
        # out the logon, the process creation and the service install that the
        # question was actually about. `include_routine_events` lifts this.
        event_ids = routine_ids if (routine_ids is not None and "EventID" in cols) else None
        # Which rows of the table are drawn at all - the AI agent steps that
        # place an actor at a moment, not the 122,000 tool results beside
        # them. The timeline lane applies the same filter.
        try:
            from timeline.data import artifact_map as _am
            row_filter = getattr(_am, "ROW_FILTERS", {}).get(table)
        except Exception:
            row_filter = None
        if row_filter and hasattr(ds, "translate_filter"):
            # ROW_FILTERS are SQLite SQL; a source in another dialect translates
            # them, and one that cannot runs without the filter and says so.
            translated = ds.translate_filter(row_filter)
            if translated is None:
                if not_applied is not None and table not in not_applied:
                    not_applied.append(table)
                row_filter = None
            else:
                row_filter = translated
        try:
            from timeline.data import artifact_map as _am
            is_list, same_as = _am.list_time_column(table, column)
        except Exception:
            is_list, same_as = False, None
        if is_list:
            # A JSON list of times (a .pf's `run_times`, B17): each entry is
            # its own event at its own time, and an entry repeating
            # `same_as` (the last run) is the event that column already
            # gives. A source that cannot take the list apart says so; its
            # datetime() of the list would silently match nothing.
            if not hasattr(ds, "list_time_window"):
                named = "%s.%s" % (table, column)
                if lists_not_split is not None and named not in lists_not_split:
                    lists_not_split.append(named)
                return [], 0
            fetched, total = ds.list_time_window(
                db_name, table, column, start, end, columns=columns,
                name_from=name_from, same_as=same_as, limit=limit)
        else:
            fetched, total = ds.time_window(
                db_name, table, column, start, end, columns=columns, name_from=name_from,
                event_ids=event_ids, row_filter=row_filter, text_time=ai_steps, limit=limit)
        if ai_steps:
            for r in fetched:
                r["step_kind"] = r.pop("kind", None)

        described = entry[3] if len(entry) > 3 else ""
        is_log = table in ("SystemLogs", "SecurityLogs", "ApplicationLogs")
        out = []
        for r in fetched:
            # Normalise before sorting. The stored formats differ per parser -
            # `2026-02-14 04:33:18` from the event log,
            # `2026-02-14T04:26:23.916647+00:00` from the MFT - and sorting
            # those as strings puts every `T` after every space, so a merged
            # chronology comes out interleaved wrongly and reads as though the
            # file activity happened after the log entries.
            raw = r.get("_when")
            when = self._parse_dt(raw)
            row = {
                "timestamp": (when.strftime("%Y-%m-%d %H:%M:%S")
                              if when else raw),
                "exactness": "key upper bound" if bounded else "exact",
                "artifact": artifact,
                "database": db_name,
                "table": table,
                "rowid": r.get("_rowid"),
                "time_column": column,
                "kind": entry[2],
                "what": r.get("_name") or "",
            }
            if described:
                row["means"] = described
            for d in details:
                if r.get(d) not in (None, ""):
                    row[d] = r[d]
            if r.get("step_kind"):
                row["step_kind"] = r["step_kind"]
            if is_log:
                # An event log row has no name column; what it IS is its ID.
                # `4688` tells a reader nothing, so the same table of meanings
                # the timeline labels its markers from is used here, keyed on
                # (provider, ID): Winlogon's 7001 is not Service Control
                # Manager's "Service dependency failed".
                try:
                    from timeline.data import artifact_map as _am
                    meaning = _am.event_meaning(r.get("EventID"), r.get("Source"))
                except Exception:
                    meaning = None
                row["what"] = (meaning[1] if meaning
                               else "Event %s" % r.get("EventID"))
            out.append(row)
        return out, total

    def handle_semantic_search_artifacts(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Semantic (embedding) discovery over forensic data rows.

        Returns ranked CANDIDATE rows with database/table/rowid provenance for a
        natural-language concept ("remote access tools", "powershell download
        cradle"). This is a DISCOVERY aid — candidates are approximate and not
        complete; the model must confirm them with exact SQL (`query_database`).
        """
        svc = getattr(self.cm, "evidence_index_service", None)
        if svc is None or not svc.available():
            return {
                "success": False,
                "error": ("Semantic search is unavailable — no embedding server is configured. "
                          "Enable it in Settings (Semantic Retrieval) or use query_database / "
                          "search_artifacts instead."),
            }
        query = params.get("query") or params.get("search_term")
        if not query:
            return {"success": False, "error": "Missing 'query' parameter."}
        try:
            top_k = int(params.get("top_k", 10) or 10)
        except (TypeError, ValueError):
            top_k = 10
        tables = params.get("tables")
        if isinstance(tables, str):
            tables = [t.strip() for t in tables.split(",") if t.strip()]
        return svc.search(query, top_k=min(50, max(1, top_k)), tables=tables)

    def handle_list_case_files(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Navigate and list files in the case directory."""
        if not self.cm.case_directory:
            return {"success": False, "error": "No case directory configured."}
            
        sub_path = params.get("sub_path", "")

        case_root = Path(self.cm.case_directory).resolve()
        target = (case_root / sub_path).resolve()
        
        # Security: Prevent path traversal using Path.relative_to (robust on Windows)
        try:
            target.relative_to(case_root)
        except ValueError:
            return {"success": False, "error": "Access denied: Path is outside case directory."}
            
        files = []
        total_files = 0
        if target.exists() and target.is_dir():
            for item in target.iterdir():
                try:
                    total_files += 1
                    if len(files) < 50:
                        stat = item.stat()
                        files.append({
                            "name": item.name,
                            "type": "directory" if item.is_dir() else "file",
                            "size": stat.st_size if item.is_file() else 0,
                            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat()
                        })
                except Exception:
                    continue
                    
        result = {"success": True, "files": files}
        if total_files > 50:
            result["note"] = f"List truncated. Showing 50 of {total_files} items to protect context limits."
        return result

    # ── Imported document evidence (reports / e-mail exports / browser output) ──

    def _imported_evidence_manifest(self):
        """Manifest rooted at the case's artifacts dir (Target_Artifacts)."""
        from eye.services.imported_evidence_manifest import ImportedEvidenceManifest
        artifacts_dir = getattr(getattr(self.cm, "database_service", None),
                                "case_directory", None)
        if not artifacts_dir and self.cm.case_directory:
            cand = Path(self.cm.case_directory) / "Target_Artifacts"
            artifacts_dir = cand if cand.exists() else self.cm.case_directory
        if not artifacts_dir:
            return None
        return ImportedEvidenceManifest(artifacts_dir)

    _DOC_READ_CAP = 20_000  # chars per call — keeps one document from flooding context

    def handle_read_imported_evidence(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List or read VERBATIM-imported document evidence (third-party reports,
        Gmail/e-mail exports, browser-forensics output) from
        ``Imported_Evidence/Documents/``. Without ``name`` → the document list
        (with SHA-256). With ``name`` (+ optional ``offset``) → extracted text.
        """
        manifest = self._imported_evidence_manifest()
        if manifest is None:
            return {"success": False, "error": "No case directory configured."}

        docs = manifest.list_documents()
        name = (params.get("name") or "").strip()
        if not name:
            return {"success": True, "data": {
                "documents": [{
                    "name": d.get("name"), "source_type": d.get("source_type"),
                    "size_bytes": d.get("size_bytes"),
                    "imported_at": d.get("imported_at"),
                    "sha256": d.get("sha256"),
                } for d in docs],
                "count": len(docs),
                "hint": "Call again with {name: <document name>} to read its text.",
            }}

        entry = next((d for d in docs if d.get("name") == name), None)
        if entry is None:
            # forgiving match (case-insensitive / stem)
            low = name.lower()
            entry = next((d for d in docs
                          if (d.get("name") or "").lower() == low
                          or Path(d.get("name") or "").stem.lower() == low), None)
        if entry is None:
            return {"success": False,
                    "error": f"No imported document named '{name}'. "
                             f"Available: {[d.get('name') for d in docs][:20]}"}

        path = Path(entry.get("dest_path") or "")
        if not path.exists():
            return {"success": False, "error": f"Document file missing on disk: {path.name}"}

        try:
            text = self._extract_document_text(path)
        except Exception as e:
            return {"success": False, "error": f"Could not extract text from {path.name}: {e}"}

        offset = max(0, int(params.get("offset") or 0))
        chunk = text[offset:offset + self._DOC_READ_CAP]
        truncated = (offset + len(chunk)) < len(text)
        data = {
            "name": entry.get("name"),
            "sha256": entry.get("sha256"),
            "total_chars": len(text),
            "offset": offset,
            "content": chunk,
        }
        if truncated:
            data["note"] = (f"Truncated at {self._DOC_READ_CAP} chars — call again with "
                            f"offset={offset + len(chunk)} for the next part.")
        return {"success": True, "data": data,
                "evidence_refs": [f"imported_document:{entry.get('name')}:{entry.get('sha256')}"]}

    @staticmethod
    def _extract_document_text(path: Path) -> str:
        """Best-effort text extraction per document type (stdlib-first)."""
        ext = path.suffix.lower()
        if ext in (".txt", ".md", ".log", ".csv"):
            return path.read_text(encoding="utf-8", errors="replace")
        if ext in (".html", ".htm"):
            import re as _re
            raw = path.read_text(encoding="utf-8", errors="replace")
            raw = _re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
            raw = _re.sub(r"(?s)<[^>]+>", " ", raw)
            return _re.sub(r"[ \t]{2,}", " ", raw)
        if ext == ".eml":
            import email
            from email import policy
            msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
            parts = [f"{h}: {msg.get(h, '')}" for h in ("From", "To", "Cc", "Date", "Subject")]
            body = msg.get_body(preferencelist=("plain", "html"))
            parts.append("")
            parts.append(body.get_content() if body is not None else "(no text body)")
            return "\n".join(parts)
        if ext == ".mbox":
            import mailbox
            out = []
            for i, msg in enumerate(mailbox.mbox(str(path))):
                out.append(f"--- Message {i + 1} ---")
                for h in ("From", "To", "Date", "Subject"):
                    out.append(f"{h}: {msg.get(h, '')}")
                try:
                    payload = msg.get_payload(decode=True)
                    if payload:
                        out.append(payload.decode("utf-8", errors="replace"))
                except Exception:
                    out.append("(could not decode body)")
                out.append("")
            return "\n".join(out) if out else "(empty mailbox)"
        if ext == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                try:
                    from PyPDF2 import PdfReader  # older environments
                except ImportError:
                    raise RuntimeError("PDF support needs the 'pypdf' package "
                                       "(pip install pypdf)")
            reader = PdfReader(str(path))
            return "\n".join((page.extract_text() or "") for page in reader.pages)
        # Unknown type — try plain text.
        return path.read_text(encoding="utf-8", errors="replace")

    def handle_internet_search(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Perform internet forensic research using the dedicated service."""
        query = params.get("query")
        if not query:
            return {"success": False, "error": "Missing search query."}

        return self.cm.internet_search_service.search(query)

    def handle_fetch_web_content(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Handler for fetching specific forensic technical pages (Anatomy)."""
        url = params.get("url")
        if not url:
            return {"success": False, "error": "URL is required."}
            
        # Security: allow only http(s) URLs whose HOST is an approved forensic/
        # anatomy domain. Hostname matching (exact or subdomain), NOT substring —
        # a substring check let "crow-eye.com.attacker.com" or
        # "evil.test/?x=github.com" through (SSRF), and an unrestricted scheme let
        # "file://" read local files.
        domain_whitelist = ["crow-eye.com", "loldrivers.io", "lolbas-project.github.io", "github.com", "microsoft.com", "msdn.microsoft.com", "learn.microsoft.com"]

        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or not host:
            return {
                "success": False,
                "error": "Access Denied: only http(s) URLs are permitted.",
            }
        if not any(host == d or host.endswith("." + d) for d in domain_whitelist):
            return {
                "success": False,
                "error": "Access Denied: URL host not in forensic whitelist. Only technical/anatomy domains are permitted for deep analysis.",
            }

        return self.cm.internet_search_service.fetch_page_content(url)

    def handle_switch_model(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Switch the active LLM model."""
        model_name = params.get("model_name")
        if not model_name:
            return {"success": False, "error": "Missing model_name parameter."}
            
        self.cm.model_router.switch_model(model_name)
        # Re-size the context window to the new model so a larger backend isn't
        # left capped at the previous model's (or default) limit, and rescale
        # the per-component token budget to match the new window.
        self.cm.max_total_tokens = self.cm._resolve_context_window(
            getattr(self.cm, "default_max_total_tokens", 64000)
        )
        self.cm.token_budget = self.cm._resolve_token_budget()
        return {
            "success": True,
            "message": f"Successfully switched to model: {model_name}",
            "max_total_tokens": self.cm.max_total_tokens,
            "token_budget": self.cm.token_budget,
        }

    def handle_query_threat_intel(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Query external threat intelligence (VirusTotal) for indicator reputation."""
        indicator = params.get("indicator")
        indicator_type = params.get("indicator_type", "auto")
        
        if not indicator:
            return {"success": False, "error": "Missing indicator parameter."}
            
        return self.cm.threat_intel_service.query_threat_intel(indicator, indicator_type)

    def handle_query_living_off_the_land_intel(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Query live intel for binaries, scripts, or drivers."""
        binary_name = params.get("binary_name", "").upper()
        if not binary_name:
            return {"success": False, "error": "Missing binary_name parameter."}

        self._ensure_intel_fetched()

        # If the feeds genuinely could not be loaded (offline / sources down),
        # do NOT report an authoritative "no match" — that would falsely clear a
        # potential LOLBIN. Return an explicit unavailable status so the model
        # tells the investigator to retry instead of concluding the binary is safe.
        if not any(self._intel_cache.get(k) for k in self._intel_urls):
            return {
                "success": False,
                "intel_unavailable": True,
                "error": (
                    "Live Living-off-the-Land intelligence feeds (LOLBAS / LOLDrivers / "
                    "Bootloaders / LOFL) could not be loaded — likely no network access to "
                    f"the sources. I cannot confirm OR rule out '{binary_name}' as a LOLBIN "
                    "right now; retry when connectivity is available."
                ),
                "matches": [],
            }

        matches = []

        # 1. Search LOLBAS
        for item in self._intel_cache.get("lolbas", []):
            if binary_name in item.get("Name", "").upper():
                matches.append({
                    "source": "LOLBAS",
                    "name": item.get("Name"),
                    "description": item.get("Description"),
                    "commands": [c.get("Category") for c in item.get("Commands", [])]
                })

        # 2. Search LOLDrivers
        for item in self._intel_cache.get("loldrivers", []):
            if binary_name in item.get("Name", "").upper():
                matches.append({
                    "source": "LOLDrivers",
                    "name": item.get("Name"),
                    "description": item.get("Overview"),
                    "tags": item.get("Tags", [])
                })

        # 3. Search Bootloaders
        for item in self._intel_cache.get("bootloaders", []):
            if binary_name in item.get("Name", "").upper():
                matches.append({
                    "source": "Bootloaders",
                    "name": item.get("Name"),
                    "description": item.get("Description")
                })

        # 4. Search LOFL
        for item in self._intel_cache.get("lofl", []):
            if binary_name in item.get("Name", "").upper():
                matches.append({
                    "source": "LOFL",
                    "name": item.get("Name"),
                    "description": item.get("Description")
                })

        if not matches:
            return {
                "success": True, 
                "message": f"No direct matches found for '{binary_name}' in the live intelligence databases.",
                "matches": []
            }

        return {
            "success": True,
            "message": f"Found {len(matches)} intelligence matches for '{binary_name}'.",
            "matches": matches
        }

    def _ensure_intel_fetched(self):
        """
        Ensure the intelligence feeds are loaded.

        On a COLD cache (no feed has any data yet) we fetch SYNCHRONOUSLY so the
        very first lookup has real data — otherwise the handler would
        authoritatively report a known LOLBIN as "no match" simply because the
        async download hadn't finished (a dangerous false negative for a forensic
        tool). When the cache is merely STALE (warm but past TTL) we refresh in a
        background thread so the investigator isn't blocked.
        """
        import time
        import threading

        current_time = time.time()
        expiry_seconds = 24 * 3600  # 24 hours

        needs_fetch = False
        for key in self._intel_urls:
            last_fetch = self._intel_cache_time.get(key, 0)
            if key not in self._intel_cache or (current_time - last_fetch) > expiry_seconds:
                needs_fetch = True
                break

        if not needs_fetch:
            return

        # Cold = not a single feed currently holds data (covers first-use and the
        # case where every prior fetch failed and left empty lists).
        cold = not any(self._intel_cache.get(k) for k in self._intel_urls)

        if cold:
            self.logger.info("Cold intelligence cache — fetching synchronously before lookup...")
            self._fetch_intel_worker()
        elif self._fetching_thread is None or not self._fetching_thread.is_alive():
            self.logger.info("Starting background intelligence refresh...")
            self._fetching_thread = threading.Thread(target=self._fetch_intel_worker, daemon=True)
            self._fetching_thread.start()

    def _fetch_intel_worker(self):
        """Worker thread to fetch intel without blocking."""
        import time
        for key, url in self._intel_urls.items():
            try:
                self.logger.info(f"Fetching live intelligence: {key}")
                response = requests.get(url, timeout=15)
                if response.status_code == 200:
                    self._intel_cache[key] = response.json()
                    self._intel_cache_time[key] = time.time()
            except Exception as e:
                self.logger.error(f"Failed to fetch {key} intelligence: {e}")
                if key not in self._intel_cache:
                    self._intel_cache[key] = []
