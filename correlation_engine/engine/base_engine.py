"""
Base Correlation Engine
Abstract base class for all correlation engines.

This module provides the foundation for implementing different correlation strategies
while maintaining a consistent interface for the pipeline executor.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from dataclasses import dataclass
from datetime import datetime


@dataclass
class EngineMetadata:
    """
    Metadata describing a correlation engine.
    
    Attributes:
        name: Human-readable engine name
        version: Engine version string
        description: Brief description of engine capabilities
        complexity: Big-O complexity notation (e.g., "O(N²)", "O(N log N)")
        best_for: List of use cases where this engine excels
        supports_identity_filter: Whether engine supports identity-based filtering
    """
    name: str
    version: str
    description: str
    complexity: str
    best_for: List[str]
    supports_identity_filter: bool


@dataclass
class FilterConfig:
    """
    Configuration for filtering correlation records.
    
    Attributes:
        time_period_start: Start of time period filter (inclusive)
        time_period_end: End of time period filter (inclusive)
        identity_filters: List of identity patterns to match (supports wildcards)
        case_sensitive: Whether identity matching is case-sensitive
    """
    time_period_start: Optional[datetime] = None
    time_period_end: Optional[datetime] = None
    identity_filters: Optional[List[str]] = None
    case_sensitive: bool = False
    
    def __post_init__(self):
        """Validate filter configuration"""
        # Validate time period
        if (self.time_period_start and self.time_period_end and 
            self.time_period_start > self.time_period_end):
            raise ValueError(
                f"time_period_start ({self.time_period_start}) must be "
                f"before time_period_end ({self.time_period_end})"
            )
        
        # Validate identity filters
        if self.identity_filters is not None:
            if not isinstance(self.identity_filters, list):
                raise TypeError("identity_filters must be a list of strings")
            # Filter out empty strings
            self.identity_filters = [f.strip() for f in self.identity_filters if f.strip()]


class BaseCorrelationEngine(ABC):
    """
    Abstract base class for correlation engines.
    
    All correlation engines must inherit from this class and implement
    the required abstract methods. This ensures a consistent interface
    for the pipeline executor regardless of which engine is selected.
    
    Example:
        class MyEngine(BaseCorrelationEngine):
            @property
            def metadata(self) -> EngineMetadata:
                return EngineMetadata(
                    name="My Engine",
                    version="1.0.0",
                    description="Custom correlation engine",
                    complexity="O(N)",
                    best_for=["Fast processing"],
                    supports_identity_filter=False
                )
            
            def execute(self, wing_configs: List[Any]) -> Dict[str, Any]:
                # Implementation here
                pass
    """
    
    # The registered engine id (engine_registry); every concrete engine sets it.
    ENGINE_TYPE: Optional[str] = None
    # True when set_output_directory() makes the engine write matches to the
    # results database while it runs (the executor then creates the execution
    # row first).
    SUPPORTS_STREAMING: bool = False

    def __init__(self, config: Any, filters: Optional[FilterConfig] = None):
        """
        Initialize correlation engine.

        Args:
            config: Pipeline configuration object
            filters: Optional filter configuration
        """
        self.config = config
        self.filters = filters or FilterConfig()

    # ---- What PipelineExecutor calls on every engine. -----------------------
    # These were duck-typed: the executor probed with hasattr and silently did
    # without when a method was missing. The defaults below are the honest
    # "nothing to do" for an engine that has no such capability.

    def execute_wing(self, wing: Any, feather_paths: Dict[str, str]) -> Any:
        """Run one Wing and return its CorrelationResult."""
        raise NotImplementedError(
            f"{type(self).__name__} does not implement execute_wing()")

    def execute_wing_partitioned(self, wing: Any, partitions: Dict[str, Dict[str, str]],
                                 clock_skew_s: Optional[Dict[str, float]] = None,
                                 max_workers: int = 1, pending: Optional[Dict[str, Any]] = None,
                                 max_cost: Optional[float] = None, account: bool = True) -> Any:
        """Run one Wing over several machines' feathers, ``{agent_id:
        {feather_id: path}}``, by its host scope. The
        several-machine run is Crow-Eye Sentinel's: a copy without it raises
        NotImplementedError."""
        try:
            from .partitioned import execute_wing_partitioned
        except ImportError:
            raise NotImplementedError(
                "a run over several machines is Crow-Eye Sentinel's; this copy runs one case at a time")
        return execute_wing_partitioned(self, wing, partitions, clock_skew_s=clock_skew_s,
                                        max_workers=max_workers, pending=pending,
                                        max_cost=max_cost, account=account)

    def set_output_directory(self, output_dir: str, execution_id: int = None):
        """Where (and under which execution) streamed matches are written."""

    def register_progress_listener(self, listener):
        """Receive progress events (callable or ProgressListener)."""

    def request_cancellation(self, reason: Optional[str] = None):
        """Ask a running Wing to stop at its next check."""
        self._cancelled = True

    def set_feather_cache(self, cache) -> None:
        """Share one run's feather work across that run's Wings."""

    @abstractmethod
    def execute(self, wing_configs: List[Any]) -> Dict[str, Any]:
        """
        Execute correlation with configured filters.
        
        Args:
            wing_configs: List of Wing configuration objects
            
        Returns:
            Dictionary containing:
                - 'result': Correlation result object
                - 'engine_type': Engine type identifier
                - 'filters_applied': Dictionary of applied filters
                
        Raises:
            Exception: If correlation fails
        """
        pass
    
    @abstractmethod
    def get_results(self) -> Any:
        """
        Get correlation results from last execution.
        
        Returns:
            Correlation results object (format depends on engine)
        """
        pass
    
    @abstractmethod
    def get_statistics(self) -> Dict[str, Any]:
        """
        Get correlation statistics from last execution.
        
        Returns:
            Dictionary containing statistics:
                - execution_time: Execution duration in seconds
                - record_count: Number of records processed
                - match_count: Number of matches found
                - duplicate_rate: Percentage of duplicate matches
                - etc.
        """
        pass
    
    @property
    @abstractmethod
    def metadata(self) -> EngineMetadata:
        """
        Get engine metadata.
        
        Returns:
            EngineMetadata describing this engine
        """
        pass
    
    def apply_time_period_filter(self, records: List[Dict]) -> List[Dict]:
        """
        Apply time period filter to records (common implementation).
        
        This method is provided as a common implementation that both engines
        can use. It filters records to only include those within the configured
        time period.
        
        Args:
            records: List of records to filter
            
        Returns:
            Filtered list of records within time period
        """
        if not self.filters.time_period_start and not self.filters.time_period_end:
            return records # No filter applied
        
        filtered = []
        skipped_count = 0
        
        for record in records:
            timestamp = self._parse_timestamp(record.get('timestamp'))
            
            if not timestamp:
                skipped_count += 1
                continue
            
            # Check start time
            if self.filters.time_period_start and timestamp < self.filters.time_period_start:
                continue
            
            # Check end time
            if self.filters.time_period_end and timestamp > self.filters.time_period_end:
                continue
            
            filtered.append(record)
        
        # Log filter statistics
        if skipped_count > 0:
            import logging
            logger = logging.getLogger(__name__)
            logger.info(f"[Time Filter] Skipped {skipped_count} records with invalid timestamps")
        
        if len(filtered) < len(records):
            import logging
            logger = logging.getLogger(__name__)
            logger.info(f"[Time Filter] Filtered {len(records)} → {len(filtered)} records "
                  f"({len(records) - len(filtered)} excluded)")
        
        return filtered
    
    def _parse_timestamp(self, value: Any) -> Optional[datetime]:
        """
        Parse timestamp from various formats using ResilientTimestampParser.
        """
        # parse_timestamp is an INSTANCE method returning a result object.
        # Called on the class, `value` became `self` and every call raised
        # AttributeError - swallowed by the callers, so the Identity engine's
        # time filter never filtered anything.
        parser = getattr(self, '_ts_parser', None)
        if parser is None:
            from .timestamp_parser import ResilientTimestampParser
            parser = self._ts_parser = ResilientTimestampParser()
        result = parser.parse_timestamp(value)
        return result.datetime_value if getattr(result, 'success', False) else None
