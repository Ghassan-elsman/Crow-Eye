"""
Identity-Based Engine Adapter

Adapter that wraps the IdentityCorrelationEngine to provide BaseCorrelationEngine interface
and integrates semantic mapping, weighted scoring, and progress tracking systems.
"""

import logging
import uuid
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple

from .base_engine import BaseCorrelationEngine, EngineMetadata, FilterConfig
from .identity_correlation_engine import IdentityCorrelationEngine
from .identity_grouping import sub_identity_key
from .anchor_choice import choose_anchor
from .correlation_result import CorrelationResult, CorrelationMatch
from .weighted_scoring import WeightedScoringEngine
from .progress_tracking import ProgressTracker, ProgressListener, ProgressEvent, ProgressEventType, CorrelationProgressReporter, CorrelationStallMonitor, CorrelationStallException, OperationCancelledException
from .progress_tracking import WINDOW_PROGRESS_THROTTLE_S
from sys import intern
from ..integration.semantic_mapping_integration import SemanticMappingIntegration, SemanticMappingStats
from ..integration.weighted_scoring_integration import WeightedScoringIntegration
from ..config.identifier_extraction_config import WingsConfig

logger = logging.getLogger(__name__)

_COPY_SUFFIX = None


def _feathers_of_match(feather_records_json):
    """The feather ids one stored match draws on (its feather_records keys).

    A trailing `_<n>` copy suffix is dropped and nothing else. The count used
    to keep only the text before the FIRST underscore, so `mft_usn`,
    `security_logs`, `amcache_app` and every other underscored feather counted
    under a name no feather has - their "matches created" read 0 and they
    were missing from the Matches by Feather chart."""
    global _COPY_SUFFIX
    if not feather_records_json:
        return ()
    try:
        import json
        keys = json.loads(feather_records_json).keys()
    except (ValueError, TypeError, AttributeError):
        return ()
    if _COPY_SUFFIX is None:
        import re
        _COPY_SUFFIX = re.compile(r"_\d+$")
    return {_COPY_SUFFIX.sub("", k) for k in keys}

# Rows read per batch while a feather streams (memory stays flat, cancel and
# progress get a chance between batches).
_FETCH_BATCH = 5000

# The run's progress bar (D152-CEBAR). The log keeps its own cadence (a line
# every 2 s while a feather loads, every 1 s while identities correlate); the
# bar is told more often: every _BAR_EVERY_S, or every read batch when a batch
# takes longer. ProgressTracker passes at most one WINDOW_PROGRESS event per
# WINDOW_PROGRESS_THROTTLE_S (250 ms) and drops the rest, so this is set just
# over it - none is made only to be dropped - and the bar hears about the run
# about every 0.27 s. The phase's last N/N always passes.
_BAR_EVERY_S = WINDOW_PROGRESS_THROTTLE_S + 0.02
# How one wing's work is split on the bar: reading the feathers (shared between
# them by file size - their row counts are only known as each is opened, and
# counting them up front would read every feather twice), then correlating the
# identities they hold. A fixed estimate, measured on the synthetic bar harness
# (scratch, D152-CEBAR): reading took ~20% of an identity wing's time (10 s of
# 49 s), correlating the rest.
_LOAD_SHARE = 0.2
# A big first read is most of its wing (D152-CEBAR4: 5.6M MFT/USN rows took
# 7-8 min of the wing and moved the bar 1%): above _LOAD_SHARE_FROM bytes
# of feather not read before, the reading share grows towards
# _LOAD_SHARE_MAX, half way there 512 MB further on.
_LOAD_SHARE_FROM = 64 * 1024 * 1024
_LOAD_SHARE_MAX = 0.8
_LOAD_SHARE_HALF = 512 * 1024 * 1024


def _load_share_for(fresh_bytes):
    """The share of a wing its reading takes, for `fresh_bytes` of feather
    not read before: _LOAD_SHARE up to _LOAD_SHARE_FROM, then towards
    _LOAD_SHARE_MAX."""
    over = max(0.0, float(fresh_bytes) - _LOAD_SHARE_FROM)
    return _LOAD_SHARE + (_LOAD_SHARE_MAX - _LOAD_SHARE) * over / (over + _LOAD_SHARE_HALF)
# Keys the engine adds to a record; never part of a row's content.
_INTERNAL_KEYS = ('_feather_id', '_table', '_sub_variant_key')

# How often the long phases look at Stop, by the clock (D152-FREEZE). The
# identities were checked every 15,000: at the 15-60 identities a second of a
# 5.8M-row case that was minutes, and the window's Stop waited 53 s for the
# engine to notice.
_CANCEL_CHECK_S = 0.5
# Rows merged into the identity index between two looks at the clock.
_MERGE_CHECK_ROWS = 4096


class _IdentityStopped(Exception):
    """Stop arrived while one identity's anchors were being built: the
    identity is left out and the wing pauses before it."""


def _drain(container):
    """Empty a large dict or list a piece at a time. Emptied in one call the
    whole of it is freed in one go while the GIL is held - on a 5.8M-row case
    that held the window still for seconds (D152-FREEZE); a Python loop lets
    the window thread in between the pieces."""
    if not container:
        return
    pop = container.popitem if isinstance(container, dict) else container.pop
    while container:
        pop()


def _drain_owned(extracted, owned):
    """_drain a feather's extracted rows once the wing has merged them - only
    when `owned`: _extract_feather_identities read them for this wing and
    the run's feather cache does not hold them (no cache, a put refused for
    its size, or evicted at once). A list the cache serves or keeps is the
    next wing's too, and is never emptied here."""
    if owned and isinstance(extracted, list):
        _drain(extracted)


class _RowFetcher:
    """Full feather rows by reference, read only when a match is built.

    A reference is (feather_id, table, rowid, first_timestamp, variant_tag);
    rowid None means the table had no rowid and the reference carries the
    record itself as a sixth element. One read-only connection per feather,
    kept for the wing and closed with it.
    """

    def __init__(self, feather_paths):
        self._paths = dict(feather_paths or {})
        self._conns = {}
        self._columns = {}

    def _conn(self, fid):
        conn = self._conns.get(fid)
        if conn is None:
            import sqlite3
            conn = sqlite3.connect(self._paths[fid])
            self._conns[fid] = conn
        return conn

    def records(self, refs):
        """The record dicts for `refs`, in the same order - exactly what the
        old SELECT * + dict(zip()) built, plus the engine's three tags."""
        out = [None] * len(refs)
        groups = {}
        for i, ref in enumerate(refs):
            if ref[2] is None:
                out[i] = ref[5]
                continue
            groups.setdefault((ref[0], ref[1]), []).append(i)
        for (fid, table), positions in groups.items():
            conn = self._conn(fid)
            rows_by_id = {}
            ids = [refs[i][2] for i in positions]
            cols = self._columns.get((fid, table))
            for start in range(0, len(ids), 900):
                chunk = ids[start:start + 900]
                cur = conn.execute(
                    'SELECT rowid, * FROM "%s" WHERE rowid IN (%s)'
                    % (table.replace('"', '""'), ",".join("?" * len(chunk))), chunk)
                if cols is None:
                    cols = self._columns[(fid, table)] = [d[0] for d in cur.description[1:]]
                for row in cur:
                    rows_by_id[row[0]] = row[1:]
            for i in positions:
                ref = refs[i]
                row = rows_by_id.get(ref[2])
                if row is None:
                    continue
                record = dict(zip(cols, row))
                record['_feather_id'] = fid
                record['_table'] = table
                record['_sub_variant_key'] = ref[4]
                out[i] = record
        return [r for r in out if r is not None]

    def close(self):
        for conn in self._conns.values():
            try:
                conn.close()
            except Exception:
                pass
        self._conns.clear()


# Slash dates the feathers carry besides ISO text: AmCache's link_date is
# month first ("12/31/2025 12:13:05"), its install_date can be day first
# ("20/12/2026 00:00:00"). Month first is tried first, as dateutil does.
_ANCHOR_TIME_FORMATS = (
    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d",
)


