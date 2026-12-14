"""
Semantic Rule Evaluator

Evaluates semantic rules against correlation results with support for:
- Rule priority (wing > pipeline > global)
- AND/OR logic evaluation
- Wildcard matching
- Identity-level semantic results
- Query-based evaluation for performance optimization

This module provides the SemanticRuleEvaluator class that integrates
with both Identity Correlation Engine and Time-Based Engine, along with
the QueryBuilder class for translating semantic rules into SQL queries.
"""

import logging
import sqlite3
import re
import os
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor, as_completed

from ..config.semantic_mapping import (SemanticRule, SemanticCondition, SemanticMappingManager,
                                      rule_is_advanced)

logger = logging.getLogger(__name__)


@dataclass
class SemanticMatchResult:
    """Result of a semantic rule match."""
    rule_id: str
    rule_name: str
    semantic_value: str
    logic_operator: str
    matched_feathers: List[str]
    conditions: List[str]
    confidence: float
    category: str
    severity: str
    scope: str # global, wing, pipeline
    # Evaluation strategy that produced this match (match/absence/threshold/sequence)
    rule_type: str = "match"
    # Structured MITRE ATT&CK mapping carried through from the rule
    technique_id: List[str] = field(default_factory=list)
    tactic: List[str] = field(default_factory=list)
    # The rows that made an advanced rule fire: their time span and count.
    # None for match rules and when the rows carried no timestamp.
    first_seen: Optional[str] = None
    last_seen: Optional[str] = None
    evidence_rows: Optional[int] = None
    # The witness rows themselves, kept only when the evaluator was asked to
    # (``keep_witness_rows``) - the Behavioural engine turns them into hits that
    # point at their UBA events. ``witness_steps`` is the same rows per step of a
    # sequence. Never serialised: to_dict() is unchanged.
    witness: Optional[List[Dict[str, Any]]] = field(default=None, repr=False, compare=False)
    witness_steps: Optional[List[List[Dict[str, Any]]]] = field(default=None, repr=False,
                                                                compare=False)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        data = {
            'rule_id': self.rule_id,
            'rule_name': self.rule_name,
            'semantic_value': self.semantic_value,
            'logic_operator': self.logic_operator,
            'matched_feathers': self.matched_feathers,
            'conditions': self.conditions,
            'confidence': self.confidence,
            'category': self.category,
            'severity': self.severity,
            'scope': self.scope,
            'rule_type': self.rule_type,
            'technique_id': list(self.technique_id),
            'tactic': list(self.tactic),
        }
        if self.first_seen is not None:
            data['first_seen'] = self.first_seen
            data['last_seen'] = self.last_seen
        if self.evidence_rows is not None:
            data['evidence_rows'] = self.evidence_rows
        return data


@dataclass
class EvaluationStatistics:
    """Statistics from semantic rule evaluation."""
    total_rules_evaluated: int = 0
    rules_matched: int = 0
    identities_evaluated: int = 0
    identities_with_matches: int = 0
    wing_rules_applied: int = 0
    pipeline_rules_applied: int = 0
    global_rules_applied: int = 0
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            'total_rules_evaluated': self.total_rules_evaluated,
            'rules_matched': self.rules_matched,
            'identities_evaluated': self.identities_evaluated,
            'identities_with_matches': self.identities_with_matches,
            'wing_rules_applied': self.wing_rules_applied,
            'pipeline_rules_applied': self.pipeline_rules_applied,
            'global_rules_applied': self.global_rules_applied
        }


class QueryBuilder:
    """
    Builds SQL queries from semantic rule conditions.
    
    Translates semantic rule conditions into SQL WHERE clauses with proper
    escaping and operator mapping. Supports parameterized queries to prevent
    SQL injection.
    
    This class handles the complexity of translating semantic rule conditions
    into safe, efficient SQL queries for query-based semantic evaluation.
    
    Supported Operators:
        - equals: Field equals exact value (=)
        - contains: Field contains substring (LIKE with wildcards)
        - regex: Field matches regular expression (REGEXP)
        - wildcard: Field is not null and not empty (IS NOT NULL AND != '')
        - greater_than: Field is greater than value (>)
        - less_than: Field is less than value (<)
        - greater_equal: Field is greater than or equal to value (>=)
        - less_equal: Field is less than or equal to value (<=)
        - not_equals: Field does not equal value (!=)
    
    Usage:
        builder = QueryBuilder()
        query, params = builder.build_query_from_rule(rule)
        if query:
            cursor.execute(query, params)
    """
    
    def __init__(self):
        """
        Initialize QueryBuilder with operator mappings.
        
        The operator_map defines how semantic rule operators are translated
        to SQL operators. This centralized mapping makes it easy to add new
        operators or modify existing translations.
        """
        self.operator_map = {
            'equals': '=',
            'contains': 'LIKE',
            'regex': 'REGEXP',
            'greater_than': '>',
            'less_than': '<',
            'greater_equal': '>=',
            'less_equal': '<=',
            'not_equals': '!='
        }
    
    def translate_condition(self, condition: SemanticCondition) -> Optional[Tuple[str, Any]]:
        """
        Translate single condition to SQL WHERE clause.
        
        Args:
            condition: Semantic condition to translate
            
        Returns:
            Tuple of (WHERE clause string, parameter value), or None if cannot translate
            
        Operator Mapping:
            equals -> field = ?
            contains -> field LIKE ? (value wrapped with %)
            regex -> field REGEXP ?
            wildcard -> field IS NOT NULL AND field != ''
            greater_than -> field > ?
            less_than -> field < ?
            greater_equal -> field >= ?
            less_equal -> field <= ?
            not_equals -> field != ?
            
        Design Note: Uses parameterized queries for security.
        Special handling for 'contains' operator (adds % wildcards).
        Special handling for 'wildcard' operator (no parameter needed).
        """
        operator = condition.operator
        field_name = condition.field_name
        value = condition.value
        
        # Handle wildcard operator specially - no parameter needed
        if operator == 'wildcard':
            where_clause = f"{field_name} IS NOT NULL AND {field_name} != ''"
            return (where_clause, None)
        
        # Check if operator is supported
        if operator not in self.operator_map:
            logger.warning(f"Unsupported operator '{operator}' in condition for field '{field_name}'")
            return None
        
        sql_operator = self.operator_map[operator]

        # Handle contains operator - add % wildcards
        if operator == 'contains':
            param_value = f"%{value}%"
            where_clause = f"{field_name} {sql_operator} ?"
            return (where_clause, param_value)

        # not_equals must be NULL-safe: SQL three-valued logic makes
        # `field != value` evaluate to NULL (falsy) for any row where
        # field IS NULL, silently excluding those rows. Analysts expect
        # "field is not X" to include rows where the field is unset.
        if operator == 'not_equals':
            where_clause = f"({field_name} {sql_operator} ? OR {field_name} IS NULL)"
            return (where_clause, value)

        # Standard operators with parameterized value
        where_clause = f"{field_name} {sql_operator} ?"
        return (where_clause, value)
    
    def combine_conditions(self, clauses: List[Tuple[str, Any]], logic_operator: str) -> Tuple[str, List[Any]]:
        """
        Combine WHERE clauses with AND/OR logic.
        
        Args:
            clauses: List of (WHERE clause, parameter) tuples
            logic_operator: "AND" or "OR"
            
        Returns:
            Tuple of (combined WHERE clause, parameters list)
            
        Design Note: Properly handles parentheses for complex logic.
        Flattens parameter lists for SQLite parameter binding.
        
        Example:
            clauses = [("field1 = ?", "value1"), ("field2 LIKE ?", "%value2%")]
            logic_operator = "AND"
            returns: ("(field1 = ?) AND (field2 LIKE ?)", ["value1", "%value2%"])
        """
        if not clauses:
            return ("", [])
        
        # Separate WHERE clauses and parameters
        where_parts = []
        params = []
        
        for clause, param in clauses:
            # Wrap each clause in parentheses for proper precedence
            where_parts.append(f"({clause})")
            # Only add parameter if it's not None (wildcard operator has no parameter)
            if param is not None:
                params.append(param)
        
        # Join clauses with the logic operator
        combined_where = f" {logic_operator} ".join(where_parts)
        
        return (combined_where, params)
    
    def build_query_from_rule(self, rule: SemanticRule, table_name: str = "feather_data") -> Optional[Tuple[str, List[Any]]]:
        """
        Build complete SQL query from semantic rule.
        
        Args:
            rule: Semantic rule to translate
            table_name: Name of table to query
            
        Returns:
            Tuple of (SQL query string, parameters list), or None if cannot translate
            
        Design Note: Returns parameterized query to prevent SQL injection.
        Uses ? placeholders for SQLite parameter binding.
        
        Example:
            rule with condition: field="executable_name", operator="regex", value="CHROME"
            returns: ("SELECT * FROM feather_data WHERE (executable_name REGEXP ?)", ["CHROME"])
        """
        if not rule.conditions:
            logger.warning(f"Rule '{rule.rule_id}' has no conditions")
            return None
        
        # Translate all conditions
        translated_clauses = []
        for condition in rule.conditions:
            clause = self.translate_condition(condition)
            if clause is None:
                # Cannot translate this condition - return None to trigger fallback
                logger.warning(f"Cannot translate condition for field '{condition.field_name}' with operator '{condition.operator}'")
                return None
            translated_clauses.append(clause)
        
        # Combine conditions using rule's logic operator
        logic_operator = rule.logic_operator.upper()
        if logic_operator not in ['AND', 'OR']:
            logger.warning(f"Unsupported logic operator '{logic_operator}' in rule '{rule.rule_id}'")
            return None
        
        where_clause, params = self.combine_conditions(translated_clauses, logic_operator)
        
        if not where_clause:
            logger.warning(f"Failed to build WHERE clause for rule '{rule.rule_id}'")
            return None
        
        # Build complete SELECT query
        query = f"SELECT * FROM {table_name} WHERE {where_clause}"
        
        return (query, params)
    
    def can_translate_rule(self, rule: SemanticRule) -> bool:
        """
        Check if rule can be translated to SQL.
        
        Args:
            rule: Semantic rule to check
            
        Returns:
            True if rule can be translated, False otherwise
            
        Cannot translate if:
        - Uses unsupported operators
        - Has complex nested logic (more than 2 levels)
        - References non-existent fields
        - Uses custom Python functions in conditions
        
        Design Note: Conservative approach - if unsure, return False
        to trigger fallback to in-memory evaluation.
        """
        # Check if rule has conditions
        if not rule.conditions:
            logger.debug(f"Rule '{rule.rule_id}' has no conditions - cannot translate")
            return False

        # Advanced rule types (sequence / absence / threshold) and nested
        # condition groups are handled by dedicated in-memory evaluators, not
        # by the flat single-table SQL builder. Force the in-memory path.
        if getattr(rule, 'rule_type', 'match') != 'match':
            logger.debug(f"Rule '{rule.rule_id}' has rule_type '{rule.rule_type}' - cannot translate")
            return False
        if getattr(rule, 'condition_groups', None):
            logger.debug(f"Rule '{rule.rule_id}' has condition_groups - cannot translate")
            return False

        # Check logic operator is supported (only AND/OR at single level)
        logic_operator = rule.logic_operator.upper()
        if logic_operator not in ['AND', 'OR']:
            logger.debug(f"Rule '{rule.rule_id}' has unsupported logic operator '{logic_operator}' - cannot translate")
            return False

        # Check each condition
        for condition in rule.conditions:
            # Advanced conditions are only fully supported in-memory:
            # cross-feather comparison spans separate SQLite feather files, and
            # condition-level negation needs NULL-aware inversion. Fall back to
            # keep SQL and in-memory results identical (operator parity).
            if getattr(condition, 'negate', False) or getattr(condition, 'compare_to_feather', None):
                logger.debug(f"Rule '{rule.rule_id}' has advanced condition (negate/cross-feather) - cannot translate")
                return False

            # Check if operator is supported
            if condition.operator not in self.operator_map and condition.operator != 'wildcard':
                logger.debug(f"Rule '{rule.rule_id}' has unsupported operator '{condition.operator}' - cannot translate")
                return False
            
            # Check for empty or invalid field names
            if not condition.field_name or not isinstance(condition.field_name, str):
                logger.debug(f"Rule '{rule.rule_id}' has invalid field name - cannot translate")
                return False
            
            # Check for custom Python functions in field names (e.g., "len(field_name)")
            # These would indicate programmatic evaluation rather than simple field comparison
            if '(' in condition.field_name or ')' in condition.field_name:
                logger.debug(f"Rule '{rule.rule_id}' has custom function in field name '{condition.field_name}' - cannot translate")
                return False
            
            # Check for complex nested logic indicators in field names
            # (e.g., field names with dots that aren't simple feather.field references)
            if condition.field_name.count('.') > 1:
                logger.debug(f"Rule '{rule.rule_id}' has complex nested field reference '{condition.field_name}' - cannot translate")
                return False
            
            # For operators that require a value, check that value is present and valid
            if condition.operator != 'wildcard':
                if condition.value is None:
                    logger.debug(f"Rule '{rule.rule_id}' has condition with operator '{condition.operator}' but no value - cannot translate")
                    return False
                
                # Check for callable values (custom Python functions)
                if callable(condition.value):
                    logger.debug(f"Rule '{rule.rule_id}' has callable value (custom function) - cannot translate")
                    return False
        
        # Check for nested logic by looking at the rule structure
        # If the rule has nested conditions (indicated by nested logic operators),
        # we cannot translate it. Currently, SemanticRule supports only single-level
        # AND/OR logic, so this is a safety check for future extensions.
        # We consider more than 10 conditions as potentially complex nested logic
        if len(rule.conditions) > 10:
            logger.debug(f"Rule '{rule.rule_id}' has {len(rule.conditions)} conditions (>10) - may be too complex, cannot translate")
            return False
        
        # All checks passed - rule can be translated
        logger.debug(f"Rule '{rule.rule_id}' can be translated to SQL")
        return True
    
    def setup_regexp_function(self, connection: sqlite3.Connection):
        """
        Setup REGEXP function for SQLite connection.
        
        Args:
            connection: SQLite database connection
            
        Design Note: SQLite doesn't have REGEXP by default.
        This method adds a custom REGEXP function using Python's re module.
        Called once per connection before executing regex queries.
        
        Implementation:
            def regexp(pattern, value):
                return re.search(pattern, value, re.IGNORECASE) is not None
            connection.create_function("REGEXP", 2, regexp)
        """
        def regexp(pattern, value):
            """Custom REGEXP function for SQLite."""
            if pattern is None or value is None:
                return False
            try:
                return re.search(str(pattern), str(value), re.IGNORECASE) is not None
            except re.error:
                # Invalid regex pattern
                logger.warning(f"Invalid regex pattern: {pattern}")
                return False
        
        try:
            connection.create_function("REGEXP", 2, regexp)
            logger.debug("REGEXP function registered with SQLite connection")
        except Exception as e:
            logger.warning(f"Failed to register REGEXP function: {e}")


