# Correlation Engine Architecture

> **Version 0.11.0 — Reliability & Extensibility Release.** This document describes the architecture as of 0.11.0.

This document describes the architecture of the Crow-Eye Correlation Engine, explaining how the various components work together to process forensic data and produce correlation results.

> ## What's New in 0.11.0 (architectural impact)
>
> 0.11.0 doesn't change the high-level dual-engine architecture — it makes the supporting infrastructure trustworthy and extensible.
>
> **New canonical modules** (single source of truth):
> - `utils/standard_fields.py` — loads field-name synonyms from `config/standard_fields/*.json`. Replaces hardcoded `CORE_IDENTITY_FIELDS` / `_TIMESTAMP_FIELDS` constants the engine, GUI viewers, and identity-semantic phase used to duplicate.
> - `correlation_engine/config/feather_schemas.json` + `feather_schemas.py` — per-table metadata (primary timestamp column, multi-timestamp JSON columns, identity priority). Engine consults this before falling back to heuristics.
> - `correlation_engine/engine/identity_grouping.py` — canonical `identity_key` (heavy) and `sub_identity_key` (mild) normalization. Engine, both viewers, and identity-semantic phase all delegate here.
> - `correlation_engine/engine/timestamp_format_codec.py` — `detect_column_format()` + `format_for_query()` codec pair, extracted from `OptimizedFeatherQuery` so other engines can reuse it.
> - `correlation_engine/feather/writer.py` — `FeatherWriter`: WAL mode, manual transactions, `executemany()` batched inserts, schema metadata stamping, multi-timestamp JSON column declaration. Canonical write contract for parsers + Feather Builder.
>
> **New engine module layout** (re-export shims today; physical extraction staged):
> ```
> correlation_engine/engine/
> ├── feather_query.py              # OptimizedFeatherQuery
> ├── window_query_manager.py       # WindowQueryManager
> ├── time_window_engine.py         # TimeWindowScanningEngine
> ├── identity_grouping.py          # ← canonical identity normalization
> ├── timestamp_format_codec.py     # ← canonical column-format codec
> └── time_based_engine.py          # historical megafile; class bodies stay here
>                                   # for back-compat, re-exported by the new modules
> ```
> External imports continue working unchanged — new code can use either path.
>
> **New diagnostics surface**:
> - Per-window INFO log: `records_in / no_identity / parse_cache_hits / below_threshold / matches_emitted / min_feathers`. Locates dropped evidence at a glance.
> - `_last_window_correlation_stats` dict exposes the same data programmatically.
> - `TimeWindowScanningConfig.min_feathers_override` + `low_confidence_review_mode` let analysts tune correlation strictness per case.
>
> **Performance foundation**:
> - `OptimizedFeatherQuery._cache_lock` (RLock) wraps cache mutations — thread safety for opt-in parallel correlation.
> - `query_time_range_iter()` — streaming generator, O(1) memory across feather size.
> - `TimeWindowScanningConfig.parallel_strategy` (`'none' | 'threads' | 'processes'`) — opt-in escape hatch wired in but disabled by default; profiling + process-pool dispatch staged for follow-up.
>
> **Test coverage**: 78-test pytest regression suite under `correlation_engine/tests/`.
>
> See [`docs/CORRELATION_ENGINE_OVERVIEW.md`](docs/CORRELATION_ENGINE_OVERVIEW.md#whats-new-in-0110) for the full release notes and [`docs/ADDING_AN_ARTIFACT.md`](docs/ADDING_AN_ARTIFACT.md) for the new "plug in a parser" workflow.

> ## Earlier consolidation (still applies)
>
> Prior structural cleanup that 0.11.0 builds on:
>
> **Dead code deleted (8 files, ~3,200 LoC):**
> - `gui/correlation_results_view.py`, `gui/hierarchical_results_view.py`, `gui/time_based_results_view.py` (empty) — superseded by the `identity_results_view.py` + `timebased_results_viewer.py` dual-viewer split
> - `engine/semantic_matches_evaluator.py` and `engine/semantic_matches_evaluator_enhanced.py` (empty) — superseded by `semantic_rule_evaluator.py`
> - `config/score_config_migration_tool.py` — one-shot migration utility, no live callers
> - `integration/error_handling.py` (empty) and `integration/integration_logging.py` (truncated, no callers)
>
> **Config public surface: 7 manager classes → 3.** The three `case_*_manager.py` files were renamed to private services (`_case_config_file_service.py`, `_case_specific_config_service.py`, `_case_coordinator_service.py`) and are now reached exclusively through `IntegratedConfigurationManager`. See [Configuration façade](#configuration-façade-integratedconfigurationmanager) below and [docs/config/CONFIG_DOCUMENTATION.md](docs/config/CONFIG_DOCUMENTATION.md) for the full mapping.
>
> **Result views: 5 → 2 active + orchestrator.** Both `IdentityResultsView` and `TimeBasedResultsViewer` are active (hosted by `DynamicResultsTabWidget` in `results_viewer.py`); the two superseded views were deleted.
>
> The architecture diagrams below still apply — only the file inventory changed, not the data-flow.

---

## Overview

The Correlation Engine is a modular system for correlating forensic artifacts across multiple data sources (feathers). It runs **three engines**, each answering a different question:

- **Time-Window Scanning Engine (TWSE)**: Systematically scans the timeline in fixed windows, using indexed timestamp queries to gather records within each window. Suitable for any dataset size; recommended for time-based artifact analysis. **Complexity: O(N log N)**

- **Identity-Based Correlation Engine (IBCE)**: Groups records by identity (application/file) first, then creates temporal anchors within each identity bucket. Suitable for any dataset size; recommended for identity tracking and filtering. **Complexity: O(N log N)**

- **Behavioural Engine** (`engine/behavioural_engine.py`): Reads no Feathers. It runs **Behaviour Wings** over the behaviours User Behavior Analytics found in the case (`<case>/UBA/uba_events.db`, through `BehaviorEngine.run_or_load()`), one person (SID) at a time: each Wing is a set of steps (a UBA rule, built-in or analyst-made, or an activity, with optional conditions and a minimum count) that must all happen for one person, in order or in any order, within a set number of minutes. Hits are stored as pointers to the behaviours (`behaviour_hits`, `behaviour_actors`, `behaviour_runs` in `correlation_results.db`). Signal Wings (a program first seen on this machine, a staged chain) also raise one **signal alert** per program and kind (`signal_alerts`, kept across runs: a re-run updates the row it finds again, latest severity beside the highest in `peak_severity`, and drops none; each lists the `behaviour_hits` it rests on). No column names a person: the path is masked and the `ref` is an HMAC under the case's own random key, kept in the file `signal_ref.key` beside the database, never in a table. The **Signals** tab (`gui/signals_view.py`) beside Behaviour Results shows them. Each alert also keeps where its program came from (`origin`: kind, risky, the download's host, never a URL or a person; round CE48-5), which the Signals tab's Origin column shows. A behaviour hit is context for Time and Identity matches (`behaviour_context`) and never adds to their score.

Every Wing has a **category** (Time, Identity or Behaviour) and `engine/engine_registry.py` sends it to the engine that category names; a Wing given to the wrong engine is skipped with the reason. 44 Wings ship in `integration/default_wings/`: 11 Identity, 9 Time and 24 Behaviour.

The Time-Window and Identity engines share the **same asymptotic complexity** - neither performs the pairwise O(N²) comparison that an older naive approach would. The choice between them is about *what question you're asking* (time-bucketed vs. identity-bucketed), not about dataset size. The Behavioural engine answers a third question - what one person did, in what order - from behaviours rather than Feathers.

The Time-Window and Identity engines implement the `BaseCorrelationEngine` interface, allowing seamless switching between strategies based on dataset characteristics and analysis requirements. The `EngineSelector` factory provides a unified interface for engine creation and metadata retrieval.

**Key Benefits of Separate Engines**:
- **Flexibility**: Choose the right engine for your dataset size and analysis goals
- **Performance**: Identity-Based engine scales to millions of records with streaming mode
- **Compatibility**: The Time-Window and Identity engines produce compatible result formats; Behaviour results have their own tab and point back to User Behavior
- **Extensibility**: Common interface allows adding new correlation strategies

For detailed engine documentation, see [ENGINE_DOCUMENTATION.md](docs/engine/ENGINE_DOCUMENTATION.md).

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              USER INTERFACE                                  │
│  ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────────────────┐  │
│  │ Pipeline Builder│  │ Results Viewer  │  │ Identity Results View       │  │
│  │ (pipeline_      │  │ (results_       │  │ (identity_results_view.py)  │  │
│  │  builder.py)    │  │  viewer.py)     │  │                             │  │
│  └────────┬────────┘  └────────┬────────┘  └──────────────┬──────────────┘  │
└───────────┼─────────────────────┼─────────────────────────┼─────────────────┘
            │                     │                         │
            ▼                     │                         │
┌───────────────────────┐         │                         │
│   Pipeline Executor   │         │                         │
│ (pipeline_executor.py)│         │                         │
└───────────┬───────────┘         │                         │
            │                     │                         │
            ▼                     │                         │
┌───────────────────────┐         │                         │
│   Engine Selector     │         │                         │
│ (engine_selector.py)  │         │                         │
└───────────┬───────────┘         │                         │
            │                     │                         │
     ┌──────┴──────┐              │                         │
     ▼             ▼              │                         │
┌─────────┐  ┌──────────────┐     │                         │
│Time-    │  │Identity-Based│     │                         │
│Based    │  │Engine Adapter│     │                         │
│Engine   │  │              │     │                         │
└────┬────┘  └──────┬───────┘     │                         │
     │              │             │                         │
     └──────┬───────┘             │                         │
            ▼                     │                         │
┌───────────────────────┐         │                         │
│  Correlation Result   │◄────────┴─────────────────────────┘
│ (correlation_result.py)│
└───────────┬───────────┘
            │
            ▼
┌───────────────────────┐
│ Database Persistence  │
│(database_persistence.py)│
└───────────────────────┘
            │
            ▼
    ┌───────────────┐
    │ SQLite DB     │
    │ (.db file)    │
    └───────────────┘
```

## Component Details

---

## 1. Pipeline Builder (`gui/pipeline_builder.py`)

**Purpose**: GUI for creating and configuring correlation pipelines.

**Responsibilities**:
- Create/edit pipeline configurations
- Add/remove feathers (data sources)
- Configure wings (correlation rules)
- Set engine type (time-based or identity-based)
- Configure filters (time period, identity patterns)
- Save/load pipeline configurations

**Key Classes**:
- `PipelineBuilderWidget`: Main widget for pipeline configuration

**Outputs**:
- `PipelineConfig` object containing all pipeline settings

---

## 2. Pipeline Executor (`pipeline/pipeline_executor.py`)

**Purpose**: Orchestrates the execution of correlation pipelines.

**Responsibilities**:
- Load pipeline configuration
- Create appropriate correlation engine via `EngineSelector`
- Execute wings (correlation rules) against feathers
- Collect results from engine
- Save results to database via `ResultsDatabase`
- Generate JSON summaries

**Key Classes**:
- `PipelineExecutor`: Main executor class

**Flow**:
```
1. Load PipelineConfig
2. Create FilterConfig from pipeline settings
3. Use EngineSelector to create appropriate engine
4. For each wing:
   a. Resolve feather database paths
   b. Call engine.execute_wing(wing, feather_paths)
   c. Collect CorrelationResult
5. Call _generate_report() to save to database
6. Return execution summary
```

**Key Method**: `_generate_report()`
- Creates `ResultsDatabase` instance
- Calls `db.save_execution()` with all results
- Handles streaming mode results (already in DB)

---

## 3. Engine Selector (`engine/engine_selector.py`)

**Purpose**: Factory for creating correlation engine instances.

**Responsibilities**:
- Create engine based on type string
- Provide metadata about available engines
- Validate engine types

**Key Classes**:
- `EngineType`: Constants for engine types
- `EngineSelector`: Factory class with static methods

**Engine Types**:
| Type | Class | Complexity | Best For | Default |
|------|-------|------------|----------|---------|
| `identity_based` | `IdentityBasedEngineAdapter` | **O(N log N)** | Identity tracking & filtering | **Yes** |
| `time_based`     | `TimeWindowScanningEngine`   | **O(N log N)** | Time-bucketed temporal analysis | No |

Both engines share the same asymptotic complexity. Choose by *question*
(time-bucketed vs identity-bucketed), not by dataset size.

---

## 4. Base Engine (`engine/base_engine.py`)

**Purpose**: Abstract base class defining the engine interface.

**Key Classes**:
- `EngineMetadata`: Dataclass describing engine capabilities
- `FilterConfig`: Dataclass for filter settings
- `BaseCorrelationEngine`: Abstract base class

**Required Methods** (must be implemented by engines):
```python
@abstractmethod
def execute(self, wing_configs: List[Any]) -> Dict[str, Any]

@abstractmethod
def get_results(self) -> Any

@abstractmethod
def get_statistics(self) -> Dict[str, Any]

@property
@abstractmethod
def metadata(self) -> EngineMetadata
```

**Provided Methods** (common implementations):
- `apply_time_period_filter()`: Filter records by time range
- `_parse_timestamp()`: Parse various timestamp formats

---

## 5. Identity Correlation Engine (`engine/identity_correlation_engine.py`)

**Purpose**: Implements identity-first correlation with temporal anchors.

**Key Classes**:
- `IdentityCorrelationEngine`: Core correlation logic
- `IdentityBasedEngineAdapter`: Adapter implementing `BaseCorrelationEngine`

**Algorithm**:
```
1. Extract identities from all records
   - Use field patterns (name, path, hash)
   - Normalize identity keys
   - Group records by identity

2. For each identity:
   - Sort evidence by timestamp
   - Create temporal anchors (clusters)
   - Classify evidence (primary/secondary/supporting)

**Identity Case-Sensitivity**:
The `IdentityRegistry` manages identity keys with specific case-sensitivity rules based on the identity type. Identity keys are case-sensitive for types defined in `_CASE_SENSITIVE_IDENTITY_TYPES` (e.g., SIDs, Hashes, and POSIX paths), while Windows-style paths and usernames are handled case-insensitively to ensure accurate grouping across different forensic artifacts.

3. Convert to CorrelationMatch objects
   - One match per anchor
   - Include feather_records from each source
```

**Streaming Mode** (for large datasets > 5000 anchors):
```
1. Create StreamingMatchWriter
2. Create result record with execution_id=0 (placeholder)
3. Write matches directly to database
4. Later, save_result() updates execution_id
```

**Key Fields for Identity Extraction**:
- Name fields: `executable_name`, `app_name`, `fn_filename`, `Source`, etc.
- Path fields: `app_path`, `Local_Path`, `reconstructed_path`, etc.
- Hash fields: `sha256`, `md5`, `Hashes`, etc.

---

## 6. Correlation Result (`engine/correlation_result.py`)

**Purpose**: Data structures for storing correlation results.

**Key Classes**:

### `CorrelationMatch`
Represents a single correlation match:
```python
@dataclass
class CorrelationMatch:
    match_id: str              # Unique identifier
    timestamp: str             # Central timestamp
    feather_records: Dict      # feather_id -> record data
    match_score: float         # 0.0 to 1.0
    feather_count: int         # Number of feathers matched
    time_spread_seconds: float # Time range of match
    anchor_feather_id: str     # Primary feather
    anchor_artifact_type: str  # Artifact type
    matched_application: str   # Application name
    matched_file_path: str     # File path
    weighted_score: Dict       # Weighted scoring data
    semantic_data: Dict        # Identity metadata
```

### `CorrelationResult`
Represents results from executing a wing:
```python
@dataclass
class CorrelationResult:
    wing_id: str
    wing_name: str
    matches: List[CorrelationMatch]
    total_matches: int
    feathers_processed: int
    feather_metadata: Dict     # feather_id -> metadata
    
    # Streaming support
    streaming_mode: bool
    _result_id: int            # Database result_id (for streaming)
```

**Streaming Mode Methods**:
- `enable_streaming(db_writer, result_id)`: Enable streaming to database
- `add_match(match)`: Add match (streams if enabled)
- `finalize_streaming()`: Flush and close writer

---

## 7. Database Persistence (`engine/database_persistence.py`)

**Purpose**: SQLite storage for correlation results.

**Key Classes**:

### `StreamingMatchWriter`
Efficient batch writer for large result sets:
```python
class StreamingMatchWriter:
    def create_result(...) -> int    # Create result record, return result_id
    def write_match(result_id, match) # Add match to batch
    def flush()                       # Write batch to database
    def update_result_count(...)      # Update final counts
```

### `ResultsDatabase`
Main database interface:
```python
class ResultsDatabase:
    def save_execution(...) -> int   # Save execution + results
    def save_result(execution_id, result)  # Save single result
    def get_execution_results(execution_id) -> List[Dict]
    def get_matches(result_id) -> List[Dict]
    def get_match_details(match_id) -> Dict
```

**Database Schema**:
```sql
-- Pipeline executions
executions (
    execution_id, pipeline_name, execution_time,
    total_wings, total_matches, engine_type, ...
)

-- Wing results
results (
    result_id, execution_id, wing_id, wing_name,
    total_matches, feathers_processed, ...
)

-- Individual matches
matches (
    match_id, result_id, timestamp, match_score,
    feather_count, feather_records (JSON), ...
)

-- Feather metadata
feather_metadata (
    result_id, feather_id, artifact_type, total_records
)
```

**Streaming Mode Handling**:
When `save_result()` detects a streamed result (`_result_id > 0`):
1. Updates existing result record with correct `execution_id`
2. Skips saving matches (already in database)
3. Updates feather metadata

---

## 8. Results Viewer (`gui/results_viewer.py`)

**Purpose**: GUI for viewing and filtering correlation results.

**Key Classes**:
- `ResultsTableWidget`: Table displaying matches
- `MatchDetailViewer`: Detail panel for selected match
- `FilterPanelWidget`: Filter controls
- `DynamicResultsTabWidget`: Tab container for wing results

**Loading Flow**:
```
1. Check for pipeline_summary.json
2. If results truncated or full_results_in_database:
   a. Load from SQLite via _load_results_from_database()
3. Else:
   a. Load from JSON files via CorrelationResult.load_from_file()
4. Create tabs for each wing
5. For identity-based results, use IdentityResultsView
```

---

## 9. Identity Results View (`gui/identity_results_view.py`)

**Purpose**: Specialized view for identity-based correlation results.

**Features**:
- Groups matches by identity
- Shows identity hierarchy (Identity → Sub-Identity → Anchor → Evidence)
- Displays feather contribution per identity
- Timeline visualization
- **Cascade expand on Sub-Identity click**: clicking a Sub-Identity row opens it AND each of its Anchor children in one go, so the underlying evidence rows surface without a second click. Implemented in `_on_item_clicked` via `_set_subtree_expanded(item, expanded=True, max_depth=2)`.

**Key Classes**:
- `IdentityResultsView`: Main widget
- `IdentityTreeWidget`: Tree view of identities
- `AnchorDetailWidget`: Details for selected anchor

---

## 10. Time-Based Results View (`gui/timebased_results_viewer.py`)

**Purpose**: Specialized view for time-window correlation results — the complement to the Identity view.

**Tree shape**: `Time Window → Identity → Sub-Identity → Anchor → Evidence`. The user-adjustable window size (default 3 hours) drives the top-level grouping; identities within a window are clustered chronologically.

**Features**:
- Pagination (100 windows/page)
- Dynamic re-grouping when window size changes
- Shares the semantic-search utility with the Identity view (`_search_semantic_data`)
- **Cascade expand on Sub-Identity click**, identical to the Identity view

**Hosted by**: `DynamicResultsTabWidget` in `results_viewer.py`, added as a dynamic tab.

**Key Classes**:
- `TimeBasedResultsViewer`: Main widget

---

## 10a. File and program links (`engine/file_links.py`, `gui/file_app_map.py`)

**Purpose**: search a file and see every program that read or changed it (or a program and its files), and the Application story map of one of them in a window of its own.

**Built** after the Wings, by the Identity engine (`IdentityBasedEngineAdapter.build_file_links(artifacts_dir)`, called from `PipelineExecutor._build_file_links`; a Time-Window run builds the same) into the run's `correlation_results.db`. A rebuild adds only new rows (no time is stored as `''`, never NULL, so the UNIQUE keys hold). Each case database's mtime and size (its sources and everything `case_rules` reads: `partition_analysis.db`, `amcache.db`, `authenticode.db`) are kept in `file_app_meta`: an unchanged case is not read again. The case's rules are computed first and always compared (while `RULE_DBS` - `prefetch_data.db`, `partition_analysis.db`, `registry_data.db`, `amcache.db`, `authenticode.db` - keep their mtime and size, the stored ones are used and `case_rules` is not run, unless they were `case_rules`' fallback (an unreadable case) or another path reading's `RULES_VERSION` made them); other rules or another `BUILD_VERSION` is another key space, so the derived tables (`file_app_links`, `_runs`, `_changes`, `_subjects`) are dropped and built again. The run's Cancel is checked between sources. Trailing dots and spaces are decided by the reader (`file_key(..., source=)`): the Jump List/LNK, MRU and Office readers drop them; Prefetch, SRUM and the MFT/USN correlator never do (a live case's Prefetch writes `\VOLUME{serial}` as `C:\...`); a typed query goes by the path's form, and a typed or opened path with a segment ending in a dot or a space also tries the unstripped key: when the case knows both files, both are listed, the dotted one first, and it is the one opened. Paths are placed through the case's own volume map (`path_geometry`, the case's placed volumes), never the analysing machine's.

- **Proven links** (`file_app_links`, `link_kind = 'proven'`): one record names both the program and the file: Prefetch resources (`prefetch`), Jump Lists by AppID (`jumplist`), Office recent files with their `[T]` time (`office_mru`), Office trusted documents (`office_trust`), and the open/save dialog's last folder (`lastvisited_mru`, program and folder only).
- **Nearby links**: worked out when the map or search asks, from the stored run windows (`file_app_runs`: Prefetch runs, SRUM App Timeline spans) and file changes (`file_app_changes`, from `mft_usn_correlated`). Their words are exactly "changed while X ran"; they are never proof. A Prefetch run has no end: with no time window it reaches `file_links_prefetch_run_reach_minutes` past its start (Settings, General; 10 by default); with a window it reaches the window's end or that reach, whichever comes first. A window is `[start, end)`, as the Time-Window engine's are. A SRUM span over 24 hours is bogus: counted as `long_spans` in the build's stats and never used. Each file's changes are swept against the runs that can hold them (no range driven by the longest span).
- **The search** (`FileAppSearchView`) runs on a worker thread (a newer search discards an older result) and fills its table in steps. It lists at most `SEARCH_LIMIT` (200) subjects and `TOTAL_LINK_LIMIT` links; past that a subject is listed with its links on demand (its map reads them). Every cap hit (`SEARCH_LIMIT`, `NEARBY_LIMIT`, `TOTAL_LINK_LIMIT`, `CHANGE_LIMIT`) is said in the view. Every GUI-thread read of the results database waits `BUSY_TIMEOUT_SECONDS` (3 s) for another run's lock; the build, off the GUI thread, waits `BUILD_BUSY_TIMEOUT_SECONDS` (30 s) on every connection it opens to it and on the case databases it reads (`_open_ro(path, timeout=...)`). Only "no such table" reads as not built, so a locked database is said to be busy ("The case's results are busy (another run is writing them); search again in a moment.") in the search, in the map window's counts line and by the Identity and Time-Window results' map openers, never "no links yet" or "0 proven". The search view built under a lock reads the results once (the names), says it is busy and reads nothing more on the GUI thread; the case's names left unread are read by the next search before it searches. A case database still held past the build's wait is skipped and counted in the build's stats (`busy`); its state is not stored, so the next build of the unchanged case is not skipped and reads it (the case's names, when unread, keep the last build's only when it read this very case folder, otherwise none are stored). A results database the build creates is WAL, and the next build that writes an older rollback-journal one switches it to WAL (a failed switch is ignored).
- **The map pop-up** (`FileAppMapWindow`): its own OS window (never a tab), one live window for the whole app, raised again (another results database closes it and opens a new one). Subject in the centre; a satellite whose first link is at or before the median first time on the left, later ones on the right; a time strip under it; proven links solid green, nearby links dashed grey and labelled. Each satellite's link labels sit in a label column at its own row; the curves start at that column's outer edge with a short straight lead-in, so no curve crosses a label. A proven label says its source in a few words ("loaded when it ran (Prefetch)", "in its Jump List", "in its recent files", "trusted it", "its save dialog's folder"); a nearby one "changed while X ran", where only X may be elided; the full words are in the tooltips, the evidence and `map_model()`. A satellite box's detail is one line, "N proven · N nearby · first MM-DD HH:MM". A map that fits whole at 0.6 or more opens fitted (on open and on every time-window change); a bigger one opens at 0.8, the rest scrolled, centred on the centre box; **Fit all** shows the whole scene, however small, until the user zooms (Ctrl and the wheel) or the time window changes. At most `MAP_NODE_CAP` (16) boxes: satellites with proven links first, the rest gathered in one "+N programs" (or "+N files") box that holds their links; the counts are the subject's true ones. With no window the pickers are off and read "every time"; tick the box (the pickers open on the links' span, the end one second past the last link), choose a start and an end, and Apply to redraw with only the links inside the window, which is written on the map. A click on a node or a link lists its evidence rows (`Source`, `Database`, `Table`, `Row`, `Time`, `Link`; filled in steps, `EVIDENCE_ROW_CAP` at most, a cap hit said) and the selected row's record. Every shown text (labels, tooltips, title, notes, the record, the search cells) is masked with `behavioural_engine.mask_text` (profile folders in any separator form and the case's names; a segment right under the root's Users that ends the path is a profile, dot or not, unless it is `desktop.ini`, `ntuser.dat*`, `ntuser.ini`, `ntuser.pol`, `thumbs.db` or a common file type, its extension exact (`.exe`, `.dll`, `.ps1`, `.zip`, `.dat`, `.docx`, ...; `john.docherty` is a person); a UNC `\\server\share` is a root too, also as `\\?\UNC\server\share` and JSON-escaped, and so are the device forms `\\.\C:` and `\\?\GLOBALROOT\Device\HarddiskVolumeN`; privacy first, the words after it stay only when the case's names say where the name ends (the longest name it starts with), otherwise it is masked to the end of its run, before another path too, so `C:\Users\Alice Smith` never shows "Smith" and `C:\Users\bob was copied to D:\x` reads `C:\Users\<user> D:\x`). A map moved to another results database masks with that case's names. When the results are busy, opening the map, a new time window or a new subject says so in the counts line and keeps the last map (with none yet, the centre box alone, marked busy, with no path in it and no "No links"); after the first busy read the action reads nothing more, so it blocks at most one `BUSY_TIMEOUT_SECONDS`, and the case's names left unread are read by the next load before anything is shown.
- **Opened from** the Identity results (the **Files and programs** button, and a right-click on an identity) and the Time-Window results (a right-click on an identity: the programs of that identity, at that window; an identity that names a file opens that file's map). An identity name opens the program of that exact name first, then a substring match.

---

## 11. Configuration façade (`IntegratedConfigurationManager`)

**Purpose**: Single public entry point for case-level and scoring configuration. Replaces what used to be three separate public managers (`CaseConfigurationManager`, `CaseConfigurationFileManager`, `CaseSpecificConfigurationManager`) — those are now private services and reached only through this class.

**Import**:
```python
from correlation_engine.config import IntegratedConfigurationManager
```

**Surface** (selection):
- `m.case_files.*` — file-lifecycle ops for case configs (validate / repair / archive / compress / statistics)
- `m.case_specific.*` — per-case semantic mappings, scoring weights, metadata; CRUD + copy + backup + export/import
- `m.score_config_manager` — routes to the `ScoreConfigurationManager` singleton
- `m.load_case_specific_configuration(case_id)` / `m.save_case_specific_configuration(config)` — global+case merged view
- `m.validate_configuration(config)` — schema check
- `m.resolve_configuration_conflicts(...)` — multi-source reconciliation

**Sibling public classes** (orthogonal domains, kept separate):
- `ConfigManager` — Feather/Wing/Pipeline JSON artifact CRUD
- `PipelineConfigurationManager` — pipeline execution session state

See [docs/config/CONFIG_DOCUMENTATION.md](docs/config/CONFIG_DOCUMENTATION.md) for the full method inventory.

---

## Data Flow

### Execution Flow
```
User clicks "Execute" in Pipeline Builder
         │
         ▼
PipelineExecutor.execute()
         │
         ├─► EngineSelector.create_engine(engine_type)
         │            │
         │            ▼
         │   TimeBasedEngine OR IdentityBasedEngineAdapter
         │
         ├─► engine.execute_wing(wing, feather_paths)
         │            │
         │            ▼
         │   CorrelationResult (with matches)
         │   [If streaming: matches written to DB directly]
         │
         ▼
PipelineExecutor._generate_report()
         │
         ├─► ResultsDatabase.save_execution()
         │            │
         │            ▼
         │   save_result() for each result
         │   [If streamed: updates execution_id, skips match save]
         │
         ▼
Returns execution_id + summary
```

### Viewing Flow
```
User opens Results Viewer
         │
         ▼
DynamicResultsTabWidget.load_results(output_dir)
         │
         ├─► Check pipeline_summary.json for execution_id
         │
         ├─► If large/streamed results:
         │   │
         │   ▼
         │   _load_results_from_database(db_path, execution_id)
         │            │
         │            ├─► db.get_execution_results(execution_id)
         │            │
         │            ├─► For each result:
         │            │   db.get_matches(result_id)
         │            │   db.get_match_details(match_id)
         │            │
         │            ▼
         │   Create CorrelationResult objects
         │
         ├─► Else:
         │   │
         │   ▼
         │   CorrelationResult.load_from_file(json_path)
         │
         ▼
Create tabs (IdentityResultsView or standard view)
```

---

## Key Relationships

```
PipelineConfig ──────► PipelineExecutor
                              │
                              ▼
                       EngineSelector
                              │
              ┌───────────────┴───────────────┐
              ▼                               ▼
    TimeBasedEngine              IdentityBasedEngineAdapter
              │                               │
              └───────────┬───────────────────┘
                          ▼
                  CorrelationResult
                          │
              ┌───────────┴───────────┐
              ▼                       ▼
    In-Memory Matches         StreamingMatchWriter
              │                       │
              └───────────┬───────────┘
                          ▼
                  ResultsDatabase
                          │
                          ▼
                    SQLite DB
                          │
              ┌───────────┴───────────┐
              ▼                       ▼
       ResultsViewer          IdentityResultsView
```

---

## File Summary

| File | Purpose | Key Classes |
|------|---------|-------------|
| `pipeline_builder.py` | GUI for pipeline config | `PipelineBuilderWidget` |
| `pipeline_executor.py` | Execute pipelines | `PipelineExecutor` |
| `engine_selector.py` | Engine factory | `EngineSelector`, `EngineType` |
| `base_engine.py` | Engine interface | `BaseCorrelationEngine`, `FilterConfig` |
| `identity_based_engine_adapter.py` | Identity correlation adapter | `IdentityBasedEngineAdapter` |
| `identity_correlation_engine.py` | Identity correlation | `IdentityCorrelationEngine` |
| `time_based_engine.py` | Time correlation | `TimeBasedCorrelationEngine` |
| `correlation_result.py` | Result data structures | `CorrelationResult`, `CorrelationMatch` |
| `database_persistence.py` | SQLite storage | `ResultsDatabase`, `StreamingMatchWriter` |
| `results_viewer.py` | Results GUI orchestrator (the tab host) | `DynamicResultsTabWidget`, `FilterPanelWidget`, `MatchDetailViewer` |
| `results_tab_widget.py` | Tab container for the two viewers | `ResultsTabWidget` |
| `identity_results_view.py` | Identity-centric results tree (Sub-Identity → Anchor → Evidence) | `IdentityResultsView` |
| `timebased_results_viewer.py` | Time-window results tree (Window → Identity → Anchor → Evidence) | `TimeBasedResultsViewer` |
| `file_links.py` (engine) | File and program links: proven links, run windows and file changes into `correlation_results.db`; the search | `build_links`, `search`, `search_info`, `subject`, `file_key` |
| `file_app_map.py` (gui) | File and program search and the map pop-up (its own window) | `FileAppSearchView`, `FileAppMapWindow` |

---

## Streaming Mode (Large Datasets)

For datasets with > 5000 anchors, the identity engine uses streaming mode to avoid memory issues:

1. **During Execution**:
   - `StreamingMatchWriter` created
   - Result record created with `execution_id=0` (placeholder)
   - Matches written directly to database in batches
   - `CorrelationResult.matches` list stays empty

2. **During Report Generation**:
   - `save_result()` detects `_result_id > 0`
   - Updates existing result record with correct `execution_id`
   - Skips match saving (already in DB)

3. **During Viewing**:
   - Detects `full_results_in_database: true` in JSON
   - Loads from SQLite instead of JSON
   - Queries matches by `result_id`


---

## Component Integration

This section provides comprehensive diagrams and explanations showing how Feathers, Wings, Config, Pipeline, and Engines interact to form the complete correlation system.

### Complete Data Flow Diagram

```mermaid
graph TB
    subgraph "Data Sources"
        RawData[Raw Forensic Data<br/>CSV, JSON, SQLite]
    end
    
    subgraph "Feather Layer"
        FeatherBuilder[Feather Builder]
        FeatherDB[(Feather Database<br/>SQLite)]
        FeatherConfig[Feather Config<br/>JSON]
    end
    
    subgraph "Configuration Layer"
        WingConfig[Wing Config<br/>JSON/YAML]
        PipelineConfig[Pipeline Config<br/>JSON]
        SemanticMappings[Semantic Mappings]
    end
    
    subgraph "Execution Layer"
        PipelineExecutor[Pipeline Executor]
        EngineSelector[Engine Selector]
    end
    
    subgraph "Engine Layer"
        TimeEngine[Time-Based Engine]
        IdentityEngine[Identity-Based Engine]
    end
    
    subgraph "Results Layer"
        CorrelationResults[Correlation Results]
        ResultsDB[(Results Database<br/>SQLite)]
        ResultsViewer[Results Viewer GUI]
    end
    
    RawData -->|Transform| FeatherBuilder
    FeatherBuilder -->|Create| FeatherDB
    FeatherBuilder -->|Generate| FeatherConfig
    
    FeatherConfig -->|Reference| WingConfig
    WingConfig -->|Include| PipelineConfig
    SemanticMappings -->|Used by| WingConfig
    
    PipelineConfig -->|Load| PipelineExecutor
    PipelineExecutor -->|Create Engine| EngineSelector
    
    EngineSelector -->|Instantiate| TimeEngine
    EngineSelector -->|Instantiate| IdentityEngine
    
    FeatherDB -->|Load Records| TimeEngine
    FeatherDB -->|Load Records| IdentityEngine
    WingConfig -->|Correlation Rules| TimeEngine
    WingConfig -->|Correlation Rules| IdentityEngine
    
    TimeEngine -->|Generate| CorrelationResults
    IdentityEngine -->|Generate| CorrelationResults
    
    CorrelationResults -->|Save| ResultsDB
    ResultsDB -->|Load| ResultsViewer
    
    style FeatherDB fill:#87CEEB
    style ResultsDB fill:#87CEEB
    style TimeEngine fill:#FF6B6B
    style IdentityEngine fill:#4ECDC4
    style CorrelationResults fill:#C7CEEA
```

### Component Interaction Sequence

```mermaid
sequenceDiagram
    participant User
    participant Pipeline as Pipeline Executor
    participant Selector as Engine Selector
    participant Engine as Correlation Engine
    participant Feather as Feather Database
    participant Results as Results Database
    
    User->>Pipeline: Execute Pipeline
    activate Pipeline
    
    Pipeline->>Pipeline: Load Pipeline Config
    Pipeline->>Pipeline: Load Wing Configs
    
    Pipeline->>Selector: Create Engine(engine_type, filters)
    activate Selector
    Selector->>Engine: Instantiate Engine
    Selector-->>Pipeline: Return Engine Instance
    deactivate Selector
    
    loop For Each Wing
        Pipeline->>Engine: Execute Wing(wing, feather_paths)
        activate Engine
        
        loop For Each Feather
            Engine->>Feather: Load Records
            Feather-->>Engine: Return Records
        end
        
        Engine->>Engine: Apply Filters
        Engine->>Engine: Extract Identities / Collect Anchors
        Engine->>Engine: Create Temporal Clusters
        Engine->>Engine: Generate Matches
        
        Engine-->>Pipeline: Return CorrelationResult
        deactivate Engine
        
        Pipeline->>Results: Save Result
    end
    
    Pipeline-->>User: Return Execution Summary
    deactivate Pipeline
```

### How Feather Configurations Affect Engines

**Feather Configuration Structure**:
```json
{
  "feather_id": "prefetch",
  "artifact_type": "Prefetch",
  "database_path": "path/to/prefetch.db",
  "field_mappings": {
    "timestamp": "last_executed",
    "application": "executable_name",
    "path": "path"
  }
}
```

**Impact on Engines**:

1. **Field Mappings** → Engine knows which fields contain identity/timestamp data
2. **Artifact Type** → Engine uses artifact-specific extraction patterns
3. **Database Path** → Engine loads records from correct location
4. **Metadata** → Engine uses for anchor priority and scoring

**Example**:
```python
# Feather config specifies artifact type
feather_config = {
    "artifact_type": "Prefetch"
}

# Identity Engine uses artifact-specific mappings
if artifact_type == "Prefetch":
    name_fields = ["executable_name", "filename"]
    path_fields = ["path", "file_path"]
```

### How Wing Configurations Control Correlation

**Wing Configuration Structure**:
```json
{
  "wing_id": "execution-proof",
  "wing_name": "Execution Proof",
  "correlation_rules": {
    "time_window_minutes": 5,
    "minimum_matches": 2,
    "anchor_priority": ["Prefetch", "SRUM", "AmCache"]
  },
  "feathers": [
    {
      "feather_id": "prefetch",
      "feather_config_name": "prefetch_config",
      "weight": 0.4
    }
  ]
}
```

**Impact on Engines**:

1. **time_window_minutes** → Defines temporal proximity threshold
2. **minimum_matches** → Filters weak correlations
3. **anchor_priority** → Determines which artifacts are preferred as anchors
4. **feather weights** → Affects confidence scoring (Time-Based Engine)
5. **feather selection** → Determines which data sources are correlated

**Example**:
```python
# Wing specifies time window
time_window = wing.correlation_rules.time_window_minutes  # 5 minutes

# Engine uses this to cluster evidence
if (evidence.timestamp - anchor.start_time).total_seconds() / 60 <= time_window:
    anchor.add_evidence(evidence)
```

### How Pipeline Configurations Orchestrate Workflow

**Pipeline Configuration Structure**:
```json
{
  "pipeline_name": "Investigation Pipeline",
  "engine_type": "identity_based",
  "output_directory": "output/results",
  "wings": [
    {"wing_id": "execution-proof"},
    {"wing_id": "file-access"}
  ],
  "feathers": [
    {"feather_id": "prefetch", "database_path": "..."},
    {"feather_id": "srum", "database_path": "..."}
  ],
  "filters": {
    "time_period_start": "2024-01-01T00:00:00",
    "time_period_end": "2024-12-31T23:59:59",
    "identity_filters": ["chrome.exe", "firefox.exe"]
  }
}
```

**Impact on Execution**:

1. **engine_type** → Determines which engine is created
2. **wings** → Defines correlation rules to execute
3. **feathers** → Specifies data sources and their locations
4. **filters** → Applies global filtering before correlation
5. **output_directory** → Determines where results are saved

**Execution Flow**:
```python
# Pipeline Executor orchestrates everything
pipeline = PipelineExecutor(pipeline_config)

# 1. Create engine based on config
engine = EngineSelector.create_engine(
    config=pipeline_config,
    engine_type=pipeline_config.engine_type,
    filters=pipeline_config.filters
)

# 2. Execute each wing
for wing_config in pipeline_config.wings:
    wing = load_wing(wing_config)
    result = engine.execute_wing(wing, pipeline_config.feathers)
    save_result(result, pipeline_config.output_directory)
```

### Component Dependency Diagram

```mermaid
graph LR
    subgraph "Foundation Layer"
        Config[Config Management]
        DataStructures[Data Structures]
    end
    
    subgraph "Data Layer"
        Feather[Feather System]
    end
    
    subgraph "Rules Layer"
        Wings[Wings System]
    end
    
    subgraph "Engine Layer"
        BaseEngine[Base Engine]
        TimeEngine[Time-Based Engine]
        IdentityEngine[Identity-Based Engine]
        EngineSelector[Engine Selector]
    end
    
    subgraph "Orchestration Layer"
        Pipeline[Pipeline Executor]
    end
    
    subgraph "Presentation Layer"
        GUI[GUI Components]
    end
    
    Feather --> Config
    Wings --> Config
    
    BaseEngine --> DataStructures
    TimeEngine --> BaseEngine
    TimeEngine --> Feather
    TimeEngine --> Wings
    IdentityEngine --> BaseEngine
    IdentityEngine --> Feather
    IdentityEngine --> Wings
    EngineSelector --> TimeEngine
    EngineSelector --> IdentityEngine
    
    Pipeline --> EngineSelector
    Pipeline --> Wings
    Pipeline --> Config
    
    GUI --> Pipeline
    GUI --> Config
    
    style Config fill:#FFE4B5
    style BaseEngine fill:#95E1D3
    style TimeEngine fill:#FF6B6B
    style IdentityEngine fill:#4ECDC4
    style Pipeline fill:#DDA0DD
```

### Impact of Schema Changes

#### Feather Schema Changes

**Scenario**: Adding a new field to a feather database

**Impact**:
1. **Feather Config** → Update field mappings if new field is important
2. **Wing Config** → No change required (uses feather_id reference)
3. **Engine** → Automatically picks up new field in records
4. **Identity Engine** → May improve extraction if field contains identity info

**Example**:
```sql
-- Add new field to feather
ALTER TABLE prefetch_data ADD COLUMN file_size INTEGER;

-- Update feather config (optional)
{
  "field_mappings": {
    "size": "file_size"  // Map new field
  }
}

-- Engine automatically includes in records
record = {
    "executable_name": "chrome.exe",
    "file_size": 1024000  // New field available
}
```

#### Wing Configuration Changes

**Scenario**: Changing time window in wing

**Impact**:
1. **Pipeline** → No change required
2. **Engine** → Uses new time window for correlation
3. **Results** → Different matches found (wider/narrower window)
4. **Feathers** → No change required

**Example**:
```json
// Before
"correlation_rules": {
  "time_window_minutes": 5
}

// After
"correlation_rules": {
  "time_window_minutes": 10  // Wider window = more matches
}
```

---

## Wing vs Feather: Key Differences

This section clarifies the distinction between Wings and Feathers, two fundamental concepts that are often confused.

### Comparison Table

| Aspect | Feather | Wing |
|--------|---------|------|
| **Purpose** | Data storage | Correlation rules |
| **Format** | SQLite database | JSON/YAML configuration |
| **Contains** | Normalized forensic records | Correlation parameters |
| **Created By** | Feather Builder | Wings Creator / Manual |
| **Used By** | Correlation Engines | Pipeline Executor |
| **Lifecycle** | Created once per artifact | Reusable across cases |
| **Size** | Large (MB-GB) | Small (KB) |
| **Content** | Actual data | Metadata and rules |

### Feather Database Structure

**Purpose**: Store normalized forensic artifact data in a queryable format

**SQLite Schema**:
```sql
-- Feather metadata table
CREATE TABLE feather_metadata (
    feather_id TEXT PRIMARY KEY,
    artifact_type TEXT,
    source_file TEXT,
    record_count INTEGER,
    created_timestamp TEXT
);

-- Artifact data table (structure varies by artifact type)
CREATE TABLE prefetch_data (
    row_id INTEGER PRIMARY KEY,
    executable_name TEXT,
    path TEXT,
    last_executed TEXT,
    run_count INTEGER,
    hash TEXT,
    -- ... artifact-specific fields
);

-- Indexes for performance
CREATE INDEX idx_timestamp ON prefetch_data(last_executed);
CREATE INDEX idx_name ON prefetch_data(executable_name);
```

**Example Feather Database**:
```
prefetch.db (SQLite)
├── feather_metadata (1 row)
│   └── feather_id: "prefetch"
│       artifact_type: "Prefetch"
│       record_count: 500
├── prefetch_data (500 rows)
│   ├── row_id: 1, executable_name: "CHROME.EXE", last_executed: "2024-01-15 10:30:00"
│   ├── row_id: 2, executable_name: "FIREFOX.EXE", last_executed: "2024-01-15 10:32:00"
│   └── ...
└── Indexes
```

### Wing Configuration Format

**Purpose**: Define correlation rules and feather relationships

**JSON Structure**:
```json
{
  "wing_id": "execution-proof",
  "wing_name": "Execution Proof",
  "description": "Correlate execution artifacts to prove program execution",
  "correlation_rules": {
    "time_window_minutes": 5,
    "minimum_matches": 2,
    "anchor_priority": ["Prefetch", "SRUM", "AmCache"]
  },
  "feathers": [
    {
      "feather_id": "prefetch",
      "feather_config_name": "prefetch_config",
      "artifact_type": "Prefetch",
      "weight": 0.4,
      "required": true
    },
    {
      "feather_id": "shimcache",
      "feather_config_name": "shimcache_config",
      "artifact_type": "ShimCache",
      "weight": 0.3,
      "required": false
    }
  ]
}
```

### Relationship Flow Diagram

```mermaid
graph TB
    subgraph "Data Creation"
        RawArtifact[Raw Artifact<br/>Prefetch Files]
        FeatherBuilder[Feather Builder]
        FeatherDB[(Feather Database<br/>prefetch.db)]
    end
    
    subgraph "Configuration"
        FeatherConfig[Feather Config<br/>prefetch_config.json]
        WingConfig[Wing Config<br/>execution-proof.json]
        PipelineConfig[Pipeline Config<br/>investigation.json]
    end
    
    subgraph "Execution"
        Pipeline[Pipeline Executor]
        Engine[Correlation Engine]
    end
    
    RawArtifact -->|Transform| FeatherBuilder
    FeatherBuilder -->|Create| FeatherDB
    FeatherBuilder -->|Generate| FeatherConfig
    
    FeatherConfig -->|Referenced by| WingConfig
    WingConfig -->|Included in| PipelineConfig
    
    PipelineConfig -->|Load| Pipeline
    Pipeline -->|Read Wing| WingConfig
    WingConfig -->|Specifies| FeatherDB
    Pipeline -->|Create| Engine
    FeatherDB -->|Load Data| Engine
    WingConfig -->|Correlation Rules| Engine
    
    style FeatherDB fill:#87CEEB
    style WingConfig fill:#98FB98
    style Engine fill:#FF6B6B
```

### How Pipeline Reads Wing Configs

**Step-by-Step Process**:

1. **Pipeline Loads Configuration**
   ```python
   pipeline_config = load_pipeline_config("investigation.json")
   # Contains: engine_type, wings[], feathers[]
   ```

2. **Pipeline Reads Wing Configs**
   ```python
   for wing_ref in pipeline_config.wings:
       wing = load_wing(wing_ref.wing_id)
       # Wing contains: correlation_rules, feathers[]
   ```

3. **Pipeline Resolves Feather Databases**
   ```python
   for feather_spec in wing.feathers:
       # Get database path from pipeline config
       db_path = pipeline_config.get_feather_path(feather_spec.feather_id)
       feather_paths[feather_spec.feather_id] = db_path
   ```

4. **Pipeline Executes Wing**
   ```python
   result = engine.execute_wing(wing, feather_paths)
   ```

### How Engine Uses Wing Correlation Rules

**Wing Rules → Engine Behavior**:

```python
# Wing specifies correlation rules
wing.correlation_rules = {
    "time_window_minutes": 5,
    "minimum_matches": 2,
    "anchor_priority": ["Prefetch", "SRUM"]
}

# Time-Based Engine uses rules
for anchor in anchors:
    # Use time window
    matches = find_records_within_window(
        anchor.timestamp,
        time_window=wing.correlation_rules.time_window_minutes
    )
    
    # Check minimum matches
    if len(matches) >= wing.correlation_rules.minimum_matches:
        create_correlation_match(anchor, matches)

# Identity-Based Engine uses rules
for identity in identities:
    # Use time window for anchor clustering
    anchors = cluster_by_time_window(
        identity.evidence,
        time_window=wing.correlation_rules.time_window_minutes
    )
```

### How Feather Metadata Affects Identity Extraction

**Feather Metadata → Identity Engine**:

```python
# Feather metadata includes artifact type
feather_metadata = {
    "feather_id": "prefetch",
    "artifact_type": "Prefetch"
}

# Identity Engine uses artifact type for field mapping
if artifact_type == "Prefetch":
    # Use Prefetch-specific field patterns
    name_fields = ["executable_name", "filename"]
    path_fields = ["path", "file_path"]
    hash_fields = ["hash", "prefetch_hash"]
elif artifact_type == "SRUM":
    # Use SRUM-specific field patterns
    name_fields = ["app_name", "application"]
    path_fields = ["app_path", "ExePath"]
    hash_fields = []

# Extract identity using artifact-specific patterns
identity = extract_identity(record, name_fields, path_fields, hash_fields)
```

### Concrete Example

**Scenario**: Correlating Prefetch and ShimCache artifacts

**1. Feather Databases**:
```
prefetch.db:
  - Table: prefetch_data
  - Records: 500 rows
  - Fields: executable_name, path, last_executed, hash

shimcache.db:
  - Table: shimcache_data
  - Records: 2000 rows
  - Fields: filename, path, last_modified, entry_hash
```

**2. Feather Configs**:
```json
// prefetch_config.json
{
  "feather_id": "prefetch",
  "artifact_type": "Prefetch",
  "database_path": "prefetch.db"
}

// shimcache_config.json
{
  "feather_id": "shimcache",
  "artifact_type": "ShimCache",
  "database_path": "shimcache.db"
}
```

**3. Wing Config**:
```json
// execution-proof.json
{
  "wing_id": "execution-proof",
  "correlation_rules": {
    "time_window_minutes": 5,
    "minimum_matches": 1
  },
  "feathers": [
    {"feather_id": "prefetch", "feather_config_name": "prefetch_config"},
    {"feather_id": "shimcache", "feather_config_name": "shimcache_config"}
  ]
}
```

**4. Pipeline Config**:
```json
// investigation.json
{
  "pipeline_name": "Investigation",
  "engine_type": "identity_based",
  "wings": [
    {"wing_id": "execution-proof"}
  ],
  "feathers": [
    {"feather_id": "prefetch", "database_path": "data/prefetch.db"},
    {"feather_id": "shimcache", "database_path": "data/shimcache.db"}
  ]
}
```

**5. Execution Flow**:
```
Pipeline Executor
  ↓ Load pipeline config
  ↓ Load wing: execution-proof
  ↓ Resolve feather paths: prefetch.db, shimcache.db
  ↓ Create Identity-Based Engine
  ↓ Execute wing
    ↓ Load records from prefetch.db (500 records)
    ↓ Load records from shimcache.db (2000 records)
    ↓ Extract identities (e.g., "chrome.exe")
    ↓ Cluster by time window (5 minutes)
    ↓ Create correlation matches
  ↓ Save results
```

**6. Result**:
```
Identity: chrome.exe
  Anchor 1 (2024-01-15 10:30:00):
    - prefetch: CHROME.EXE executed at 10:30:00
    - shimcache: chrome.exe modified at 10:32:00
  Anchor 2 (2024-01-15 14:45:00):
    - prefetch: CHROME.EXE executed at 14:45:00
    - shimcache: chrome.exe modified at 14:47:00
```

---

## 12. Reliability and Robustness

The Crow-eye Correlation Engine implements several measures to ensure data integrity and system stability:

- **Atomic Configuration Saving**: All configuration updates (feathers, wings, pipelines) use atomic file operations via `os.replace`. This prevents configuration corruption during power failures or crashes on both POSIX and Windows systems.
- **Specific Exception Handling**: The codebase has eliminated bare `except:` clauses in favor of specific exception handling (e.g., `except sqlite3.Error`, `except ValueError`). This ensures that critical system errors (like `KeyboardInterrupt` or `MemoryError`) are not accidentally suppressed.
- **Resource Management**: All database connections and file handles are managed using `try...finally` blocks or context managers. Specifically, all temporary database connections are safely wrapped in `try...finally: conn.close()` blocks to prevent resource leaks during long-running correlation tasks.
- **Resilient Timestamp Parsing**: All engines now delegate timestamp parsing to `ResilientTimestampParser`. This centralized component provides consistent, robust parsing across a wide variety of forensic timestamp formats (FILETIME, Unix, ISO, etc.) with built-in validation.

---

## 13. Logging & Output

The engine uses a tiered approach to communication:

- **Internal Logic Logging**: All internal state changes, errors, and debugging information are recorded using the standard Python `logging` module. This allows for fine-grained control over log levels and persistent logging to files.
- **Real-time User Feedback**: Progress updates, SQL semantic phase notifications (e.g., `[Progress]`, `[SQL Semantic]`), and immediate status reports use `print()` statements. This ensures that the user receives immediate, non-buffered feedback in the console or GUI during long-running operations.

---

## 14. Centralized Score Configuration

**Authoritative Source**: `CentralizedScoreConfig` (`config/centralized_score_config.py`)

**Purpose**: Single source of truth for all score-interpretation thresholds, penalties, bonuses, and tier weights across the engine and UI. By centralizing these values, Crow-eye ensures consistent behavior between the correlation engines, wings, and GUI components. Previous versions of the codebase had duplicated default values in `wings/core/wing_model.py`, `integration/default_wings`, and `config/config_manager.py`. `CentralizedScoreConfig` is now the ONLY authoritative source. Any new engines, wings, or integrations MUST compute or reference their default thresholds and weights from `CentralizedScoreConfig` to ensure consistent forensic analysis.