def parse_anchor_time(value):
    """A record's time for anchor clustering, or None when it is not a time.

    Standard library only, so a run gives the same anchors with or without
    dateutil installed. dateutil gated the clustering until 2026-11-02 (E8):
    without it (the Sentinel server on Linux) every record of an identity fell
    into one anchor, and with it the slash dates above parsed where nothing
    else did."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        pass
    for fmt in _ANCHOR_TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def wing_time_window_minutes(wing_config: Any, default: int = 180) -> int:
    """The Wing's time window in minutes: WingConfig keeps it at the top level,
    the Wing model under correlation_rules. `default` when neither is a
    positive number."""
    rules = getattr(wing_config, 'correlation_rules', None)
    if isinstance(wing_config, dict):
        candidates = (wing_config.get('time_window_minutes'),
                      (wing_config.get('correlation_rules') or {}).get('time_window_minutes'))
    else:
        candidates = (getattr(wing_config, 'time_window_minutes', None),
                      rules.get('time_window_minutes') if isinstance(rules, dict)
                      else getattr(rules, 'time_window_minutes', None))
    for value in candidates:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return value
    return default


class IdentityBasedEngineAdapter(BaseCorrelationEngine):
    """
    Adapter for Identity-Based Correlation Engine with integrated semantic mapping,
    weighted scoring, and progress tracking.
    
    This adapter wraps the existing IdentityCorrelationEngine and provides:
    - BaseCorrelationEngine interface compliance
    - Semantic mapping integration
    - Weighted scoring integration 
    - Progress tracking integration
    - Enhanced result formatting
    """

    ENGINE_TYPE = "identity_based"
    SUPPORTS_STREAMING = True
    
    def __init__(self, config: Any, filters: Optional[FilterConfig] = None,
                 mapping_integration: Optional[Any] = None,
                 scoring_integration: Optional[Any] = None):
        """
        Initialize Identity-Based Engine Adapter.
        
        Args:
            config: Pipeline configuration object
            filters: Optional filter configuration
            mapping_integration: Optional semantic mapping integration (shared instance)
            scoring_integration: Optional weighted scoring integration (shared instance)
        """
        super().__init__(config, filters)
        
        # Debug mode control
        self.debug_mode = getattr(config, 'debug_mode', False)
        self.verbose_logging = getattr(config, 'verbose_logging', False)

        # `results` rows this engine streamed into during the current execute().
        # Reset per call; read afterwards to stamp CorrelationResult._result_id.
        self._streamed_result_ids: List[int] = []
        self._wing_rule_passes: List[Any] = []

        # Run-scoped feather cache, shared across the wings of one run when the
        # caller provides one (see set_feather_cache). None = load every time,
        # which is exactly the behaviour before the cache existed.
        self._feather_cache = None
        
        # Initialize centralized score configuration manager via the
        # integrated façade so all external entry points share one route.
        # Requirements: 7.2, 8.3
        from ..config.integrated_configuration_manager import IntegratedConfigurationManager
        self.score_config_manager = IntegratedConfigurationManager().score_config_manager
        
        # Use provided integrations or create new ones
        # This allows sharing integrations across multiple engines in the same pipeline
        if mapping_integration:
            self.semantic_integration = mapping_integration
            if self.verbose_logging:
                logger.info("[Identity Engine] Using shared semantic mapping integration")
        else:
            self.semantic_integration = SemanticMappingIntegration(getattr(config, 'config_manager', None))
            if self.verbose_logging:
                logger.info("[Identity Engine] Created new semantic mapping integration")
        
        if scoring_integration:
            self.scoring_integration = scoring_integration
            if self.verbose_logging:
                logger.info("[Identity Engine] Using shared weighted scoring integration")
        else:
            self.scoring_integration = WeightedScoringIntegration(getattr(config, 'config_manager', None))
            if self.verbose_logging:
                logger.info("[Identity Engine] Created new weighted scoring integration")
        
        self.progress_tracker = ProgressTracker(debug_mode=self.debug_mode)
        
        # Initialize core engine with debug mode only
        # (semantic mapping and scoring are handled by the adapter, not the core engine)
        # Note: IdentityCorrelationEngine doesn't accept filters parameter
        # Filters are stored in the adapter and applied during execution
        self.core_engine = IdentityCorrelationEngine(
            debug_mode=self.debug_mode
        )
        
        # Verify semantic integration health (only log if verbose)
        if not self.semantic_integration.is_healthy() and self.verbose_logging:
            logger.warning("Semantic mapping integration health check failed - some features may not work correctly")
        
        # Task 2.3: Add logging for semantic integration health status
        # Requirements: 5.1, 5.2, 5.4 - Log semantic integration initialization status
        if self.verbose_logging:
            health_status = "healthy" if self.semantic_integration.is_healthy() else "unhealthy"
            enabled_status = "enabled" if self.semantic_integration.is_enabled() else "disabled"
            logger.info(f"[Identity Engine] Semantic integration status: {health_status}, {enabled_status}")
            
            # Task 6.3: Enhanced configuration validation and warnings
            # Requirements: 7.4, 7.5 - Provide helpful error messages for troubleshooting
            if not self.semantic_integration.is_enabled():
                logger.warning("[Identity Engine] Semantic mapping is disabled - correlation will continue without semantic enhancement")
                print("[SEMANTIC] WARNING: Semantic mapping disabled for Identity Engine")
                print("[SEMANTIC] HELP: Check semantic mapping configuration to enable semantic features")
            elif not self.semantic_integration.is_healthy():
                logger.warning("[Identity Engine] Semantic integration health check failed - some features may not work correctly")
                print("[SEMANTIC] WARNING: Semantic integration unhealthy for Identity Engine")
                print("[SEMANTIC] HELP: Check semantic mapping configuration files and permissions")
            
            # Log configuration source and availability
            manager = self.semantic_integration.semantic_manager
            if manager.config_dir.exists():
                logger.info(f"[Identity Engine] Semantic config directory found: {manager.config_dir}")
                if manager.default_rules_path.exists():
                    logger.info(f"[Identity Engine] Default rules file: available")
                else:
                    logger.warning(f"[Identity Engine] Default rules file: missing")
                    print(f"[SEMANTIC] WARNING: Default rules file missing: {manager.default_rules_path}")
                if manager.custom_rules_path.exists():
                    logger.info(f"[Identity Engine] Custom rules file: available")
                else:
                    logger.info(f"[Identity Engine] Custom rules file: not found (optional)")
            else:
                logger.warning(f"[Identity Engine] Semantic config directory not found: {manager.config_dir}")
                print(f"[SEMANTIC] WARNING: Config directory not found: {manager.config_dir}")
                print("[SEMANTIC] HELP: Create semantic mapping configuration directory and files")
        
        # Log semantic rules source (JSON vs built-in)
        if self.verbose_logging:
            manager = self.semantic_integration.semantic_manager
            rules_count = len(manager.global_rules)
            mappings_count = sum(len(v) for v in manager.global_mappings.values())
            logger.info(f"[Identity Engine] Semantic rules loaded: {rules_count} rules, {mappings_count} mappings")
            logger.info(f"[Identity Engine] Rules source: JSON files (configs directory)")
            if manager.config_dir.exists():
                logger.info(f"[Identity Engine] Config directory: {manager.config_dir}")
                if manager.default_rules_path.exists():
                    logger.info(f"[Identity Engine] - Default rules: {manager.default_rules_path.name}")
                if manager.custom_rules_path.exists():
                    logger.info(f"[Identity Engine] - Custom rules: {manager.custom_rules_path.name}")
        
        # Results storage
        self.last_results: Optional[CorrelationResult] = None
        self.last_statistics: Dict[str, Any] = {}
        
        # Streaming support
        self._output_dir = None
        self._execution_id = None

        # The corroboration floor, as the Time engine has it (its
        # scanning_config carries the same two knobs): None takes the Wing's
        # own (CorrelationRules.required_feather_count: the anchor plus
        # minimum_matches, never below 2); 0 emits every anchor; review mode
        # keeps the anchors below the floor, labelled "Low - single feather".
        self.min_feathers_override: Optional[int] = None
        self.low_confidence_review_mode: bool = False
    
    def _feather_floor(self, wing_config: Any) -> int:
        """Distinct feathers an anchor must span to be emitted: the override
        when set (0 = every anchor), else the anchor plus the Wing's
        minimum_matches, never below 2 (CorrelationRules.required_feather_count)."""
        if self.min_feathers_override is not None:
            return int(self.min_feathers_override)
        rules = getattr(wing_config, 'correlation_rules', None)
        if rules is not None and hasattr(rules, 'required_feather_count'):
            return rules.required_feather_count()
        mm = getattr(wing_config, 'minimum_matches', None)
        if mm is None and isinstance(wing_config, dict):
            mm = wing_config.get('minimum_matches')
        try:
            return max(2, int(mm) + 1)
        except (TypeError, ValueError):
            return 2

    def set_output_directory(self, output_dir: str, execution_id: int = None):
        """
        Set output directory for streaming results to database.
        
        Args:
            output_dir: Directory where correlation_results.db will be created
            execution_id: Optional execution ID for database records
        """
        self._output_dir = output_dir
        self._execution_id = execution_id
        logger.info(f"[Identity Engine] Streaming mode enabled: output_dir={output_dir}, execution_id={execution_id}")

    def build_file_links(self, artifacts_dir: Optional[str] = None, rules=None, cancel=None,
                         progress=None):
        """The case's file and program links (round CE48-ID) into this run's
        correlation_results.db: proven links stored with their link_kind,
        the run windows and changes nearby links are computed from
        (engine/file_links.py). The pipeline calls it after the Wings, when
        the case's Target_Artifacts folder is known. A re-run adds only new
        rows. `progress(done, total)` hears the rows read (D152-CEBAR3)."""
        from .file_links import build_for_engine
        return build_for_engine(self, artifacts_dir, rules=rules, cancel=cancel, progress=progress)
    
    @property
    def metadata(self) -> EngineMetadata:
        """Get engine metadata"""
        return EngineMetadata(
            name="Identity-Based Correlation",
            version="2.0.0",
            description="Identity-first clustering with temporal anchors. Fast, clean results "
                       "with identity tracking and relationship mapping. Optimized for "
                       "performance with large datasets. Includes semantic mapping and weighted scoring.",
            complexity="O(N log N)",
            best_for=[
                "Large datasets (>1,000 records)",
                "Production environments",
                "Identity tracking",
                "Performance-critical analysis",
                "Relationship mapping",
                "Semantic analysis"
            ],
            supports_identity_filter=True
        )
    
    def execute(self, wing_configs: List[Any], resume_execution_id: int = None) -> Dict[str, Any]:
        """
        Execute identity-based correlation with integrated systems.
        
        Args:
            wing_configs: List of Wing configuration objects
            resume_execution_id: Optional execution ID to resume from paused state
            
        Returns:
            Dictionary containing correlation results and metadata
        """
        start_time = datetime.now()
        
        try:
            # Always print which engine is being used
            logger.info("\n" + "="*70)
            logger.info("CORRELATION ENGINE: Identity-Based")
            logger.info("="*70)
            
            # Check if this is a resume operation
            if resume_execution_id:
                logger.info(f"[Identity Engine] Resuming execution ID: {resume_execution_id}")
                return self._resume_execution(resume_execution_id, wing_configs, start_time)
            
            logger.info("="*70)
            
            # Simple startup message
            logger.info("[Identity Engine] Starting correlation...")
            
            self.progress_tracker.start_scanning(
                total_windows=1,
                window_size_minutes=getattr(self.core_engine, 'time_window_minutes', 180),
                time_range_start=self.filters.time_period_start or datetime(2000, 1, 1),
                time_range_end=self.filters.time_period_end or datetime.now(),
                parallel_processing=False,
                max_workers=1
            )
            
            # Log identity-specific progress start (only if verbose)
            if self.verbose_logging:
                logger.info(f"Starting identity-based correlation")
            
            # Check if streaming mode is enabled
            streaming_enabled = self._output_dir is not None and self._execution_id is not None
            
            # Process each wing
            all_matches = []
            total_identities = 0
            total_match_count = 0 # Track total matches even when streaming
            all_feather_stats = {} # Collect feather stats from all wings
            # Result rows this call streamed into, filled by _process_wing.
            self._streamed_result_ids = []
            # One WingRulePass per wing processed by this call.
            self._wing_rule_passes = []
            
            for wing_idx, wing_config in enumerate(wing_configs, 1):
                wing_name = getattr(wing_config, 'wing_name', 'Unknown')
                logger.info(f"[Identity Engine] Wing {wing_idx}/{len(wing_configs)}: {wing_name}")
                try:
                    wing_matches, wing_identity_count, wing_feather_stats = self._process_wing(wing_config, 0, 1)
                except BaseException:
                    # a wing that fails inside the engine lets go of its
                    # feathers and its results connection now, not at the
                    # next garbage collection: a feather left open could
                    # not be re-parsed ("open in another program")
                    self._release_wing_handles()
                    raise

                # Tag every match with the wing that produced it so attribution
                # survives even when multiple wings run in one execute() call
                wing_id = getattr(wing_config, 'wing_id', None)
                for m in wing_matches:
                    m.wing_id = wing_id
                    m.wing_name = wing_name

                # Merge feather stats from this wing
                for feather_id, stats in wing_feather_stats.items():
                    if feather_id not in all_feather_stats:
                        all_feather_stats[feather_id] = stats
                    else:
                        # Merge stats if feather appears in multiple wings
                        all_feather_stats[feather_id]['total'] += stats['total']
                        all_feather_stats[feather_id]['extracted'] += stats['extracted']
                        all_feather_stats[feather_id]['filtered'] += stats.get('filtered', 0)
                        all_feather_stats[feather_id]['identities'].update(stats['identities'])
                
                if streaming_enabled:
                    # In streaming mode, matches are written to DB, wing_matches is empty
                    # But we need to count them - get count from the result record
                    # The match count is tracked in _process_wing and saved to DB
                    pass # No action needed here, matches already saved
                else:
                    all_matches.extend(wing_matches)
                
                total_identities += wing_identity_count
            
            # Get actual match count
            if streaming_enabled:
                # Query the database for the actual match count
                from pathlib import Path
                from .database_persistence import ResultsDatabase
                db_path = Path(self._output_dir) / "correlation_results.db"
                with ResultsDatabase(str(db_path)) as db:
                    results = db.get_execution_results(self._execution_id)
                    total_match_count = sum(r.get('total_matches', 0) for r in results)
            else:
                total_match_count = len(all_matches)
            
            # Task 1.1: Remove semantic mappings from correlation processing
            # Requirements: 1.1, 1.2, 1.3, 1.4
            # Semantic matching will be applied AFTER correlation reaches 100% in Identity Semantic Phase
            # Skip if streaming mode (matches already in DB)
            if streaming_enabled:
                scored_matches = []
            else:
                # Calculate weighted scores (silent unless verbose)
                # NO semantic mappings applied during correlation
                if self.verbose_logging:
                    logger.info(f"[Identity Engine] Calculating weighted scores...")
                scored_matches = self._apply_weighted_scoring(all_matches, wing_configs)
            
            # Create correlation result
            execution_time = (datetime.now() - start_time).total_seconds()
            
            # Get stats and convert to dicts for serialization
            semantic_stats = self.semantic_integration.get_mapping_statistics()
            scoring_stats = self.scoring_integration.get_scoring_statistics()
            
            # Convert stats objects to dictionaries
            semantic_stats_dict = {
                'total_records_processed': semantic_stats.total_records_processed,
                'mappings_applied': semantic_stats.mappings_applied,
                'unmapped_fields': semantic_stats.unmapped_fields,
                'pattern_matches': semantic_stats.pattern_matches,
                'exact_matches': semantic_stats.exact_matches,
                'global_mappings_used': getattr(semantic_stats, 'global_mappings_used', 0),
                'case_specific_mappings_used': getattr(semantic_stats, 'case_specific_mappings_used', 0)
            }
            
            scoring_stats_dict = {
                'total_matches_scored': getattr(scoring_stats, 'total_matches_scored', 0),
                'scores_calculated': getattr(scoring_stats, 'scores_calculated', 0),
                'fallback_to_simple_count': getattr(scoring_stats, 'fallback_to_simple_count', 0),
                'average_score': getattr(scoring_stats, 'average_score', 0.0),
                'highest_score': getattr(scoring_stats, 'highest_score', 0.0),
                'lowest_score': getattr(scoring_stats, 'lowest_score', 0.0)
            }
            
            # Note: Identity Semantic Phase will extract identities from CorrelationResult
            # No need to manually build identities_list here

            # A single CorrelationResult can only carry one wing label. In
            # production execute_wing() always passes exactly one wing; if a
            # caller passes several, label the collapsed result honestly
            # instead of falsely attributing everything to the first wing.
            if len(wing_configs) > 1:
                logger.warning(
                    f"[Identity Engine] execute() called with {len(wing_configs)} wings; "
                    f"results are collapsed into one CorrelationResult labeled 'Multi-Wing'. "
                    f"Per-wing attribution is preserved on each match (wing_id/wing_name)."
                )
                result_wing_id = "multi_wing"
                result_wing_name = f"Multi-Wing ({len(wing_configs)})"
            else:
                result_wing_id = wing_configs[0].wing_id if wing_configs else "unknown"
                result_wing_name = wing_configs[0].wing_name if wing_configs else "unknown"

            self.last_results = CorrelationResult(
                wing_id=result_wing_id,
                wing_name=result_wing_name,
                matches=scored_matches,
                total_matches=total_match_count, # Use tracked count (works for both streaming and non-streaming)
                execution_duration_seconds=execution_time,
                filters_applied=self._get_applied_filters(),
                feather_metadata={}, # Filled below, before the Identity Semantic Phase
                # CRITICAL: Set database info for Identity Semantic Phase (streaming mode support)
                streaming_mode=streaming_enabled,
                database_path=str(Path(self._output_dir) / "correlation_results.db") if streaming_enabled and self._output_dir else None,
                execution_id=self._execution_id if streaming_enabled else None
                # Note: identities field left empty - Identity Semantic Phase extracts from matches/database
            )
            
            # Store engine type as a direct attribute for easy access
            self.last_results.engine_type = "identity_based"

            self._stamp_streamed_result_id(self.last_results, streaming_enabled)
            
            
            # Feather metadata BEFORE the Identity Semantic Phase. It reads only
            # the matches already written (the semantic phase changes only their
            # semantic columns), and it is what the Summary's statistics and
            # charts are drawn from. Written after the phase, a run stopped or
            # killed inside it - a phase that ran most of an hour on a large
            # case - left the result row with no feather_metadata and the
            # Summary with nothing to draw. Requirements: 7.1, 7.2
            feather_metadata = {}
            
            # Calculate matches per feather by counting how many matches each feather contributed to
            matches_per_feather = {}
            
            if streaming_enabled:
                # In streaming mode, use SQL aggregation to count matches per feather efficiently
                # This avoids loading all matches into memory which causes resource leaks
                from pathlib import Path
                from .database_persistence import ResultsDatabase
                import sqlite3
                import json
                
                db_path = Path(self._output_dir) / "correlation_results.db"
                conn = None
                try:
                    # Use direct SQL connection for efficient aggregation
                    conn = sqlite3.connect(str(db_path), timeout=30.0)
                    cursor = conn.cursor()

                    # Get result_ids for this execution
                    cursor.execute("""
                        SELECT result_id FROM results WHERE execution_id = ?
                    """, (self._execution_id,))
                    result_ids = [row[0] for row in cursor.fetchall()]

                    logger.info(f"[Identity Engine] Counting matches per feather for {len(result_ids)} results...")

                    # For each result, count matches per feather using efficient SQL
                    for result_id in result_ids:
                        # Get total match count first
                        cursor.execute("SELECT COUNT(*) FROM matches WHERE result_id = ?", (result_id,))
                        total_matches = cursor.fetchone()[0]

                        if total_matches == 0:
                            continue

                        # One pass, read in chunks. LIMIT/OFFSET re-walked every
                        # earlier row for each page, so the count slowed down
                        # page by page on a large run.
                        cursor.execute("""
                            SELECT feather_records FROM matches
                            WHERE result_id = ?
                        """, (result_id,))
                        counted = 0
                        while True:
                            batch = cursor.fetchmany(10000)
                            if not batch:
                                break
                            for row in batch:
                                for feather_id in _feathers_of_match(row[0]):
                                    matches_per_feather[feather_id] = matches_per_feather.get(feather_id, 0) + 1
                            counted += len(batch)
                            # Show progress for large datasets
                            if total_matches > 50000 and counted % 50000 < 10000:
                                logger.info(f"[Identity Engine] Processed {counted:,}/{total_matches:,} matches...")

                    logger.info(f"[Identity Engine] [OK] Counted matches for {len(matches_per_feather)} feathers")

                except Exception as e:
                    logger.info(f"[Identity Engine] Warning: Could not count matches per feather: {e}")
                    # Use feather stats as fallback
                    for feather_id in all_feather_stats.keys():
                        matches_per_feather[feather_id] = 0
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
            else:
                # In memory mode, count from scored_matches.
                # match.feather_records is Dict[feather_id, List[Dict]]
                # — iterating the dict directly yields the KEYS (feather
                # ids as strings), not the record dicts, which used to
                # crash on `record.get('_feather_id', ...)`. The fix
                # uses .items() and counts each matching feather once
                # per match (a feather either participated in a match
                # or it didn't; the records list inside is the evidence,
                # not separate matches).
                for match in scored_matches:
                    fr = getattr(match, 'feather_records', None)
                    if not fr:
                        continue
                    for feather_id, _records in fr.items():
                        matches_per_feather[feather_id] = matches_per_feather.get(feather_id, 0) + 1
            
            for feather_id, stats in all_feather_stats.items():
                feather_metadata[feather_id] = {
                    'feather_name': feather_id,
                    'records_processed': stats['total'],
                    'identities_extracted': stats['extracted'],
                    'identities_filtered': stats.get('filtered', 0),
                    'identities_final': len(stats['identities']),
                    'identities_found': len(stats['identities']), # Alias for GUI compatibility
                    'matches_created': matches_per_feather.get(feather_id, 0) # Actual count from matches
                }
            
            # Add engine metadata as a special entry
            feather_metadata['_engine_metadata'] = {
                'engine_type': 'identity_based',
                'streaming_mode': streaming_enabled,
                'semantic_mapping_enabled': self.semantic_integration.is_enabled(),
                'semantic_stats': semantic_stats_dict,
                'weighted_scoring_enabled': self.scoring_integration.is_enabled(),
                'scoring_stats': scoring_stats_dict,
                'identities_processed': total_identities,
                'core_engine_stats': self._get_core_engine_stats()
            }
            
            # Update the correlation result with the correct feather metadata
            self.last_results.feather_metadata = feather_metadata
            
            # Save feather_metadata to database if in streaming mode
            if streaming_enabled:
                from pathlib import Path
                from .database_persistence import ResultsDatabase
                db_path = Path(self._output_dir) / "correlation_results.db"
                db = None
                try:
                    db = ResultsDatabase(str(db_path))

                    # Get all results for this execution
                    results = db.get_execution_results(self._execution_id)
                    for result in results:
                        result_id = result.get('result_id')
                        if result_id:
                            # Update the result with feather_metadata
                            db.update_result_count(
                                result_id=result_id,
                                total_matches=result.get('total_matches', 0),
                                execution_duration=execution_time,
                                duplicates_prevented=0,
                                feather_metadata=feather_metadata
                            )

                    logger.info(f"[Identity Engine] [OK] Feather metadata saved to database")
                except Exception as e:
                    logger.info(f"[Identity Engine] Warning: Could not save feather metadata to database: {e}")
                    import traceback
                    traceback.print_exc()
                finally:
                    if db is not None:
                        try:
                            db.close()
                        except Exception:
                            pass
            
            # Provisional execution totals, for the same reason: the pipeline
            # writes the final ones after every wing, and a run that never gets
            # there kept "0 matches, 0 s" on its execution row.
            if streaming_enabled and self._execution_id:
                try:
                    from pathlib import Path
                    from .database_persistence import ResultsDatabase
                    with ResultsDatabase(str(Path(self._output_dir) / "correlation_results.db")) as _db:
                        _db.update_execution_stats(
                            execution_id=self._execution_id,
                            execution_duration=(datetime.now() - start_time).total_seconds(),
                            total_matches=total_match_count)
                except Exception as e:
                    logger.info(f"[Identity Engine] Warning: provisional execution totals not saved: {e}")

            # Task 7.1: Execute Identity Semantic Phase after correlation completes
            # Requirements: 10.1, 10.2, 10.3
            # This applies identity-level semantic mappings in a dedicated final analysis phase
            logger.info(f"[Identity Engine] Starting Identity Semantic Phase...")
            logger.debug(f"[Identity Engine] DEBUG: About to call _execute_identity_semantic_phase")
            # Each of the two steps has its share of the wing on the run's bar
            # when the pipeline planned it (D152-CEBAR3): 66 s and 10 s on the
            # timed test case, with the bar standing at 97%.
            with self._post_step('semantic', total_match_count):
                self.last_results = self._execute_identity_semantic_phase(
                    self.last_results,
                    wing_configs
                )
            logger.debug(f"[Identity Engine] DEBUG: _execute_identity_semantic_phase returned")
            logger.info(f"[Identity Engine] Identity Semantic Phase completed")
            # After the SQL phase, which replaces semantic_data on the matches
            # global rules hit: put the Wing-rule annotations back.
            with self._post_step('rule_hits', total_match_count):
                self._write_wing_rule_annotations(streaming_enabled, feather_metadata)
            # The phase may hand back another result object; the statistics
            # built above must stay on whatever the pipeline saves next, or its
            # final save_result writes the row back without them.
            if not getattr(self.last_results, 'feather_metadata', None):
                self.last_results.feather_metadata = feather_metadata

            logger.info(f"[Identity Engine] Feather metadata summary:")
            for feather_id, metadata in feather_metadata.items():
                if feather_id.startswith('_'): # Skip engine metadata
                    continue
                identities_count = metadata.get('identities_found', metadata.get('identities_final', 0))
                matches_count = metadata.get('matches_created', 0)
                logger.info(f" - {feather_id}: {identities_count} identities, {matches_count} matches")
            
            # Complete progress tracking
            self.progress_tracker.complete_scanning()
            
            # Print simple completion summary
            logger.info(f"[Identity Engine] Complete!")
            logger.info(f"[Identity Engine] Processed {total_identities:,} identities")
            logger.info(f"[Identity Engine] Created {total_match_count:,} matches")
            if streaming_enabled:
                logger.info(f"[Identity Engine] Matches saved to database via streaming")
            
            # Format execution time nicely
            if execution_time < 60:
                time_str = f"{execution_time:.2f}s"
            elif execution_time < 3600:
                minutes = int(execution_time // 60)
                seconds = execution_time % 60
                time_str = f"{minutes}m {seconds:.1f}s"
            else:
                hours = int(execution_time // 3600)
                minutes = int((execution_time % 3600) // 60)
                seconds = execution_time % 60
                time_str = f"{hours}h {minutes}m {seconds:.0f}s"
            
            logger.info(f"[Identity Engine] Time: {time_str}")
            logger.info("="*70 + "\n")
            
            # Store statistics
            self.last_statistics = {
                'execution_time': execution_time,
                'record_count': sum(len(match.feather_records) for match in scored_matches) if scored_matches else 0,
                'match_count': total_match_count,
                'identities_processed': total_identities,
                'semantic_mappings_applied': semantic_stats.mappings_applied,
                'weighted_scoring_stats': scoring_stats_dict,
                'duplicate_rate': 0.0, # Identity-based engine has minimal duplicates
                'streaming_mode': streaming_enabled
            }
            
            # Log final statistics
            self._log_final_statistics()
            
            return {
                'result': self.last_results,
                'engine_type': 'identity_based',
                'filters_applied': self._get_applied_filters()
            }
            
        except Exception as e:
            # Check if this is a cancellation
            if "cancelled" in str(e).lower() or "OperationCancelledException" in str(type(e).__name__):
                logger.info(f"[Identity Engine] Correlation cancelled by user")
                # Return partial results if available
                if hasattr(self, 'last_results') and self.last_results:
                    return {
                        'result': self.last_results,
                        'engine_type': 'identity_based',
                        'filters_applied': self._get_applied_filters(),
                        'cancelled': True
                    }
                else:
                    # Return empty result for cancellation
                    empty_result = CorrelationResult(
                        wing_id="cancelled",
                        wing_name="Cancelled",
                        matches=[],
                        total_matches=0,
                        execution_duration_seconds=(datetime.now() - start_time).total_seconds()
                    )
                    # The wing's streamed row is this result's (D152-CEBAR3):
                    # unstamped, the pipeline's save INSERTed a second row for
                    # the stopped wing, and the stopped run listed it twice
                    # (execution 28 of the 12.12.2026 case: results 28 and 29).
                    # Stamped, the save UPDATEs that row with this result's
                    # counts - so they are the matches the row really holds.
                    self._stamp_streamed_result_id(
                        empty_result,
                        self._output_dir is not None and self._execution_id is not None)
                    streamed = getattr(empty_result, '_result_id', 0) or 0
                    if streamed > 0:
                        empty_result.total_matches = self._streamed_match_count(streamed)
                        # A Stop before the identities (while the wing loads
                        # its feathers) leaves the row at its default,
                        # COMPLETED: the wing was stopped, so it reads PAUSED,
                        # as a Stop in the identities saves it
                        self._mark_streamed_paused(streamed)
                    return {
                        'result': empty_result,
                        'engine_type': 'identity_based',
                        'filters_applied': self._get_applied_filters(),
                        'cancelled': True
                    }
            else:
                # Handle other errors
                import traceback
                error_msg = f"{str(e)}\n{traceback.format_exc()}"
                self.progress_tracker.report_error(f"Identity correlation failed: {str(e)}", str(e))
                logger.error(f"Identity-based correlation failed: {error_msg}")
                logger.info(f"[Identity Engine] CRITICAL ERROR: {error_msg}")
                raise
    
    def _resume_execution(self, execution_id: int, wing_configs: List[Any], start_time: datetime) -> Dict[str, Any]:
        """
        Resume a paused execution from where it left off.
        
        Args:
            execution_id: Execution ID to resume
            wing_configs: Wing configurations
            start_time: Current start time
            
        Returns:
            Dictionary containing correlation results and metadata
        """
        logger.info(f"[Identity Engine] Loading paused execution state...")
        
        # Load existing results from database
        if not self._output_dir or not self._execution_id:
            logger.info(f"[Identity Engine] ERROR: Cannot resume - no output directory or execution ID set")
            return self.execute(wing_configs) # Fall back to new execution
        
        from pathlib import Path
        from .database_persistence import ResultsDatabase
        db_path = Path(self._output_dir) / "correlation_results.db"
        
        try:
            with ResultsDatabase(str(db_path)) as db:
                # Get paused execution info
                paused_executions = db.get_paused_executions()
                paused_execution = None
                
                for exec_data in paused_executions:
                    if exec_data['execution_id'] == execution_id:
                        paused_execution = exec_data
                        break
                
                if not paused_execution:
                    logger.info(f"[Identity Engine] WARNING: No paused execution found with ID {execution_id}")
                    return self.execute(wing_configs) # Fall back to new execution
                
                progress_details = paused_execution.get('progress_details', {})
                identities_processed = progress_details.get('identities_processed', 0)
                total_identities = progress_details.get('total_identities', 0)
                percentage_complete = progress_details.get('percentage_complete', 0)
                
                logger.info(f"[Identity Engine] Found paused execution:")
                logger.info(f" - Wing: {paused_execution['wing_name']}")
                print(f" - Progress: {identities_processed:,}/{total_identities:,} identities ({percentage_complete:.1f}%)")
                logger.info(f" - Existing matches: {paused_execution['total_matches']:,}")
                logger.info(f" - Paused at: {progress_details.get('pause_timestamp', 'Unknown')}")
                
                # Load existing matches
                existing_matches = paused_execution['total_matches']
                
                # Create result object with existing data
                
                resumed_result = CorrelationResult(
                    wing_id=wing_configs[0].wing_id if wing_configs else "resumed",
                    wing_name=wing_configs[0].wing_name if wing_configs else "Resumed",
                    matches=[], # Matches are in database
                    total_matches=existing_matches,
                    execution_duration_seconds=(datetime.now() - start_time).total_seconds(),
                    streaming_mode=True,
                    database_path=str(db_path),
                    execution_id=execution_id
                )
                
                logger.info(f"[Identity Engine] Resume complete!")
                logger.info(f"[Identity Engine] Loaded {existing_matches:,} existing matches")
                logger.info(f"[Identity Engine] Status: Ready to continue or view results")
                
                return {
                    'result': resumed_result,
                    'engine_type': 'identity_based',
                    'filters_applied': {},
                    'resumed': True,
                    'resume_info': {
                        'identities_processed': identities_processed,
                        'total_identities': total_identities,
                        'percentage_complete': percentage_complete,
                        'existing_matches': existing_matches
                    }
                }
                
        except Exception as e:
            logger.info(f"[Identity Engine] ERROR: Failed to resume execution: {e}")
            logger.info(f"[Identity Engine] Falling back to new execution...")
            return self.execute(wing_configs) # Fall back to new execution
    
    def _smart_truncate_path(self, name: str, max_length: int = 60) -> str:
        """
        Smart truncation for long identity names and paths.
        
        Preserves important information (filename) by showing first 30 and last 27 characters
        with "..." in the middle for names longer than max_length.
        
        Args:
            name: Identity name or path to truncate
            max_length: Maximum length before truncation (default: 60)
            
        Returns:
            Truncated string if longer than max_length, otherwise original string
            
        Requirements: 3.1, 3.2, 3.3, 3.7, 3.8
        """
        if not name or len(name) <= max_length:
            return name
        
        # For long names (>60 chars), show first 30 and last 27 with "..." in middle
        # This preserves the filename at the end for paths
        first_part = name[:30]
        last_part = name[-27:]
        
        return f"{first_part}...{last_part}"
    
    def _get_core_engine_stats(self) -> Dict[str, Any]:
        """
        Get statistics from the core identity correlation engine.
        
        Returns:
            Dictionary with core engine statistics or empty dict if not available
        """
        try:
            # Try different methods to get stats from core engine
            if hasattr(self.core_engine, 'get_statistics'):
                return self.core_engine.get_statistics()
            elif hasattr(self.core_engine, 'stats'):
                return self.core_engine.stats
            elif hasattr(self.core_engine, 'statistics'):
                return self.core_engine.statistics
            else:
                # Return basic info about the engine
                return {
                    'engine_type': 'IdentityCorrelationEngine',
                    'debug_mode': getattr(self.core_engine, 'debug_mode', False),
                    'identity_index_size': len(getattr(self.core_engine, 'identity_index', {})),
                    'stats_available': False
                }
        except Exception as e:
            return {
                'error': f"Failed to get core engine stats: {str(e)}",
                'stats_available': False
            }
    
    def execute_wing(self, wing: Any, feather_paths: Dict[str, str]) -> Any:
        """
        Execute correlation for a single wing (backward compatibility method).
        
        This method provides backward compatibility with code that calls execute_wing directly.
        It wraps the execute() method to provide the same interface as other engines.
        
        Args:
            wing: Wing configuration object
            feather_paths: Dictionary mapping feather_id to database path
            
        Returns:
            CorrelationResult object with correlation results
        """
        if self.verbose_logging:
            logger.info(f"[Identity Engine Adapter] execute_wing called for: {wing.wing_name}")
            logger.info(f"[Identity Engine Adapter] Available feather_paths: {len(feather_paths)} feathers")
        
        # Store feather_paths for use in _process_wing
        self._current_feather_paths = feather_paths
        
        try:
            # Execute using the main execute method with a single wing
            result_dict = self.execute([wing])
            
            # Extract the CorrelationResult from the result dictionary
            correlation_result = result_dict.get('result')
            
            if correlation_result:
                # Update the result with wing-specific information
                correlation_result.wing_id = wing.wing_id
                correlation_result.wing_name = wing.wing_name
                
                if self.verbose_logging:
                    logger.info(f"[Identity Engine Adapter] Wing execution complete: "
                               f"{correlation_result.total_matches} matches found")
                
                return correlation_result
            else:
                # Create empty result if none returned
                empty_result = CorrelationResult(
                    wing_id=wing.wing_id,
                    wing_name=wing.wing_name
                )
                empty_result.matches = []
                empty_result.total_matches = 0
                empty_result.execution_duration_seconds = 0.0
                
                logger.warning(f"[Identity Engine Adapter] No results returned for wing: {wing.wing_name}")
                return empty_result
                
        except Exception as e:
            import traceback
            error_msg = f"{str(e)}\n{traceback.format_exc()}"
            logger.error(f"[Identity Engine Adapter] Wing execution failed for {wing.wing_name}: {error_msg}")
            logger.info(f"[Identity Engine] ERROR: Wing execution failed: {error_msg}")
            
            # Create error result
            error_result = CorrelationResult(
                wing_id=wing.wing_id,
                wing_name=wing.wing_name
            )
            error_result.matches = []
            error_result.total_matches = 0
            error_result.execution_duration_seconds = 0.0
            error_result.errors = [f"Wing execution failed: {str(e) or type(e).__name__}"]
            # A failed wing, never a completed one (D152-CEBAR3): the pipeline
            # marks its results row FAILED. The row it streamed into is this
            # result's, holding the matches it wrote before the failure - the
            # save updates it instead of adding an empty second row.
            error_result.failed = True
            error_result.failure = str(e) or type(e).__name__
            try:
                self._stamp_streamed_result_id(
                    error_result,
                    self._output_dir is not None and self._execution_id is not None)
                streamed = getattr(error_result, '_result_id', 0) or 0
                if streamed > 0:
                    error_result.total_matches = self._streamed_match_count(streamed)
            except Exception as stamp_error:
                logger.info(f"[Identity Engine] The failed wing's streamed row was not found: {stamp_error}")
            
            return error_result

    def _stamp_streamed_result_id(self, result, streaming_enabled: bool) -> None:
        """Point the result at the `results` row this call streamed into.

        Without it `CorrelationResult._result_id` stays 0,
        `ResultsDatabase.save_result` takes its INSERT branch, and the wing ends
        up with TWO rows: the streamed one (which the matches point at) and an
        empty copy carrying the same counts. `executions.total_matches` is
        SUM(results.total_matches), so every identity wing reported exactly
        double what it found - 237,282 for a wing with 118,641 matches on the
        reference run - and the Wing Breakdown listed the wing twice.

        Only when this call produced exactly one row. A collapsed multi-wing
        result cannot claim any single one of them, and INSERT is then the
        honest answer.
        """
        if not streaming_enabled or result is None:
            return
        streamed_ids = getattr(self, '_streamed_result_ids', None) or []
        if len(streamed_ids) == 1:
            result._result_id = streamed_ids[0]
        elif len(streamed_ids) > 1:
            logger.warning(
                f"[Identity Engine] {len(streamed_ids)} result rows streamed in one "
                f"execute() call; leaving _result_id unset so no row is claimed wrongly"
            )

    def _streamed_match_count(self, result_id: int) -> int:
        """The matches a stopped wing streamed into its results row, 0 when
        they cannot be counted."""
        try:
            import sqlite3
            from pathlib import Path
            db = Path(self._output_dir) / "correlation_results.db"
            con = sqlite3.connect(str(db), timeout=30)
            try:
                row = con.execute("SELECT COUNT(*) FROM matches WHERE result_id = ?",
                                  (int(result_id),)).fetchone()
                return int(row[0] or 0) if row else 0
            finally:
                con.close()
        except Exception as e:
            logger.debug(f"[Identity Engine] streamed matches not counted: {e}")
            return 0

    def _mark_streamed_paused(self, result_id: int) -> None:
        """A stopped wing's streamed results row that still reads COMPLETED
        (the column's default) is marked PAUSED."""
        try:
            import sqlite3
            from pathlib import Path
            db = Path(self._output_dir) / "correlation_results.db"
            con = sqlite3.connect(str(db), timeout=30)
            try:
                con.execute("UPDATE results SET status = 'PAUSED' WHERE result_id = ? "
                            "AND COALESCE(NULLIF(status, ''), 'COMPLETED') = 'COMPLETED'",
                            (int(result_id),))
                con.commit()
            finally:
                con.close()
        except Exception as e:
            logger.warning(f"[Identity Engine] the stopped wing's row was not marked PAUSED: {e}")

    def set_feather_cache(self, cache) -> None:
        """Share one run's feather work across the wings of that run.

        The GUI runs each wing in its own PipelineExecutor, so without this
        every wing re-opened, re-read and re-derived every feather it names -
        and wings share feathers heavily. Pass None (the default) and each wing
        loads for itself, which is exactly the behaviour before the cache
        existed.
        """
        self._feather_cache = cache

    def _filter_signature(self):
        """What the cached records were filtered BY.

        Records are cached after `_should_filter_record` has run, so a
        different filter set is a different result and must be a different key.
        Filters are fixed for a run today; this is in the key so that a
        per-wing filter added later cannot silently serve the wrong rows.
        """
        filters = getattr(self, 'filters', None)
        if filters is None:
            return ()
        return (
            str(getattr(filters, 'time_period_start', None)),
            str(getattr(filters, 'time_period_end', None)),
            tuple(getattr(filters, 'identity_filters', None) or ()),
            bool(getattr(filters, 'case_sensitive', False)),
        )

    def _extract_feather_identities(self, feather_id: str, db_path: str):
        """Read one feather and return (extracted rows, stats) for it.

        The expensive half of loading a feather: the SELECT over every table, a
        dict per row, the wing filters, and identity extraction. All of it
        depends only on the feather file and the run's filters - never on which
        wing asked - so a run-scoped cache can serve it to every wing that names
        this feather. The per-wing merge into an identity index stays in
        `_process_wing`.

        Returns:
            (extracted, stats) where `extracted` is a list of
            (identity_key, base_name, name, path, hash_val, suffix,
             variant_key, record) tuples and `stats` is this feather's
            accounting dict.
        """
        import sqlite3

        cache = getattr(self, '_feather_cache', None)
        cache_key = None
        if cache is not None:
            try:
                # The feather id is part of the key: the rows carry it
                # (record['_feather_id'] and every reference), and two wings
                # can name one feather file differently - Execution Proof's
                # 'amcache_file' is Execution Without Trace's 'amcache'. Keyed
                # by the file alone, the second wing got the first wing's
                # rows, failed to resolve them (KeyError on the other id) and
                # reported 0 matches; which wing lost depended on the order
                # the wings ran in (2026-11-02, E9).
                cache_key = cache.key(db_path, self._filter_signature(),
                                      kind="identity_records:%s" % feather_id)
                hit = cache.get(cache_key)
            except Exception as e:
                logger.warning(f"[Identity Engine] Feather cache unusable for "
                               f"{feather_id}: {e}")
                cache, cache_key, hit = None, None, None
            if hit is not None:
                extracted, stats = hit
                logger.info(f"[Identity Engine] Reusing {len(extracted)} extracted "
                            f"record(s) for {feather_id} from this run's cache")
                return extracted, self._copy_stats(stats)

        # Initialize stats for this feather. The drop sub-buckets
        # name *why* a record was excluded so the end-of-run
        # accounting can show no evidence is silently lost.
        stats = {
            'total': 0,
            'extracted': 0,
            'identities': set(),
            'filtered': 0, # legacy aggregate (kept for back-compat)
            'dropped_by_filter': 0, # _should_filter_record rejected
            'dropped_no_identity': 0, # extract_identity_info found nothing
            'dropped_read_error': 0, # table read raised
            'drop_samples': { # first 3 samples per bucket
                'by_filter': [],
                'no_identity': [],
                'read_error': [],
            },
        }
        extracted = []
        seen_keys = set()        # identity keys already given their details
        seen_variants = set()    # (identity_key, variant_key) likewise

        # ENHANCEMENT: Load feather metadata for smart identity extraction
        feather_metadata = self.core_engine.load_feather_metadata(db_path, feather_id)
        if feather_metadata and self.verbose_logging:
            logger.info(f"[Identity Engine] Loaded metadata for {feather_id}: "
                        f"app_col={feather_metadata.get('application_column')}, "
                        f"path_col={feather_metadata.get('path_column')}")

        conn = sqlite3.connect(db_path)
        try:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            # Get all tables in the database
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [row[0] for row in cursor.fetchall()]

            # Count total records first for logging
            total_feather_records = 0
            for table in tables:
                if not table.startswith('sqlite_'):
                    try:
                        cursor.execute(f"SELECT COUNT(*) FROM {table}")
                        total_feather_records += cursor.fetchone()[0]
                    except Exception:
                        pass

            # Requirement 5.1: Log feather processing start with record count
            logger.info(f"[Identity Engine] Processing feather: {feather_id} ({total_feather_records} records)")

            if self.verbose_logging:
                logger.info(f"Loading feather: {feather_id} from {db_path}")

            for table in tables:
                if table.startswith('sqlite_'):
                    continue
                # Skip feather-internal metadata tables - they
                # hold key/value rows like {'key': 'created_date',
                # 'value': '2026-05-19T...'} that the identity
                # extractor would otherwise treat as forensic
                # identities (a feather's creation date or
                # source-DB path would become a "matched
                # application"). Real data lives in the
                # artifact-specific table (e.g. prefetch_data,
                # mft_usn_correlated, SystemLogs).
                tl = table.lower()
                if tl == 'feather_metadata' or tl.endswith('_metadata'):
                    continue

                try:
                    # Streamed, not fetchall(): the record dict exists only
                    # while it is filtered and its identity extracted; the
                    # row is kept as a reference and re-read by rowid when a
                    # match is built (_RowFetcher).
                    quoted = table.replace('"', '""')
                    try:
                        cursor.execute(f'SELECT rowid AS "__crow_rowid", * FROM "{quoted}"')
                        has_rowid = True
                    except sqlite3.OperationalError:
                        cursor.execute(f'SELECT * FROM "{quoted}"')
                        has_rowid = False
                    columns = [desc[0] for desc in cursor.description]
                    if has_rowid:
                        columns = columns[1:]
                    ts_fields = [f for f in getattr(self.core_engine, 'timestamp_field_patterns', ())
                                 if f in columns]
                    table_name = table
                    while True:
                        batch = cursor.fetchmany(_FETCH_BATCH)
                        if not batch:
                            break
                        # Cancel and progress between batches - the read of a
                        # 3.8M-row feather used to be silent and unstoppable.
                        tracker = getattr(self, 'progress_tracker', None)
                        if tracker is not None:
                            tracker.check_cancellation()
                            self._loading_progress(feather_id, stats['total'] + len(batch),
                                                   total_feather_records)
                        for row in batch:
                            if has_rowid:
                                rowid = row[0]
                                record = dict(zip(columns, row[1:]))
                            else:
                                rowid = None
                                record = dict(zip(columns, row))
                            record['_feather_id'] = feather_id
                            record['_table'] = table_name

                            stats['total'] += 1

                            # Apply filters - skip record if it should be filtered out
                            if self._should_filter_record(record):
                                stats['dropped_by_filter'] += 1
                                samples = stats['drop_samples']['by_filter']
                                if len(samples) < 3:
                                    # Sample one identifying value from the row so the
                                    # accounting block can show *what* got filtered.
                                    for key in ('executable_name', 'app_name', 'name', 'filename', 'service_name', 'app_path'):
                                        if record.get(key):
                                            samples.append(str(record[key])[:80])
                                            break
                                continue

                            # ENHANCEMENT: Extract identity using core engine with feather metadata
                            name, path, hash_val, id_type = self.core_engine.extract_identity_info(record, feather_metadata)

                            if name or path or hash_val:
                                # ENHANCEMENT: Normalize identity name to get base and suffix
                                base_name, suffix = self.core_engine.normalize_identity_name(name) if name else (name, "")

                                # Normalize identity key (uses base_name internally)
                                identity_key = intern(self.core_engine.normalize_identity_key(name, path, hash_val))

                                variant_key = intern(sub_identity_key(name)) if name else ""

                                # The first timestamp in priority order - what the
                                # anchor clustering sorts and groups by.
                                ts = None
                                for ts_field in ts_fields:
                                    v = record.get(ts_field)
                                    if v:
                                        ts = str(v)
                                        break
                                ref = ((feather_id, table_name, rowid, ts, variant_key or '(base)')
                                       if rowid is not None else
                                       (feather_id, table_name, None, ts, variant_key or '(base)', record))

                                # Identity / variant details are only read the first
                                # time an identity or a variant appears (in feather
                                # order, then row order) - keep them for those rows
                                # only, not for millions of repeats.
                                info = None
                                if identity_key not in seen_keys or (variant_key and (identity_key, variant_key) not in seen_variants):
                                    info = (base_name, name, path, hash_val, suffix)
                                    seen_keys.add(identity_key)
                                    if variant_key:
                                        seen_variants.add((identity_key, variant_key))
                                extracted.append((identity_key, variant_key, bool(suffix or name), info, ref))
                                stats['identities'].add(identity_key)
                                stats['extracted'] += 1
                            else:
                                # Record reached us, no filter rejected it,
                                # but no identity could be extracted.
                                # Account explicitly so the analyst can
                                # tell apart "filtered" from "no identity".
                                stats['dropped_no_identity'] += 1
                                samples = stats['drop_samples']['no_identity']
                                if len(samples) < 3:
                                    samples.append(list(record.keys())[:6])

                except OperationCancelledException:
                    raise
                except Exception as e:
                    stats['dropped_read_error'] += 1
                    samples = stats['drop_samples']['read_error']
                    if len(samples) < 3:
                        samples.append(f"{table}: {type(e).__name__}: {e}")
                    # Always log at WARN - the previous behaviour gated
                    # this on verbose_logging, which meant table-read
                    # failures vanished silently in production.
                    logger.warning(
                        f"[Identity Engine] Failed to read table {table!r} "
                        f"from feather {feather_id!r}: {e}"
                    )
        finally:
            conn.close()

        # Calculate filtered count (records that didn't produce identities)
        stats['filtered'] = stats['total'] - stats['extracted']

        stored = False
        if cache is not None and cache_key is not None:
            try:
                cache.note_load()
                # ~200 bytes a reference (tuple + rowid + timestamp string);
                # the shared strings are interned. Sized here: walking 3.8M
                # rows to measure them cost as much as reading them.
                cache.put(cache_key, (extracted, stats), size_bytes=len(extracted) * 200)
                # a put refused for its size, or evicted at once, is not held
                stored = cache_key in cache
            except Exception as e:
                logger.warning(f"[Identity Engine] Could not cache {feather_id}: {e}")
                try:
                    stored = cache_key in cache
                except Exception:
                    stored = True        # unknown: never this wing's to empty
        if not stored:
            # Read for this wing alone: the wing may empty it once merged
            # (_owned_extract; a cache hit above never sets it).
            self._owned_extract = extracted

        return extracted, self._copy_stats(stats)

    def _loading_progress(self, feather_id, done, total):
        """'Loading feather X: n / N rows' in the log every 2 s while a feather
        reads; the bar hears about it every _BAR_EVERY_S."""
        import time as _time
        now = _time.monotonic()
        log_due = done >= total or now - getattr(self, '_last_load_progress', 0.0) >= 2.0
        if not log_due and now - getattr(self, '_last_load_bar', 0.0) < _BAR_EVERY_S:
            return
        self._last_load_bar = now
        if log_due:
            self._last_load_progress = now
        self._emit_phase_progress(f"Loading {feather_id}", done, total, unit="rows", log=log_due,
                                  wing_fraction=self._wing_fraction_loading(feather_id, done, total))

    def _plan_wing_progress(self, feather_paths):
        """Where each feather's read sits on this wing's bar: {feather_id:
        (start, share)}, sharing _LOAD_SHARE by file size (rows on disk).

        A feather an earlier wing of the run already read comes from the run's
        cache at once: it gets no share, and the wing's reading share shrinks
        with it - a wing that reads nothing new is all correlating. (Without
        this, wings 2 and 3 of a run opened with a 7% jump.)"""
        import os as _os
        sizes = {}
        for fid, path in feather_paths.items():
            try:
                sizes[fid] = max(1, _os.path.getsize(path))
            except (OSError, TypeError):
                sizes[fid] = 1
        cached = self._feathers_in_run_cache(feather_paths)
        whole = float(sum(sizes.values())) or 1.0
        fresh = float(sum(s for fid, s in sizes.items() if fid not in cached))
        load_share = _load_share_for(fresh) * fresh / whole
        plan, start = {}, 0.0
        for fid in feather_paths:
            share = 0.0 if fid in cached or not fresh else load_share * sizes[fid] / fresh
            plan[fid] = (start, share)
            start += share
        self._wing_progress_plan = plan
        self._wing_load_share = load_share
        return plan

    def _feathers_in_run_cache(self, feather_paths):
        """The feathers of this wing the run's feather cache already holds
        (looked up without counting a hit or a miss)."""
        cache = getattr(self, '_feather_cache', None)
        if cache is None:
            return set()
        held = set()
        for fid, path in feather_paths.items():
            try:
                key = cache.key(path, self._filter_signature(),
                                kind="identity_records:%s" % fid)
                if key in cache:
                    held.add(fid)
            except Exception:
                pass
        return held

    def _wing_fraction_loading(self, feather_id, done, total):
        """How far through this wing the read of `feather_id` has got (0-1), or
        None outside a planned wing (direct calls, tests)."""
        slot = (getattr(self, '_wing_progress_plan', None) or {}).get(feather_id)
        if slot is None:
            return None
        start, share = slot
        return start + share * (min(max(done / total, 0.0), 1.0) if total else 0.0)

    def _wing_fraction_correlating(self, done, total):
        load = getattr(self, '_wing_load_share', _LOAD_SHARE)
        return load + (1.0 - load) * (min(max(done / total, 0.0), 1.0) if total else 1.0)

    def set_post_step_plan(self, slots):
        """Where the steps after the identities sit on the wing's bar: {step:
        (start, share)} from progress_tracking.plan_wing_steps, set by the
        pipeline before each wing (D152-CEBAR3). Empty: the steps run as
        before, telling the log only what they always did."""
        self._post_step_plan = dict(slots or {})

    def _post_step(self, step, matches=None):
        """A StepProgress for `step` when the pipeline planned it, else a
        context that does nothing."""
        plan = getattr(self, '_post_step_plan', None) or {}
        if step not in plan:
            import contextlib
            return contextlib.nullcontext()
        from .progress_tracking import StepProgress, POST_STEP_LABELS, expected_step_seconds
        return StepProgress(self._emit_step_phase, POST_STEP_LABELS[step], slot=plan[step],
                            expected_s=expected_step_seconds(step, matches),
                            log=print, prefix="[Identity Engine]")

    def _emit_step_phase(self, phase):
        """A post-identity step's phase event (StepProgress) to the bar."""
        try:
            event = ProgressEvent(
                event_type=ProgressEventType.WINDOW_PROGRESS,
                timestamp=datetime.now(),
                overall_progress=self.progress_tracker._create_overall_progress(),
                message=str(phase.get('label', '')),
                additional_data={'phase_progress': dict(phase)},
            )
            self.progress_tracker._emit_event(event)
        except Exception as e:
            logger.debug(f"[Identity Engine] step progress not emitted: {e}")

    def _emit_phase_progress(self, label, done, total, unit="items", log=True, wing_fraction=None):
        """A phase the analyst can see: the log line (print reaches the
        Execution log) and an event the progress bar and status line read.

        log=False tells the bar only - its updates come more often than the
        log's lines. wing_fraction is how far through the whole wing this
        point is (0-1), so the bar shows the wing rather than restarting for
        every feather and phase."""
        if log:
            pct = (done / total * 100.0) if total else 0.0
            print(f"[Identity Engine] {label}: {done:,}/{total:,} {unit} ({pct:.0f}%)")
        try:
            phase = {'label': label, 'done': int(done), 'total': int(total), 'unit': unit}
            if wing_fraction is not None:
                phase['wing_fraction'] = float(wing_fraction)
            event = ProgressEvent(
                event_type=ProgressEventType.WINDOW_PROGRESS,
                timestamp=datetime.now(),
                overall_progress=self.progress_tracker._create_overall_progress(),
                message=label,
                additional_data={'phase_progress': phase},
            )
            self.progress_tracker._emit_event(event)
        except Exception as e:
            logger.debug(f"[Identity Engine] phase progress not emitted: {e}")

    @staticmethod
    def _copy_extracted(extracted):
        """Hand each wing its own record dicts.

        The merge tags every record with `_sub_variant_key` and hands it to
        match building, so wings must not share the dict objects a cached
        feather holds - one wing's tagging would otherwise show up in another
        wing's evidence. A shallow copy is enough: the values are scalars read
        out of SQLite, and it costs a fraction of the read it replaces.
        """
        return [(identity_key, base_name, name, path, hash_val, suffix,
                 variant_key, dict(record))
                for (identity_key, base_name, name, path, hash_val, suffix,
                     variant_key, record) in extracted]

    @staticmethod
    def _copy_stats(stats):
        """A per-wing copy of the accounting, so one wing cannot amend another's."""
        copied = dict(stats)
        copied['identities'] = set(stats.get('identities') or ())
        copied['drop_samples'] = {
            bucket: list(samples)
            for bucket, samples in (stats.get('drop_samples') or {}).items()
        }
        return copied

    def _release_wing_handles(self) -> None:
        """Close what a wing that failed left open: the feather connections
        of its row fetcher and its streaming writer (D152-CEBAR3)."""
        fetcher = getattr(self, '_row_fetcher', None)
        if fetcher is not None:
            try:
                fetcher.close()
            except Exception:
                pass
        writer, self._open_writer = getattr(self, '_open_writer', None), None
        if writer is not None:
            try:
                writer.close()
            except Exception:
                try:
                    writer.conn.close()
                except Exception:
                    pass

    def _process_wing(self, wing_config: Any, processed_identities_offset: int, total_identities_global: int) -> Tuple[List[CorrelationMatch], int, Dict[str, Dict]]:
        """One wing, with Python's cyclic garbage collector off while it runs.

        A wing builds an index of every identity it reads - 5.8M references
        on a large case - and the collector's full passes walked all of it
        while holding the GIL: the window stood still for a second and more
        at a time while the feathers loaded (D152-FREEZE; every stall over
        100 ms on the synthetic harness was one of those passes). The index
        holds no reference cycles - it is freed by reference counting - so
        the collector is off for the wing and back to what it was afterwards,
        whether the wing finishes, is stopped or fails.
        """
        import gc
        was_enabled = gc.isenabled()
        gc.disable()
        try:
            return self._process_wing_core(wing_config, processed_identities_offset,
                                           total_identities_global)
        finally:
            if was_enabled:
                gc.enable()

    def _stop_due(self) -> bool:
        """True when Stop was asked for. Looks no more often than every
        _CANCEL_CHECK_S, so it can sit inside a loop."""
        import time as _time
        now = _time.monotonic()
        if now - getattr(self, '_last_stop_poll', 0.0) < _CANCEL_CHECK_S:
            return False
        self._last_stop_poll = now
        tracker = getattr(self, 'progress_tracker', None)
        try:
            return bool(tracker is not None and tracker.is_cancelled())
        except Exception:
            return False

    def _process_wing_core(self, wing_config: Any, processed_identities_offset: int, total_identities_global: int) -> Tuple[List[CorrelationMatch], int, Dict[str, Dict]]:
        """
        Process a single wing configuration with identity-specific progress tracking.
        Supports streaming mode for incremental database writes.
        
        Args:
            wing_config: Wing configuration object
            processed_identities_offset: Number of identities already processed in previous wings
            total_identities_global: Total estimated identities across all wings
            
        Returns:
            Tuple of (list of correlation matches, number of identities processed in this wing, feather statistics dict)
        """
        import sqlite3
        import uuid
        from pathlib import Path
        
        wing_id = getattr(wing_config, 'wing_id', f'wing_{processed_identities_offset}')
        wing_name = getattr(wing_config, 'wing_name', f'Wing {processed_identities_offset}')
        
        # Check if streaming mode is enabled
        streaming_enabled = self._output_dir is not None and self._execution_id is not None
        streaming_writer = None
        result_id = None
        
        if streaming_enabled:
            # Initialize streaming writer
            from .database_persistence import StreamingMatchWriter
            db_path = Path(self._output_dir) / "correlation_results.db"
            streaming_writer = StreamingMatchWriter(str(db_path), batch_size=1000)
            self._open_writer = streaming_writer         # closed if the wing fails
            
            # Create result record in database
            result_id = streaming_writer.create_result(
                execution_id=self._execution_id,
                wing_id=wing_id,
                wing_name=wing_name,
                feathers_processed=0, # Will update later
                total_records_scanned=0 # Will update later
            )
            # Remember which row this wing streamed into. Without it the
            # CorrelationResult returned to the pipeline carries `_result_id = 0`,
            # `ResultsDatabase.save_result` takes its INSERT branch, and the wing
            # ends up with TWO rows in `results` - the streamed one and a copy.
            # `executions.total_matches` is SUM(results.total_matches), so every
            # identity wing reported exactly double its real match count and the
            # Wing Breakdown listed it twice.
            self._streamed_result_ids.append(result_id)
            logger.info(f"[Identity Engine] Streaming mode active: writing to result_id={result_id}")
        
        # Start wing processing progress with identity-specific formatting
        self.progress_tracker.start_window(
            window_id=f"identity_wing_{wing_id}",
            window_start_time=datetime.now(),
            window_end_time=datetime.now()
        )
        
        # Log identity-specific progress (only if verbose)
        if self.verbose_logging:
            logger.info(f"Processing identity wing {wing_id}")
        
        # Only print if debug mode is enabled
        if self.debug_mode:
            logger.info(f"[Identity Engine] Processing wing: {wing_name}")
        
        matches = [] # Only used if streaming is disabled
        match_count = 0 # Track total matches for both modes
        identity_index = {} # identity_key -> list of records
        total_records = 0
        feathers_with_records = []
        
        # Get feather paths from stored value
        feather_paths = getattr(self, '_current_feather_paths', {})
        
        if not feather_paths:
            if self.verbose_logging:
                logger.warning(f"No feather paths available for wing {wing_id}")
            if self.debug_mode:
                logger.info(f"[Identity Engine] WARNING: No feather paths available")
            
            if streaming_writer:
                streaming_writer.close()

            # Three values, like every other return: the caller unpacks
            # (matches, identities, feather_stats).
            return matches, 0, {}

        if self.debug_mode:
            logger.info(f"[Identity Engine] Loading {len(feather_paths)} feathers...")
        
        # Step 1: Load records from all feather databases and index by identity
        total_feathers = len(feather_paths)
        logger.info(f"[Identity Engine] Loading {total_feathers} feathers...")
        
        # Track per-feather extraction statistics
        feather_stats = {} # feather_id -> {total, extracted, identities}
        identity_feathers = {} # identity_key -> set of feather_ids
        variant_index = {} # (identity_key, variant_key) -> sub-identity dict

        # Where each feather's read sits on this wing's progress bar.
        self._plan_wing_progress(feather_paths)

        feather_count = 0
        for feather_id, db_path in feather_paths.items():
            feather_count += 1
            extracted = None
            extracted_owned = False
            try:
                # The expensive half - read, filter, extract - now lives in
                # _extract_feather_identities(), which a run-scoped cache can
                # serve to every wing that names this feather. What stays here
                # is the merge into THIS wing's identity index, which is
                # per-wing by definition and cheap.
                self._owned_extract = None
                extracted, stats = self._extract_feather_identities(feather_id, db_path)
                # Emptied after the merge only when read for this wing alone
                # and not held by the run's feather cache (_drain_owned).
                extracted_owned = self._owned_extract is extracted
                self._owned_extract = None
                feather_stats[feather_id] = stats

                feather_records = 0

                for (identity_key, record_variant_key, has_name, info, ref) in extracted:

                    # Stop is looked at while millions of rows are merged
                    # too (D152-FREEZE): this loop never looked.
                    if not (feather_records % _MERGE_CHECK_ROWS) and self._stop_due():
                        self.progress_tracker.check_cancellation()

                    if identity_key not in identity_index:
                        # Create new identity entry with sub-identity tracking.
                        # The first row of an identity in a feather always
                        # carries its details (info).
                        base_name, name, path, hash_val, suffix = info
                        identity_index[identity_key] = {
                            'base_name': base_name, # Base name without suffix
                            'name': name, # Original full name
                            'path': path,
                            'hash': hash_val,
                            'records': [],
                            'sub_identities': [] # Track all versions/variants
                        }
                        identity_feathers[identity_key] = set()

                    # Track sub-identity. Dedup uses the canonical
                    # sub_identity_key (case-fold + extension strip
                    # but version qualifier preserved), so
                    # "Chrome.exe v1.0" and "chrome.exe v2.0" stay
                    # as separate variants instead of collapsing
                    # to one entry. Single source of truth lives
                    # in identity_grouping.sub_identity_key - both
                    # engines and both viewers agree. A dict finds the
                    # variant (it was a scan of every variant per row).
                    if has_name and record_variant_key:
                        vkey = (identity_key, record_variant_key)
                        sub_match = variant_index.get(vkey)
                        if sub_match is None:
                            if identity_index[identity_key]['sub_identities'] and self.debug_mode:
                                logger.debug(
                                    f"[Identity Engine] identity_key={identity_key!r} "
                                    f"now bundles another sub-variant {record_variant_key!r} - "
                                    f"review if they should be separate identities"
                                )
                            sub_match = {
                                'full_name': info[1],
                                'suffix': info[4],
                                'variant_key': record_variant_key,
                                'record_count': 0,
                            }
                            identity_index[identity_key]['sub_identities'].append(sub_match)
                            variant_index[vkey] = sub_match
                        sub_match['record_count'] += 1

                    # The record's sub-variant tag travels in its reference
                    # and is put on the record when the match is built.
                    identity_index[identity_key]['records'].append(ref)
                    identity_feathers[identity_key].add(feather_id)
                    feather_records += 1
                    total_records += 1

                _drain_owned(extracted, extracted_owned)
                extracted = None

                # Requirement 5.2: Log extraction completion with identity count
                unique_identities = len(feather_stats[feather_id]['identities'])
                logger.info(f"[Identity Engine] [OK] Extracted {unique_identities} unique identities from {feather_id}")

                # Requirement 5.3: Log filtering summary if any were filtered.
                # Show per-reason breakdown so the analyst can see WHY records
                # were dropped, not just the aggregate. "filtered" stays as
                # the legacy total = by_filter + no_identity + read_error.
                stats = feather_stats[feather_id]
                if stats['filtered'] > 0:
                    detail_parts = []
                    if stats['dropped_by_filter']:
                        smp = stats['drop_samples']['by_filter']
                        suffix_text = f" e.g. {smp}" if smp else ""
                        detail_parts.append(f"by_filter={stats['dropped_by_filter']}{suffix_text}")
                    if stats['dropped_no_identity']:
                        detail_parts.append(f"no_identity={stats['dropped_no_identity']}")
                    if stats['dropped_read_error']:
                        smp = stats['drop_samples']['read_error']
                        suffix_text = f" ({'; '.join(str(s) for s in smp)})" if smp else ""
                        detail_parts.append(f"read_error={stats['dropped_read_error']}{suffix_text}")
                    detail_str = ' '.join(detail_parts) if detail_parts else ''
                    logger.info(
                        f"[Identity Engine] Dropped {stats['filtered']} records from {feather_id}"
                        + (f" - {detail_str}" if detail_str else '')
                    )

                # Requirement 5.6: Log if feather was skipped due to no valid identities
                if unique_identities == 0:
                    logger.info(f"[Identity Engine] Skipped {feather_id}: No valid identities found")

                if feather_records > 0:
                    feathers_with_records.append(feather_id)

                    if self.verbose_logging:
                        logger.info(f" Loaded {feather_records} records from {feather_id}")

            except OperationCancelledException:
                if streaming_writer:
                    streaming_writer.close()
                # Stopped while loading: what was read goes a piece at a time
                # here, not in one go when the exception lets the frame go.
                _drain_owned(extracted, extracted_owned)
                extracted = None
                _drain(identity_index)
                _drain(identity_feathers)
                _drain(variant_index)
                raise
            except Exception as e:
                # Requirement 5.5: Log errors processing feather
                logger.info(f"[Identity Engine] Error processing {feather_id}: {e}")
                logger.error(f"Error loading feather {feather_id}: {e}")
        
        # Requirement 5.4 & 5.8: Show detailed extraction statistics summary
        total_filtered = sum(stats.get('filtered', 0) for stats in feather_stats.values())
        
        logger.info(f"\n[Identity Engine] Identity Extraction Summary:")
        logger.info(f" Total Records Processed: {total_records:,}")
        logger.info(f" Unique Identities Found: {len(identity_index):,}")
        logger.info(f" Identities Filtered: {total_filtered:,}")
        
        logger.info(f"\n[Identity Engine] Extraction Statistics by Feather:")
        logger.info(f" {'Feather':<30} {'Records':<15} {'Extracted':<15} {'Filtered':<15} {'Identities':<15}")
        logger.info(f" {'-'*30} {'-'*15} {'-'*15} {'-'*15} {'-'*15}")
        
        for fid, stats in sorted(feather_stats.items(), key=lambda x: x[1]['total'], reverse=True):
            if stats['total'] == 0:
                continue
            
            records_str = f"{stats['total']:,}"
            extracted_str = f"{stats['extracted']:,}"
            filtered_str = f"{stats.get('filtered', 0):,}"
            unique_identities = len(stats['identities'])
            identities_str = f"{unique_identities:,}"
            
            # Truncate feather name if too long
            display_fid = fid if len(fid) <= 28 else fid[:25] + "..."
            
            logger.info(f" {display_fid:<30} {records_str:<15} {extracted_str:<15} {filtered_str:<15} {identities_str:<15}")
        
        # Requirement 3.6: Cross-feather correlations section - DISABLED for cleaner output
        # logger.info(f"\n[Identity Engine] Cross-Feather Correlations (identities in 2+ feathers):")
        
        # Requirement 3.4: Filter to show only identities in 2+ feathers
        multi_feather = [(k, v) for k, v in identity_feathers.items() if len(v) > 1]
        # multi_feather.sort(key=lambda x: len(x[1]), reverse=True)
        
        # if multi_feather:
        # # Show top 10 cross-feather identities
        # for identity_key, feather_set in multi_feather[:10]:
        # name = identity_index[identity_key]['name'] or identity_index[identity_key]['path'] or 'unknown'
        # 
        # # Requirement 3.1, 3.2, 3.3: Apply smart truncation to identity names
        # name = self._smart_truncate_path(name, max_length=60)
        # 
        # # Requirement 2.1, 2.2, 2.3: Deduplicate feather names
        # # Extract base feather name (before first underscore or hyphen)
        # feather_base_names = set()
        # for f in feather_set:
        # # Split on underscore or hyphen and take first part
        # base_name = f.split('_')[0].split('-')[0]
        # feather_base_names.add(base_name)
        # 
        # # Requirement 2.2: Sort alphabetically
        # feather_names = sorted(feather_base_names)
        # 
        # # Requirement 2.4, 2.5, 3.7: Consistent formatting with count matching displayed names
        # logger.info(f" {name}: Found in {len(feather_names)} feathers ({', '.join(feather_names)})")
        # else:
        # # Requirement 3.5: Don't log identities found in only 1 feather
        # logger.info(f" No identities found across multiple feathers")
        
        # Requirement 2.6, 3.6: Add cross-feather summary with totals
        # Calculate unique feathers across all multi-feather identities (for internal tracking only)
        # all_unique_feathers = set()
        # for _, feather_set in multi_feather:
        # for f in feather_set:
        # base_name = f.split('_')[0].split('-')[0]
        # all_unique_feathers.add(base_name)
        # 
        # logger.info(f"[Identity Engine] Cross-Feather Summary: {len(multi_feather)} identities across {len(all_unique_feathers)} unique feathers")
        
        logger.info(f"\n[Identity Engine] Correlating {len(identity_index):,} identities...")
        
        min_matches = 1 # identities of one record still form anchors; the floor below filters them
        # The Wing's corroboration floor (Identity honours
        # minimum_matches as Time does). Identity emitted every anchor, so
        # 75,274 of 76,369 matches on an example case named one feather
        # and correlated nothing.
        feather_floor = self._feather_floor(wing_config)
        from .behaviour_context import context_feather_ids, corroborating_count
        _context_ids = context_feather_ids(wing_config)
        self._anchor_wing = wing_config
        # The Wing's targets (wing_targets): an identity is kept when its name
        # or path is the target application and its path the target path.
        # Event IDs are a row's, and the identities here are formed before the
        # rows are read, so they are said to be unused rather than ignored.
        from .wing_targets import WingTargets
        wing_targets = WingTargets(wing_config)
        if wing_targets.active:
            print(f"[Identity Engine] Wing narrowed to {wing_targets.describe()}")
        if wing_targets.event_ids:
            print("[Identity Engine] The Wing's Event ID target is not applied by the Identity "
                  "engine (it groups identities before reading rows); run it as a Time Wing to "
                  "filter by Event ID.")
        below_floor_dropped = 0
        # The Wing's own time window clusters its anchors: a Wing written for a
        # burst (60 minutes, a brute-force spray) or a day (1440) was clustered
        # at a fixed 180 minutes whatever it said. 180 when the Wing names none.
        time_window_minutes = wing_time_window_minutes(wing_config)
        
        # Diagnostic counters
        single_record_identities = 0
        single_feather_identities = 0
        multi_feather_identities = 0
        total_anchors = 0
        match_counter = 0 # Counter to ensure unique match IDs
        
        # Task 8.2: Initialize progress reporter for identity processing
        # Requirements: 4.1, 4.2, 4.3, 4.4
        # PERFORMANCE: Use less frequent reporting for large datasets to reduce overhead
        total_identities = len(identity_index)
        
        # Adaptive progress reporting based on dataset size
        if total_identities > 100000:
            report_interval = 2.0 # Report every 2% for very large datasets
        elif total_identities > 50000:
            report_interval = 2.0 # Report every 2% for large datasets
        else:
            report_interval = 1.0 # Report every 1% for smaller datasets
        
        progress_reporter = CorrelationProgressReporter(
            total_items=total_identities,
            report_percentage_interval=report_interval,
            phase_name="Identity Correlation"
        )
        
        logger.info(f"[Identity Engine] PERFORMANCE: Using {report_interval}% progress reporting for {total_identities:,} identities")
        
        # Task 9.2: Initialize stall monitor for identity processing
        # Requirements: 5.2, 5.3, 5.4, 5.5
        # Detects stalls when no progress for 300 seconds (5 minutes)
        stall_monitor = CorrelationStallMonitor(stall_timeout_seconds=300)
        
        # Report initial progress (0%)
        progress_reporter.force_report()
        
        # Task 9.2: Update stall monitor at start
        stall_monitor.update_progress(0, current_stage="identity_processing", last_operation="started_identity_correlation")
        
        # Performance optimization: Check stall less frequently (every 20000 identities for large datasets)
        if total_identities > 100000:
            stall_check_interval = 20000 # Less frequent for very large datasets
        else:
            stall_check_interval = 10000 # Standard frequency
        
        logger.info(f"[Identity Engine] PERFORMANCE: Stall check every {stall_check_interval:,} identities")
        
        processed_count = 0
        # An identity whose rows span fewer corroborating feathers than the
        # floor cannot make an anchor that reaches it - an anchor holds some
        # of the identity's rows - so its rows are not read and no match is
        # built (D152-FREEZE: 618,173 of 618,394 identities on a test case,
        # mft_usn names no logon could share, each read back row by row only
        # to be dropped; 15-60 identities a second). Its anchors are still
        # counted, from the times its references carry, by the clustering
        # the built anchors use: the match ids (the counter) and the "not
        # emitted" count are what they were. Never in review mode, never
        # with a floor of 1 or 0: every anchor is emitted there.
        skip_below_floor = feather_floor > 1 and not self.low_confidence_review_mode
        # Stop is looked at by the clock (_CANCEL_CHECK_S), not every 15,000
        # identities, and always before the first.
        last_cancel_check = None
        # Full rows are read back by rowid only when a match is built.
        self._row_fetcher = _RowFetcher(feather_paths)
        # The Wing's own semantic rules (match per anchor, advanced per
        # identity), annotating the matches they hit.
        from .wing_rule_pass import WingRulePass
        rule_pass = WingRulePass(
            wing_config,
            semantic_manager=getattr(self.semantic_integration, 'semantic_manager', None))
        self._wing_rule_passes.append(rule_pass)
        import time as _time
        last_phase_emit = 0.0
        last_bar_emit = 0.0

        def pause_here(identity_key):
            """The Stop, saved: the matches so far, the results row PAUSED
            with how far the identities got."""
            logger.info(f"[Identity Engine] Correlation paused by user")
            # Update progress to show paused state
            progress_reporter.processed_items = processed_count
            logger.info(f"[Identity Correlation] PAUSED: {processed_count:,}/{total_identities:,} identities processed ({processed_count/total_identities*100:.1f}%)")

            # Save partial results to database for resume capability
            if streaming_enabled and streaming_writer:
                logger.info(f"[Identity Engine] Saving {match_count:,} partial matches to database...")
                streaming_writer.flush()

                # Update result record with partial counts and paused status
                streaming_writer.update_result_counts(
                    result_id=result_id,
                    total_matches=match_count,
                    feathers_processed=len(feathers_with_records),
                    total_records_scanned=total_records,
                    status="PAUSED",
                    progress_info={
                        'identities_processed': processed_count,
                        'total_identities': total_identities,
                        'percentage_complete': processed_count/total_identities*100,
                        'last_identity_key': identity_key,
                        'pause_timestamp': datetime.now().isoformat()
                    }
                )

                streaming_writer.close()
                logger.info(f"[Identity Engine] [OK] Partial results saved - can resume later")

            self._row_fetcher.close()
            # What is left of the index goes a piece at a time (_drain).
            _drain(identity_index)
            _drain(identity_feathers)
            _drain(variant_index)
            # Return partial results for immediate display
            return matches, processed_count, feather_stats

        # The identities in the order they were found, each taken out of the
        # index as it is handled, so the index is freed as the loop goes
        # instead of all at once when the wing returns (D152-FREEZE: 150 ms
        # of a still window for 50k identities, seconds on a large case).
        identity_order = list(identity_index)
        for identity_key in identity_order:
            identity_data = identity_index.pop(identity_key)
            identity_feathers.pop(identity_key, None)
            for sub in identity_data.get('sub_identities') or ():
                variant_index.pop((identity_key, sub.get('variant_key')), None)

            now = _time.monotonic()
            if last_cancel_check is None or now - last_cancel_check >= _CANCEL_CHECK_S:
                last_cancel_check = now
                try:
                    self.progress_tracker.check_cancellation()
                except Exception:
                    return pause_here(identity_key)

            # Task 9.2: Check for stall periodically (not every iteration for performance)
            # Requirements: 5.2, 5.3, 5.4
            if processed_count % stall_check_interval == 0:
                if stall_monitor.check_for_stall():
                    diagnostics = stall_monitor.get_stall_diagnostics()
                    logger.error(f"Correlation stalled during identity processing. Diagnostics: {diagnostics}")
                    raise CorrelationStallException(
                        f"Correlation stalled: No progress for {diagnostics['time_since_last_progress']:.1f} seconds. "
                        f"Last operation: {diagnostics['last_successful_operation']}"
                    )

            records = identity_data['records']

            # Get unique feathers for this identity
            feather_ids = list(set(r[0] for r in records))

            # Count by category
            if len(records) == 1:
                single_record_identities += 1
            elif len(feather_ids) == 1:
                single_feather_identities += 1
            else:
                multi_feather_identities += 1

            # Create anchors for this identity using temporal clustering
            in_target = (not wing_targets.active or
                         wing_targets.identity_matches(identity_data.get('name'), identity_data.get('path')))
            below_floor = skip_below_floor and (
                sum(1 for fid in feather_ids if fid not in _context_ids) < feather_floor)
            if len(records) >= min_matches and in_target and below_floor:
                # Every anchor would be dropped by the floor below: counted,
                # not built (see skip_below_floor).
                anchor_count = len(self._cluster_anchor_refs(records, time_window_minutes))
                match_counter += anchor_count
                below_floor_dropped += anchor_count
            elif len(records) >= min_matches and in_target:
                # Log hash processing for first few identities or periodically
                if self.debug_mode and (processed_count < 5 or processed_count % 1000 == 0):
                    logger.info(f"[Identity Engine] Processing identity {processed_count}: {len(records)} records, {len(feather_ids)} feathers")
                    logger.info(f"[Identity Engine] Identity key: {identity_key[:50]}...")
                    logger.info(f"[Identity Engine] About to create temporal anchors (will trigger hash calculations)")

                try:
                    identity_anchors = self._create_temporal_anchors(
                        records,
                        identity_data,
                        time_window_minutes,
                        feather_paths,
                        match_counter_start=match_counter
                    )
                except _IdentityStopped:
                    # Stop inside an identity of many anchors: it is left
                    # out, and the wing pauses before it.
                    return pause_here(identity_key)

                if self.debug_mode and (processed_count < 5 or processed_count % 1000 == 0):
                    logger.info(f"[Identity Engine] Created {len(identity_anchors)} anchors for identity {processed_count}")

                # Increment match counter for next identity
                match_counter += len(identity_anchors)

                if feather_floor > 1 and not self.low_confidence_review_mode:
                    # A Behaviour feather is context, never corroboration
                    # (engine/behaviour_context).
                    kept = [a for a in identity_anchors
                            if (corroborating_count(a.feather_records or {}, _context_ids)
                                if _context_ids else
                                (getattr(a, 'feather_count', 0) or len(a.feather_records or {})))
                            >= feather_floor]
                    below_floor_dropped += len(identity_anchors) - len(kept)
                    identity_anchors = kept

                if rule_pass.enabled:
                    rule_pass.annotate(identity_data, records, identity_anchors)

                # Handle streaming vs in-memory
                if streaming_enabled and streaming_writer:
                    # Task 1.1: Apply scoring to each match before writing to database
                    # Requirements: 1.1, 1.2, 1.3, 1.4
                    # NO semantic mappings during correlation - will be applied in Identity Semantic Phase
                    for match in identity_anchors:
                        # Apply weighted scoring (NO semantic mappings during correlation)
                        scored_match = self._apply_scoring_to_single_match(match, wing_config)
                        streaming_writer.write_match(result_id, scored_match)
                        match_count += 1
                else:
                    # Store in memory (old behavior)
                    matches.extend(identity_anchors)
                    match_count += len(identity_anchors)

                total_anchors += len(identity_anchors)

            # Task 8.2: Update progress (will auto-report at 1%, 2%, 3%, etc.)
            # Requirements: 4.2, 4.3, 4.4
            processed_count += 1
            progress_reporter.update(items_processed=1)
            now = _time.monotonic()
            log_due = now - last_phase_emit >= 1.0 or processed_count == total_identities
            if log_due or now - last_bar_emit >= _BAR_EVERY_S:
                # The log line every second; the bar more often, so it walks.
                last_bar_emit = now
                if log_due:
                    last_phase_emit = now
                self._emit_phase_progress(
                    "Correlating identities", processed_count, total_identities,
                    unit="identities", log=log_due,
                    wing_fraction=self._wing_fraction_correlating(processed_count, total_identities))

            # Task 9.2: Update stall monitor periodically (every 10000 identities for performance)
            # Requirements: 5.2, 5.4
            if processed_count % stall_check_interval == 0:
                stall_monitor.update_progress(
                    processed_count,
                    current_stage="identity_processing",
                    last_operation=f"processed_identity_{processed_count}"
                )
        # Each identity was taken out as it was handled; the order list and
        # the per-variant index go the same way.
        _drain(identity_order)
        _drain(identity_feathers)
        _drain(variant_index)

        # Task 8.2: Report final progress (100%)
        # Requirements: 4.1, 4.5
        progress_reporter.force_report()
        self._row_fetcher.close()
        rule_pass.log_summary()
        
        # Flush any remaining matches in streaming mode
        if streaming_enabled and streaming_writer:
            logger.info(f"[Identity Engine] Flushing {match_count:,} matches to database...")
            streaming_writer.flush()
            
            # Update result record with final counts
            # Note: feather_metadata will be calculated and saved later in execute() method
            streaming_writer.update_result_counts(
                result_id=result_id,
                total_matches=match_count,
                feathers_processed=len(feathers_with_records),
                total_records_scanned=total_records
            )
            
            streaming_writer.close()
            
            # Give SQLite a moment to release the lock
            import time
            time.sleep(0.1)
            
            logger.info(f"[Identity Engine] Saved {match_count:,} matches to database")
        
        # Show completion
        logger.info(f"[Identity Engine] Created {total_anchors:,} anchors")
        
        if self.debug_mode:
            logger.info(f"[Identity Engine] Breakdown:")
            logger.info(f"[Identity Engine] - Single record: {single_record_identities:,}")
            logger.info(f"[Identity Engine] - Same feather: {single_feather_identities:,}")
            logger.info(f"[Identity Engine] - Multi-feather: {multi_feather_identities:,} (correlated)")

        if below_floor_dropped:
            # Said where the analyst reads the run: fewer matches than before
            # is the floor working, not evidence missing.
            print(f"[Identity Engine] {below_floor_dropped:,} anchor(s) spanning fewer than "
                  f"{feather_floor} feathers were not emitted (the Wing's minimum_matches). "
                  f"Set low_confidence_review_mode to see them labelled Low.")
        
        if self.verbose_logging:
            logger.info(f"Created {match_count} correlation matches for wing {wing_id}")

        # Complete wing processing progress with identity-specific details
        self.progress_tracker.complete_window(
            window_id=f"identity_wing_{wing_id}",
            window_start_time=datetime.now(),
            window_end_time=datetime.now(),
            records_found=total_records,
            matches_created=match_count,
            feathers_with_records=feathers_with_records,
            memory_usage_mb=None
        )

        # Engine-level evidence accounting. Sum the per-feather drop
        # buckets so the analyst can verify "no evidence left over" at
        # a glance. Every record that reached the engine ended up in
        # one of: extracted-into-an-identity, dropped-by-filter,
        # dropped-no-identity, or dropped-read-error.
        total_dropped_by_filter = sum(s.get('dropped_by_filter', 0) for s in feather_stats.values())
        total_dropped_no_identity = sum(s.get('dropped_no_identity', 0) for s in feather_stats.values())
        total_dropped_read_error = sum(s.get('dropped_read_error', 0) for s in feather_stats.values())
        total_seen = sum(s.get('total', 0) for s in feather_stats.values())
        total_extracted = sum(s.get('extracted', 0) for s in feather_stats.values())

        logger.info(f"\n[Identity Engine] Evidence accounting (wing {wing_id}):")
        logger.info(f"[Identity Engine] • Records seen: {total_seen:,}")
        logger.info(f"[Identity Engine] • Records extracted into identities: {total_extracted:,}")
        logger.info(f"[Identity Engine] • Identities formed: {total_identities:,}")
        logger.info(f"[Identity Engine] • Matches emitted: {match_count:,}")
        if total_dropped_by_filter:
            logger.info(f"[Identity Engine] • Dropped by filter: {total_dropped_by_filter:,}")
        if total_dropped_no_identity:
            logger.info(f"[Identity Engine] • Dropped (no extractable identity): {total_dropped_no_identity:,}")
        if total_dropped_read_error:
            logger.info(f"[Identity Engine] • Dropped (table read error): {total_dropped_read_error:,}")

        return matches, total_identities, feather_stats
    
    def _cluster_anchor_refs(self, records: List[Any], time_window_minutes: int) -> List[Tuple[List[Any], str, str]]:
        """An identity's records grouped into its temporal anchors, in the
        order the anchors are made: (records, start time, end time) per
        anchor, the records without a time last as one more anchor ("", "").

        The one clustering of the Identity engine: the anchors that are built
        (_create_temporal_anchors) and the anchors only counted for an
        identity below the floor (_process_wing) both come from here, so the
        count can never differ from what building would have made.

        A record's time is the first timestamp its reference carries (read
        when the feather streamed); times parse with parse_anchor_time
        (standard library only), so the anchors do not depend on whether
        dateutil is installed (E8)."""
        records_with_timestamps = []
        records_without_timestamps = []
        for record in records:
            timestamp = record[3]
            if timestamp:
                records_with_timestamps.append((timestamp, record))
            else:
                records_without_timestamps.append(record)

        # Sort records by timestamp
        records_with_timestamps.sort(key=lambda x: x[0])

        # Cluster records into temporal anchors based on time proximity. The
        # anchor end is parsed once and carried forward.
        groups = []
        current_anchor_records = []
        current_anchor_start = None
        current_anchor_end = None
        dt_anchor_end = None
        dt_anchor_end_ok = False

        for timestamp, record in records_with_timestamps:
            dt_current = parse_anchor_time(timestamp)
            dt_current_ok = dt_current is not None
            if not current_anchor_records:
                # Start first anchor
                current_anchor_records = [record]
                current_anchor_start = timestamp
            else:
                should_create_new_anchor = False
                try:
                    if not (dt_current_ok and dt_anchor_end_ok):
                        raise ValueError("unparsable timestamp")
                    # If the time difference exceeds the window, a new anchor
                    time_diff = (dt_current - dt_anchor_end).total_seconds() / 60
                    if abs(time_diff) > time_window_minutes:
                        should_create_new_anchor = True
                except Exception:
                    # An unparsable time stays in the current anchor.
                    pass

                if should_create_new_anchor:
                    groups.append((current_anchor_records, current_anchor_start, current_anchor_end))
                    current_anchor_records = [record]
                    current_anchor_start = timestamp
                else:
                    current_anchor_records.append(record)
            current_anchor_end = timestamp
            dt_anchor_end, dt_anchor_end_ok = dt_current, dt_current_ok

        if current_anchor_records:
            groups.append((current_anchor_records, current_anchor_start, current_anchor_end))

        # Records without timestamps make a separate anchor. It has no time:
        # it was stamped with the moment the engine ran, which put undated
        # evidence on the timeline at the analysis and made two runs of the
        # same case disagree.
        if records_without_timestamps:
            groups.append((records_without_timestamps, "", ""))
        return groups

    def _create_temporal_anchors(self, records: List[Dict[str, Any]], identity_data: Dict[str, Any],
                                time_window_minutes: int, feather_paths: Dict[str, str],
                                match_counter_start: int = 0) -> List[CorrelationMatch]:
        """
        Create temporal anchors by clustering records into time windows.

        Args:
            records: List of records for this identity
            identity_data: Identity metadata (name, path, hash)
            time_window_minutes: Time window size for clustering
            feather_paths: Dictionary of feather paths

        Returns:
            List of CorrelationMatch objects (one per anchor)

        Raises _IdentityStopped when Stop arrives between two anchors of an
        identity (looked at every _CANCEL_CHECK_S): an identity of thousands
        of anchors was otherwise built to its end first.
        """
        anchors = []
        for index, (group, start, end) in enumerate(
                self._cluster_anchor_refs(records, time_window_minutes)):
            if index and self._stop_due():
                raise _IdentityStopped()
            anchor_match = self._create_anchor_match(
                group,
                identity_data,
                start,
                end,
                feather_paths,
                match_counter=match_counter_start + len(anchors)
            )
            if anchor_match:
                anchors.append(anchor_match)
        return anchors
    
    def _create_anchor_match(self, records: List[Dict[str, Any]], identity_data: Dict[str, Any],
                            start_time: str, end_time: str, feather_paths: Dict[str, str],
                            match_counter: int = 0) -> Optional[CorrelationMatch]:
        """
        Create a CorrelationMatch for a temporal anchor.
        
        Args:
            records: Records in this anchor
            identity_data: Identity metadata
            start_time: Anchor start time
            end_time: Anchor end time
            feather_paths: Dictionary of feather paths
            
        Returns:
            CorrelationMatch object or None
        """
        if not records:
            return None
        # References -> the full records, read back by rowid
        if isinstance(records[0], tuple):
            fetcher = getattr(self, '_row_fetcher', None)
            if fetcher is None:
                fetcher = self._row_fetcher = _RowFetcher(feather_paths)
            records = fetcher.records(records)
            if not records:
                return None

        # PERFORMANCE OPTIMIZED: Use simplified hash-based deduplication
        # Deduplicate records using a fast hash set for O(N) performance
        feather_records_dict = {}
        seen_hashes = {} # Track seen record hashes per feather
        
        # Debug logging for hash calculation
        hash_start_time = None
        if self.debug_mode:
            import time
            hash_start_time = time.time()
            logger.info(f"[Identity Engine] HASH: Processing {len(records)} records for anchor")
        
        hash_stats = {
            'total_records': len(records),
            'unique_hashes': 0,
            'duplicate_hashes': 0,
            'feathers_involved': set(),
            'timestamp_fields_found': 0,
            'records_without_timestamp': 0
        }
        
        for record_idx, record in enumerate(records):
            fid = record.get('_feather_id', 'unknown')
            hash_stats['feathers_involved'].add(fid)
            
            if fid not in feather_records_dict:
                feather_records_dict[fid] = []
                seen_hashes[fid] = set()
            
            # PERFORMANCE: Create a fast hash using only essential fields
            # Use timestamp + name + path for deduplication (much faster than all fields)
            ts = None
            for ts_field in self.core_engine.timestamp_field_patterns:
                if ts_field in record and record[ts_field]:
                    ts = str(record[ts_field])
                    hash_stats['timestamp_fields_found'] += 1
                    break
            
            if ts is None:
                hash_stats['records_without_timestamp'] += 1
                if self.debug_mode and record_idx < 3: # Log first few records without timestamp
                    logger.info(f"[Identity Engine] HASH: Record {record_idx} has no timestamp, feather={fid}")
            
            # Create fast hash from essential fields only
            name = record.get('name', '')
            path = record.get('path', '')
            
            # Log hash creation for debugging (first few records only)
            if self.debug_mode and record_idx < 3:
                logger.info(f"[Identity Engine] HASH: Record {record_idx} - ts='{ts}', name='{name[:30]}...', path='{path[:30]}...', fid='{fid}'")
            
            # A duplicate is an identical ROW, not "same time + name + path":
            # MFT rows have no name / path keys, so every MFT record of an
            # identity sharing its first timestamp collapsed into one and the
            # rest of that evidence was dropped.
            record_hash = hash((fid, tuple(v for k, v in record.items()
                                           if k not in _INTERNAL_KEYS)))
            
            if self.debug_mode and record_idx < 3:
                logger.info(f"[Identity Engine] HASH: Record {record_idx} hash = {record_hash}")
            
            # Check if we've seen this hash before (fast O(1) lookup)
            if record_hash not in seen_hashes[fid]:
                seen_hashes[fid].add(record_hash)
                feather_records_dict[fid].append(record)
                hash_stats['unique_hashes'] += 1
                
                if self.debug_mode and record_idx < 3:
                    logger.info(f"[Identity Engine] HASH: Record {record_idx} is unique, added to feather {fid}")
            else:
                hash_stats['duplicate_hashes'] += 1
                
                if self.debug_mode and record_idx < 3:
                    logger.info(f"[Identity Engine] HASH: Record {record_idx} is duplicate, skipped for feather {fid}")
        
        # Log hash statistics
        if self.debug_mode:
            hash_end_time = time.time()
            hash_duration = hash_end_time - hash_start_time if hash_start_time else 0
            
            logger.info(f"[Identity Engine] HASH STATS:")
            logger.info(f" Total records processed: {hash_stats['total_records']}")
            logger.info(f" Unique hashes created: {hash_stats['unique_hashes']}")
            logger.info(f" Duplicate hashes found: {hash_stats['duplicate_hashes']}")
            logger.info(f" Feathers involved: {len(hash_stats['feathers_involved'])} ({', '.join(sorted(hash_stats['feathers_involved']))})")
            logger.info(f" Records with timestamps: {hash_stats['timestamp_fields_found']}")
            logger.info(f" Records without timestamps: {hash_stats['records_without_timestamp']}")
            logger.info(f" Hash processing time: {hash_duration:.4f} seconds")
            
            dedup_rate = (hash_stats['duplicate_hashes'] / hash_stats['total_records'] * 100) if hash_stats['total_records'] > 0 else 0
            logger.info(f" Deduplication rate: {dedup_rate:.1f}%")
            
            if hash_stats['total_records'] > 0 and hash_duration > 0:
                records_per_second = hash_stats['total_records'] / hash_duration
                logger.info(f" Hash performance: {records_per_second:.0f} records/second")
        
        # Flatten for CorrelationMatch
        flattened_feather_records = {}
        for fid, record_list in feather_records_dict.items():
            # Always include ALL records consistently (whether 1 or many)
            # This ensures no data loss and consistent behavior
            flattened_feather_records[fid] = record_list if record_list else []
            
            # Log record inclusion for verification
            if record_list and self.debug_mode:
                logger.debug(f"[Identity Engine] Included {len(record_list)} records for feather_id={fid}")
        
        if self.debug_mode:
            logger.info(f"[Identity Engine] MATCH: Flattened to {len(flattened_feather_records)} feather records")
        
        # Get unique feathers (fast)
        feather_ids = list(feather_records_dict.keys())
        
        # PERFORMANCE: Use counter-based ID with execution_id for guaranteed uniqueness
        # Include execution_id and counter to prevent collisions
        import time
        # The execution and the run's own counter make the id unique, and the
        # same on a rerun of the same case (the counter follows the engine's
        # deterministic order), so two runs can be compared match by match.
        # The clock was part of it, which made every rerun's ids differ; it is
        # kept only when there is no execution to scope the counter.
        if self._execution_id:
            match_id = f"match_e{self._execution_id}_{match_counter}_{len(feather_ids)}"
        else:
            match_id = f"match_{int(time.time() * 1000000)}_{match_counter}_{len(feather_ids)}"
        
        if self.debug_mode:
            logger.info(f"[Identity Engine] MATCH: Generated ID = {match_id}")
            logger.info(f"[Identity Engine] MATCH: Feathers involved = {feather_ids}")
            logger.info(f"[Identity Engine] MATCH: Creating CorrelationMatch with {len(feather_ids)} feathers")
        
        # Confidence labeling — parity with the time engine. A match
        # with only one feather of evidence is tagged "Low - single
        # feather" so the analyst's High view focuses on real cross-
        # feather correlation. Multi-feather matches stay "High".
        # Without this every identity-engine match was tagged High by
        # default, drowning the genuine cross-feather signal under a
        # flood of single-feather (mostly mft_usn-only) entries.
        n_feathers = len(feather_ids)
        if n_feathers <= 1:
            confidence_category = "Low - single feather"
            confidence_score = 0.5
        else:
            confidence_category = "High"
            confidence_score = 1.0

        # Path-based impersonation detection. With name-only identity
        # grouping (so cross-feather matches actually form) we lose the
        # ability to separate "chrome.exe in C:\Program Files" from
        # "chrome.exe in C:\Temp" at the identity-key level. Instead,
        # after the match is formed, scan all records' path-like fields
        # and classify them as TRUSTED (Program Files, Windows), USER
        # (Users\<name>), or SUSPICIOUS (Temp, root drive, AppData
        # randomized folders). A match that has BOTH a trusted and a
        # suspicious path is a red flag for impersonation / sideloading.
        impersonation_flag = self._detect_impersonation(flattened_feather_records)

        # Create match
        match = CorrelationMatch(
            match_id=match_id,
            timestamp=start_time,
            feather_records=flattened_feather_records,
            match_score=confidence_score,
            feather_count=n_feathers,
            time_spread_seconds=0, # Simplified for performance
            # The Wing's anchor priority (anchor_choice), not list order.
            anchor_feather_id=choose_anchor(feather_ids, getattr(self, '_anchor_wing', None)),
            anchor_artifact_type='Identity',
            matched_application=identity_data.get('base_name', identity_data['name']), # Use base name for display
            matched_file_path=identity_data['path'],
            confidence_score=confidence_score,
            confidence_category=confidence_category,
        )
        if impersonation_flag:
            # Stash on semantic_data so the GUI / downstream readers
            # surface it alongside other rule-derived tags. Created
            # lazily to avoid clobbering existing semantic_data.
            sd = getattr(match, 'semantic_data', None) or {}
            if not isinstance(sd, dict):
                sd = {}
            sd['impersonation_alert'] = impersonation_flag
            match.semantic_data = sd
        
        # Add anchor metadata
        match.anchor_start_time = start_time
        match.anchor_end_time = end_time
        match.anchor_record_count = len(records)
        
        # ENHANCEMENT: Add sub-identity information if available
        # This allows UI to show grouped versions/variants
        if 'sub_identities' in identity_data and identity_data['sub_identities']:
            match.sub_identities = identity_data['sub_identities']
            match.has_sub_identities = True
            match.sub_identity_count = len(identity_data['sub_identities'])
        else:
            match.sub_identities = []
            match.has_sub_identities = False
            match.sub_identity_count = 0

        return match

    # Path categorisation for impersonation detection. Lowercased
    # substring matches against each record's path-like fields.
    # All entries lowercase — the matcher lowercases the field value
    # before testing.
    #
    # TRUSTED — legitimate install / system locations on Windows
    # (Mac/Linux paths included as defense for cross-platform cases).
    # A binary observed only in these locations is unlikely to be
    # impersonating a system file.
    _IMPERSONATION_TRUSTED_PREFIXES = (
        # Windows install roots (forward + back slash + volume-id variants)
        r'c:\program files', 'c:/program files',
        r'c:\program files (x86)', 'c:/program files (x86)',
        r'c:\windows', 'c:/windows',
        r'c:\windows\system32', 'c:/windows/system32',
        r'c:\windows\syswow64', 'c:/windows/syswow64',
        r'c:\windows\winsxs', 'c:/windows/winsxs',
        r'c:\windows\assembly', 'c:/windows/assembly',
        r'c:\windows\microsoft.net', 'c:/windows/microsoft.net',
        r'c:\windows\servicing', 'c:/windows/servicing',
        r'c:\windows\inf', 'c:/windows/inf',
        r'c:\windows\boot', 'c:/windows/boot',
        r'c:\windows\fonts', 'c:/windows/fonts',
        r'c:\windows\policydefinitions', 'c:/windows/policydefinitions',
        r'c:\program files\common files', 'c:/program files/common files',
        r'c:\program files (x86)\common files', 'c:/program files (x86)/common files',
        r'c:\program files\windowsapps', 'c:/program files/windowsapps',
        r'c:\programdata\microsoft', 'c:/programdata/microsoft',
        # BAM / SRUM use /device/harddiskvolumeN/ instead of c:\
        '/program files/', '\\program files\\',
        '/program files (x86)/', '\\program files (x86)\\',
        '/windows/system32/', '\\windows\\system32\\',
        '/windows/syswow64/', '\\windows\\syswow64\\',
        '/windows/winsxs/', '\\windows\\winsxs\\',
        '/windows/microsoft.net/', '\\windows\\microsoft.net\\',
        '/windows/assembly/', '\\windows\\assembly\\',
        '/windows/servicing/', '\\windows\\servicing\\',
        # Common vendor data folders that are legitimate (driver/OEM
        # software typically lives under ProgramData\Vendor\)
        r'c:\programdata\microsoft\windows defender', 'c:/programdata/microsoft/windows defender',
        # Apple / Unix paths — defensive coverage if a case ever
        # carries cross-platform artifacts
        '/applications/', '/system/library/', '/usr/bin/', '/usr/sbin/',
        '/usr/local/bin/', '/bin/', '/sbin/', '/system/applications/',
    )

    # SUSPICIOUS — locations malware commonly hides in. A binary
    # observed in any of these AND in a trusted location with the
    # same identity is a strong impersonation signal.
    _IMPERSONATION_SUSPICIOUS_PREFIXES = (
        # Temp / cache folders
        r'c:\temp', 'c:/temp',
        r'c:\windows\temp', 'c:/windows/temp',
        r'c:\users\public', 'c:/users/public',
        r'\appdata\local\temp', '/appdata/local/temp',
        r'\appdata\roaming\temp', '/appdata/roaming/temp',
        r'\appdata\local\microsoft\windows\inetcache',
        '/appdata/local/microsoft/windows/inetcache',
        r'\appdata\local\microsoft\windows\temporary internet files',
        '/appdata/local/microsoft/windows/temporary internet files',
        r'c:\windows\system32\tasks', 'c:/windows/system32/tasks',
        r'c:\perflogs', 'c:/perflogs',
        r'c:\intel', 'c:/intel',
        r'c:\$recycle.bin', 'c:/$recycle.bin',
        '/recycle.bin/', '\\$recycle.bin\\',
        '/$recycle.bin/', '\\recycle.bin\\',
        # Download / staging folders (binaries here mimicking system
        # names are highly suspicious)
        r'\downloads\\', '/downloads/',
        '\\downloads\\', '/downloads',
        r'\desktop\\', '/desktop/',
        # Unix temp
        '/tmp/', '\\tmp\\', '/var/tmp/', '/dev/shm/',
        # Removable media — top-level binaries on D:, E:, F:, etc.
        # are unusual unless on an installer disc
        r'd:\\', 'd:/', r'e:\\', 'e:/', r'f:\\', 'f:/', r'g:\\', 'g:/',
        # Public / shared writable directories
        r'c:\programdata\temp', 'c:/programdata/temp',
        # Startup / Run targets pointing into Temp (a binary autostarting
        # from %TEMP% is almost always malware)
        r'\start menu\programs\startup',
        '/start menu/programs/startup',
        # Network-share execution
        '\\\\', 'smb://', 'file://',
        # AppData\Local\<random>\<random>.exe — common dropper layout.
        # We can't pattern-match the random parts cheaply; the temp /
        # cache rules above catch the strongest signals.
    )

    # Record fields that hold a path-like string. Sourced from the
    # canonical identities.json registry — pulling from these specific
    # categories means the path-impersonation check automatically picks
    # up new field synonyms added to the registry without code edits
    # here. Built lazily on first access so the import order is
    # tolerant of missing-config environments. Falls back to a baked-in
    # tuple if the registry isn't loadable.
    _PATH_FIELDS_CACHED: Optional[Tuple[str, ...]] = None

    @classmethod
    def _path_fields(cls) -> Tuple[str, ...]:
        """Lazy-load the path-field list from identities.json."""
        if cls._PATH_FIELDS_CACHED is not None:
            return cls._PATH_FIELDS_CACHED
        out: List[str] = []
        seen: set = set()
        # Categories from identities.json that carry path-like strings.
        # Order matters: forensic-strength fields first
        # (reconstructed_path, target_path), then weaker ones (command).
        path_categories = (
            'file_path', 'target_path', 'source_path',
            'parent_directory', 'image_path',
            'command_line', 'registry_key',
            # Service / scheduled-task image fields
            'service_image_path', 'scheduled_task_path',
        )
        try:
            from utils.standard_fields import StandardFields as _SF
            for cat in path_categories:
                for syn in _SF.category('identities', cat):
                    if syn not in seen:
                        seen.add(syn)
                        out.append(syn)
        except Exception:
            out = [] # registry not available; use fallback below
        if not out:
            # Defensive fallback — keep the engine working when the
            # registry can't be loaded (test harness, broken install).
            out = [
                'reconstructed_path', 'full_path', 'path', 'file_path',
                'target_path', 'Local_Path', 'Source_Path',
                'image_path', 'ImagePath', 'executable_path', 'app_path',
                'command', 'CommandLine', 'command_line',
                'registry_path', 'key_path',
                'lower_case_long_path', 'long_path',
                'original_path', 'original_filename',
                'parent_path',
            ]
        cls._PATH_FIELDS_CACHED = tuple(out)
        return cls._PATH_FIELDS_CACHED

    def _detect_impersonation(self, feather_records: Dict[str, List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
        """Return a small dict describing impersonation evidence, or None.

        A match is flagged when its records contain BOTH a trusted-
        location path (Program Files, Windows\\System32, WinSxS,
        WindowsApps, ProgramData\\Microsoft) AND a suspicious-location
        path (Temp, Downloads, Public, AppData\\Local\\Temp, Recycle
        Bin, removable drive root, network share, $Recycle.Bin) for
        the SAME identity. Same path can't count on both sides:
        SUSPICIOUS wins (so ``c:\\windows\\temp\\...`` is treated as
        suspicious even though ``c:\\windows`` would otherwise match
        trusted). The classification is substring-based against the
        record's known path-like fields; lowercased for case
        insensitivity.
        """
        if not feather_records:
            return None
        path_fields = self._path_fields()
        trusted_paths: List[str] = []
        suspicious_paths: List[str] = []
        seen_paths: set = set() # avoid re-classifying the same path twice
        for fid, records in feather_records.items():
            if not records:
                continue
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                for field in path_fields:
                    val = rec.get(field)
                    if not val:
                        continue
                    pl = str(val).lower()
                    if pl in seen_paths:
                        continue
                    seen_paths.add(pl)
                    # Suspicious FIRST — a path under c:\windows\temp
                    # should not double-count as trusted just because
                    # c:\windows is a trusted prefix. Once a path is
                    # marked suspicious it's not eligible for trusted.
                    if any(p in pl for p in self._IMPERSONATION_SUSPICIOUS_PREFIXES):
                        if len(suspicious_paths) < 3:
                            suspicious_paths.append(pl)
                        continue
                    if any(p in pl for p in self._IMPERSONATION_TRUSTED_PREFIXES):
                        if len(trusted_paths) < 3:
                            trusted_paths.append(pl)
        if trusted_paths and suspicious_paths:
            return {
                'severity': 'high',
                'reason': 'same identity observed in both trusted and suspicious locations',
                'trusted_paths_sample': trusted_paths,
                'suspicious_paths_sample': suspicious_paths,
            }
        return None

    def _are_records_identical(self, record1: Dict[str, Any], record2: Dict[str, Any]) -> bool:
        """
        Check if two records are identical (same data and same timestamp).
        
        Args:
            record1: First record
            record2: Second record
            
        Returns:
            True if records are identical, False otherwise
        """
        # Get timestamps from both records
        ts1 = None
        ts2 = None
        
        for ts_field in self.core_engine.timestamp_field_patterns:
            if ts_field in record1 and record1[ts_field]:
                ts1 = str(record1[ts_field])
                break
        
        for ts_field in self.core_engine.timestamp_field_patterns:
            if ts_field in record2 and record2[ts_field]:
                ts2 = str(record2[ts_field])
                break
        
        # If timestamps are different, records are different
        if ts1 != ts2:
            return False
        
        # Compare key fields (excluding internal metadata fields)
        exclude_fields = {'_feather_id', '_table', '_rowid'}
        
        # Get all keys from both records (excluding internal fields)
        keys1 = set(k for k in record1.keys() if k not in exclude_fields)
        keys2 = set(k for k in record2.keys() if k not in exclude_fields)
        
        # If different keys, records are different
        if keys1 != keys2:
            return False
        
        # Compare values for all keys
        for key in keys1:
            val1 = record1.get(key)
            val2 = record2.get(key)
            
            # Convert to string for comparison (handles different types)
            str_val1 = str(val1) if val1 is not None else ''
            str_val2 = str(val2) if val2 is not None else ''
            
            if str_val1 != str_val2:
                return False
        
        # All fields match - records are identical
        return True
    
    def _report_identity_milestone(self, processed_identities: int, total_identities: int):
        """
        Report identity processing milestone with specific formatting.
        
        Args:
            processed_identities: Number of identities processed so far
            total_identities: Total number of identities to process
        """
        # Calculate progress percentage
        progress_percent = (processed_identities / total_identities * 100) if total_identities > 0 else 0
        
        # Always print percentage progress
        print(f"[Identity Engine] Progress: {progress_percent:.1f}% complete ({processed_identities:,}/{total_identities:,} identities)")
        
        # Log identity-specific progress format (only if verbose)
        if self.verbose_logging:
            logger.info(f"Processing identity {processed_identities} of {total_identities} ({progress_percent:.1f}% complete)")
        
        # Report to progress tracker with identity-specific message
        from .progress_tracking import ProgressEvent, ProgressEventType
        
        # Create identity-specific progress event
        event = ProgressEvent(
            event_type=ProgressEventType.WINDOW_PROGRESS,
            timestamp=datetime.now(),
            overall_progress=self.progress_tracker._create_overall_progress(),
            message=f"Processing identity {processed_identities} of {total_identities}",
            additional_data={
                'identity_progress': {
                    'processed_identities': processed_identities,
                    'total_identities': total_identities,
                    'progress_percent': progress_percent,
                    'engine_type': 'identity_based'
                }
            }
        )
        
        # Emit the event to all listeners
        self.progress_tracker._emit_event(event)
    
    def _emit_identity_progress(self, processed_identities: int, total_identities: int):
        """
        Emit identity progress update (alias for _report_identity_milestone).
        
        Args:
            processed_identities: Number of identities processed so far
            total_identities: Total number of identities to process
        """
        self._report_identity_milestone(processed_identities, total_identities)
    
    def _extract_semantic_data_from_records(self, 
                                           enhanced_records: Dict[str, Dict]) -> Dict[str, Any]:
        """
        Extract semantic data from enhanced feather records.
        
        This method iterates through enhanced records that have been processed by
        the semantic integration layer and extracts the _semantic_mappings from each
        record to build a consolidated semantic_data dict for the CorrelationMatch.
        
        Args:
            enhanced_records: Dict of feather_id -> enhanced record with _semantic_mappings
            
        Returns:
            Consolidated semantic_data dict for the match containing:
            - Individual semantic mappings keyed by feather_id.field_name
            - _metadata with mappings_applied flag and count
            
        Requirements: 1.2, 1.3
        """
        semantic_data = {}
        mappings_count = 0
        
        for feather_id, record in enhanced_records.items():
            if not isinstance(record, dict):
                continue
            
            semantic_mappings = record.get('_semantic_mappings', {})
            if not semantic_mappings:
                continue
            
            for field_name, mapping_info in semantic_mappings.items():
                if isinstance(mapping_info, dict) and 'semantic_value' in mapping_info:
                    # Use feather_id.field_name as key to avoid collisions
                    key = f"{feather_id}.{field_name}" if feather_id else field_name
                    semantic_data[key] = {
                        'semantic_value': mapping_info['semantic_value'],
                        'technical_value': mapping_info.get('technical_value', ''),
                        'description': mapping_info.get('description', ''),
                        'category': mapping_info.get('category', ''),
                        'confidence': mapping_info.get('confidence', 1.0),
                        'rule_name': mapping_info.get('rule_name', field_name),
                        'feather_id': feather_id
                    }
                    mappings_count += 1
        
        # Add metadata
        semantic_data['_metadata'] = {
            'mappings_applied': mappings_count > 0,
            'mappings_count': mappings_count,
            'engine_type': self.__class__.__name__
        }
        
        # Task 11.1: Add debug logging for semantic data extraction
        # Requirements: 7.1, 7.2 - Log semantic mapping application details
        if getattr(self, 'verbose_logging', False) and mappings_count > 0:
            logger.debug(f"[Identity Engine] Extracted semantic data: {mappings_count} mappings from {len(enhanced_records)} records")
            # Log summary of semantic values found
            semantic_values = [v.get('semantic_value', '') for k, v in semantic_data.items() 
                             if k != '_metadata' and isinstance(v, dict)]
            if semantic_values:
                unique_values = list(set(semantic_values))[:5] # Show first 5 unique values
                logger.debug(f"[Identity Engine] Semantic values sample: {unique_values}")
        
        return semantic_data
    
    def _apply_semantic_mappings(self, 
                               matches: List[CorrelationMatch], 
                               wing_configs: List[Any]) -> List[CorrelationMatch]:
        """
        Apply semantic mappings to correlation matches with comprehensive error handling.
        
        IMPORTANT: This method checks the SemanticMappingController to determine if
        per-record semantic mapping should be skipped (when Identity Semantic Phase is enabled).
        
        Task 6.1: Enhanced graceful degradation for semantic mapping failures
        Requirements: 7.1, 7.2, 7.3 - Ensure correlation continues even if semantic mapping fails
        Requirements: 1.5, 2.5 - Semantic processing isolation (skip if Identity Semantic Phase enabled)
        
        Args:
            matches: List of correlation matches
            wing_configs: Wing configurations for context
            
        Returns:
            Enhanced matches with semantic mapping information (or original matches if skipped)
        """
        # CRITICAL: Check if per-record semantic mapping should be skipped
        # This ensures semantic processing isolation when Identity Semantic Phase is enabled
        from ..identity_semantic_phase import SemanticMappingController
        
        # Check if we have a semantic mapping controller that says to skip per-record mapping
        if hasattr(self, 'semantic_mapping_controller'):
            if not self.semantic_mapping_controller.should_apply_per_record_semantic_mapping():
                if self.verbose_logging:
                    logger.info("[Identity Engine] Skipping per-record semantic mapping - will be applied in Identity Semantic Phase")
                logger.info("[Identity Engine] Semantic mapping deferred to Identity Semantic Phase")
                return matches
        
        # Task 6.1: Check if semantic integration is available before proceeding
        if not hasattr(self, 'semantic_integration') or not self.semantic_integration:
            logger.warning("Semantic integration not available - skipping semantic mapping")
            print("[SEMANTIC] WARNING: Semantic integration not initialized - continuing without semantic mapping")
            return matches
        
        if not self.semantic_integration.is_enabled():
            if self.verbose_logging:
                logger.info("Semantic mapping is disabled, skipping mapping application")
            print("[SEMANTIC] INFO: Semantic mapping disabled - continuing correlation")
            return matches
        
        # Task 6.1: Check semantic integration health before processing
        if not self.semantic_integration.is_healthy():
            logger.warning("Semantic integration health check failed - continuing without semantic mapping")
            print("[SEMANTIC] WARNING: Semantic integration unhealthy - continuing correlation without semantic mapping")
            return matches

        if self.verbose_logging:
            logger.info(f"Applying semantic mappings to {len(matches)} correlation matches")
        
        enhanced_matches = []
        errors_count = 0
        critical_failure = False
        
        try:
            for i, match in enumerate(matches):
                try:
                    # Log progress for large datasets (only if verbose)
                    if self.verbose_logging and len(matches) > 100 and i % 50 == 0:
                        logger.info(f"Processing semantic mappings: {i}/{len(matches)} matches completed")
                    
                    # Convert match feather_records to format expected by semantic integration
                    # IMPORTANT: Include feather_id in each record so semantic rules can match
                    records_list = []
                    for feather_id, record in match.feather_records.items():
                        record_with_feather = record.copy() if isinstance(record, dict) else {'value': record}
                        record_with_feather['_feather_id'] = feather_id
                        records_list.append(record_with_feather)
                    
                    # Apply semantic mappings with error handling
                    enhanced_records_list = self.semantic_integration.apply_to_correlation_results(
                        records_list,
                        wing_id=getattr(match, 'wing_id', None),
                        pipeline_id=getattr(match, 'pipeline_id', None),
                        artifact_type=getattr(match, 'artifact_type', match.anchor_artifact_type)
                    )
                    
                    # Convert back to match format
                    enhanced_feather_records = {}
                    for j, enhanced_record in enumerate(enhanced_records_list):
                        # Use original keys if available, otherwise use index
                        original_keys = list(match.feather_records.keys())
                        key = original_keys[j] if j < len(original_keys) else f"record_{j}"
                        enhanced_feather_records[key] = enhanced_record
                    
                    # CRITICAL FIX: Extract actual semantic values from enhanced records
                    # Requirements: 1.1, 1.2 - Store semantic data in CorrelationMatch.semantic_data
                    semantic_data = self._extract_semantic_data_from_records(enhanced_feather_records)
                    
                    # Task 11.1: Log per-match semantic mapping count (Requirements: 7.1, 7.2)
                    if getattr(self, 'debug_mode', False):
                        mappings_count = semantic_data.get('_metadata', {}).get('mappings_count', 0)
                        if mappings_count > 0:
                            logger.debug(f"[Identity Engine] Match {match.match_id}: {mappings_count} semantic mappings applied")
                    
                    # Create enhanced match with actual semantic data (not just a flag)
                    enhanced_match = CorrelationMatch(
                        match_id=match.match_id,
                        timestamp=match.timestamp,
                        feather_records=enhanced_feather_records,
                        match_score=match.match_score,
                        feather_count=match.feather_count,
                        time_spread_seconds=match.time_spread_seconds,
                        anchor_feather_id=match.anchor_feather_id,
                        anchor_artifact_type=match.anchor_artifact_type,
                        matched_application=match.matched_application,
                        matched_file_path=match.matched_file_path,
                        matched_event_id=match.matched_event_id,
                        score_breakdown=match.score_breakdown,
                        confidence_score=match.confidence_score,
                        confidence_category=match.confidence_category,
                        weighted_score=match.weighted_score,
                        time_deltas=match.time_deltas,
                        field_similarity_scores=match.field_similarity_scores,
                        candidate_counts=match.candidate_counts,
                        algorithm_version=match.algorithm_version,
                        wing_config_hash=match.wing_config_hash,
                        is_duplicate=match.is_duplicate,
                        duplicate_info=match.duplicate_info,
                        semantic_data=semantic_data # Now contains actual values
                    )
                    
                    enhanced_matches.append(enhanced_match)
                    
                except Exception as e:
                    # Task 6.1: Log error and continue processing remaining matches
                    # Requirements: 7.1, 7.2, 7.3 - Never stop correlation due to semantic mapping failures
                    errors_count += 1
                    logger.warning(f"Failed to apply semantic mappings to match {match.match_id}: {e}")
                    
                    # Create match with error metadata in semantic_data
                    error_semantic_data = {
                        '_metadata': {
                            'mappings_applied': False,
                            'error': str(e),
                            'error_type': type(e).__name__,
                            'match_id': match.match_id,
                            'engine_type': 'IdentityBasedEngineAdapter',
                            'fallback_reason': 'Individual match semantic mapping failed'
                        }
                    }
                    
                    # Keep original match but add error semantic_data
                    error_match = CorrelationMatch(
                        match_id=match.match_id,
                        timestamp=match.timestamp,
                        feather_records=match.feather_records, # Keep original records
                        match_score=match.match_score,
                        feather_count=match.feather_count,
                        time_spread_seconds=match.time_spread_seconds,
                        anchor_feather_id=match.anchor_feather_id,
                        anchor_artifact_type=match.anchor_artifact_type,
                        matched_application=match.matched_application,
                        matched_file_path=match.matched_file_path,
                        matched_event_id=match.matched_event_id,
                        score_breakdown=match.score_breakdown,
                        confidence_score=match.confidence_score,
                        confidence_category=match.confidence_category,
                        weighted_score=match.weighted_score,
                        time_deltas=match.time_deltas,
                        field_similarity_scores=match.field_similarity_scores,
                        candidate_counts=match.candidate_counts,
                        algorithm_version=match.algorithm_version,
                        wing_config_hash=match.wing_config_hash,
                        is_duplicate=match.is_duplicate,
                        duplicate_info=match.duplicate_info,
                        semantic_data=error_semantic_data
                    )
                    
                    enhanced_matches.append(error_match)
        
        except Exception as e:
            # Task 6.1: Critical failure in semantic mapping - continue correlation without semantic data
            # Requirements: 7.1, 7.2, 7.3 - Never crash correlation due to semantic mapping issues
            critical_failure = True
            logger.error(f"Critical failure in semantic mapping processing: {e}")
            print(f"[SEMANTIC] ERROR: Critical semantic mapping failure - {str(e)[:100]}...")
            print("[SEMANTIC] WARNING: Continuing correlation without semantic mapping")
            
            # Return original matches with error metadata
            enhanced_matches = []
            for match in matches:
                error_semantic_data = {
                    '_metadata': {
                        'mappings_applied': False,
                        'error': str(e),
                        'error_type': type(e).__name__,
                        'engine_type': 'IdentityBasedEngineAdapter',
                        'fallback_reason': 'Critical semantic mapping failure'
                    }
                }
                
                error_match = CorrelationMatch(
                    match_id=match.match_id,
                    timestamp=match.timestamp,
                    feather_records=match.feather_records, # Keep original records
                    match_score=match.match_score,
                    feather_count=match.feather_count,
                    time_spread_seconds=match.time_spread_seconds,
                    anchor_feather_id=match.anchor_feather_id,
                    anchor_artifact_type=match.anchor_artifact_type,
                    matched_application=match.matched_application,
                    matched_file_path=match.matched_file_path,
                    matched_event_id=match.matched_event_id,
                    score_breakdown=match.score_breakdown,
                    confidence_score=match.confidence_score,
                    confidence_category=match.confidence_category,
                    weighted_score=match.weighted_score,
                    time_deltas=match.time_deltas,
                    field_similarity_scores=match.field_similarity_scores,
                    candidate_counts=match.candidate_counts,
                    algorithm_version=match.algorithm_version,
                    wing_config_hash=match.wing_config_hash,
                    is_duplicate=match.is_duplicate,
                    duplicate_info=match.duplicate_info,
                    semantic_data=error_semantic_data
                )
                
                enhanced_matches.append(error_match)
        
        # Add GUI terminal output showing semantic rule detection statistics - SUMMARY ONLY
        # Requirements: 4.1, 4.2, 4.3 - Print detected semantic rules to GUI terminal
        try:
            if not critical_failure:
                # Don't print individual engine summaries - let the integration handle global summary
                semantic_stats = self.semantic_integration.get_mapping_statistics()
                
                # Only show errors if any
                if errors_count > 0:
                    print(f"[SEMANTIC] WARNING: Identity Engine had {errors_count} semantic mapping errors")
            else:
                print("[SEMANTIC] ERROR: Identity Engine semantic mapping failed - correlation completed")
        except Exception as stats_error:
            # Even statistics printing should not crash correlation
            logger.debug(f"Failed to print semantic mapping statistics: {stats_error}")
            # Don't print error to GUI - just continue silently
        
        # Log completion with statistics (only if debug mode)
        if self.debug_mode and not critical_failure:
            try:
                semantic_stats = self.semantic_integration.get_mapping_statistics()
                logger.debug(f"Identity Engine semantic mapping completed: {semantic_stats.mappings_applied} mappings on {len(matches)} matches")
                if errors_count > 0:
                    logger.debug(f"Semantic mapping errors: {errors_count}")
            except Exception as log_error:
                logger.debug(f"Failed to log semantic mapping completion statistics: {log_error}")
        
        return enhanced_matches
    
    def _apply_weighted_scoring(self, 
                              matches: List[CorrelationMatch], 
                              wing_configs: List[Any]) -> List[CorrelationMatch]:
        """
        Apply weighted scoring to correlation matches using integration layer.
        
        Args:
            matches: List of correlation matches
            wing_configs: Wing configurations for scoring context
            
        Returns:
            Matches with weighted scoring information
        """
        scored_matches = []
        case_id = getattr(self.config, 'case_id', None)
        
        # Check if weighted scoring is enabled
        if not self.scoring_integration.is_enabled():
            if self.verbose_logging:
                logger.info("Weighted scoring is disabled, using simple count-based scoring")
            return self._apply_simple_count_scoring(matches, wing_configs)
        
        if self.verbose_logging:
            logger.info(f"Applying weighted scoring to {len(matches)} correlation matches")
        
        for match in matches:
            try:
                # Find appropriate wing config for this match
                wing_config = wing_configs[0] if wing_configs else None # Simplified
                
                if wing_config:
                    # Calculate weighted score using integration layer
                    weighted_score = self.scoring_integration.calculate_match_scores(
                        match.feather_records, wing_config, case_id
                    )
                    
                    # Update match with scoring information. PRESERVE
                    # the single-feather Low label set by _create_anchor_match:
                    # the weighted scorer's interpretation gets computed
                    # from the score breakdown and tends to label even
                    # single-feather matches as "High - Strong Match",
                    # which drowns the genuine cross-feather signal. A
                    # match with only one feather of evidence is always
                    # Low regardless of how the weighted scorer rates
                    # that one feather, so the feather-count test wins.
                    incoming_score = weighted_score.get('score', match.match_score) if isinstance(weighted_score, dict) else match.match_score
                    incoming_category = weighted_score.get('interpretation', match.confidence_category) if isinstance(weighted_score, dict) else match.confidence_category
                    if match.feather_count <= 1:
                        final_confidence_score = 0.5
                        final_confidence_category = "Low - single feather"
                    else:
                        final_confidence_score = incoming_score
                        final_confidence_category = incoming_category

                    scored_match = CorrelationMatch(
                        match_id=match.match_id,
                        timestamp=match.timestamp,
                        feather_records=match.feather_records,
                        match_score=final_confidence_score,
                        feather_count=match.feather_count,
                        time_spread_seconds=match.time_spread_seconds,
                        anchor_feather_id=match.anchor_feather_id,
                        anchor_artifact_type=match.anchor_artifact_type,
                        matched_application=match.matched_application,
                        matched_file_path=match.matched_file_path,
                        matched_event_id=match.matched_event_id,
                        score_breakdown=weighted_score.get('breakdown', match.score_breakdown) if isinstance(weighted_score, dict) else match.score_breakdown,
                        confidence_score=final_confidence_score,
                        confidence_category=final_confidence_category,
                        weighted_score=weighted_score if isinstance(weighted_score, dict) else None,
                        time_deltas=match.time_deltas,
                        field_similarity_scores=match.field_similarity_scores,
                        candidate_counts=match.candidate_counts,
                        algorithm_version=match.algorithm_version,
                        wing_config_hash=match.wing_config_hash,
                        is_duplicate=match.is_duplicate,
                        duplicate_info=match.duplicate_info,
                        semantic_data=getattr(match, 'semantic_data', {})
                    )
                else:
                    # No wing config available, keep original match
                    scored_match = match
                
                scored_matches.append(scored_match)
                
            except Exception as e:
                # If weighted scoring fails for this match, fall back to simple scoring
                if self.verbose_logging:
                    logger.warning(f"Weighted scoring failed for match {match.match_id}: {e}")
                    logger.info(f"Falling back to simple count-based scoring for match {match.match_id}")
                
                # Apply simple scoring to this match
                simple_scored_match = self._apply_simple_count_scoring_to_match(match, wing_configs)
                scored_matches.append(simple_scored_match)
        
        # Log weighted scoring statistics (only if verbose)
        if self.verbose_logging:
            scoring_stats = self.scoring_integration.get_scoring_statistics()
            logger.info(f"Weighted scoring application completed:")
            logger.info(f" Matches processed: {len(matches)}")
            logger.info(f" Scores calculated: {scoring_stats.scores_calculated}")
            logger.info(f" Fallbacks to simple count: {scoring_stats.fallback_to_simple_count}")
            logger.info(f" Average score: {scoring_stats.average_score:.2f}")
        
        # Log detailed scoring summary
        execution_time = (datetime.now() - datetime.now()).total_seconds() # This would be actual execution time
        self.scoring_integration.log_scoring_summary(len(matches), execution_time)
        
        return scored_matches
    
    def _apply_simple_count_scoring(self, 
                                  matches: List[CorrelationMatch], 
                                  wing_configs: List[Any]) -> List[CorrelationMatch]:
        """
        Apply simple count-based scoring as fallback when weighted scoring is disabled.
        
        Args:
            matches: List of correlation matches
            wing_configs: Wing configurations for context
            
        Returns:
            Matches with simple count-based scoring information
        """
        scored_matches = []
        
        for match in matches:
            scored_match = self._apply_simple_count_scoring_to_match(match, wing_configs)
            scored_matches.append(scored_match)
        
        if self.verbose_logging:
            logger.info(f"Simple count-based scoring applied to {len(matches)} matches")
        return scored_matches
    
    def _apply_scoring_to_single_match(self, 
                                       match: CorrelationMatch, 
                                       wing_config: Any) -> CorrelationMatch:
        """
        Apply weighted scoring to a single match.
        Used in streaming mode to score matches before writing to database.
        
        Task 1.1: Remove semantic mapping from correlation processing
        Requirements: 1.1, 1.2, 1.3, 1.4
        Semantic matching will be applied AFTER correlation reaches 100% in Identity Semantic Phase
        
        Args:
            match: Correlation match to process
            wing_config: Wing configuration for context
            
        Returns:
            Match with scoring applied (NO semantic data during correlation)
        """
        try:
            case_id = getattr(self.config, 'case_id', None)
            
            # Task 1.1: NO semantic mapping during correlation
            # Semantic data will be applied in Identity Semantic Phase after 100% completion
            semantic_data = None
            
            # Apply weighted scoring if enabled
            weighted_score = None
            score_breakdown = None
            confidence_score = None
            confidence_category = None
            
            if self.scoring_integration.is_enabled() and wing_config:
                try:
                    weighted_score = self.scoring_integration.calculate_match_scores(
                        match.feather_records, wing_config, case_id
                    )
                    if isinstance(weighted_score, dict):
                        score_breakdown = weighted_score.get('breakdown')
                        confidence_score = weighted_score.get('score')
                        confidence_category = weighted_score.get('interpretation')
                except Exception as e:
                    if getattr(self, 'verbose_logging', False):
                        logger.warning(f"Weighted scoring failed for match {match.match_id}: {e}")
                    # Fall back to simple scoring
                    weighted_score = self._calculate_simple_score(match, wing_config)
            else:
                # Use simple scoring
                weighted_score = self._calculate_simple_score(match, wing_config)
            
            # Create scored match WITHOUT semantic data (will be added in Identity Semantic Phase)
            scored_match = CorrelationMatch(
                match_id=match.match_id,
                timestamp=match.timestamp,
                feather_records=match.feather_records, # Original records, no semantic enhancement
                match_score=weighted_score.get('score', match.match_score) if isinstance(weighted_score, dict) else match.match_score,
                feather_count=match.feather_count,
                time_spread_seconds=match.time_spread_seconds,
                anchor_feather_id=match.anchor_feather_id,
                anchor_artifact_type=match.anchor_artifact_type,
                matched_application=match.matched_application,
                matched_file_path=match.matched_file_path,
                matched_event_id=match.matched_event_id,
                score_breakdown=score_breakdown or match.score_breakdown,
                confidence_score=confidence_score or match.confidence_score,
                confidence_category=confidence_category or match.confidence_category,
                weighted_score=weighted_score if isinstance(weighted_score, dict) else None,
                is_duplicate=match.is_duplicate,
                semantic_data=semantic_data
            )
            
            # Copy anchor metadata
            if hasattr(match, 'anchor_start_time'):
                scored_match.anchor_start_time = match.anchor_start_time
            if hasattr(match, 'anchor_end_time'):
                scored_match.anchor_end_time = match.anchor_end_time
            if hasattr(match, 'anchor_record_count'):
                scored_match.anchor_record_count = match.anchor_record_count
            
            return scored_match
            
        except Exception as e:
            if getattr(self, 'verbose_logging', False):
                logger.warning(f"Error applying scoring to match {match.match_id}: {e}")
            return match
    
    def _calculate_simple_score(self, match: CorrelationMatch, wing_config: Any) -> Dict[str, Any]:
        """Calculate simple count-based score for a match."""
        feather_count = match.feather_count or len(match.feather_records)
        total_feathers = len(getattr(wing_config, 'feathers', [])) if wing_config else feather_count
        
        if total_feathers > 0:
            score = feather_count / total_feathers
            match_percentage = score * 100
            if match_percentage >= 80:
                interpretation = f"Strong Match ({feather_count}/{total_feathers} feathers)"
            elif match_percentage >= 50:
                interpretation = f"Good Match ({feather_count}/{total_feathers} feathers)"
            elif match_percentage >= 25:
                interpretation = f"Partial Match ({feather_count}/{total_feathers} feathers)"
            else:
                interpretation = f"Weak Match ({feather_count}/{total_feathers} feathers)"
        else:
            score = 0.5
            interpretation = f"Match ({feather_count} feathers)"
        
        return {
            'score': score,
            'interpretation': interpretation,
            'breakdown': {
                'feather_count': feather_count,
                'total_feathers': total_feathers,
                'scoring_method': 'simple_count'
            }
        }
    
    def _apply_simple_count_scoring_to_match(self, 
                                           match: CorrelationMatch, 
                                           wing_configs: List[Any]) -> CorrelationMatch:
        """
        Apply simple count-based scoring to a single match.
        
        Args:
            match: Correlation match to score
            wing_configs: Wing configurations for context
            
        Returns:
            Match with simple count-based scoring information
        """
        # Get wing configuration for context
        wing_config = wing_configs[0] if wing_configs else None
        
        # Calculate simple score based on feather count
        feather_count = match.feather_count or len(match.feather_records)
        total_feathers = len(getattr(wing_config, 'feathers', [])) if wing_config else feather_count
        
        # Simple score is just the count of matched feathers
        simple_score = feather_count
        
        # Generate simple interpretation
        if total_feathers > 0:
            match_percentage = (feather_count / total_feathers) * 100
            if match_percentage >= 80:
                interpretation = f"Strong Match ({feather_count}/{total_feathers} feathers)"
            elif match_percentage >= 50:
                interpretation = f"Good Match ({feather_count}/{total_feathers} feathers)"
            elif match_percentage >= 25:
                interpretation = f"Partial Match ({feather_count}/{total_feathers} feathers)"
            else:
                interpretation = f"Weak Match ({feather_count}/{total_feathers} feathers)"
        else:
            interpretation = f"Match ({feather_count} feathers)"
        
        # Create simple scoring breakdown
        simple_breakdown = {
            feather_id: {
                'matched': True,
                'weight': 1.0,
                'contribution': 1.0,
                'tier': 1,
                'tier_name': 'Standard'
            }
            for feather_id in match.feather_records.keys()
        }
        
        # Create simple weighted score structure
        simple_weighted_score = {
            'score': simple_score,
            'interpretation': interpretation,
            'breakdown': simple_breakdown,
            'matched_feathers': feather_count,
            'total_feathers': total_feathers,
            'scoring_mode': 'simple_count'
        }
        
        # Update match with simple scoring information
        return CorrelationMatch(
            match_id=match.match_id,
            timestamp=match.timestamp,
            feather_records=match.feather_records,
            match_score=simple_score,
            feather_count=match.feather_count,
            time_spread_seconds=match.time_spread_seconds,
            anchor_feather_id=match.anchor_feather_id,
            anchor_artifact_type=match.anchor_artifact_type,
            matched_application=match.matched_application,
            matched_file_path=match.matched_file_path,
            matched_event_id=match.matched_event_id,
            score_breakdown=simple_breakdown,
            confidence_score=simple_score,
            confidence_category=interpretation,
            weighted_score=simple_weighted_score,
            time_deltas=match.time_deltas,
            field_similarity_scores=match.field_similarity_scores,
            candidate_counts=match.candidate_counts,
            algorithm_version=match.algorithm_version,
            wing_config_hash=match.wing_config_hash,
            is_duplicate=match.is_duplicate,
            duplicate_info=match.duplicate_info,
            semantic_data=getattr(match, 'semantic_data', {})
        )
    
    def _should_run_identity_semantic_phase(self) -> bool:
        """
        Determine if Identity Semantic Phase should run.
        
        Task 4.1: Add _should_run_identity_semantic_phase() method
        Requirements: 2.1, 2.3
        
        Returns:
            True if phase is enabled and correlation is complete
        """
        # Check if Identity Semantic Phase is enabled in configuration
        # Default to True if not explicitly set
        if not hasattr(self.config, 'identity_semantic_phase_enabled'):
            # Default: enabled
            phase_enabled = True
        else:
            phase_enabled = self.config.identity_semantic_phase_enabled
        
        if not phase_enabled:
            if self.verbose_logging:
                logger.info("[Identity Engine] Identity Semantic Phase disabled in configuration")
            return False
        
        # Check if semantic integration is available
        if not hasattr(self, 'semantic_integration'):
            if self.verbose_logging:
                logger.warning("[Identity Engine] Semantic integration not available")
            return False
        
        # Check if semantic integration is enabled
        if not self.semantic_integration.is_enabled():
            if self.verbose_logging:
                logger.info("[Identity Engine] Semantic integration disabled")
            return False
        
        # All checks passed - phase should run
        return True
    
    def _calculate_score(self, match: CorrelationMatch, wing_config: Any) -> float:
        """
        Calculate score for a match using centralized configuration.
        
        This method delegates to the scoring integration layer which uses
        the centralized score configuration.
        
        Args:
            match: Correlation match to score
            wing_config: Wing configuration for scoring context
        
        Returns:
            Calculated score value
        
        Requirements: 7.2, 8.3
        """
        if self.scoring_integration.is_enabled():
            case_id = getattr(self.config, 'case_id', None)
            weighted_score = self.scoring_integration.calculate_match_scores(
                match.feather_records, wing_config, case_id
            )
            if isinstance(weighted_score, dict):
                return weighted_score.get('score', 0.0)
        
        # Fallback to simple count-based scoring
        feather_count = match.feather_count or len(match.feather_records)
        total_feathers = len(getattr(wing_config, 'feathers', [])) if wing_config else feather_count
        return feather_count / total_feathers if total_feathers > 0 else 0.5
    
    def _interpret_score(self, score: float) -> str:
        """
        Interpret a score value using centralized configuration thresholds.
        
        Args:
            score: Score value to interpret (0.0 to 1.0)
        
        Returns:
            String interpretation ('Critical', 'High', 'Medium', 'Low', or 'Minimal')
        
        Requirements: 7.2, 8.3
        """
        config = self.score_config_manager.get_configuration()
        return config.interpret_score(score)
    
    def _execute_identity_semantic_phase(self, 
                                        correlation_results: CorrelationResult,
                                        wing_configs: List[Any]) -> CorrelationResult:
        """
        Execute Identity Semantic Phase after correlation completes.
        
        This method applies identity-level semantic mappings in a dedicated final analysis phase,
        processing each unique identity once rather than per-record during correlation.
        
        Task 4.2: Add _execute_identity_semantic_phase() method
        Task 7.1: Integrate with IdentityBasedEngineAdapter
        Requirements: 2.1, 2.2, 2.4, 10.1, 10.2, 10.3, 14.1, 14.2
        
        Args:
            correlation_results: Results from correlation engine
            wing_configs: Wing configurations for context
            
        Returns:
            Enhanced correlation results with identity-level semantic data
        """
        # Check if Identity Semantic Phase should run
        if not self._should_run_identity_semantic_phase():
            if self.verbose_logging:
                logger.info("[Identity Engine] Identity Semantic Phase skipped")
            return correlation_results
        
        try:
            # Import Identity Semantic Phase components
            from ..identity_semantic_phase.identity_semantic_controller import (
                IdentitySemanticController,
                IdentitySemanticConfig
            )
            
            # Create configuration for Identity Semantic Phase
            semantic_enabled = self.semantic_integration.is_enabled()
            
            phase_config = IdentitySemanticConfig(
                enabled=True,
                semantic_mapping_enabled=semantic_enabled,
                identity_extraction_enabled=True,
                progress_reporting_enabled=True,
                debug_mode=self.debug_mode
            )
            
            # Create Identity Semantic Controller
            controller = IdentitySemanticController(
                config=phase_config,
                semantic_integration=self.semantic_integration,
                # Stop reaches the phase (it checks between candidate chunks).
                cancel_check=self.is_cancelled
            )
            
            # Execute final analysis phase
            enhanced_results = controller.execute_final_analysis(
                correlation_results=correlation_results,
                engine_type="identity_based"
            )
            
            return enhanced_results
            
        except ImportError as e:
            # Identity Semantic Phase components not available
            logger.warning(f"[Identity Engine] Identity Semantic Phase not available: {e}")
            if self.verbose_logging:
                logger.info(f"[Identity Engine] Identity Semantic Phase import failed: {e}")
            return correlation_results
            
        except Exception as e:
            # Error during Identity Semantic Phase execution
            # Log error but return original results (graceful degradation)
            logger.error(f"[Identity Engine] Identity Semantic Phase failed: {e}")
            logger.info(f"[Identity Engine] WARNING: Identity Semantic Phase failed: {e}")
            logger.info(f"[Identity Engine] Continuing with original correlation results")
            return correlation_results
    
    def _write_wing_rule_annotations(self, streaming_enabled: bool,
                                     feather_metadata: Dict[str, Any]) -> None:
        """Store the Wing-rule hits of this call and note them in the run's
        engine metadata (counts per rule; never part of the score)."""
        from pathlib import Path
        passes = getattr(self, '_wing_rule_passes', None) or []
        summaries = []
        for rule_pass in passes:
            if streaming_enabled and self._output_dir:
                try:
                    written = rule_pass.write_back(
                        str(Path(self._output_dir) / "correlation_results.db"))
                    if written:
                        logger.info(f"[Identity Engine] Wing rule hits written to "
                                    f"{written:,} matches")
                except Exception as e:
                    logger.warning(f"[Identity Engine] Could not store Wing rule hits: {e}")
            summaries.append(rule_pass.summary())
        if summaries and isinstance(feather_metadata.get('_engine_metadata'), dict):
            feather_metadata['_engine_metadata']['wing_rules'] = summaries

    def _estimate_total_identities(self, wing_configs: List[Any]) -> int:
        """
        Estimate total number of identities to process for progress tracking.
        
        Args:
            wing_configs: Wing configurations
            
        Returns:
            Estimated number of identities
        """
        # Simple estimation - in real implementation would analyze wing contents
        return len(wing_configs) * 100 # Assume 100 identities per wing
    
    def _should_filter_record(self, record: Dict[str, Any]) -> bool:
        """
        Check if a record should be filtered out based on time period and identity filters.

        Args:
            record: Record to check

        Returns:
            True if record should be filtered out (excluded), False if it should be kept
        """
        # Apply time period filter. We accept a record if ANY of its
        # timestamp fields falls in the window — same OR semantics the
        # time-engine uses at SQL level. The previous logic picked the
        # FIRST timestamp field found (priority order) and filtered
        # against that alone, which silently dropped records like MFT
        # rows with si_creation_time=2001 (placeholder) but
        # usn_timestamp=2026 (real activity). The first-found check
        # never saw the recent timestamp.
        if self.filters.time_period_start or self.filters.time_period_end:
            start = self.filters.time_period_start
            end = self.filters.time_period_end
            # Normalize boundaries: strip tzinfo so we can safely
            # compare against parsed timestamps from records. _parse_timestamp
            # in many code paths returns timezone-aware datetimes, and
            # mixing aware/naive raises TypeError — that TypeError used
            # to escape this filter, bubble out of the per-row loop in
            # _process_wing, get caught by the outer table-read handler,
            # and STOP the iteration of an entire feather after the
            # very first row. That's why ApplicationLogs (11,430 rows),
            # Prefetch (491), MFT_USN_Correlated (368,930) all
            # reported records_processed=1.
            if start and getattr(start, 'tzinfo', None) is not None:
                start = start.replace(tzinfo=None)
            if end and getattr(end, 'tzinfo', None) is not None:
                end = end.replace(tzinfo=None)
            any_in_window = False
            any_timestamp_found = False
            for ts_field in self.core_engine.timestamp_field_patterns:
                if ts_field in record and record[ts_field]:
                    try:
                        timestamp = self._parse_timestamp(record[ts_field])
                    except Exception:
                        continue
                    if not timestamp:
                        continue
                    # Strip tzinfo to match start/end normalization.
                    if getattr(timestamp, 'tzinfo', None) is not None:
                        timestamp = timestamp.replace(tzinfo=None)
                    any_timestamp_found = True
                    # Plausibility gate — drop placeholder dates like
                    # 1980-01-01 / 2000-01-01 / 2001-01-01 the NTFS /
                    # LNK parsers emit for unknown values; they
                    # shouldn't be allowed to gate window inclusion.
                    try:
                        year = timestamp.year
                    except Exception:
                        continue
                    if year < 1990 or year > 2100:
                        continue
                    try:
                        if start and timestamp < start:
                            continue
                        if end and timestamp > end:
                            continue
                    except TypeError:
                        # Comparison still failed (e.g. _parse_timestamp
                        # returned a non-datetime). Don't let it kill
                        # the row — treat the timestamp as unusable.
                        continue
                    any_in_window = True
                    break
            # Filter out only if we saw real timestamps AND none fell
            # in the window. If no timestamp was extractable at all,
            # we keep the record (the identity engine's correlation
            # phase will decide what to do with it).
            if any_timestamp_found and not any_in_window:
                return True
        
        # Apply identity filter
        if self.filters.identity_filters:
            # Extract identity from record
            name, path, hash_val, _ = self.core_engine.extract_identity_info(record)
            
            # Check if any identity component matches the filter patterns
            identity_matches = False
            for filter_pattern in self.filters.identity_filters:
                # Support wildcards
                import fnmatch
                
                # Prepare comparison strings
                if self.filters.case_sensitive:
                    name_cmp = name
                    path_cmp = path
                    pattern_cmp = filter_pattern
                else:
                    name_cmp = name.lower() if name else ""
                    path_cmp = path.lower() if path else ""
                    pattern_cmp = filter_pattern.lower()
                
                # Check if pattern matches name, path, or hash
                if (fnmatch.fnmatch(name_cmp, pattern_cmp) or
                    fnmatch.fnmatch(path_cmp, pattern_cmp) or
                    (hash_val and fnmatch.fnmatch(hash_val.lower(), pattern_cmp.lower()))):
                    identity_matches = True
                    break
            
            # If identity filters are specified but no match found, filter out
            if not identity_matches:
                return True # Filter out (doesn't match identity filter)
        
        return False # Keep record
    
    def _get_applied_filters(self) -> Dict[str, Any]:
        """Get dictionary of applied filters"""
        return {
            'time_period_start': self.filters.time_period_start.isoformat() if self.filters.time_period_start else None,
            'time_period_end': self.filters.time_period_end.isoformat() if self.filters.time_period_end else None,
            'identity_filters': self.filters.identity_filters,
            'case_sensitive': self.filters.case_sensitive
        }
    
    def _log_final_statistics(self):
        """Log final correlation statistics including comprehensive semantic mapping details and identity-specific metrics"""
        stats = self.last_statistics
        # Only log detailed statistics if verbose logging is enabled
        if self.verbose_logging:
            semantic_stats = self.semantic_integration.get_mapping_statistics()
            
            logger.info("Identity-based correlation completed:")
            logger.info(f" Execution time: {stats.get('execution_time', 0):.2f} seconds")
            logger.info(f" Records processed: {stats.get('record_count', 0)}")
            logger.info(f" Matches found: {stats.get('match_count', 0)}")
            logger.info(f" Identities processed: {stats.get('identities_processed', 0)}")
            
            # Log identity-specific progress tracking statistics
            if hasattr(self, 'progress_tracker'):
                progress_data = self.progress_tracker._create_overall_progress()
                logger.info("Identity processing statistics:")
                logger.info(f" Total identities: {progress_data.total_windows}")
                logger.info(f" Identities completed: {progress_data.windows_processed}")
                logger.info(f" Processing rate: {progress_data.processing_rate_windows_per_second:.2f} identities/second" if progress_data.processing_rate_windows_per_second else " Processing rate: N/A")
                logger.info(f" Average time per identity: {1.0/progress_data.processing_rate_windows_per_second:.3f} seconds" if progress_data.processing_rate_windows_per_second else " Average time per identity: N/A")
            
            if self.semantic_integration.is_enabled():
                logger.info("Semantic mapping statistics:")
                logger.info(f" Total records processed: {semantic_stats.total_records_processed}")
                logger.info(f" Semantic mappings applied: {semantic_stats.mappings_applied}")
                logger.info(f" Unmapped fields: {semantic_stats.unmapped_fields}")
                logger.info(f" Pattern matches: {semantic_stats.pattern_matches}")
            logger.info(f" Exact matches: {semantic_stats.exact_matches}")
            
            if semantic_stats.total_records_processed > 0:
                mapping_rate = (semantic_stats.mappings_applied / semantic_stats.total_records_processed) * 100
                logger.info(f" Mapping rate: {mapping_rate:.1f}%")
            
            # Log case-specific vs global mapping usage
            if self.semantic_integration.case_specific_enabled:
                logger.info(f" Global mappings used: {semantic_stats.global_mappings_used}")
                logger.info(f" Case-specific mappings used: {semantic_stats.case_specific_mappings_used}")
            
            # Log fallback statistics if any failures occurred
            fallback_stats = self.semantic_integration.get_fallback_statistics()
            if fallback_stats['total_fallbacks'] > 0:
                logger.warning("Semantic mapping fallback statistics:")
                logger.warning(f" Total fallbacks: {fallback_stats['total_fallbacks']}")
                logger.warning(f" Manager failures: {fallback_stats['manager_failures']}")
                logger.warning(f" Recovery attempts: {fallback_stats['recovery_attempts']}")
                logger.warning(f" Successful recoveries: {fallback_stats['successful_recoveries']}")
        else:
            logger.info("Semantic mapping was disabled for this correlation")
    
    def get_results(self) -> Optional[CorrelationResult]:
        """Get correlation results from last execution"""
        return self.last_results
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get correlation statistics from last execution"""
        base_stats = self.last_statistics.copy() if self.last_statistics else {}
        
        # Add semantic mapping statistics
        if hasattr(self, 'semantic_integration'):
            semantic_stats = self.semantic_integration.get_mapping_statistics()
            base_stats['semantic_mapping'] = {
                'enabled': self.semantic_integration.is_enabled(),
                'total_records_processed': semantic_stats.total_records_processed,
                'mappings_applied': semantic_stats.mappings_applied,
                'unmapped_fields': semantic_stats.unmapped_fields,
                'pattern_matches': semantic_stats.pattern_matches,
                'exact_matches': semantic_stats.exact_matches,
                'global_mappings_used': semantic_stats.global_mappings_used,
                'case_specific_mappings_used': semantic_stats.case_specific_mappings_used,
                'fallback_statistics': self.semantic_integration.get_fallback_statistics()
            }
        
        # Add weighted scoring statistics
        if hasattr(self, 'scoring_integration'):
            scoring_stats = self.scoring_integration.get_scoring_statistics()
            base_stats['weighted_scoring'] = {
                'enabled': self.scoring_integration.is_enabled(),
                'total_matches_scored': scoring_stats.total_matches_scored,
                'scores_calculated': scoring_stats.scores_calculated,
                'fallback_to_simple_count': scoring_stats.fallback_to_simple_count,
                'average_score': scoring_stats.average_score,
                'highest_score': scoring_stats.highest_score,
                'lowest_score': scoring_stats.lowest_score,
                'case_specific_configs_used': scoring_stats.case_specific_configs_used,
                'global_configs_used': scoring_stats.global_configs_used
            }
        
        return base_stats
    
    def add_progress_listener(self, listener: ProgressListener):
        """
        Add a progress listener to receive progress events.
        
        Args:
            listener: ProgressListener to receive events
        """
        self.progress_tracker.add_listener(listener)
    
    def register_progress_listener(self, listener):
        """
        Register a progress listener for GUI updates.
        
        Args:
            listener: Callable that receives progress events or ProgressListener object
        """
        # Support both old-style callable listeners and new ProgressListener objects
        if hasattr(listener, 'on_progress_event'):
            # New-style ProgressListener
            self.progress_tracker.add_listener(listener)
        else:
            # Legacy callable listener - wrap it in a ProgressListener
            class LegacyListenerWrapper(ProgressListener):
                def __init__(self, callback):
                    self.callback = callback
                
                def on_progress_event(self, event: ProgressEvent):
                    # Convert to legacy format for backward compatibility
                    legacy_event = type('LegacyEvent', (), {
                        'event_type': event.event_type.value,
                        'data': {
                            'windows_processed': event.overall_progress.windows_processed,
                            'total_windows': event.overall_progress.total_windows,
                            'matches_found': event.overall_progress.matches_found,
                            'completion_percentage': event.overall_progress.completion_percentage,
                            'message': event.message,
                            # The phase ("Loading prefetch", "Correlating
                            # identities") and how far through the wing it
                            # is. Dropping it left the run's bar at 0 for the
                            # whole run (D152-CEBAR).
                            'phase_progress': (getattr(event, 'additional_data', None)
                                               or {}).get('phase_progress'),
                        }
                    })()
                    self.callback(legacy_event)
            
            wrapper = LegacyListenerWrapper(listener)
            self.progress_tracker.add_listener(wrapper)
    
    def remove_progress_listener(self, listener: ProgressListener):
        """
        Remove a progress listener.
        
        Args:
            listener: ProgressListener to remove
        """
        self.progress_tracker.remove_listener(listener)
    
    def request_cancellation(self, reason=None):
        """Request cancellation of the current correlation operation.

        PipelineExecutor calls this with a reason; without the parameter that
        call raised TypeError and the engine never heard the Cancel."""
        self.progress_tracker.request_cancellation()
    
    def is_cancelled(self) -> bool:
        """Check if cancellation has been requested"""
        return self.progress_tracker.is_cancelled()
    
    def get_semantic_mapping_info(self) -> Dict[str, Any]:
        """
        Get semantic mapping information for UI display and debugging.
        
        Returns:
            Dictionary with semantic mapping status and statistics
        """
        if not hasattr(self, 'semantic_integration'):
            return {'enabled': False, 'error': 'Semantic integration not initialized'}
        
        try:
            stats = self.semantic_integration.get_mapping_statistics()
            available_mappings = self.semantic_integration.get_available_mappings()
            
            return {
                'enabled': self.semantic_integration.is_enabled(),
                'healthy': self.semantic_integration.is_healthy(),
                'case_specific_enabled': self.semantic_integration.case_specific_enabled,
                'current_case_id': self.semantic_integration.current_case_id,
                'available_mappings_count': len(available_mappings),
                'statistics': {
                    'total_records_processed': stats.total_records_processed,
                    'mappings_applied': stats.mappings_applied,
                    'unmapped_fields': stats.unmapped_fields,
                    'pattern_matches': stats.pattern_matches,
                    'exact_matches': stats.exact_matches,
                    'global_mappings_used': stats.global_mappings_used,
                    'case_specific_mappings_used': stats.case_specific_mappings_used
                },
                'fallback_statistics': self.semantic_integration.get_fallback_statistics()
            }
        except Exception as e:
            logger.error(f"Failed to get semantic mapping info: {e}")
            return {'enabled': False, 'error': str(e)}
    
    def get_paused_executions(self, output_dir: str) -> List[Dict[str, Any]]:
        """
        Get list of paused executions that can be resumed.
        
        Args:
            output_dir: Directory containing correlation_results.db
            
        Returns:
            List of paused execution information
        """
        from pathlib import Path
        from .database_persistence import ResultsDatabase
        
        db_path = Path(output_dir) / "correlation_results.db"
        
        if not db_path.exists():
            return []
        
        try:
            with ResultsDatabase(str(db_path)) as db:
                return db.get_paused_executions()
        except Exception as e:
            logger.info(f"[Identity Engine] Error loading paused executions: {e}")
            return []