class ParallelFeatherProcessor:
    """
    Manages parallel processing of feather queries for semantic evaluation.
    
    This class uses ThreadPoolExecutor to process multiple feather databases
    concurrently, significantly improving performance on multi-core systems.
    Each feather database can be queried independently, making this an ideal
    use case for parallel processing.
    
    Design Rationale:
        - Uses threads (not processes) because database I/O is I/O-bound, not CPU-bound
        - Each thread opens its own database connection to avoid SQLite threading issues
        - Results are aggregated thread-safely using concurrent.futures
        - Default of 4 workers balances performance and resource usage
        - Can achieve 2-4x speedup on multi-core systems with multiple feathers
    
    Performance Characteristics:
        - Best for: 4+ feathers with complex queries
        - Overhead: Minimal thread creation/management overhead
        - Speedup: 2-4x on quad-core systems, scales with core count
        - Memory: Each thread maintains its own database connection
    
    Thread Safety:
        - Each thread processes one feather independently
        - No shared state between threads during processing
        - Results aggregation uses thread-safe concurrent.futures
        - Database connections are per-thread (SQLite requirement)
    
    Usage:
        processor = ParallelFeatherProcessor(max_workers=4)
        results = processor.process_feathers_parallel(
            feather_paths={'prefetch': '/path/to/prefetch.db'},
            rules=[rule1, rule2],
            query_builder=QueryBuilder()
        )
    
    Args:
        max_workers: Maximum number of concurrent threads (default: 4)
                    Set to 1 to disable parallel processing
                    Recommended: Number of CPU cores or feather count, whichever is smaller
    
    Note:
        This class is designed for I/O-bound database operations. For CPU-bound
        operations (e.g., complex in-memory processing), consider using ProcessPoolExecutor
        instead. However, for database queries, ThreadPoolExecutor is more efficient
        due to lower overhead and better handling of I/O wait times.
    """
    
    def __init__(self, max_workers: int = 4):
        """
        Initialize parallel processor with configurable worker count.
        
        Args:
            max_workers: Maximum number of concurrent threads for parallel processing.
                        Default is 4, which balances performance and resource usage.
                        Set to 1 to disable parallel processing (sequential execution).
                        Recommended values:
                        - 2-4 for typical workloads
                        - min(cpu_count, feather_count) for optimal performance
                        - 1 for debugging or resource-constrained environments
        
        Design Note:
            The default of 4 workers is chosen based on:
            1. Most systems have 4+ cores
            2. Database I/O benefits from moderate parallelism
            3. Diminishing returns beyond 4-8 workers for typical workloads
            4. Balances performance gains with resource consumption
            
            The max_workers parameter can be tuned based on:
            - System capabilities (CPU cores, memory)
            - Workload characteristics (number of feathers, query complexity)
            - Resource constraints (database connection limits)
        """
        if max_workers < 1:
            raise ValueError(f"max_workers must be >= 1, got {max_workers}")
        
        self.max_workers = max_workers
        
        logger.debug(
            f"ParallelFeatherProcessor initialized with max_workers={max_workers}"
        )
    
    def process_feathers_parallel(
        self,
        feather_paths: Dict[str, str],
        rules: List[SemanticRule],
        query_builder: QueryBuilder,
        identity_data: Dict[str, Any],
        check_metadata_func,
        execute_query_func,
        fallback_func
    ) -> List[SemanticMatchResult]:
        """
        Process multiple feathers in parallel for semantic evaluation.
        
        This method distributes feather processing across multiple threads, with each
        thread independently querying a feather database and evaluating semantic rules.
        Results are aggregated thread-safely using concurrent.futures.
        
        Args:
            feather_paths: Dict mapping feather_id to database file path
            rules: List of semantic rules to evaluate
            query_builder: QueryBuilder instance for SQL generation
            identity_data: Identity data structure (for fallback)
            check_metadata_func: Function to check feather metadata (pre-filtering)
            execute_query_func: Function to execute SQL queries
            fallback_func: Function to fallback to in-memory evaluation
            
        Returns:
            Combined list of semantic match results from all feathers
            
        Design Note:
            Each feather is processed independently in a thread. The ThreadPoolExecutor
            manages the thread pool and ensures proper cleanup. Results from all threads
            are collected using as_completed(), which yields results as they become
            available (improving responsiveness).
            
            Thread Safety:
            - Each thread opens its own database connection (SQLite requirement)
            - No shared state is modified during processing
            - Results are collected using thread-safe concurrent.futures
            - Database connections are closed after processing in each thread
            
            Performance:
            - Can achieve 2-4x speedup on quad-core systems with 4+ feathers
            - Scales with core count (more cores = better performance)
            - Best for I/O-bound database queries (which this is)
            - Minimal overhead from thread creation/management
            
            Error Handling:
            - Exceptions in worker threads are caught and logged
            - Failed feathers don't prevent other feathers from processing
            - Partial results are returned even if some threads fail
            - Each thread can independently fallback to in-memory evaluation
            
        Example:
            processor = ParallelFeatherProcessor(max_workers=4)
            results = processor.process_feathers_parallel(
                feather_paths={'prefetch': '/path/to/prefetch.db', 'srum': '/path/to/srum.db'},
                rules=[rule1, rule2],
                query_builder=QueryBuilder(),
                identity_data=identity_data,
                check_metadata_func=self._check_feather_metadata,
                execute_query_func=self._execute_query_with_fallback,
                fallback_func=self._fallback_to_inmemory
            )
        """
        if not feather_paths:
            logger.debug("No feather paths to process in parallel")
            return []
        
        if not rules:
            logger.debug("No rules to evaluate in parallel")
            return []
        
        # Group rules by feather_id to minimize redundant processing
        rules_by_feather = {}
        for rule in rules:
            # Get unique feather_ids from rule conditions
            feather_ids = set()
            for condition in rule.conditions:
                if condition.feather_id != "_identity":
                    feather_ids.add(condition.feather_id)
            
            # Add rule to each feather's rule list
            for feather_id in feather_ids:
                if feather_id not in rules_by_feather:
                    rules_by_feather[feather_id] = []
                rules_by_feather[feather_id].append(rule)
        
        # Filter to only feathers we have paths for
        feathers_to_process = []
        for feather_id, feather_rules in rules_by_feather.items():
            if feather_id in feather_paths:
                feathers_to_process.append((feather_id, feather_paths[feather_id], feather_rules))
            else:
                logger.debug(
                    f"No database path for feather '{feather_id}'. "
                    f"Skipping {len(feather_rules)} rules for this feather."
                )
        
        if not feathers_to_process:
            logger.debug("No feathers to process after filtering")
            return []
        
        logger.info(
            f"Processing {len(feathers_to_process)} feathers in parallel with "
            f"{self.max_workers} workers"
        )
        
        # Process feathers in parallel using ThreadPoolExecutor
        all_results = []
        
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # Submit all feather processing tasks to the thread pool
            future_to_feather = {}
            
            for feather_id, feather_path, feather_rules in feathers_to_process:
                future = executor.submit(
                    self.process_single_feather,
                    feather_id=feather_id,
                    feather_path=feather_path,
                    rules=feather_rules,
                    query_builder=query_builder,
                    identity_data=identity_data,
                    check_metadata_func=check_metadata_func,
                    execute_query_func=execute_query_func,
                    fallback_func=fallback_func
                )
                future_to_feather[future] = feather_id
            
            # Collect results in submission order: which feather's thread
            # finished first decided the order of the merged results.
            for future in list(future_to_feather):
                feather_id = future_to_feather[future]
                
                try:
                    # Get results from completed thread
                    feather_results = future.result()
                    
                    if feather_results:
                        logger.debug(
                            f"Feather '{feather_id}' processing completed: "
                            f"{len(feather_results)} rules matched"
                        )
                        all_results.extend(feather_results)
                    else:
                        logger.debug(
                            f"Feather '{feather_id}' processing completed: no matches"
                        )
                        
                except Exception as e:
                    # Log error but continue with other feathers
                    logger.error(
                        f"Error processing feather '{feather_id}' in parallel: {e}",
                        exc_info=True
                    )
                    continue
        
        # Aggregate results across all feathers
        # Deduplicate matched_feathers for rules that matched multiple feathers
        aggregated_results = {}
        for result in all_results:
            if result.rule_id in aggregated_results:
                # Merge matched_feathers (deduplicate)
                existing = aggregated_results[result.rule_id]
                # First-seen order, not a set's: a set of strings comes out in
                # a different order in each process, and the list is stored.
                existing.matched_feathers = list(dict.fromkeys(
                    existing.matched_feathers + result.matched_feathers
                ))
            else:
                aggregated_results[result.rule_id] = result
        
        final_results = list(aggregated_results.values())
        
        logger.info(
            f"Parallel processing completed: {len(final_results)} unique rules matched "
            f"across {len(feathers_to_process)} feathers"
        )
        
        return final_results
    
    def process_single_feather(
        self,
        feather_id: str,
        feather_path: str,
        rules: List[SemanticRule],
        query_builder: QueryBuilder,
        identity_data: Dict[str, Any],
        check_metadata_func,
        execute_query_func,
        fallback_func
    ) -> List[SemanticMatchResult]:
        """
        Process a single feather in a worker thread.
        
        This method is called by worker threads in the thread pool. Each thread
        processes one feather independently, opening its own database connection
        and evaluating all applicable semantic rules.
        
        Args:
            feather_id: Identifier for the feather being processed
            feather_path: Path to feather database file
            rules: List of semantic rules to evaluate for this feather
            query_builder: QueryBuilder instance for SQL generation
            identity_data: Identity data structure (for fallback)
            check_metadata_func: Function to check feather metadata
            execute_query_func: Function to execute SQL queries
            fallback_func: Function to fallback to in-memory evaluation
            
        Returns:
            List of semantic match results for this feather
            
        Design Note:
            Each thread opens its own database connection to avoid SQLite threading
            issues. The connection is closed after processing (handled by
            execute_query_func which opens/closes connections per query).
            
            This method implements the same evaluation logic as the sequential
            feather-level evaluation, but is designed to run independently in a
            thread without shared state.
            
            Thread Safety:
            - No shared state is modified
            - Each thread has its own database connection
            - Results are returned (not stored in shared data structures)
            - All function calls are thread-safe
            
            Error Handling:
            - Exceptions are caught and logged
            - Failed rules don't prevent other rules from being evaluated
            - Can fallback to in-memory evaluation for individual rules
            - Returns partial results even if some rules fail
            
        Performance:
            - Processes all rules for a feather in a single pass
            - Minimizes database connections (one per query)
            - Pre-filtering reduces unnecessary queries
            - Query-based evaluation minimizes memory usage
        """
        logger.debug(
            f"[Thread] Processing feather '{feather_id}' with {len(rules)} rules"
        )
        
        matched_results = []
        matched_rule_ids = set()
        
        # Process each rule for this feather
        for rule in rules:
            # Skip if rule already matched (avoid duplicates)
            if rule.rule_id in matched_rule_ids:
                continue
            
            try:
                # Step 1: Extract required columns from rule conditions
                required_columns = []
                for condition in rule.conditions:
                    if condition.feather_id == feather_id:
                        required_columns.append(condition.field_name)
                
                if not required_columns:
                    logger.debug(
                        f"[Thread] Rule '{rule.rule_id}' has no conditions for feather '{feather_id}'"
                    )
                    continue
                
                # Step 2: Check feather metadata (pre-filtering)
                metadata_check_passed = check_metadata_func(
                    feather_path,
                    required_columns,
                    required_artifact_type=None
                )
                
                if not metadata_check_passed:
                    logger.debug(
                        f"[Thread] Feather '{feather_id}' failed metadata check for rule '{rule.rule_id}'"
                    )
                    continue
                
                # Step 3: Check if rule can be translated to SQL
                if not query_builder.can_translate_rule(rule):
                    logger.debug(
                        f"[Thread] Rule '{rule.rule_id}' cannot be translated to SQL. "
                        f"Falling back to in-memory for this rule."
                    )
                    # Fallback for this specific rule
                    fallback_results = fallback_func(
                        identity_data,
                        [rule],
                        f"Rule '{rule.rule_id}' cannot be translated to SQL"
                    )
                    matched_results.extend(fallback_results)
                    if fallback_results:
                        matched_rule_ids.add(rule.rule_id)
                    continue
                
                # Step 4: Build SQL query from rule
                query_result = query_builder.build_query_from_rule(rule)
                
                if query_result is None:
                    logger.warning(
                        f"[Thread] Failed to build SQL query for rule '{rule.rule_id}'. "
                        f"Falling back to in-memory for this rule."
                    )
                    # Fallback for this specific rule
                    fallback_results = fallback_func(
                        identity_data,
                        [rule],
                        f"Failed to build SQL query for rule '{rule.rule_id}'"
                    )
                    matched_results.extend(fallback_results)
                    if fallback_results:
                        matched_rule_ids.add(rule.rule_id)
                    continue
                
                query, params = query_result
                
                # Step 5: Execute query against feather database
                matching_records = execute_query_func(
                    feather_path,
                    query,
                    params,
                    rule
                )
                
                # Step 6: Process matching records
                if matching_records is None:
                    # Query execution failed - fallback for this rule
                    logger.debug(
                        f"[Thread] Query execution failed for rule '{rule.rule_id}' on feather '{feather_id}'. "
                        f"Falling back to in-memory for this rule."
                    )
                    fallback_results = fallback_func(
                        identity_data,
                        [rule],
                        f"Query execution failed for rule '{rule.rule_id}' on feather '{feather_id}'"
                    )
                    matched_results.extend(fallback_results)
                    if fallback_results:
                        matched_rule_ids.add(rule.rule_id)
                    continue
                
                # Step 7: Track evidence if matches found
                if matching_records:
                    logger.debug(
                        f"[Thread] Rule '{rule.rule_id}' matched {len(matching_records)} records "
                        f"in feather '{feather_id}'"
                    )
                    
                    # Create semantic match result with evidence
                    result = SemanticMatchResult(
                        rule_id=rule.rule_id,
                        rule_name=rule.name,
                        semantic_value=rule.semantic_value,
                        logic_operator=rule.logic_operator,
                        matched_feathers=[feather_id], # Track which feather matched
                        conditions=[
                            f"{c.feather_id}.{c.field_name} {c.operator} '{c.value}'"
                            for c in rule.conditions
                        ],
                        confidence=rule.confidence,
                        category=rule.category,
                        severity=rule.severity,
                        scope=rule.scope,
                        rule_type=getattr(rule, 'rule_type', 'match'),
                        technique_id=list(getattr(rule, 'technique_id', []) or []),
                        tactic=list(getattr(rule, 'tactic', []) or []),
                    )
                    
                    matched_results.append(result)
                    matched_rule_ids.add(rule.rule_id)
                else:
                    logger.debug(
                        f"[Thread] Rule '{rule.rule_id}' had no matches in feather '{feather_id}'"
                    )
            
            except Exception as e:
                # Log error but continue with other rules
                logger.error(
                    f"[Thread] Error evaluating rule '{rule.rule_id}' on feather '{feather_id}': {e}",
                    exc_info=True
                )
                # Try fallback for this rule
                try:
                    fallback_results = fallback_func(
                        identity_data,
                        [rule],
                        f"Exception during evaluation: {str(e)}"
                    )
                    matched_results.extend(fallback_results)
                    if fallback_results:
                        matched_rule_ids.add(rule.rule_id)
                except Exception as fallback_error:
                    logger.error(
                        f"[Thread] Fallback also failed for rule '{rule.rule_id}': {fallback_error}",
                        exc_info=True
                    )
                continue
        
        logger.debug(
            f"[Thread] Feather '{feather_id}' processing completed: "
            f"{len(matched_results)} rules matched out of {len(rules)} evaluated"
        )
        
        return matched_results


class SemanticRuleEvaluator:
    """
    Evaluates semantic rules against correlation results.
    
    Supports:
    - Rule priority: wing-specific > pipeline-specific > global
    - AND/OR logic for multi-condition rules
    - Wildcard matching for "any value" patterns
    - Identity-level and anchor-level evaluation
    
    Usage:
        evaluator = SemanticRuleEvaluator(semantic_manager)
        results = evaluator.evaluate_identity(identity_data, wing_id='my_wing')
    """
    
    def __init__(self, semantic_manager: Optional[SemanticMappingManager] = None,
                 debug_mode: bool = False,
                 enable_parallel: bool = True,
                 parallel_threshold: int = 3,
                 max_workers: int = 4):
        """
        Initialize SemanticRuleEvaluator.
        
        Args:
            semantic_manager: SemanticMappingManager instance for rule storage
            debug_mode: Enable debug logging
            enable_parallel: Enable parallel processing for feather evaluation (default: True)
            parallel_threshold: Minimum number of feathers to trigger parallel processing (default: 3)
            max_workers: Maximum number of worker threads for parallel processing (default: 4)
        """
        self.semantic_manager = semantic_manager or SemanticMappingManager()
        self.debug_mode = debug_mode
        self.statistics = EvaluationStatistics()
        
        # Parallel processing configuration
        self.enable_parallel = enable_parallel
        self.parallel_threshold = parallel_threshold
        self.max_workers = max_workers
        
        # Cache for merged rules by context
        self._rule_cache: Dict[str, List[SemanticRule]] = {}

        # Keep the rows that made an advanced rule fire on its result
        # (SemanticMatchResult.witness). Off by default: the Identity engine
        # needs only their span and count.
        self.keep_witness_rows = False

        # Raise an error inside a Wing's own rule (one that will not parse,
        # or an advanced rule failing while it is evaluated) instead of
        # logging it and answering "no match". Off by default; the
        # Behavioural engine sets it, so a Wing whose rule fails is FAILED
        # with the reason, never COMPLETED with no hit (round CE48-2, W0).
        self.raise_rule_errors = False
        # The step-set rules whose search spent its node budget without a
        # result (round CE48-3, review H1): a caller says so, never a silent
        # no-match. The caller clears it.
        self.search_limit_rules = set()
        # The join keys whose search budget is spent, kept across one
        # occurrence loop (final check M-a): None (not kept) unless a caller
        # sets a set and clears it after the loop.
        self.spent_join_keys = None

    def get_rules_for_context(self, wing_id: Optional[str] = None,
                              pipeline_id: Optional[str] = None,
                              wing_rules: Optional[List[Dict]] = None,
                              wing_rules_only: bool = False) -> List[SemanticRule]:
        """
        Get all applicable rules for a given execution context.
        
        Priority order (highest to lowest):
        1. Wing-specific rules (from wing config)
        2. Wing-specific rules (from semantic manager)
        3. Pipeline-specific rules
        4. Global rules
        
        Args:
            wing_id: Wing ID for wing-specific rules
            pipeline_id: Pipeline ID for pipeline-specific rules
            wing_rules: Wing-specific rules from WingConfig.semantic_rules
            
            wing_rules_only: Only ``wing_rules`` - no manager, pipeline or
                global rules (the Identity engine runs those separately).
        Returns:
            List of SemanticRule objects in priority order
        """
        # Keyed on the rule ids, not their count: two different rule sets of
        # the same size used to share one cache entry.
        rule_ids = tuple(str(r.get('rule_id')) if isinstance(r, dict) else str(id(r))
                         for r in (wing_rules or []))
        cache_key = (wing_id, pipeline_id, rule_ids, bool(wing_rules_only))
        
        if cache_key in self._rule_cache:
            return self._rule_cache[cache_key]
        
        rules = []
        
        # 1. Wing-specific rules from WingConfig (highest priority)
        if wing_rules:
            for rule_dict in wing_rules:
                try:
                    rule = SemanticRule.from_dict(rule_dict)
                    rule.scope = "wing"
                    rule.wing_id = wing_id
                    rules.append(rule)
                except Exception as e:
                    if getattr(self, 'raise_rule_errors', False):
                        raise
                    logger.warning(f"Failed to parse wing rule: {e}")

        if wing_rules_only:
            self._rule_cache[cache_key] = rules
            return rules

        # 2. Wing-specific rules from semantic manager
        if wing_id:
            wing_manager_rules = self.semantic_manager.get_rules(
                scope="wing", wing_id=wing_id
            )
            # Avoid duplicates by rule_id
            existing_ids = {r.rule_id for r in rules}
            for rule in wing_manager_rules:
                if rule.rule_id not in existing_ids:
                    rules.append(rule)
        
        # 3. Pipeline-specific rules
        if pipeline_id:
            pipeline_rules = self.semantic_manager.get_rules(
                scope="pipeline", pipeline_id=pipeline_id
            )
            existing_ids = {r.rule_id for r in rules}
            for rule in pipeline_rules:
                if rule.rule_id not in existing_ids:
                    rules.append(rule)
        
        # 4. Global rules (lowest priority)
        global_rules = self.semantic_manager.get_rules(scope="global")
        existing_ids = {r.rule_id for r in rules}
        for rule in global_rules:
            if rule.rule_id not in existing_ids:
                rules.append(rule)
        
        # Cache the result
        self._rule_cache[cache_key] = rules
        
        if self.debug_mode:
            logger.debug(f"Loaded {len(rules)} rules for context: wing={wing_id}, pipeline={pipeline_id}")
        
        return rules
    
    @staticmethod
    def _rule_is_advanced(rule: Any) -> bool:
        """True if a rule needs the Identity engine; the one definition is
        ``config.semantic_mapping.rule_is_advanced``."""
        return rule_is_advanced(rule)

    def evaluate_identity(self, identity_data: Dict[str, Any],
                         wing_id: Optional[str] = None,
                         pipeline_id: Optional[str] = None,
                         wing_rules: Optional[List[Dict]] = None,
                         allow_advanced: bool = True,
                         wing_rules_only: bool = False) -> List[SemanticMatchResult]:
        """
        Evaluate all semantic rules against an identity's data using two-tier evaluation strategy.
        
        This method orchestrates the two-tier evaluation strategy:
        1. Identity-level rules are evaluated in-memory (fast path)
        2. Feather-level rules use query-based evaluation with fallback
        
        The two-tier approach provides optimal performance by:
        - Evaluating identity-level rules without database queries
        - Using SQL queries for feather-level rules to minimize memory usage
        - Falling back to in-memory evaluation when query-based fails
        
        Args:
            identity_data: Identity data including anchors and evidence
            wing_id: Wing ID for wing-specific rules
            pipeline_id: Pipeline ID for pipeline-specific rules
            wing_rules: Wing-specific rules from WingConfig
            
        Returns:
            List of SemanticMatchResult for matched rules
            
        Design Note:
            This method implements the core of the query-based semantic evaluation
            feature. It separates rules by type (identity-level vs feather-level)
            and applies the appropriate evaluation strategy for each type.
            
            Identity-level rules (_identity feather_id) are always evaluated in-memory
            because they only check fields already in memory (identity_type, identity_value).
            
            Feather-level rules (specific feather_id) use query-based evaluation to
            minimize memory usage and improve performance on large datasets.
            
            Both evaluation paths update statistics consistently to maintain monitoring
            and debugging capabilities.
        """
        self.statistics.identities_evaluated += 1
        
        # Step 1: Get applicable rules for this context
        rules = self.get_rules_for_context(wing_id, pipeline_id, wing_rules,
                                           wing_rules_only=wing_rules_only)
        
        if not rules:
            logger.debug("No rules found for evaluation context")
            return []

        logger.debug(f"Evaluating {len(rules)} rules for identity")

        # Time-Window engine guard: advanced rules (absence/sequence/threshold,
        # nested condition_groups, negate / cross-feather conditions) need the
        # full multi-row window that only the Identity engine assembles. On the
        # match-based path they would see one representative row per feather and
        # misfire — e.g. an absence rule reporting evidence "missing" merely
        # because a single match didn't include that feather. Skip them here so
        # the Time-Window engine never produces spurious advanced-rule findings.
        if not allow_advanced:
            advanced_skipped = [r for r in rules if self._rule_is_advanced(r)]
            if advanced_skipped:
                logger.debug(
                    f"Skipping {len(advanced_skipped)} advanced semantic rule(s) on the "
                    f"match-based (Time-Window) path; these are Identity-engine-only.")
                rules = [r for r in rules if not self._rule_is_advanced(r)]

        # Step 1b: Peel off advanced rules (sequence/absence/threshold). These
        # use dedicated window-scoped evaluators rather than the match split.
        advanced_rules = [r for r in rules if getattr(r, 'rule_type', 'match') != 'match']
        rules = [r for r in rules if getattr(r, 'rule_type', 'match') == 'match']

        advanced_results: List[SemanticMatchResult] = []
        for rule in advanced_rules:
            res = self._evaluate_advanced_rule(identity_data, rule)
            if res:
                advanced_results.append(res)
        if advanced_rules:
            logger.debug(
                f"Advanced rule evaluation: {len(advanced_results)} matched "
                f"out of {len(advanced_rules)} ({len(rules)} match-rules remain)")

        # Step 2: Separate rules into identity-level and feather-level
        identity_level_rules = []
        feather_level_rules = []

        for rule in rules:
            if not rule.conditions:
                logger.debug(f"Rule '{rule.rule_id}' has no conditions, skipping")
                continue
            
            # Check if ALL conditions have feather_id == "_identity"
            all_identity = all(
                condition.feather_id == "_identity" 
                for condition in rule.conditions
            )
            
            if all_identity:
                identity_level_rules.append(rule)
            else:
                feather_level_rules.append(rule)
        
        logger.debug(
            f"Separated rules: {len(identity_level_rules)} identity-level, "
            f"{len(feather_level_rules)} feather-level"
        )
        
        # Step 3: Evaluate identity-level rules (in-memory, fast path)
        identity_results = []
        if identity_level_rules:
            logger.debug(f"Evaluating {len(identity_level_rules)} identity-level rules")
            identity_results = self._evaluate_identity_level_rules(
                identity_data,
                identity_level_rules
            )
            logger.debug(f"Identity-level evaluation: {len(identity_results)} rules matched")
        
        # Step 4: Evaluate feather-level rules (query-based with fallback)
        feather_results = []
        if feather_level_rules:
            logger.debug(f"Evaluating {len(feather_level_rules)} feather-level rules")
            
            # Extract feather paths from identity data
            feather_paths = self._get_feather_paths(identity_data)
            
            if feather_paths:
                logger.debug(f"Found {len(feather_paths)} feather paths for query-based evaluation")
                feather_results = self._evaluate_feather_level_rules(
                    identity_data,
                    feather_level_rules,
                    feather_paths,
                    enable_parallel=self.enable_parallel,
                    parallel_threshold=self.parallel_threshold
                )
                logger.debug(f"Feather-level evaluation: {len(feather_results)} rules matched")
            else:
                # No feather paths available - fallback to in-memory for all feather rules
                logger.debug(
                    "No feather paths available for query-based evaluation. "
                    "Falling back to in-memory evaluation for all feather-level rules."
                )
                feather_results = self._fallback_to_inmemory(
                    identity_data,
                    feather_level_rules,
                    "No feather paths available"
                )
                logger.debug(f"Feather-level fallback evaluation: {len(feather_results)} rules matched")
        
        # Step 5: Combine results from all evaluation tiers
        matched_results = identity_results + feather_results + advanced_results

        # Step 6: Update statistics
        # Count total rules evaluated (all tiers)
        total_evaluated = len(identity_level_rules) + len(feather_level_rules) + len(advanced_rules)
        self.statistics.total_rules_evaluated += total_evaluated
        
        # Count matched rules
        self.statistics.rules_matched += len(matched_results)
        
        # Track scope statistics
        for result in matched_results:
            if result.scope == "wing":
                self.statistics.wing_rules_applied += 1
            elif result.scope == "pipeline":
                self.statistics.pipeline_rules_applied += 1
            else:
                self.statistics.global_rules_applied += 1
        
        # Track identities with matches
        if matched_results:
            self.statistics.identities_with_matches += 1
        
        logger.debug(
            f"Identity evaluation completed: {len(matched_results)} rules matched "
            f"out of {total_evaluated} evaluated "
            f"({len(identity_results)} identity-level, {len(feather_results)} feather-level)"
        )
        
        return matched_results
    
    def _build_records_from_identity(self, identity_data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """
        Build records dictionary from identity data for rule evaluation.
        
        Args:
            identity_data: Identity data with anchors and evidence
            
        Returns:
            Dict mapping feather_id to record data
        """
        records = {}
        
        # Extract from anchors
        anchors = identity_data.get('anchors', [])
        for anchor in anchors:
            feather_id = anchor.get('feather_id', '')
            if feather_id and feather_id not in records:
                # Use anchor data directly
                records[feather_id] = anchor
            
            # Also check evidence rows within anchor
            evidence_rows = anchor.get('evidence_rows', [])
            for evidence in evidence_rows:
                fid = evidence.get('feather_id', '')
                if fid and fid not in records:
                    data = evidence.get('data', evidence)
                    records[fid] = data
        
        # Extract from sub_identities (new format)
        sub_identities = identity_data.get('sub_identities', [])
        for sub in sub_identities:
            for anchor in sub.get('anchors', []):
                feather_id = anchor.get('feather_id', '')
                if feather_id and feather_id not in records:
                    records[feather_id] = anchor
                
                for evidence in anchor.get('evidence_rows', []):
                    fid = evidence.get('feather_id', '')
                    if fid and fid not in records:
                        data = evidence.get('data', evidence)
                        records[fid] = data
        
        # Extract from direct evidence list
        evidence_list = identity_data.get('evidence', [])
        for evidence in evidence_list:
            feather_id = evidence.get('feather_id', '')
            if feather_id and feather_id not in records:
                # The row is the wrapper's 'data', as in the anchors' evidence
                # rows and _build_rows_from_identity. Keeping the wrapper
                # ({'feather_id', 'data'}) made every condition look for its
                # field on the wrapper, so a feather holding exactly one row
                # never matched any rule.
                data = evidence.get('data')
                records[feather_id] = data if isinstance(data, dict) else evidence
        
        # Extract from feather_records (CorrelationMatch format)
        feather_records = identity_data.get('feather_records', {})
        for feather_id, record in feather_records.items():
            if feather_id not in records:
                records[feather_id] = record if isinstance(record, dict) else {}
        
        return records
    
    def _check_feather_metadata(self, feather_path: str, required_columns: List[str],
                               required_artifact_type: Optional[str] = None) -> bool:
        """
        Check feather_metadata table to determine if feather is relevant.
        
        This pre-filtering method can eliminate 50-90% of feathers before any record
        processing, dramatically improving performance by avoiding unnecessary database
        queries and record loading.
        
        Args:
            feather_path: Path to feather database file
            required_columns: List of column names required by the semantic rule
            required_artifact_type: Optional artifact type filter (e.g., 'prefetch', 'srum')
            
        Returns:
            True if feather has required columns and artifact type, False otherwise
            
        Checks performed:
            1. feather_metadata table exists
            2. required columns are present in 'columns' metadata
            3. artifact_type matches if specified
            4. record_count > 0 (skip empty feathers)
            
        Design Note:
            This method connects to the feather database, queries the metadata table,
            and performs validation checks. If any check fails, the feather is skipped
            and False is returned. All skipped feathers are logged for debugging.
        """
        # Import FeatherDatabase for metadata access
        from ..feather.database import FeatherDatabase
        
        # Validate feather_path
        if not feather_path or not os.path.exists(feather_path):
            logger.debug(f"Feather path does not exist: {feather_path}")
            return False
        
        try:
            # Extract feather name from path
            feather_name = os.path.splitext(os.path.basename(feather_path))[0]
            feather_dir = os.path.dirname(feather_path)
            
            # Create FeatherDatabase instance and connect
            feather_db = FeatherDatabase(feather_dir, feather_name)
            feather_db.connect()
            
            try:
                # Check 1: Get metadata
                metadata = feather_db.get_metadata()
                
                if not metadata:
                    logger.debug(
                        f"Skipping feather '{feather_name}': feather_metadata table missing or empty"
                    )
                    return False
                
                # Check 2: Verify record count > 0
                record_count = feather_db.get_record_count()
                if record_count == 0:
                    logger.debug(
                        f"Skipping feather '{feather_name}': record_count is 0 (empty feather)"
                    )
                    return False
                
                # Check 3: Verify artifact type if specified
                if required_artifact_type:
                    artifact_type = feather_db.get_artifact_type()
                    if not artifact_type:
                        logger.debug(
                            f"Skipping feather '{feather_name}': artifact_type metadata missing"
                        )
                        return False
                    
                    # Case-insensitive comparison
                    if artifact_type.lower() != required_artifact_type.lower():
                        logger.debug(
                            f"Skipping feather '{feather_name}': artifact_type '{artifact_type}' "
                            f"does not match required '{required_artifact_type}'"
                        )
                        return False
                
                # Check 4: Verify required columns are present
                if required_columns:
                    has_all_columns = feather_db.has_columns(required_columns)
                    if not has_all_columns:
                        logger.debug(
                            f"Skipping feather '{feather_name}': missing required columns "
                            f"{required_columns}"
                        )
                        return False
                
                # All checks passed - feather is relevant
                logger.debug(
                    f"Feather '{feather_name}' passed metadata checks: "
                    f"artifact_type={feather_db.get_artifact_type()}, "
                    f"record_count={record_count}, "
                    f"has_required_columns=True"
                )
                return True
                
            finally:
                # Always close the database connection
                feather_db.close()
                
        except Exception as e:
            # Log error and return False to skip this feather
            logger.warning(
                f"Error checking metadata for feather '{feather_path}': {e}. "
                f"Skipping this feather."
            )
            return False
    
    def _get_feather_paths(self, identity_data: Dict[str, Any]) -> Dict[str, str]:
        """
        Extract feather database paths from identity data.
        
        This method extracts the database_path from feather_records in identity_data,
        creating a mapping from feather_id to the actual database file path. This
        mapping is essential for query-based semantic evaluation, as it allows the
        evaluator to connect to the correct feather database for each rule.
        
        Args:
            identity_data: Identity data structure containing feather records
            
        Returns:
            Dict mapping feather_id to database file path
            
        Design Note:
            The identity data structure can vary depending on the correlation engine
            (Identity-Based vs Time-Based) and the data format. This method handles
            multiple formats:
            
            1. feather_records format (CorrelationMatch):
               {
                   'feather_records': {
                       'prefetch': {
                           'feather_id': 'prefetch',
                           'database_path': '/path/to/prefetch.db',
                           ...
                       }
                   }
               }
            
            2. anchors format (Identity Correlation):
               {
                   'anchors': [
                       {
                           'feather_id': 'prefetch',
                           'database_path': '/path/to/prefetch.db',
                           ...
                       }
                   ]
               }
            
            3. evidence format:
               {
                   'evidence': [
                       {
                           'feather_id': 'prefetch',
                           'database_path': '/path/to/prefetch.db',
                           ...
                       }
                   ]
               }
            
            4. sub_identities format (nested identities):
               {
                   'sub_identities': [
                       {
                           'anchors': [
                               {
                                   'feather_id': 'prefetch',
                                   'database_path': '/path/to/prefetch.db',
                                   ...
                               }
                           ]
                       }
                   ]
               }
            
            Missing or invalid paths are handled gracefully by logging a warning
            and excluding that feather from the returned mapping.
        """
        feather_paths = {}
        
        # Extract from feather_records (CorrelationMatch format)
        feather_records = identity_data.get('feather_records', {})
        for feather_id, record in feather_records.items():
            if isinstance(record, dict):
                database_path = record.get('database_path')
                if database_path:
                    feather_paths[feather_id] = database_path
                else:
                    logger.debug(
                        f"Feather '{feather_id}' in feather_records has no database_path"
                    )
        
        # Extract from anchors (Identity Correlation format)
        anchors = identity_data.get('anchors', [])
        for anchor in anchors:
            if isinstance(anchor, dict):
                feather_id = anchor.get('feather_id')
                database_path = anchor.get('database_path')
                
                if feather_id and database_path:
                    # Only add if not already present (feather_records takes precedence)
                    if feather_id not in feather_paths:
                        feather_paths[feather_id] = database_path
                elif feather_id:
                    logger.debug(
                        f"Anchor with feather_id '{feather_id}' has no database_path"
                    )
                
                # Also check evidence_rows within anchor
                evidence_rows = anchor.get('evidence_rows', [])
                for evidence in evidence_rows:
                    if isinstance(evidence, dict):
                        fid = evidence.get('feather_id')
                        db_path = evidence.get('database_path')
                        
                        if fid and db_path and fid not in feather_paths:
                            feather_paths[fid] = db_path
        
        # Extract from direct evidence list
        evidence_list = identity_data.get('evidence', [])
        for evidence in evidence_list:
            if isinstance(evidence, dict):
                feather_id = evidence.get('feather_id')
                database_path = evidence.get('database_path')
                
                if feather_id and database_path:
                    if feather_id not in feather_paths:
                        feather_paths[feather_id] = database_path
                elif feather_id:
                    logger.debug(
                        f"Evidence with feather_id '{feather_id}' has no database_path"
                    )
        
        # Extract from sub_identities (nested identities format)
        sub_identities = identity_data.get('sub_identities', [])
        for sub in sub_identities:
            if isinstance(sub, dict):
                # Process anchors within sub_identity
                for anchor in sub.get('anchors', []):
                    if isinstance(anchor, dict):
                        feather_id = anchor.get('feather_id')
                        database_path = anchor.get('database_path')
                        
                        if feather_id and database_path:
                            if feather_id not in feather_paths:
                                feather_paths[feather_id] = database_path
                        
                        # Process evidence_rows within anchor
                        for evidence in anchor.get('evidence_rows', []):
                            if isinstance(evidence, dict):
                                fid = evidence.get('feather_id')
                                db_path = evidence.get('database_path')
                                
                                if fid and db_path and fid not in feather_paths:
                                    feather_paths[fid] = db_path
        
        # Validate paths exist
        validated_paths = {}
        for feather_id, path in feather_paths.items():
            if not path:
                logger.warning(
                    f"Feather '{feather_id}' has empty database_path"
                )
                continue
            
            if not isinstance(path, str):
                logger.warning(
                    f"Feather '{feather_id}' has invalid database_path type: {type(path)}"
                )
                continue
            
            if not os.path.exists(path):
                logger.warning(
                    f"Feather '{feather_id}' database_path does not exist: {path}"
                )
                continue
            
            validated_paths[feather_id] = path
        
        if self.debug_mode:
            logger.debug(
                f"Extracted {len(validated_paths)} feather paths from identity data: "
                f"{list(validated_paths.keys())}"
            )
        
        return validated_paths
    
    def _execute_query_with_fallback(self, feather_path: str, query: str, 
                                     params: List[Any], rule: SemanticRule) -> Optional[List[Dict[str, Any]]]:
        """
        Execute SQL query with error handling and fallback.
        
        This method implements graceful degradation by attempting to execute a SQL query
        against a feather database and returning None on any failure, which triggers
        fallback to in-memory evaluation. This ensures system reliability even when
        database operations fail.
        
        Args:
            feather_path: Path to feather database file
            query: SQL query string with ? placeholders
            params: List of parameter values for query binding
            rule: Semantic rule being evaluated (for logging context)
            
        Returns:
            List of matching records as dictionaries, or None if query fails
            
        Error Handling:
            The method catches and logs the following error types:
            1. Database connection errors (file not found, permissions, corruption)
            2. SQL syntax errors (invalid query construction)
            3. Missing REGEXP function (SQLite without REGEXP support)
            4. Database locking issues (concurrent access)
            5. Any other unexpected database errors
            
            All errors are logged with context (rule_id, feather_path, error message)
            to aid debugging and monitoring. The method returns None to trigger
            fallback to in-memory evaluation.
            
        Design Note:
            This method is a critical component of the graceful degradation strategy.
            By returning None on any error, it allows the evaluation system to
            automatically fall back to the proven in-memory approach, ensuring that
            semantic evaluation always completes successfully even if the optimization
            fails.
            
            The REGEXP function is set up for each connection because SQLite doesn't
            have REGEXP by default. This is done before executing the query to ensure
            regex operators work correctly.
            
            The connection is always closed in a finally block to prevent resource
            leaks, even if an error occurs during query execution.
        """
        connection = None
        
        try:
            # Validate feather_path
            if not feather_path or not os.path.exists(feather_path):
                logger.warning(
                    f"Cannot execute query for rule '{rule.rule_id}': "
                    f"feather path does not exist: {feather_path}"
                )
                return None
            
            # Connect to feather database
            logger.debug(
                f"Connecting to feather database: {feather_path} for rule '{rule.rule_id}'"
            )
            connection = sqlite3.Connection(feather_path)
            connection.row_factory = sqlite3.Row # Enable column access by name
            
            # Setup REGEXP function if query contains REGEXP operator
            if 'REGEXP' in query.upper():
                query_builder = QueryBuilder()
                query_builder.setup_regexp_function(connection)
                logger.debug(f"REGEXP function setup for rule '{rule.rule_id}'")
            
            # Execute query with parameters
            logger.debug(
                f"Executing query for rule '{rule.rule_id}': {query} with params: {params}"
            )
            cursor = connection.cursor()
            cursor.execute(query, params)
            
            # Fetch all matching records
            rows = cursor.fetchall()
            
            # Convert Row objects to dictionaries
            matching_records = []
            for row in rows:
                record_dict = dict(row)
                matching_records.append(record_dict)
            
            logger.debug(
                f"Query for rule '{rule.rule_id}' returned {len(matching_records)} matching records"
            )
            
            return matching_records
            
        except sqlite3.OperationalError as e:
            # Database connection errors, locking issues, or SQL syntax errors
            logger.warning(
                f"Database operational error for rule '{rule.rule_id}' on feather '{feather_path}': {e}. "
                f"Falling back to in-memory evaluation."
            )
            return None
            
        except sqlite3.DatabaseError as e:
            # Database corruption or other database-specific errors
            logger.warning(
                f"Database error for rule '{rule.rule_id}' on feather '{feather_path}': {e}. "
                f"Falling back to in-memory evaluation."
            )
            return None
            
        except sqlite3.Error as e:
            # Catch-all for any other SQLite errors
            logger.warning(
                f"SQLite error for rule '{rule.rule_id}' on feather '{feather_path}': {e}. "
                f"Falling back to in-memory evaluation."
            )
            return None
            
        except Exception as e:
            # Catch any unexpected errors (e.g., parameter binding issues, type errors)
            logger.error(
                f"Unexpected error executing query for rule '{rule.rule_id}' on feather '{feather_path}': {e}. "
                f"Falling back to in-memory evaluation.",
                exc_info=True
            )
            return None
            
        finally:
            # Always close the database connection to prevent resource leaks
            if connection:
                try:
                    connection.close()
                    logger.debug(f"Closed database connection for feather: {feather_path}")
                except Exception as e:
                    logger.warning(f"Error closing database connection: {e}")
    
    def _fallback_to_inmemory(self, identity_data: Dict[str, Any], 
                             rules: List[SemanticRule], reason: str) -> List[SemanticMatchResult]:
        """
        Fallback to in-memory evaluation when query-based fails.
        
        This method ensures system reliability by maintaining backward compatibility
        with the proven in-memory evaluation approach. When query-based evaluation
        fails (due to database errors, missing metadata, or unsupported rule features),
        this fallback mechanism ensures that semantic evaluation always completes
        successfully.
        
        Args:
            identity_data: Identity data structure containing feather records
            rules: List of semantic rules to evaluate
            reason: Reason for fallback (for logging and monitoring)
            
        Returns:
            List of matched semantic results using in-memory evaluation
            
        Design Note:
            This method uses the existing _build_records_from_identity() method to
            extract records from the identity data structure, then evaluates each
            rule using the existing in-memory logic. This ensures that the fallback
            produces identical results to the query-based approach when successful.
            
            The fallback reason is logged for debugging and monitoring purposes,
            allowing operators to identify patterns in fallback usage and address
            any underlying issues (e.g., missing metadata, database corruption).
            
            This method is a critical component of the graceful degradation strategy
            outlined in Requirement 9 (Backward Compatibility and Graceful Degradation).
        """
        # Log fallback reason for monitoring
        logger.debug(
            f"Falling back to in-memory evaluation for {len(rules)} rules. "
            f"Reason: {reason}"
        )
        
        # Build records dict from identity data using existing method
        records = self._build_records_from_identity(identity_data)

        if not records:
            logger.debug("No records found in identity data for in-memory evaluation")
            return []

        # Several rows of one feather (an anchor holds every row it grouped):
        # a condition holds when any of them satisfies it. Judging only the
        # first row made the outcome depend on row order.
        rows = self._build_rows_from_identity(identity_data)
        multi_row = any(len(v) > 1 for v in rows.values())
        
        # Evaluate each rule using existing in-memory logic
        matched_results = []
        
        for rule in rules:
            try:
                if multi_row:
                    matches, matched_conditions = rule.evaluate_rows(rows)
                else:
                    matches, matched_conditions = rule.evaluate(records)

                if matches:
                    # Extract feather_ids from matched_conditions (format: "feather_id.field_name")
                    matched_feather_ids = list(dict.fromkeys(
                        cond.split('.')[0] for cond in matched_conditions
                    ))
                    
                    # Create semantic match result
                    result = SemanticMatchResult(
                        rule_id=rule.rule_id,
                        rule_name=rule.name,
                        semantic_value=rule.semantic_value,
                        logic_operator=rule.logic_operator,
                        matched_feathers=matched_feather_ids, # Use extracted feather_ids
                        conditions=[
                            f"{c.feather_id}.{c.field_name} {c.operator} '{c.value}'"
                            for c in ([c for c in rule.conditions
                                       if f"{c.feather_id}.{c.field_name}" in matched_conditions]
                                      or rule.conditions)  # the conditions that held
                        ],
                        confidence=rule.confidence,
                        category=rule.category,
                        severity=rule.severity,
                        scope=rule.scope,
                        rule_type=getattr(rule, 'rule_type', 'match'),
                        technique_id=list(getattr(rule, 'technique_id', []) or []),
                        tactic=list(getattr(rule, 'tactic', []) or []),
                    )
                    matched_results.append(result)
                    
                    if self.debug_mode:
                        logger.debug(
                            f"In-memory evaluation: Rule '{rule.name}' matched with "
                            f"feathers: {matched_conditions}"
                        )
                        
            except Exception as e:
                # Log error but continue with other rules
                logger.error(
                    f"Error evaluating rule '{rule.rule_id}' in fallback mode: {e}",
                    exc_info=True
                )
                continue
        
        logger.debug(
            f"In-memory fallback evaluation completed: {len(matched_results)} rules matched "
            f"out of {len(rules)} evaluated"
        )
        
        return matched_results
    
    # =========================================================================
    # ADVANCED RULE EVALUATION (absence / threshold / sequence)
    #
    # These evaluators operate over the *window-scoped rows* already attached
    # to an identity (anchors + evidence_rows), so they respect the time window
    # the correlation engine grouped by, need no extra DB round-trips, and carry
    # per-row timestamps for ordering/counting. They are dispatched from
    # evaluate_identity ahead of the ordinary match split.
    # =========================================================================

    # Field names commonly carrying an event/artifact timestamp, in priority order.
    _TS_FIELD_CANDIDATES = (
        'timestamp', 'time_utc', 'event_time', 'event_time_utc', 'event_timestamp',
        'time_created', 'datetime', 'date_time', 'created', 'created_time', 'creation_time',
        'run_time', 'last_run', 'last_run_time', 'last_executed', 'first_run',
        'run_count_time', 'execution_time', 'exec_time', 'logged',
        'access_time', 'last_access', 'write_time', 'last_write_time', 'key_last_write',
        'modified_time', 'last_modified', 'source_created', 'date', 'time',
    )
    _TS_FORMATS = (
        '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S.%f',
        '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M', '%m/%d/%Y %H:%M:%S',
        '%Y-%m-%d',
    )

    @classmethod
    def _parse_ts(cls, value: Any) -> Optional[datetime]:
        """Best-effort parse of a timestamp value into a NAIVE UTC datetime.

        An offset ("...+00:00", "...+02:00") is converted to UTC and dropped:
        one aware value compared with a naive one raises TypeError, which lost
        the whole identity's evaluation on the MFT feather's ISO timestamps.
        """
        if value is None or value == '':
            return None
        if isinstance(value, datetime):
            return cls._naive_utc(value)
        s = str(value).strip()
        # Numeric epoch (seconds or milliseconds)
        try:
            num = float(s)
            if num > 1e12:  # milliseconds
                num /= 1000.0
            if num > 1e8:   # plausible epoch seconds
                return datetime.utcfromtimestamp(num)
        except (ValueError, TypeError, OSError, OverflowError):
            pass
        cleaned = s.replace('Z', '').replace('T', ' ').strip()
        # ISO first
        try:
            return cls._naive_utc(datetime.fromisoformat(cleaned))
        except (ValueError, TypeError):
            pass
        for fmt in cls._TS_FORMATS:
            try:
                return datetime.strptime(cleaned, fmt)
            except (ValueError, TypeError):
                continue
        return None

    @staticmethod
    def _naive_utc(dt: datetime) -> datetime:
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt

    def _row_ts(self, row: Dict[str, Any]) -> Optional[datetime]:
        """Extract a comparable timestamp from a record, trying common fields.
        A record its caller marked ``_untimed`` (round CE48-3) has none."""
        if not isinstance(row, dict) or row.get('_untimed'):
            return None
        for field_name in self._TS_FIELD_CANDIDATES:
            val = SemanticCondition._smart_field_lookup(row, field_name)
            ts = self._parse_ts(val)
            if ts is not None:
                return ts
        return None

    def _build_rows_from_identity(self, identity_data: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        """
        Build a multi-row record set (feather_id -> [row, ...]) from identity data.

        Unlike _build_records_from_identity (one representative row per feather),
        this keeps *every* evidence row so absence/threshold/sequence rules can
        count and order occurrences within the identity's window.
        """
        rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

        def add(fid: str, data: Any):
            if fid and isinstance(data, dict):
                rows[fid].append(data)

        def walk_anchor(anchor: Dict[str, Any]):
            if not isinstance(anchor, dict):
                return
            fid = anchor.get('feather_id', '')
            add(fid, anchor)
            for ev in anchor.get('evidence_rows', []) or []:
                if isinstance(ev, dict):
                    add(ev.get('feather_id', fid), ev.get('data', ev))

        for anchor in identity_data.get('anchors', []) or []:
            walk_anchor(anchor)
        for sub in identity_data.get('sub_identities', []) or []:
            if isinstance(sub, dict):
                for anchor in sub.get('anchors', []) or []:
                    walk_anchor(anchor)
        for ev in identity_data.get('evidence', []) or []:
            if isinstance(ev, dict):
                add(ev.get('feather_id', ''), ev.get('data', ev))
        for fid, rec in (identity_data.get('feather_records', {}) or {}).items():
            if isinstance(rec, dict):
                add(fid, rec)

        return dict(rows)

    @staticmethod
    def _cond(spec: Dict[str, Any]) -> SemanticCondition:
        """Parse a condition spec dict into a SemanticCondition."""
        return SemanticCondition.from_dict(spec)

    @staticmethod
    def _step_conditions(step: Dict[str, Any]) -> List[SemanticCondition]:
        """A sequence step is either a single condition or {conditions:[...]}."""
        if not isinstance(step, dict):
            return []
        if 'conditions' in step:
            return [SemanticCondition.from_dict(c) for c in step.get('conditions', [])]
        if 'feather_id' in step and 'field_name' in step:
            return [SemanticCondition.from_dict(step)]
        return []

    def _rows_matching(self, cond: SemanticCondition,
                       rows: Dict[str, List[Dict[str, Any]]],
                       first: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """All rows in cond's feather that satisfy the condition."""
        return [r for r in rows.get(cond.feather_id, []) if cond.matches(r, first)]

    @staticmethod
    def _first_records(rows: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
        """One representative row per feather (for cross-feather RHS resolution)."""
        return {fid: (lst[0] if lst else {}) for fid, lst in rows.items()}

    def _make_advanced_result(self, rule: SemanticRule,
                              matched_feathers: List[str],
                              condition_strs: List[str],
                              witness_rows: Optional[List[Dict[str, Any]]] = None,
                              witness_steps: Optional[List[List[Dict[str, Any]]]] = None
                              ) -> SemanticMatchResult:
        """Build a SemanticMatchResult for an advanced rule match.

        ``witness_rows`` are the rows that made it fire; their time span is
        recorded so a hit can be placed on the anchors it belongs to. With
        ``keep_witness_rows`` set the rows themselves ride on the result.
        """
        first_seen = last_seen = None
        evidence_rows = None
        if witness_rows is not None:
            evidence_rows = len(witness_rows)
            times = sorted(t for t in (self._row_ts(r) for r in witness_rows) if t is not None)
            if times:
                first_seen, last_seen = times[0].isoformat(sep=' '), times[-1].isoformat(sep=' ')
        keep = getattr(self, 'keep_witness_rows', False)
        return SemanticMatchResult(
            rule_id=rule.rule_id,
            rule_name=rule.name,
            semantic_value=rule.semantic_value,
            logic_operator=rule.logic_operator,
            matched_feathers=list(dict.fromkeys(matched_feathers)),
            conditions=condition_strs,
            confidence=rule.confidence,
            category=rule.category,
            severity=rule.severity,
            scope=rule.scope,
            rule_type=rule.rule_type,
            technique_id=list(getattr(rule, 'technique_id', []) or []),
            tactic=list(getattr(rule, 'tactic', []) or []),
            first_seen=first_seen,
            last_seen=last_seen,
            evidence_rows=evidence_rows,
            witness=list(witness_rows) if (keep and witness_rows is not None) else None,
            witness_steps=([list(s) for s in witness_steps]
                           if (keep and witness_steps is not None) else None),
        )

    def _densest_window(self, rows: List[Dict[str, Any]],
                        within_minutes: Optional[float]) -> List[Dict[str, Any]]:
        """The rows of the busiest ``within_minutes`` window (all rows when no
        window or no timing), the same window ``_count_within_window`` counts."""
        if not within_minutes:
            return list(rows)
        timed = sorted(((t, r) for t, r in ((self._row_ts(r), r) for r in rows) if t is not None),
                       key=lambda x: x[0])
        if len(timed) < 2:
            return list(rows)
        window = timedelta(minutes=float(within_minutes))
        best = (0, 0, 1)
        start = 0
        for end in range(len(timed)):
            while timed[end][0] - timed[start][0] > window:
                start += 1
            if end - start + 1 > best[2] - best[1]:
                best = (0, start, end + 1)
        return [r for _t, r in timed[best[1]:best[2]]]

    def _count_within_window(self, rows: List[Dict[str, Any]],
                             within_minutes: Optional[float]) -> int:
        """
        Maximum number of rows falling inside any within_minutes window.

        If no window is given, or timestamps are unavailable, the raw count is
        used (degrade gracefully rather than under-report).
        """
        if not within_minutes:
            return len(rows)
        times = sorted(t for t in (self._row_ts(r) for r in rows) if t is not None)
        if len(times) < 2:
            return len(rows)  # not enough timing info to window
        window = timedelta(minutes=float(within_minutes))
        best = 1
        start = 0
        for end in range(len(times)):
            while times[end] - times[start] > window:
                start += 1
            best = max(best, end - start + 1)
        return best

    def _evaluate_absence_rule(self, identity_data: Dict[str, Any],
                               rule: SemanticRule) -> Optional[SemanticMatchResult]:
        """
        Fire when expected evidence is present but required-absent evidence is
        missing within the window — the core stealth primitive
        (e.g. execution recorded in AmCache/EventLog but no Prefetch entry).
        """
        spec = rule.absence or {}
        rows = self._build_rows_from_identity(identity_data)
        first = self._first_records(rows)
        try:
            expect = [self._cond(s) for s in spec.get('expect_present', [])]
            absent = [self._cond(s) for s in spec.get('require_absent', [])]
        except ValueError as e:
            logger.warning(f"Absence rule '{rule.rule_id}' has an invalid condition: {e}")
            return None
        if not absent:
            return None  # nothing to assert absent

        within = spec.get('within_minutes')
        present_feathers = []
        anchor_times: List[datetime] = []
        present_rows: List[Dict[str, Any]] = []
        for c in expect:
            hits = self._rows_matching(c, rows, first)
            if not hits:
                return None  # an expected anchor is missing → rule does not apply
            present_feathers.append(c.feather_id)
            present_rows.extend(hits)
            anchor_times.extend(t for t in (self._row_ts(r) for r in hits) if t)

        for c in absent:
            hits = self._rows_matching(c, rows, first)
            if within and anchor_times and hits:
                w = timedelta(minutes=float(within))
                hits = [
                    r for r in hits
                    if (self._row_ts(r) is None)
                    or any(abs(self._row_ts(r) - at) <= w for at in anchor_times)
                ]
            if hits:
                return None  # required-absent evidence is actually present

        cond_strs = ([f"present: {c}" for c in expect] +
                     [f"absent: {c}" for c in absent])
        return self._make_advanced_result(
            rule, present_feathers + [c.feather_id for c in absent], cond_strs,
            witness_rows=present_rows)

    def _evaluate_threshold_rule(self, identity_data: Dict[str, Any],
                                 rule: SemanticRule) -> Optional[SemanticMatchResult]:
        """
        Fire only when a condition occurs at least ``min_count`` times (optionally
        within ``within_minutes`` and grouped by ``group_by``) — e.g. a real
        mass-delete burst, or >=N failed logons (password spray).
        """
        spec = rule.threshold or {}
        rows = self._build_rows_from_identity(identity_data)
        first = self._first_records(rows)
        try:
            if spec.get('condition'):
                conds = [self._cond(spec['condition'])]
            else:
                conds = [self._cond(s) for s in spec.get('conditions', [])]
        except ValueError as e:
            logger.warning(f"Threshold rule '{rule.rule_id}' has an invalid condition: {e}")
            return None
        if not conds:
            return None

        min_count = int(spec.get('min_count', 2))
        within = spec.get('within_minutes')
        group_by = spec.get('group_by')

        matched: List[Dict[str, Any]] = []
        if str(spec.get('logic_operator', '') or '').upper() == 'AND' and len(conds) > 1:
            # ``conditions`` + logic_operator AND: a row counts only when every
            # condition holds on it (they must name one feather). Without it
            # the conditions keep their historical meaning: rows matching any.
            feathers = {c.feather_id for c in conds}
            if len(feathers) != 1:
                logger.warning(f"Threshold rule '{rule.rule_id}': AND conditions must name "
                               f"one feather, not {sorted(feathers)}.")
                return None
            matched = [r for r in rows.get(conds[0].feather_id, [])
                       if all(c.matches(r, first) for c in conds)]
        else:
            for c in conds:
                matched.extend(self._rows_matching(c, rows, first))
        if not matched:
            return None

        groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in matched:
            key = '_all'
            if group_by:
                val = SemanticCondition._smart_field_lookup(r, group_by)
                key = str(val) if val is not None else '_none'
            groups[key].append(r)

        for key, grp in groups.items():
            if self._count_within_window(grp, within) >= min_count:
                cond_strs = [f"{c} (>= {min_count}x)" for c in conds]
                if group_by:
                    cond_strs.append(f"grouped by {group_by} = {key}")
                return self._make_advanced_result(
                    rule, [c.feather_id for c in conds], cond_strs,
                    witness_rows=self._densest_window(grp, within))
        return None

    @staticmethod
    def _seq_join_key(row: Dict[str, Any], join_fields: List[str]) -> Optional[tuple]:
        """Resolve a row's join key over ``join_fields`` (cross-tool field
        aliasing via smart lookup). Returns None if any join field is missing on
        the row — such a row cannot participate in a joined chain."""
        key = []
        for f in join_fields:
            val = SemanticCondition._smart_field_lookup(row, f)
            if val is None or str(val).strip() == '':
                return None
            key.append(str(val).strip().lower())
        return tuple(key)

    def _evaluate_sequence_rule(self, identity_data: Dict[str, Any],
                                rule: SemanticRule) -> Optional[SemanticMatchResult]:
        """
        Fire when the ordered steps occur in order, each consecutive gap within
        ``max_gap_minutes`` — ordered kill-chains (logon -> tool exec -> drop).

        Steps may span different feathers (multi-feather). The chain is validated
        on the actual matching RECORDS, not bare timestamps: each step is bound to
        a DISTINCT physical record, and when ``join_fields`` is set the chosen
        records must agree on those fields (e.g. same host/user), giving a true
        cross-feather correlation rather than mere time-coincidence. Records with
        no recognizable timestamp cannot be ordered.
        """
        spec = rule.sequence or {}
        steps = spec.get('steps', [])
        if self._sequence_uses_step_sets(spec):
            # ordered: false / within_minutes / per-step min_count / AND steps
            # (Behaviour Wings). A sequence without any of them takes the path
            # below, unchanged.
            return self._evaluate_step_set(identity_data, rule, spec)
        if len(steps) < 2:
            return None
        max_gap = spec.get('max_gap_minutes')
        # NOTE: distinguish "no gap constraint" (None) from an explicit 0-minute
        # gap — `if max_gap` would wrongly treat 0 as "unset".
        gap = timedelta(minutes=float(max_gap)) if max_gap is not None else None
        join_fields = spec.get('join_fields') or []
        if isinstance(join_fields, str):
            join_fields = [join_fields]

        rows = self._build_rows_from_identity(identity_data)
        first = self._first_records(rows)

        # Ordered candidate records per step: (timestamp, feather_id, row), sorted.
        step_candidates: List[List[tuple]] = []
        for idx, st in enumerate(steps):
            try:
                conds = self._step_conditions(st)
            except ValueError as e:
                logger.warning(
                    f"Sequence rule '{rule.rule_id}' step {idx + 1} is invalid: {e}")
                return None
            if not conds:
                logger.warning(
                    f"Sequence rule '{rule.rule_id}' step {idx + 1} has no valid conditions.")
                return None
            cands = []
            matched_any = False
            for c in conds:
                for r in self._rows_matching(c, rows, first):
                    matched_any = True
                    ts = self._row_ts(r)
                    if ts is not None:
                        cands.append((ts, c.feather_id, r))
            if not cands:
                # Surface WHY a step contributed nothing rather than failing silently.
                if matched_any:
                    logger.warning(
                        f"Sequence rule '{rule.rule_id}' step {idx + 1} matched records but none "
                        f"carried a recognizable timestamp — cannot order this sequence.")
                return None
            cands.sort(key=lambda x: x[0])
            step_candidates.append(cands)

        # Ordered-chain search (backtracking): pick one record per step so that
        # timestamps are non-decreasing, each consecutive gap <= max_gap, every
        # chosen record is distinct (one event can't satisfy two steps), and the
        # join key (if any) is identical across the whole chain.
        n = len(step_candidates)
        chosen: List[Optional[tuple]] = [None] * n  # (feather_id, row) per step
        used_ids = set()

        def search(step_idx: int, prev_time, binding) -> bool:
            if step_idx == n:
                return True
            for ts, fid, row in step_candidates[step_idx]:
                if prev_time is not None:
                    if ts < prev_time:
                        continue
                    if gap is not None and ts - prev_time > gap:
                        break  # sorted ascending: all later candidates exceed the gap too
                rid = id(row)
                if rid in used_ids:
                    continue
                new_binding = binding
                if join_fields:
                    key = self._seq_join_key(row, join_fields)
                    if key is None:
                        continue  # row lacks a join value → cannot bind into the chain
                    if binding is None:
                        new_binding = key
                    elif key != binding:
                        continue
                used_ids.add(rid)
                chosen[step_idx] = (fid, row)
                if search(step_idx + 1, ts, new_binding):
                    return True
                used_ids.discard(rid)
                chosen[step_idx] = None
            return False

        if not search(0, None, None):
            return None

        witness_feathers = [fid for (fid, _row) in chosen if fid]
        cond_strs = [f"step {i + 1}: {st}" for i, st in enumerate(steps)]
        if join_fields:
            cond_strs.append(f"joined on: {', '.join(join_fields)}")
        return self._make_advanced_result(rule, witness_feathers, cond_strs,
                                          witness_rows=[row for (_fid, row) in chosen if row is not None],
                                          witness_steps=[[row] for (_fid, row) in chosen
                                                         if row is not None])

    # ------------------------------------------------------------------
    # Step sets: ordered or unordered, within a total time span, with a
    # minimum count per step (the Behavioural engine's Behaviour Wings).
    #
    #   sequence: {
    #     "steps": [ {"conditions": [...], "logic_operator": "AND",
    #                 "min_count": 5, "count_field": "aggregate_count"}, ...],
    #     "ordered": true | false,        # default true
    #     "within_minutes": 60,           # the whole set must fit in this span
    #     "max_gap_minutes": 30,          # ordered only: between steps
    #     "count_field": "aggregate_count",  # optional default for every step
    #     "end_field": "ts_end",          # optional: when a record ends
    #     "join_fields": [...]            # as for ordinary sequences
    #   }
    #
    # A step with ``logic_operator: AND`` takes a record only when ALL its
    # conditions hold on that record (they must name one feather). Without it
    # a multi-condition step keeps its historical meaning: a record matching
    # ANY of the conditions. ``min_count`` N means distinct records whose
    # counts (``count_field`` of the record, else 1 each) add up to N - one
    # UBA burst event of 312 files counts 312. Every record is used by at most
    # one step.
    #
    # Ordered: each step's records all start at or after the previous step's
    # last record, the gap between the two within max_gap_minutes. Unordered:
    # one group of records per step, all inside one within_minutes span.
    #
    # ``end_field`` lets a record last (a UBA burst: 312 files over 4 minutes).
    # A record must END inside the span. One lasting longer than the span
    # cannot fit, and its files' own times are not in it, so it is counted at
    # its average rate - count x span / its duration - placed at its start;
    # the result says so.
    # ------------------------------------------------------------------

    _STEP_SET_SEARCH_LIMIT = 50000   # backtracking nodes per rule per identity

    @staticmethod
    def _sequence_uses_step_sets(spec: Dict[str, Any]) -> bool:
        """True when a sequence spec uses any step-set extension."""
        if not isinstance(spec, dict):
            return False
        if spec.get('ordered', True) is False:
            return True
        if any(isinstance(st, dict) and st.get('untimed') for st in spec.get('steps', []) or []):
            return True          # presence-only steps (round CE48-3)
        if (spec.get('within_minutes') is not None or spec.get('count_field')
                or spec.get('end_field')):
            return True
        for st in spec.get('steps', []) or []:
            if not isinstance(st, dict):
                continue
            try:
                if int(st.get('min_count', 1) or 1) > 1:
                    return True
            except (TypeError, ValueError):
                return True        # an invalid count is reported there, not ignored
            if st.get('logic_operator') or st.get('count_field'):
                return True
        return False

    @staticmethod
    def _row_weight(row: Dict[str, Any], count_field: Optional[str]) -> int:
        """How many occurrences one record stands for (1 unless ``count_field``
        holds a positive whole number)."""
        if not count_field:
            return 1
        value = row.get(count_field) if isinstance(row, dict) else None
        if value is None:
            value = SemanticCondition._smart_field_lookup(row, count_field) \
                if isinstance(row, dict) and row else None
        try:
            n = int(float(value))
        except (TypeError, ValueError):
            return 1
        return n if n > 0 else 1

    def _step_set_candidates(self, rule: SemanticRule, idx: int, st: Dict[str, Any],
                             rows: Dict[str, List[Dict[str, Any]]],
                             first: Dict[str, Dict[str, Any]],
                             default_count_field: Optional[str],
                             end_field: Optional[str] = None,
                             within: Optional[timedelta] = None,
                             prorated: Optional[Dict[int, tuple]] = None,
                             loose: Optional[List[tuple]] = None):
        """(candidates, need) for one step, or None when the step is invalid.

        candidates = [(start, feather_id, row, weight, end)] sorted by start;
        rows with no timestamp cannot be placed and are left out (logged),
        except on a step flagged ``"untimed": "present"``, whose untimed rows
        go to ``loose`` as (None, feather_id, row, weight, None). A record
        lasting longer than ``within`` gets its average-rate weight and ends
        at its start (recorded in ``prorated``).
        """
        try:
            conds = self._step_conditions(st)
        except ValueError as e:
            logger.warning(f"Sequence rule '{rule.rule_id}' step {idx + 1} is invalid: {e}")
            return None
        if not conds:
            logger.warning(f"Sequence rule '{rule.rule_id}' step {idx + 1} has no valid conditions.")
            return None
        try:
            need = int(st.get('min_count', 1) or 1)
        except (TypeError, ValueError):
            logger.warning(f"Sequence rule '{rule.rule_id}' step {idx + 1} has an invalid "
                           f"min_count {st.get('min_count')!r}.")
            return None
        need = max(1, need)
        count_field = st.get('count_field', default_count_field)
        and_mode = str(st.get('logic_operator', '') or '').upper() == 'AND'

        matched: List[tuple] = []
        if and_mode:
            feathers = {c.feather_id for c in conds}
            if len(feathers) != 1:
                logger.warning(f"Sequence rule '{rule.rule_id}' step {idx + 1}: an AND step "
                               f"must name one feather, not {sorted(feathers)}.")
                return None
            fid = conds[0].feather_id
            for r in rows.get(fid, []):
                if all(c.matches(r, first) for c in conds):
                    matched.append((fid, r))
        else:
            seen = set()
            for c in conds:
                for r in self._rows_matching(c, rows, first):
                    if id(r) not in seen:
                        seen.add(id(r))
                        matched.append((c.feather_id, r))
        cands = []
        untimed = 0
        # A step flagged "untimed": "present" (round CE48-3) keeps a record
        # with no time of its own (or one marked _untimed by its caller) in
        # ``loose``: it fills the step by presence, never by order
        keep_loose = loose is not None and st.get('untimed') == 'present'
        for fid, r in matched:
            ts = self._row_ts(r)
            if ts is None:
                untimed += 1
                if keep_loose:
                    loose.append((None, fid, r, self._row_weight(r, count_field), None))
                continue
            weight = self._row_weight(r, count_field)
            end = ts
            if end_field:
                raw_end = r.get(end_field) if end_field in r else \
                    SemanticCondition._smart_field_lookup(r, end_field)
                parsed = self._parse_ts(raw_end)
                if parsed is not None and parsed > ts:
                    end = parsed
            if within is not None and end - ts > within:
                full = weight
                weight = max(1, int(weight * (within.total_seconds() /
                                              (end - ts).total_seconds())))
                if prorated is not None:
                    prorated[id(r)] = (full, weight, ts, end)
                end = ts
            cands.append((ts, fid, r, weight, end))
        if untimed and not cands and not keep_loose:
            logger.warning(f"Sequence rule '{rule.rule_id}' step {idx + 1} matched records but "
                           f"none carried a recognizable timestamp - cannot place this step.")
        cands.sort(key=lambda x: x[0])
        return cands, need

    def _evaluate_step_set(self, identity_data: Dict[str, Any], rule: SemanticRule,
                           spec: Dict[str, Any]) -> Optional[SemanticMatchResult]:
        steps = [st for st in (spec.get('steps') or [])]
        if not steps:
            return None
        ordered = spec.get('ordered', True) is not False

        def _minutes(key):
            value = spec.get(key)
            if value is None:
                return None
            try:
                return timedelta(minutes=float(value))
            except (TypeError, ValueError):
                logger.warning(f"Sequence rule '{rule.rule_id}': {key} {value!r} is not a number.")
                raise
        try:
            within = _minutes('within_minutes')
            gap = _minutes('max_gap_minutes') if ordered else None
        except (TypeError, ValueError):
            return None
        join_fields = spec.get('join_fields') or []
        if isinstance(join_fields, str):
            join_fields = [join_fields]

        rows = self._build_rows_from_identity(identity_data)
        first = self._first_records(rows)
        step_info = []
        prorated: Dict[int, tuple] = {}
        loose_of: List[List[tuple]] = []     # per step: its untimed records (CE48-3)
        for idx, st in enumerate(steps):
            loose: List[tuple] = []
            got = self._step_set_candidates(rule, idx, st if isinstance(st, dict) else {},
                                            rows, first, spec.get('count_field'),
                                            end_field=spec.get('end_field'), within=within,
                                            prorated=prorated, loose=loose)
            if got is None:
                return None
            cands, need = got
            if sum(c[3] for c in cands) + sum(c[3] for c in loose) < need:
                return None          # this step cannot be met at all
            step_info.append((cands, need))
            loose_of.append(loose)

        n = len(step_info)
        chosen: List[Optional[List[tuple]]] = [None] * n
        used = set()
        # The search budget is per join key (round CE48-3, re-review): the
        # nodes a search spends under one key are charged to that key, so a
        # busy program cannot spend another program's. With no join_fields
        # there is one key, None, as before.
        limit = self._STEP_SET_SEARCH_LIMIT
        spent: Dict[Any, int] = defaultdict(int)
        cur = [None]                 # the key the next node is charged to
        key_of: Dict[int, Any] = {}  # id(record row) -> its join key

        def charge() -> bool:
            """One node charged to the current key: False once it is spent."""
            spent[cur[0]] += 1
            return spent[cur[0]] < limit

        def exhausted() -> bool:
            return spent.get(cur[0], 0) >= limit

        # a key spent earlier in the caller's occurrence loop stays spent
        if join_fields and self.spent_join_keys:
            for k in self.spent_join_keys:
                spent[k] = limit

        # Each step's records indexed once by join key (round CE48-3, review
        # H1): under a binding a step looks only at its own key's records, in
        # time order, so a busy case is not walked once per search node. The
        # same records in the same order as the full list, so the same match.
        keyed: List[Dict[Any, List[tuple]]] = []
        loose_keyed: List[Dict[Any, List[tuple]]] = []
        for k in range(n):
            for source, into in ((step_info[k][0], keyed), (loose_of[k], loose_keyed)):
                index: Dict[Any, List[tuple]] = defaultdict(list)
                if join_fields:
                    for c in source:
                        key = self._seq_join_key(c[2], join_fields)
                        key_of[id(c[2])] = key
                        if key is not None:
                            index[key].append(c)
                elif source:
                    index[None] = list(source)
                into.append(index)

        def step_cands(k, binding):
            """Step k's timed records a search under ``binding`` may take."""
            if join_fields and binding is not None:
                return keyed[k].get(binding, [])
            return step_info[k][0]

        def key_ok(row, binding):
            """(ok, binding') for a record under the join binding."""
            if not join_fields:
                return True, binding
            key = self._seq_join_key(row, join_fields)
            if key is None:
                return False, binding
            if binding is None:
                return True, key
            return key == binding, binding

        def build_group(cands, i, need, binding, lo=None, hi=None):
            """The shortest run of unused records from index i whose counts
            reach ``need``, within [lo, hi]: (group, binding') or None."""
            ts_i, _fid, row_i, _w, _end = cands[i]
            if id(row_i) in used:
                return None
            ok, b = key_ok(row_i, binding)
            if not ok:
                return None
            group, total = [], 0
            for j in range(i, len(cands)):
                ts, fid, row, w, end = cands[j]
                if hi is not None and ts > hi:
                    break
                if lo is not None and ts < lo:
                    continue
                if hi is not None and end > hi:
                    if j == i:
                        return None      # the first record itself overruns the span
                    continue
                if id(row) in used:
                    continue
                ok, b2 = key_ok(row, b)
                if not ok:
                    continue
                b = b2
                group.append(cands[j])
                total += w
                if total >= need:
                    return group, b
            return None

        def build_loose(k, binding):
            """The groups of unused untimed records of step k reaching its
            count: under a binding, the first such group of that key; with
            none, one group per key (any other group of a key is the same
            choice). Presence only: no time, so no span or gap applies. Each
            call is charged to the search budget (review H1): under a binding
            to that key's; with none, try_loose charges each group to its own."""
            if binding is not None or not join_fields:
                if not charge():
                    return []
            need = step_info[k][1]
            if join_fields and binding is not None:
                keys = [binding] if binding in loose_keyed[k] else []
            else:
                keys = list(loose_keyed[k])
            groups = []
            for key in keys:
                group, total = [], 0
                for item in loose_keyed[k][key]:
                    if id(item[2]) in used:
                        continue
                    group.append(item)
                    total += item[3]
                    if total >= need:
                        groups.append((group, key if join_fields else binding))
                        break
            return groups

        def take(group):
            for item in group:
                used.add(id(item[2]))

        def release(group):
            for item in group:
                used.discard(id(item[2]))

        def enter(binding) -> bool:
            """Set the key charged at this level: True at the top of a joined
            search (no binding yet), where each record is charged to its own
            key and a spent key's records are passed over."""
            if binding is not None:
                cur[0] = binding
            return bool(join_fields) and binding is None

        def charge_record(top, row) -> Optional[bool]:
            """Charge one node: True to go on, False to stop this level, None
            to pass over this record (its key's budget is spent)."""
            if top:
                cur[0] = key_of.get(id(row))
                if exhausted():
                    return None
            if charge():
                return True
            return None if top else False

        def search_ordered(k, prev_last, chain_first, binding) -> bool:
            if k == n:
                return True
            need = step_info[k][1]
            cands = step_cands(k, binding)
            top = enter(binding)
            for i in range(len(cands)):
                go = charge_record(top, cands[i][2])
                if go is None:
                    continue
                if not go:
                    return False
                ts_i = cands[i][0]
                if prev_last is not None:
                    if ts_i < prev_last:
                        continue
                    if gap is not None and ts_i - prev_last > gap:
                        break        # ascending: later records only widen the gap
                start = chain_first if chain_first is not None else ts_i
                if within is not None and ts_i - start > within:
                    break
                got = build_group(cands, i, need, binding, lo=prev_last,
                                  hi=(start + within) if within is not None else None)
                if got is None:
                    continue
                group, new_binding = got
                take(group)
                chosen[k] = group
                if search_ordered(k + 1, group[-1][0], start, new_binding):
                    return True
                release(group)
                chosen[k] = None
            if not top and exhausted():
                return False
            # A timed record in order is preferred; failing one, a flagged
            # step takes untimed records by presence: the chain's place in
            # time stays the timed step's before it (gap and span unchanged)
            return try_loose(k, binding, lambda b: search_ordered(k + 1, prev_last, chain_first, b))

        def try_loose(k, binding, rest) -> bool:
            top = enter(binding)
            for group, new_binding in build_loose(k, binding):
                go = charge_record(top, group[0][2])
                if go is None:
                    continue
                if not go:
                    return False
                take(group)
                chosen[k] = group
                if rest(new_binding):
                    return True
                release(group)
                chosen[k] = None
            return False

        def search_unordered(order, pos, lo, hi, binding) -> bool:
            if pos == len(order):
                return True
            k = order[pos]
            need = step_info[k][1]
            cands = step_cands(k, binding)
            top = enter(binding)
            for i in range(len(cands)):
                go = charge_record(top, cands[i][2])
                if go is None:
                    continue
                if not go:
                    return False
                ts_i = cands[i][0]
                if ts_i < lo:
                    continue
                if hi is not None and ts_i > hi:
                    break
                got = build_group(cands, i, need, binding, lo=lo, hi=hi)
                if got is None:
                    continue
                group, new_binding = got
                take(group)
                chosen[k] = group
                if search_unordered(order, pos + 1, lo, hi, new_binding):
                    return True
                release(group)
                chosen[k] = None
            if not top and exhausted():
                return False
            return try_loose(k, binding, lambda b: search_unordered(order, pos + 1, lo, hi, b))

        found = False
        if ordered:
            found = search_ordered(0, None, None, None)
        else:
            starts = sorted({c[0] for cands, _need in step_info for c in cands})
            for t0 in starts:
                hi = (t0 + within) if within is not None else None
                # Every step must be able to reach its count inside the span.
                in_span = []
                feasible = True
                for k, (cands, need) in enumerate(step_info):
                    total = sum(c[3] for c in cands
                                if c[0] >= t0 and (hi is None or c[4] <= hi))
                    total += sum(c[3] for c in loose_of[k])     # presence only
                    if total < need:
                        feasible = False
                        break
                    in_span.append(total)
                if not feasible:
                    continue
                # Scarce steps first: fewer choices, earlier failure.
                order = sorted(range(n), key=lambda k: in_span[k])
                if search_unordered(order, 0, t0, hi, None):
                    found = True
                    break
                if not join_fields and spent.get(None, 0) >= limit:
                    break
                if within is None:
                    break            # one span covers everything
        spent_keys = [k for k, used_n in spent.items() if used_n >= limit]
        # A joined search says a spent key even when another key matched:
        # that key's chain was not looked at to the end (final check M-a)
        if spent_keys and (join_fields or not found):
            # warned once per key and occurrence loop (last check L-1): a key
            # seeded as spent by an earlier search of the loop is not again
            fresh = [k for k in spent_keys if k not in (self.spent_join_keys or ())]
            if fresh:
                logger.warning(f"Sequence rule '{rule.rule_id}': search stopped after "
                               f"{limit:,} steps without a result (for {len(fresh)} join "
                               f"key(s)); treated as not matched.")
            # said to the caller, never a silent no-match (review H1)
            self.search_limit_rules.add(rule.rule_id)
            if join_fields and self.spent_join_keys is not None:
                # the caller's occurrence loop leaves them out from now on
                self.spent_join_keys.update(k for k in spent_keys if k is not None)
        if not found:
            return None

        witness_steps = [[c[2] for c in grp] for grp in chosen]
        witness_rows = [row for grp in witness_steps for row in grp]
        witness_feathers = [c[1] for grp in chosen for c in grp]
        cond_strs = []
        for i, st in enumerate(steps):
            need = step_info[i][1]
            try:
                joiner = (" AND " if str(st.get('logic_operator', '') or '').upper() == 'AND'
                          else " OR ")
                described = joiner.join(str(c) for c in self._step_conditions(st))
            except (ValueError, AttributeError):
                described = str(st)
            text = f"step {i + 1}: {described}"
            if need > 1:
                text += f" (at least {need})"
            if chosen[i] and all(c[0] is None for c in chosen[i]):
                text += " (present, time not recorded)"
            cond_strs.append(text)
        if len(steps) > 1:
            cond_strs.append("in this order" if ordered else "in any order")
        if within is not None:
            cond_strs.append(f"within {spec.get('within_minutes')} minutes")
        if gap is not None:
            cond_strs.append(f"at most {spec.get('max_gap_minutes')} minutes between steps")
        if join_fields:
            cond_strs.append(f"joined on: {', '.join(join_fields)}")
        for row in witness_rows:
            if id(row) in prorated:
                full, counted, start, end = prorated[id(row)]
                minutes = (end - start).total_seconds() / 60.0
                cond_strs.append(
                    f"a record lasting {minutes:.0f} minutes (longer than the time range) "
                    f"was counted at its average rate: {counted} of {full}")
        return self._make_advanced_result(rule, witness_feathers, cond_strs,
                                          witness_rows=witness_rows,
                                          witness_steps=witness_steps)

    def _evaluate_advanced_rule(self, identity_data: Dict[str, Any],
                                rule: SemanticRule) -> Optional[SemanticMatchResult]:
        """Dispatch an advanced (non-match) rule to its evaluator."""
        try:
            if rule.rule_type == 'absence':
                return self._evaluate_absence_rule(identity_data, rule)
            if rule.rule_type == 'threshold':
                return self._evaluate_threshold_rule(identity_data, rule)
            if rule.rule_type == 'sequence':
                return self._evaluate_sequence_rule(identity_data, rule)
        except Exception as e:
            if getattr(self, 'raise_rule_errors', False):
                raise
            logger.error(
                f"Error evaluating advanced rule '{rule.rule_id}' "
                f"(type={rule.rule_type}): {e}", exc_info=True)
        return None

    def _evaluate_identity_level_rules(self, identity_data: Dict[str, Any],
                                       rules: List[SemanticRule]) -> List[SemanticMatchResult]:
        """
        Evaluate rules that check identity-level fields (_identity feather_id).
        
        Identity-level rules are semantic rules that use "_identity" as the feather_id
        in their conditions, indicating they should evaluate against identity-level fields
        (identity_type, identity_value) rather than querying specific feather databases.
        These rules are fast because they only check fields already in memory - no database
        queries are needed.
        
        This supports default semantic rules with scope="global" that apply across all
        identities regardless of feather type, as specified in Requirement 7 (Default
        Semantic Rules Support).
        
        Args:
            identity_data: Identity data with identity_type, identity_value fields
            rules: List of semantic rules to evaluate
            
        Returns:
            List of matched semantic results
            
        Design Note:
            Identity-level rules are evaluated using the existing in-memory evaluation
            logic. The key difference is that we construct a special records dictionary
            with "_identity" as the key, containing the identity_type and identity_value
            fields from the identity data.
            
            A rule is considered identity-level if ALL of its conditions have
            feather_id == "_identity". This ensures that the rule only checks
            identity-level fields and doesn't require querying feather databases.
            
            This is a fast path because:
            1. No database connections needed
            2. No SQL query construction or execution
            3. Data is already in memory
            4. Simple field comparisons
            
            Example identity-level rule:
                {
                    "rule_id": "identity-web-browser",
                    "conditions": [
                        {
                            "feather_id": "_identity",
                            "field_name": "identity_type",
                            "operator": "equals",
                            "value": "application"
                        },
                        {
                            "feather_id": "_identity",
                            "field_name": "identity_value",
                            "operator": "regex",
                            "value": "(CHROME|FIREFOX|EDGE)"
                        }
                    ],
                    "logic_operator": "AND",
                    "semantic_value": "Web Browser Activity"
                }
        """
        # Filter rules where ALL conditions have feather_id == "_identity"
        identity_rules = []
        for rule in rules:
            if rule.conditions:
                # Check if all conditions are identity-level
                all_identity = all(
                    condition.feather_id == "_identity" 
                    for condition in rule.conditions
                )
                if all_identity:
                    identity_rules.append(rule)
        
        if not identity_rules:
            logger.debug("No identity-level rules to evaluate")
            return []
        
        logger.debug(f"Evaluating {len(identity_rules)} identity-level rules")
        
        # Build records dict with identity-level fields
        # The "_identity" key contains identity_type and identity_value
        records = {
            "_identity": {
                "identity_type": identity_data.get("identity_type", ""),
                "identity_value": identity_data.get("identity_value", ""),
                "identity_name": identity_data.get("identity_name", ""),
                # Include any other identity-level fields that might be useful
                "feather_id": "_identity"
            }
        }
        
        # Evaluate each identity-level rule using existing in-memory logic
        matched_results = []
        
        for rule in identity_rules:
            try:
                # Use the rule's evaluate method (existing in-memory logic)
                matches, matched_conditions = rule.evaluate(records)
                
                if matches:
                    # Create semantic match result
                    result = SemanticMatchResult(
                        rule_id=rule.rule_id,
                        rule_name=rule.name,
                        semantic_value=rule.semantic_value,
                        logic_operator=rule.logic_operator,
                        matched_feathers=["_identity"], # Identity-level rules match against _identity
                        conditions=[
                            f"{c.feather_id}.{c.field_name} {c.operator} '{c.value}'"
                            for c in ([c for c in rule.conditions
                                       if f"{c.feather_id}.{c.field_name}" in matched_conditions]
                                      or rule.conditions)  # the conditions that held
                        ],
                        confidence=rule.confidence,
                        category=rule.category,
                        severity=rule.severity,
                        scope=rule.scope,
                        rule_type=getattr(rule, 'rule_type', 'match'),
                        technique_id=list(getattr(rule, 'technique_id', []) or []),
                        tactic=list(getattr(rule, 'tactic', []) or []),
                    )
                    matched_results.append(result)
                    
                    if self.debug_mode:
                        logger.debug(
                            f"Identity-level rule '{rule.name}' matched: {rule.semantic_value} "
                            f"(identity_type={records['_identity']['identity_type']}, "
                            f"identity_value={records['_identity']['identity_value']})"
                        )
                        
            except Exception as e:
                # Log error but continue with other rules
                logger.error(
                    f"Error evaluating identity-level rule '{rule.rule_id}': {e}",
                    exc_info=True
                )
                continue
        
        logger.debug(
            f"Identity-level evaluation completed: {len(matched_results)} rules matched "
            f"out of {len(identity_rules)} evaluated"
        )
        
        return matched_results
    
    def _evaluate_feather_level_rules(self, identity_data: Dict[str, Any],
                                      rules: List[SemanticRule],
                                      feather_paths: Dict[str, str],
                                      enable_parallel: bool = True,
                                      parallel_threshold: int = 3) -> List[SemanticMatchResult]:
        """
        Evaluate rules that query specific feather databases.
        
        This method implements query-based semantic evaluation for performance optimization.
        Instead of loading all records into memory, it queries feather databases directly
        using SQL, only loading matching records. This dramatically reduces memory usage
        and improves performance for large datasets.
        
        Args:
            identity_data: Identity data structure
            rules: List of feather-specific semantic rules
            feather_paths: Mapping of feather_id to database path
            enable_parallel: Enable parallel processing (default: True)
            parallel_threshold: Minimum number of feathers to trigger parallel processing (default: 3)
            
        Returns:
            List of matched semantic results with evidence
            
        Design Note:
            This is where the performance optimization happens. For each rule:
            1. Check feather metadata (pre-filtering) - skip irrelevant feathers
            2. Build SQL query from rule conditions
            3. Execute query against feather database
            4. Process only matching records
            5. Track evidence (matched_feathers)
            
            Fallback: If query-based evaluation fails for any reason, falls back
            to in-memory evaluation to ensure reliability.
            
            The method processes rules grouped by feather_id to minimize database
            connections. For each feather, all applicable rules are evaluated in
            a single pass.
            
            Evidence tracking is critical for forensic analysis - the matched_feathers
            array records which feathers contributed to each semantic match, providing
            traceability back to the source data.
            
            Parallel Processing:
            When enable_parallel=True and the number of feathers >= parallel_threshold,
            the method uses ParallelFeatherProcessor to process feathers concurrently.
            This can achieve 2-4x speedup on multi-core systems. For fewer feathers,
            sequential processing is used to avoid thread overhead.
        """
        # Filter rules where NOT all conditions have feather_id == "_identity"
        feather_rules = []
        for rule in rules:
            if rule.conditions:
                # Check if any condition is NOT identity-level
                has_feather_condition = any(
                    condition.feather_id != "_identity" 
                    for condition in rule.conditions
                )
                if has_feather_condition:
                    feather_rules.append(rule)
        
        if not feather_rules:
            logger.debug("No feather-level rules to evaluate")
            return []
        
        logger.debug(f"Evaluating {len(feather_rules)} feather-level rules")
        
        # If no feather paths available, fallback to in-memory
        if not feather_paths:
            logger.info(
                "No feather paths available for query-based evaluation. "
                "Falling back to in-memory evaluation."
            )
            return self._fallback_to_inmemory(
                identity_data, 
                feather_rules, 
                "No feather paths available"
            )
        
        # Group rules by feather_id to minimize database connections
        rules_by_feather = {}
        for rule in feather_rules:
            # Get unique feather_ids from rule conditions
            feather_ids = set()
            for condition in rule.conditions:
                if condition.feather_id != "_identity":
                    feather_ids.add(condition.feather_id)
            
            # Add rule to each feather's rule list
            for feather_id in feather_ids:
                if feather_id not in rules_by_feather:
                    rules_by_feather[feather_id] = []
                rules_by_feather[feather_id].append(rule)
        
        logger.debug(
            f"Grouped rules by feather: {len(rules_by_feather)} feathers to query"
        )
        
        # Determine whether to use parallel or sequential processing
        use_parallel = enable_parallel and len(rules_by_feather) >= parallel_threshold
        
        if use_parallel:
            logger.info(
                f"Using parallel processing for {len(rules_by_feather)} feathers "
                f"(threshold: {parallel_threshold})"
            )
            
            # Use ParallelFeatherProcessor for concurrent processing
            processor = ParallelFeatherProcessor(max_workers=self.max_workers)
            
            # Initialize QueryBuilder for SQL query construction
            query_builder = QueryBuilder()
            
            # Process feathers in parallel
            matched_results = processor.process_feathers_parallel(
                feather_paths=feather_paths,
                rules=feather_rules,
                query_builder=query_builder,
                identity_data=identity_data,
                check_metadata_func=self._check_feather_metadata,
                execute_query_func=self._execute_query_with_fallback,
                fallback_func=self._fallback_to_inmemory
            )
            
            logger.info(
                f"Parallel processing completed: {len(matched_results)} rules matched"
            )
            
            return matched_results
        else:
            logger.info(
                f"Using sequential processing for {len(rules_by_feather)} feathers "
                f"(below threshold: {parallel_threshold})"
            )
            
            # Initialize QueryBuilder for SQL query construction
            query_builder = QueryBuilder()
            
            # Track matched results across all feathers
            matched_results = []
            
            # Track which rules have been matched (to avoid duplicates)
            matched_rule_ids = set()
        
        # Sequential processing (original logic)
        for feather_id, feather_rules_for_id in rules_by_feather.items():
            # Check if we have a path for this feather
            if feather_id not in feather_paths:
                logger.debug(
                    f"No database path for feather '{feather_id}'. "
                    f"Skipping {len(feather_rules_for_id)} rules for this feather."
                )
                continue
            
            feather_path = feather_paths[feather_id]
            
            logger.debug(
                f"Processing feather '{feather_id}' with {len(feather_rules_for_id)} rules"
            )
            
            # Process each rule for this feather
            for rule in feather_rules_for_id:
                # Skip if rule already matched (avoid duplicates)
                if rule.rule_id in matched_rule_ids:
                    continue
                
                try:
                    # Step 1: Extract required columns from rule conditions
                    required_columns = []
                    for condition in rule.conditions:
                        if condition.feather_id == feather_id:
                            required_columns.append(condition.field_name)
                    
                    if not required_columns:
                        logger.debug(
                            f"Rule '{rule.rule_id}' has no conditions for feather '{feather_id}'"
                        )
                        continue
                    
                    # Step 2: Check feather metadata (pre-filtering)
                    # This can eliminate 50-90% of feathers before any record processing
                    metadata_check_passed = self._check_feather_metadata(
                        feather_path,
                        required_columns,
                        required_artifact_type=None # Could be extracted from rule if available
                    )
                    
                    if not metadata_check_passed:
                        logger.debug(
                            f"Feather '{feather_id}' failed metadata check for rule '{rule.rule_id}'. "
                            f"Skipping this feather."
                        )
                        continue
                    
                    # Step 3: Check if rule can be translated to SQL
                    if not query_builder.can_translate_rule(rule):
                        logger.debug(
                            f"Rule '{rule.rule_id}' cannot be translated to SQL. "
                            f"Falling back to in-memory for this rule."
                        )
                        # Fallback for this specific rule
                        fallback_results = self._fallback_to_inmemory(
                            identity_data,
                            [rule],
                            f"Rule '{rule.rule_id}' cannot be translated to SQL"
                        )
                        matched_results.extend(fallback_results)
                        if fallback_results:
                            matched_rule_ids.add(rule.rule_id)
                        continue
                    
                    # Step 4: Build SQL query from rule
                    query_result = query_builder.build_query_from_rule(rule)
                    
                    if query_result is None:
                        logger.warning(
                            f"Failed to build SQL query for rule '{rule.rule_id}'. "
                            f"Falling back to in-memory for this rule."
                        )
                        # Fallback for this specific rule
                        fallback_results = self._fallback_to_inmemory(
                            identity_data,
                            [rule],
                            f"Failed to build SQL query for rule '{rule.rule_id}'"
                        )
                        matched_results.extend(fallback_results)
                        if fallback_results:
                            matched_rule_ids.add(rule.rule_id)
                        continue
                    
                    query, params = query_result
                    
                    # Step 5: Execute query against feather database
                    matching_records = self._execute_query_with_fallback(
                        feather_path,
                        query,
                        params,
                        rule
                    )
                    
                    # Step 6: Process matching records
                    if matching_records is None:
                        # Query execution failed - fallback for this rule
                        logger.debug(
                            f"Query execution failed for rule '{rule.rule_id}' on feather '{feather_id}'. "
                            f"Falling back to in-memory for this rule."
                        )
                        fallback_results = self._fallback_to_inmemory(
                            identity_data,
                            [rule],
                            f"Query execution failed for rule '{rule.rule_id}' on feather '{feather_id}'"
                        )
                        matched_results.extend(fallback_results)
                        if fallback_results:
                            matched_rule_ids.add(rule.rule_id)
                        continue
                    
                    # Step 7: Track evidence if matches found
                    if matching_records:
                        logger.debug(
                            f"Rule '{rule.rule_id}' matched {len(matching_records)} records "
                            f"in feather '{feather_id}'"
                        )
                        
                        # Create semantic match result with evidence
                        result = SemanticMatchResult(
                            rule_id=rule.rule_id,
                            rule_name=rule.name,
                            semantic_value=rule.semantic_value,
                            logic_operator=rule.logic_operator,
                            matched_feathers=[feather_id], # Track which feather matched
                            conditions=[
                                f"{c.feather_id}.{c.field_name} {c.operator} '{c.value}'"
                                for c in rule.conditions
                            ],
                            confidence=rule.confidence,
                            category=rule.category,
                            severity=rule.severity,
                            scope=rule.scope,
                            rule_type=getattr(rule, 'rule_type', 'match'),
                            technique_id=list(getattr(rule, 'technique_id', []) or []),
                            tactic=list(getattr(rule, 'tactic', []) or []),
                        )
                        
                        matched_results.append(result)
                        matched_rule_ids.add(rule.rule_id)
                        
                        if self.debug_mode:
                            logger.debug(
                                f"Query-based evaluation: Rule '{rule.name}' matched with "
                                f"feather: {feather_id}, records: {len(matching_records)}"
                            )
                    else:
                        logger.debug(
                            f"Rule '{rule.rule_id}' had no matches in feather '{feather_id}'"
                        )
                
                except Exception as e:
                    # Log error but continue with other rules
                    logger.error(
                        f"Error evaluating feather-level rule '{rule.rule_id}' on feather '{feather_id}': {e}",
                        exc_info=True
                    )
                    # Try fallback for this rule
                    try:
                        fallback_results = self._fallback_to_inmemory(
                            identity_data,
                            [rule],
                            f"Exception during evaluation: {str(e)}"
                        )
                        matched_results.extend(fallback_results)
                        if fallback_results:
                            matched_rule_ids.add(rule.rule_id)
                    except Exception as fallback_error:
                        logger.error(
                            f"Fallback also failed for rule '{rule.rule_id}': {fallback_error}",
                            exc_info=True
                        )
                    continue
        
        # Step 8: Aggregate results across all feathers
        # Deduplicate matched_feathers for rules that matched multiple feathers
        aggregated_results = {}
        for result in matched_results:
            if result.rule_id in aggregated_results:
                # Merge matched_feathers (deduplicate)
                existing = aggregated_results[result.rule_id]
                # First-seen order, not a set's: a set of strings comes out in
                # a different order in each process, and the list is stored.
                existing.matched_feathers = list(dict.fromkeys(
                    existing.matched_feathers + result.matched_feathers
                ))
            else:
                aggregated_results[result.rule_id] = result
        
        final_results = list(aggregated_results.values())
        
        logger.info(
            f"Feather-level evaluation completed: {len(final_results)} rules matched "
            f"out of {len(feather_rules)} evaluated across {len(feather_paths)} feathers"
        )
        
        return final_results
    
    def evaluate_match(self, match: Any,
                      wing_id: Optional[str] = None,
                      pipeline_id: Optional[str] = None,
                      wing_rules: Optional[List[Dict]] = None) -> List[SemanticMatchResult]:
        """
        Evaluate semantic rules against a CorrelationMatch.
        
        Args:
            match: CorrelationMatch object
            wing_id: Wing ID for wing-specific rules
            pipeline_id: Pipeline ID for pipeline-specific rules
            wing_rules: Wing-specific rules from WingConfig
            
        Returns:
            List of SemanticMatchResult for matched rules
        """
        # Convert match to identity-like format
        identity_data = {
            'feather_records': getattr(match, 'feather_records', {}),
            'anchors': [],
            'evidence': []
        }

        # Match-based evaluation (Time-Window engine): one representative row per
        # feather, so advanced (absence/sequence/threshold/nested/negate/
        # cross-feather) rules cannot be evaluated correctly and are skipped.
        return self.evaluate_identity(identity_data, wing_id, pipeline_id, wing_rules,
                                      allow_advanced=False)
    
    def evaluate_window(self, window_data: Dict[str, Any],
                       wing_id: Optional[str] = None,
                       pipeline_id: Optional[str] = None,
                       wing_rules: Optional[List[Dict]] = None) -> Dict[str, List[SemanticMatchResult]]:
        """
        Evaluate semantic rules for all identities in a time window.
        
        Args:
            window_data: Time window data with identities
            wing_id: Wing ID for wing-specific rules
            pipeline_id: Pipeline ID for pipeline-specific rules
            wing_rules: Wing-specific rules from WingConfig
            
        Returns:
            Dict mapping identity_name to list of SemanticMatchResult
        """
        results = {}
        
        identities = window_data.get('identities', [])
        for identity in identities:
            identity_name = identity.get('identity_name', 'Unknown')
            # Window-scoped (Time-Window engine) evaluation: advanced rules are
            # Identity-engine-only, so skip them here for the same reason as
            # evaluate_match (avoid spurious absence/sequence/threshold findings).
            matched = self.evaluate_identity(identity, wing_id, pipeline_id, wing_rules,
                                             allow_advanced=False)
            if matched:
                results[identity_name] = matched
        
        return results
    
    def clear_cache(self):
        """Clear the rule cache."""
        self._rule_cache.clear()
    
    def reset_statistics(self):
        """Reset evaluation statistics."""
        self.statistics = EvaluationStatistics()
    
    def get_statistics(self) -> EvaluationStatistics:
        """Get current evaluation statistics."""
        return self.statistics
