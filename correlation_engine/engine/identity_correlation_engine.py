"""
Identity Correlation Engine
Implements identity-based correlation with temporal anchor clustering.

This module provides the core identity correlation functionality:
- Identity extraction from forensic records
- Identity key normalization
- Identity matching strategies
- Temporal anchor clustering
- Primary/secondary/supporting evidence classification
- Semantic rule evaluation for identity-level semantic results
"""

import logging
from correlation_engine.engine.gui_pump import pump_gui
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any, Tuple
from pathlib import Path
from dataclasses import dataclass

from .data_structures import Identity, Anchor, EvidenceRow, CorrelationResults, CorrelationStatistics
from .cancellation_support import EnhancedCancellationManager
from .semantic_rule_evaluator import SemanticRuleEvaluator


# normalize_identity_name's suffixes, in the order it tries them, compiled
# once: re.search() with a pattern string looked each one up in re's cache
# for every row - a tenth of a 5.6M-row feather's read (D152-CEBAR4)
_NAME_SUFFIX_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    # Pattern 1: Date suffix (DD.MM.YYYY, YYYY-MM-DD, DD-MM-YYYY, YYYYMMDD)
    r'[-_]?\d{2}\.\d{2}\.\d{4}$',
    r'[-_]?\d{4}-\d{2}-\d{2}$',
    r'[-_]?\d{2}-\d{2}-\d{4}$',
    r'[-_]?\d{8}$',
    # Pattern 2: Version suffix (v1.0, v2.3.1, _v1, Build 20240613)
    r'[-_]?v?\d+\.\d+(\.\d+)?$',
    r'[-_]v\d+$',
    r'\s+Build\s+\d+$',
    # Pattern 3: Number suffix (_1, _2, (1), (2), - Copy, - Copy (2))
    r'[-_]\d+$',
    r'\s*\(\d+\)$',
    r'\s*-\s*Copy(\s*\(\d+\))?$',
    # Pattern 4: x64, x86 suffixes
    r'\s+x64$',
    r'\s+x86$',
))
_RE_SPACES = re.compile(r'\s+')

# Used 142 times in this module and never defined: every debug_mode path and
# the legacy methods raised NameError.
logger = logging.getLogger(__name__)


class IdentityCorrelationEngine:
    """
    Core engine for identity-based correlation.
    
    Implements identity-first clustering followed by temporal anchor creation.
    """
    
    def __init__(self, debug_mode: bool = False):
        """
        Initialize identity correlation engine.
        
        Args:
            debug_mode: Enable debug logging
        """
        self.debug_mode = debug_mode
        self.identity_index: Dict[str, Identity] = {} # Hash index for O(1) lookup
        
        # Initialize identity validator for filtering invalid values
        # Requirements: 1.1, 1.2, 1.5, 1.6
        from .identity_validator import IdentityValidator
        self.identity_validator = IdentityValidator()
        
        # ENHANCEMENT: Cache for feather metadata (smart identity extraction)
        # Maps feather_id -> {application_column, path_column, artifact_type}
        self.feather_metadata_cache: Dict[str, Dict[str, str]] = {}
        
        # Common field name variations for identity extraction
        # ENHANCED: More comprehensive field patterns for better identity extraction
        self.name_field_patterns = [
            # Primary application/executable names
            'executable_name', # Prefetch: AESM_SERVICE.EXE
            'app_name', # SRUM: System, chrome.exe
            'application', # LastSaveMRU: Sourcetrail.exe
            'name', # InventoryApplication: Microsoft.Windows.PrintQueueActionCenter
            'file_name', # ShellBags, MFT: fn_filename
            'fn_filename', # MFT: $MFT, file.exe
            'filename', # Prefetch, ShimCache
            'Source_Name', # LNK/Jumplist: WinRAR.lnk
            'original_filename', # RecycleBin: MFT_Claw.py
            'program_name', # AutoStartPrograms: SecurityHealth
            'display_name', # InstalledSoftware: 7-Zip 23.01 (x64)
            'product_name', # InventoryApplicationFile: microsoft® windows® operating system
            'Source', # Event Logs: Microsoft-Windows-Security-Auditing
            # AmCache specific
            'FileName', 'Name', 'ProductName', 'FileDescription',
            'OriginalFileName', 'InternalName', 'CompanyName',
            # UserAssist specific
            'value', 'Value', 'entry_name', 'program',
            # BAM/DAM specific
            'executable', 'Executable', 'app', 'App',
            # Services specific
            'service_name', 'ServiceName', 'ImagePath',
            # Tasks specific
            'task_name', 'TaskName', 'action_path',
            # Network specific
            'process', 'Process', 'application_name',
            # Generic fallbacks
            'process_name', 'program', 'binary', 'command', 'target_name',
            'exe', 'Exe', 'module', 'Module', 'image', 'Image'
        ]
        
        self.path_field_patterns = [
            # Primary path fields
            'app_path', # SRUM: System, C:\Program Files\...
            'Local_Path', # LNK/Jumplist: C:\Program Files (x86)\WinRAR\WinRAR.exe
            'path', # ShimCache, generic
            'file_path', # OpenSaveMRU: Cases\20 Dec\Correlation\wings\test 2 Dec 20.json
            'original_path', # RecycleBin: C:\Crow-Eye-Crow-Eye\...
            'reconstructed_path', # MFT: [Unknown], C:\Windows\...
            'lower_case_long_path', # InventoryApplicationFile: c:\program files (x86)\...
            'install_location', # InstalledSoftware: C:\Program Files\7-Zip\
            'root_dir_path', # InventoryApplication: C:\Windows\SystemApps\...
            'ShortcutTargetPath', # InventoryApplicationShortcut: C:\Program Files (x86)\7-Zip\7zFM.exe
            'Source_Path', # LNK/Jumplist: C:\Users\...\AppData\Roaming\...
            'folder_path', # LastSaveMRU: Crow-Eye-master2\Crow-Eye-master
            'registry_path', # ShellBags: Software\Classes\Local Settings\...
            # AmCache specific
            'FullPath', 'Path', 'FilePath', 'LowerCaseLongPath',
            'LinkDate', 'BinaryType',
            # UserAssist specific
            'focus_path', 'run_path',
            # BAM/DAM specific
            'ExecutablePath', 'executable_path',
            # Services specific
            'image_path', 'ImagePath', 'binary_path', 'BinaryPath',
            # Tasks specific
            'action_arguments', 'working_directory',
            # Network specific
            'remote_address', 'local_address',
            # Generic fallbacks
            'full_path', 'executable_path', 'application_path', 'binary_path',
            'program_path', 'command_line', 'image_path', 'exe_path', 'exepath',
            'target_path', 'TargetPath', 'destination', 'Destination',
            'location', 'Location', 'directory', 'Directory'
        ]
        
        self.hash_field_patterns = [
            'hash', # Prefetch: D648B59E
            'entry_hash', # ShimCache: b376b1d9843f2a458ceb5fdbde1360e6
            'md5', 'sha1', 'sha256', 'file_hash', 'executable_hash',
            'sha256_hash', 'md5_hash', 'sha1_hash',
            # AmCache specific
            'SHA1', 'SHA256', 'MD5', 'FileId', 'ProgramId',
            'Hash', 'Sha1', 'Sha256', 'Md5',
            # PE specific
            'pe_hash', 'imphash', 'ImpHash', 'authenticode_hash'
        ]
        
        # Timestamp field patterns — sourced from the canonical
        # timestamps.json registry. `priority='real_first'` puts real
        # observation timestamps (event_time, last_executed, creation
        # times) ahead of parser bookkeeping. We then filter
        # bookkeeping fields out entirely: parsed_at / parsed_timestamp
        # / inserted_at / created_at record WHEN THE FEATHER WAS
        # GENERATED rather than when the artifact was observed.
        # Including them as a fallback would assign a misleading
        # observation moment to timeless-feather records (every row
        # would land in the window containing the feather-gen date).
        # Exact-match against the bookkeeping list — not a suffix
        # match — so unrelated columns happening to end in "_at" stay.
        _BOOKKEEPING_FIELDS = {
            'parsed_at', 'parsed_timestamp',
            'parse_timestamp', 'inserted_at', 'created_at',
        }
        try:
            from utils.standard_fields import StandardFields as _SF
            _all = list(_SF.all_timestamp_fields(priority='real_first'))
            self.timestamp_field_patterns = [
                f for f in _all if f.lower() not in _BOOKKEEPING_FIELDS
            ]
        except Exception:
            # Defensive fallback for environments where the registry
            # isn't importable (test harnesses, packaged tools without
            # the config dir). Real per-row event-time fields only,
            # no bookkeeping suffixes.
            self.timestamp_field_patterns = [
                'timestamp', 'event_time', 'last_executed', 'last_execution',
                'EventTimestampUTC', 'usn_timestamp', 'deletion_time',
                'install_date', 'link_date', 'last_modified',
                'si_creation_time', 'si_modification_time',
                'created_time', 'modified_time', 'accessed_time',
                'created_on', 'modified_on', 'accessed_on',
            ]
        
        # Artifact-specific field mappings (checked FIRST before generic patterns)
        # ENHANCED: More comprehensive mappings for each artifact type
        self.artifact_field_mappings = {
            'Prefetch': {
                'name': ['executable_name', 'filename', 'name', 'FileName'],
                'path': ['path', 'file_path', 'Path', 'FilePath'],
                'hash': ['hash', 'prefetch_hash', 'Hash']
            },
            'SRUM': {
                'name': ['app_name', 'application', 'ExeInfo', 'AppId', 'ApplicationName'],
                'path': ['app_path', 'ExePath', 'AppPath', 'ApplicationPath'],
                'hash': []
            },
            # EventLogs identity priority: prefer the actual entity
            # being audited (user, process) over the event-channel
            # metadata. With the previous order (Source / Provider /
            # Channel first) every Security log record collapsed to
            # "Microsoft-Windows-Security-Auditing" — useless for
            # cross-feather correlation. Now the engine extracts:
            # 1. NewProcessName / TargetFilename / Image — the process
            # executed (4688) or file accessed (4663)
            # 2. TargetUserName / SubjectUserName — the user
            # authenticated or acted-upon (4624 / 4625 / 4672)
            # 3. ProcessName — generic
            # 4. Provider / Source / Channel — last-resort metadata
            # The path list keeps process/file paths for impersonation
            # detection downstream.
            'EventLogs': {
                'name': [
                    # Real entity being audited (process for 4688/4663,
                    # user for 4624/4625/4672, etc.)
                    'NewProcessName', 'new_process_name',
                    'TargetFilename', 'target_filename',
                    'Image', 'image',
                    'ProcessName', 'process_name',
                    'TargetUserName', 'target_user_name',
                    'SubjectUserName', 'subject_user_name',
                    # Generic name fallbacks
                    'executable_name', 'filename', 'file_name', 'name', 'Name',
                    # Last-resort: channel / provider metadata
                    'Source', 'Provider', 'ProviderName',
                    'source_name', 'Channel', 'EventSource',
                ],
                'path': ['ProcessName', 'Image', 'CommandLine', 'TargetFilename', 'NewProcessName', 'ParentProcessName'],
                'hash': ['Hashes', 'FileHash']
            },
            'Event Logs': {
                'name': [
                    'NewProcessName', 'new_process_name',
                    'TargetFilename', 'target_filename',
                    'Image', 'image',
                    'ProcessName', 'process_name',
                    'TargetUserName', 'target_user_name',
                    'SubjectUserName', 'subject_user_name',
                    'executable_name', 'filename', 'file_name', 'name', 'Name',
                    'Source', 'Provider', 'ProviderName',
                    'source_name', 'Channel', 'EventSource',
                ],
                'path': ['ProcessName', 'Image', 'CommandLine', 'TargetFilename', 'NewProcessName', 'ParentProcessName'],
                'hash': ['Hashes', 'FileHash']
            },
            # Three concrete log feathers — same priority as EventLogs.
            # Without explicit entries the engine would fall through to
            # the generic patterns and pick whatever field happened to
            # come first; explicit mappings make the choice deterministic.
            # Real per-row columns in the user's case feathers (verified
            # via SELECT * FROM SecurityLogs LIMIT 1):
            # EventID / Source / EventType / Category /
            # EventTimestampUTC / ComputerName / User / Keywords /
            # TaskCategory / EventDescription
            # — note the flattened columns are 'User' and 'ComputerName',
            # not the raw 'TargetUserName' / 'SubjectUserName' you'd see
            # in unprocessed event XML. Priority puts the per-row entity
            # (User) first; Computer second; raw event fields kept as
            # fallback in case a different parser flavor lands here.
            'SecurityLogs': {
                'name': [
                    # Per-row entity in the user's feather schema
                    'User', 'user',
                    'ComputerName', 'computername', 'computer_name',
                    # Raw Windows-event-log column names (alternate parsers)
                    'NewProcessName', 'new_process_name',
                    'TargetFilename', 'target_filename',
                    'Image', 'image',
                    'ProcessName', 'process_name',
                    'TargetUserName', 'target_user_name',
                    'SubjectUserName', 'subject_user_name',
                    # Generic name fallbacks
                    'executable_name', 'filename', 'file_name', 'name', 'Name',
                    # Last-resort: channel / provider metadata. By the
                    # time we reach this, the record had no real entity
                    # name available.
                    'Source', 'Provider', 'ProviderName', 'Channel',
                ],
                'path': ['ProcessName', 'Image', 'CommandLine', 'TargetFilename', 'NewProcessName', 'ParentProcessName'],
                'hash': ['Hashes', 'FileHash']
            },
            'SystemLogs': {
                'name': [
                    'User', 'user',
                    'ComputerName', 'computername', 'computer_name',
                    'NewProcessName', 'new_process_name',
                    'Image', 'image',
                    'ProcessName', 'process_name',
                    'service_name', 'ServiceName',
                    'driver_name', 'DriverName',
                    'executable_name', 'filename', 'file_name', 'name', 'Name',
                    'Source', 'Provider', 'ProviderName', 'Channel',
                ],
                'path': ['ProcessName', 'Image', 'CommandLine', 'TargetFilename', 'ImagePath'],
                'hash': []
            },
            'ApplicationLogs': {
                'name': [
                    'User', 'user',
                    'ComputerName', 'computername', 'computer_name',
                    'ProcessName', 'process_name',
                    'Image', 'image',
                    'executable_name', 'filename', 'file_name', 'name', 'Name',
                    'app_name', 'application_name',
                    'Source', 'Provider', 'ProviderName', 'Channel',
                ],
                'path': ['ProcessName', 'Image', 'CommandLine', 'TargetFilename'],
                'hash': []
            },
            'LNK': {
                'name': ['Source_Name', 'name', 'filename', 'lnk_name', 'SourceName', 'LinkName'],
                'path': ['Local_Path', 'Source_Path', 'target_path', 'TargetPath', 'LocalPath', 'SourcePath'],
                'hash': []
            },
            'Jumplist': {
                'name': ['Source_Name', 'name', 'filename', 'AppId', 'SourceName', 'ApplicationName'],
                'path': ['Local_Path', 'Source_Path', 'target_path', 'TargetPath', 'LocalPath'],
                'hash': []
            },
            'Jumplists': {
                'name': ['Source_Name', 'name', 'filename', 'AppId', 'SourceName', 'ApplicationName'],
                'path': ['Local_Path', 'Source_Path', 'target_path', 'TargetPath', 'LocalPath'],
                'hash': []
            },
            'MFT': {
                'name': ['fn_filename', 'file_name', 'filename', 'name', 'FileName', 'Name'],
                'path': ['reconstructed_path', 'full_path', 'path', 'parent_path', 'FullPath', 'ParentPath'],
                'hash': ['entry_hash', 'hash', 'Hash']
            },
            # MFT_USN specific - correlated MFT and USN data
            'MFT_USN': {
                'name': ['fn_filename', 'file_name', 'filename', 'name', 'FileName', 'Name'],
                'path': ['reconstructed_path', 'full_path', 'path', 'parent_path', 'FullPath', 'ParentPath'],
                'hash': []
            },
            'ShimCache': {
                'name': ['filename', 'name', 'file_name', 'Path', 'FileName', 'Name'],
                'path': ['path', 'file_path', 'full_path', 'Path', 'FilePath', 'FullPath'],
                'hash': ['entry_hash', 'hash', 'Hash']
            },
            'AmCache': {
                'name': ['name', 'filename', 'file_name', 'FileName', 'Name', 'ProductName', 
                         'FileDescription', 'OriginalFileName', 'InternalName'],
                'path': ['path', 'file_path', 'full_path', 'FullPath', 'Path', 'FilePath',
                         'LowerCaseLongPath', 'lower_case_long_path'],
                'hash': ['sha1', 'sha256', 'hash', 'FileId', 'SHA1', 'SHA256', 'Hash', 'ProgramId']
            },
            'Registry': {
                'name': ['data', 'Data', 'value_name', 'key_name', 'name', 'ValueName', 'KeyName', 'Name', 'value', 'Value'],
                'path': ['registry_path', 'key_path', 'path', 'KeyPath', 'RegistryPath', 'Path'],
                'hash': []
            },
            'RecycleBin': {
                'name': ['original_filename', 'filename', 'name', 'FileName', 'OriginalFileName', 'Name'],
                'path': ['original_path', 'path', 'OriginalPath', 'Path'],
                'hash': []
            },
            'ShellBags': {
                'name': ['file_name', 'name', 'folder_name', 'value', 'FileName', 'Name', 'FolderName', 'Value'],
                'path': ['path', 'folder_path', 'registry_path', 'abs_path', 'Path', 'FolderPath', 'AbsPath'],
                'hash': []
            },
            'Browser': {
                'name': ['title', 'name', 'url', 'Title', 'Name', 'URL', 'PageTitle'],
                'path': ['url', 'path', 'URL', 'Path', 'VisitedURL'],
                'hash': []
            },
            'BrowserHistory': {
                'name': ['title', 'name', 'url', 'Title', 'Name', 'URL', 'PageTitle'],
                'path': ['url', 'path', 'URL', 'Path', 'VisitedURL'],
                'hash': []
            },
            'USN': {
                'name': ['filename', 'file_name', 'name', 'FileName', 'Name'],
                'path': ['path', 'full_path', 'parent_path', 'Path', 'FullPath', 'ParentPath'],
                'hash': []
            },
            # NEW: UserAssist artifact
            'UserAssist': {
                'name': ['value', 'Value', 'name', 'Name', 'program', 'Program', 'entry_name'],
                'path': ['path', 'Path', 'focus_path', 'run_path'],
                'hash': []
            },
            'userassist': {
                'name': ['value', 'Value', 'name', 'Name', 'program', 'Program', 'entry_name'],
                'path': ['path', 'Path', 'focus_path', 'run_path'],
                'hash': []
            },
            # NEW: BAM/DAM artifact
            'BAM': {
                'name': ['executable', 'Executable', 'name', 'Name', 'app', 'App'],
                'path': ['path', 'Path', 'executable_path', 'ExecutablePath'],
                'hash': []
            },
            'DAM': {
                'name': ['executable', 'Executable', 'name', 'Name', 'app', 'App'],
                'path': ['path', 'Path', 'executable_path', 'ExecutablePath'],
                'hash': []
            },
            # NEW: Services artifact
            'Services': {
                'name': ['service_name', 'ServiceName', 'name', 'Name', 'display_name', 'DisplayName'],
                'path': ['image_path', 'ImagePath', 'path', 'Path', 'binary_path', 'BinaryPath'],
                'hash': []
            },
            # NEW: Tasks artifact
            'Tasks': {
                'name': ['task_name', 'TaskName', 'name', 'Name'],
                'path': ['action_path', 'ActionPath', 'path', 'Path', 'working_directory'],
                'hash': []
            },
            'ScheduledTasks': {
                'name': ['task_name', 'TaskName', 'name', 'Name'],
                'path': ['action_path', 'ActionPath', 'path', 'Path', 'working_directory'],
                'hash': []
            },
            # NEW: Network connections
            'Network': {
                'name': ['process', 'Process', 'application', 'Application', 'name', 'Name'],
                'path': ['path', 'Path', 'process_path', 'ProcessPath'],
                'hash': []
            },
            # NEW: TypedPaths/TypedURLs
            #
            # row_data holds the typed path; `name` is only the MRU slot
            # (url1, url2), so it must never be the first candidate. `data` is
            # the column name older case databases used - kept so those still
            # resolve. Neither was listed here, so the path was never matched.
            'TypedPaths': {
                'name': ['row_data', 'data', 'value', 'Value', 'path', 'Path', 'name', 'Name'],
                'path': ['row_data', 'data', 'value', 'Value', 'path', 'Path'],
                'hash': []
            },
            'typedpaths': {
                'name': ['row_data', 'data', 'value', 'Value', 'path', 'Path', 'name', 'Name'],
                'path': ['row_data', 'data', 'value', 'Value', 'path', 'Path'],
                'hash': []
            },
            # NEW: Run keys
            'RunKeys': {
                'name': ['name', 'Name', 'value_name', 'ValueName'],
                'path': ['value', 'Value', 'path', 'Path', 'data', 'Data'],
                'hash': []
            },
            # NEW: Installed Programs
            'InstalledPrograms': {
                'name': ['name', 'Name', 'display_name', 'DisplayName', 'product_name', 'ProductName'],
                'path': ['install_location', 'InstallLocation', 'path', 'Path'],
                'hash': []
            },
            # NEW: AppCompat
            'AppCompat': {
                'name': ['name', 'Name', 'filename', 'FileName'],
                'path': ['path', 'Path', 'full_path', 'FullPath'],
                'hash': ['sha1', 'SHA1', 'hash', 'Hash']
            }
        }
    
    def load_feather_metadata(self, feather_db_path: str, feather_id: str = None) -> Dict[str, str]:
        """
        Load feather metadata from JSON config file for smart identity extraction.
        
        This method reads the feather's JSON configuration to determine which fields
        contain application names and paths, eliminating the need for hardcoded mappings.
        
        Args:
            feather_db_path: Path to feather database (.db file)
            feather_id: Optional feather ID for caching
        
        Returns:
            Dict with keys: application_column, path_column, artifact_type, feather_id
            Returns empty dict if JSON config not found
        
        Example:
            metadata = engine.load_feather_metadata('RecentDocs.db')
            # Returns: {'application_column': 'data', 'path_column': None, 'artifact_type': 'RecentDocs'}
        """
        import json
        
        # Check cache first
        cache_key = feather_id or feather_db_path
        if cache_key in self.feather_metadata_cache:
            return self.feather_metadata_cache[cache_key]
        
        # Try to load JSON config
        json_path = feather_db_path.replace('.db', '.json')
        metadata = {}
        
        try:
            if Path(json_path).exists():
                with open(json_path, 'r') as f:
                    config = json.load(f)
                    metadata = {
                        'application_column': config.get('application_column'),
                        'path_column': config.get('path_column'),
                        'artifact_type': config.get('artifact_type'),
                        'feather_id': config.get('feather_id') or config.get('config_name'),
                        'timestamp_column': config.get('timestamp_column')
                    }
                    
                    if self.debug_mode:
                        logger.info(f"[Identity Engine] Loaded metadata for {metadata.get('feather_id', 'unknown')}: "
                              f"app_col={metadata.get('application_column')}, "
                              f"path_col={metadata.get('path_column')}")
        except Exception as e:
            if self.debug_mode:
                logger.info(f"[Identity Engine] Could not load metadata from {json_path}: {e}")
        
        # Cache the result (even if empty)
        self.feather_metadata_cache[cache_key] = metadata
        
        return metadata
    
    def normalize_identity_name(self, name: str) -> Tuple[str, str]:
        """
        Normalize identity name by removing version/date/number suffixes and cleaning separators.
        
        This groups similar identities together (e.g., different versions of the same file).
        Also replaces hyphens and underscores with spaces for cleaner display.
        
        Args:
            name: Original identity name
            
        Returns:
            Tuple of (base_name, suffix)
            - base_name: Name without version/date/number suffix, with cleaned separators
            - suffix: The removed suffix (empty string if no suffix found)
            
        Examples:
            "Conference-LaTeX-template-UD23.09.2024" -> ("Conference LaTeX template UD", "23.09.2024")
            "chrome_v120.0.1" -> ("chrome", "v120.0.1")
            "document (2)" -> ("document", "(2)")
            "Report_2024-01-15" -> ("Report", "2024-01-15")
        """
        if not name:
            return name, ""

        # Try each suffix pattern in order (_NAME_SUFFIX_PATTERNS)
        base_name = name
        suffix = ""

        for pattern in _NAME_SUFFIX_PATTERNS:
            match = pattern.search(base_name)
            if match:
                suffix = match.group(0)
                base_name = base_name[:match.start()]
                # Clean up base name (remove trailing separators)
                base_name = base_name.rstrip('-_ ')
                # Clean up suffix (remove leading separators)
                suffix = suffix.lstrip('-_ ')
                break
        
        # ENHANCEMENT: Replace hyphens and underscores with spaces for cleaner display
        # This makes "Conference-LaTeX-template-UD" -> "Conference LaTeX template UD"
        base_name_cleaned = base_name.replace('-', ' ').replace('_', ' ')
        # Remove multiple consecutive spaces
        base_name_cleaned = _RE_SPACES.sub(' ', base_name_cleaned).strip()
        
        if self.debug_mode and (suffix or base_name != base_name_cleaned):
            logger.info(f"[Identity Normalization] '{name}' -> base='{base_name_cleaned}', suffix='{suffix}'")
        
        return base_name_cleaned, suffix
    
    def normalize_identity_key(self, name: str = "", path: str = "", hash_value: str = "") -> str:
        """
        Normalize identity information into a composite key for grouping.

        Name-only grouping via the canonical ``identity_grouping.identity_key``
        helper. Path and hash are deliberately NOT part of the primary key
        because different feathers normalize paths differently (Prefetch
        omits path, BAM uses ``/device/harddiskvolume3/...``, LNK uses
        ``c:/users/...``, MFT uses 8.3 short paths, etc.) — including
        path in the key splits the same application across feathers and
        kills cross-feather correlation.

        Path-based impersonation detection (chrome.exe in C:\\Temp vs
        the real one in C:\\Program Files) is handled separately, after
        matches are formed, by walking each match's feather_records and
        flagging mixed trusted-vs-suspicious paths in semantic_data.

        The composite return value keeps three pipe-separated slots for
        downstream code that splits on ``|`` but path/hash are blank:
        ``"normalized_name||"``.

        Args:
            name: Application or file name (used)
            path: File path (kept for API back-compat; not in the key)
            hash_value: File hash (kept for API back-compat; not in the key)

        Returns:
            Normalized composite key.
        """
        from .identity_grouping import identity_key as _identity_key

        # Canonical heavy normalization for the name component. Returns
        # an empty string for empty/whitespace input; preserves version
        # qualifiers ("chrome v1" / "chrome v2" stay distinct) while
        # collapsing pure case / extension / spacing variation.
        normalized_name = _identity_key(name) if name else ""
        
        # Normalize path: forward slashes, lowercase, strip whitespace
        normalized_path = ""
        # Path / hash slots intentionally blank — they're not in the
        # primary grouping key (see docstring). Kept in the composite
        # shape for back-compat with code that splits on "|".
        normalized_path = ""
        normalized_hash = ""

        # Create composite key
        # Use pipe separator to avoid conflicts with path separators
        composite_key = f"{normalized_name}|{normalized_path}|{normalized_hash}"

        if self.debug_mode:
            logger.info(f"[DEBUG] Normalized identity: name='{normalized_name}' (from '{name}'), path-not-in-key='{path}', hash-not-in-key='{hash_value}'")

        return composite_key
    
    def extract_identity_info(self, record: Dict[str, Any], feather_metadata: Dict[str, str] = None) -> Tuple[str, str, str, str]:
        """
        Extract identity information from a forensic record with enhanced validation.
        
        ENHANCED: Now supports smart feather-aware extraction using metadata:
        - Prioritizes feather metadata (application_column, path_column from JSON config)
        - Falls back to artifact-specific mappings if metadata not available
        - Validates all extracted values before use
        - Prioritizes fields by quality (executable_name > filename > path)
        - Extracts filename from generic paths
        - Extracts executable from command lines
        - Skips records with all-invalid fields
        - Logs validation decisions with field names and reasons
        
        Args:
            record: Forensic record dictionary
            feather_metadata: Optional metadata from feather JSON config
                             (application_column, path_column, artifact_type)
        
        Returns:
            Tuple of (name, path, hash, identity_type)
            identity_type is one of: "name", "path", "hash", "composite"
        
        Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 8.8
        """
        # Track extraction attempts for validation logging
        extraction_attempts = [] # List of (field_name, value, is_valid, reason)
        
        name = ""
        path = ""
        hash_value = ""
        
        # STEP 0: Try feather metadata FIRST (highest priority)
        # This allows feather creators to specify exact fields to use
        if feather_metadata:
            app_col = feather_metadata.get('application_column')
            path_col = feather_metadata.get('path_column')
            
            # Extract from application_column if specified
            if app_col and app_col in record and record[app_col]:
                extracted_value = str(record[app_col])
                is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=app_col)
                extraction_attempts.append((app_col, extracted_value, is_valid, reason))
                
                if is_valid:
                    name = extracted_value
                    if self.debug_mode:
                        logger.info(f"[Identity Engine] [OK] Used feather metadata: app_col='{app_col}' -> '{name[:50]}'")
                elif self.debug_mode:
                    logger.info(f"[Identity Engine] [WARN] Feather metadata field '{app_col}' rejected: '{extracted_value}' (reason: {reason})")
            
            # Extract from path_column if specified
            if path_col and path_col in record and record[path_col]:
                extracted_value = str(record[path_col])
                is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=path_col)
                extraction_attempts.append((path_col, extracted_value, is_valid, reason))
                
                if is_valid:
                    path = extracted_value
                    if self.debug_mode:
                        logger.info(f"[Identity Engine] [OK] Used feather metadata: path_col='{path_col}' -> '{path[:50]}'")
                elif self.debug_mode:
                    logger.info(f"[Identity Engine] [WARN] Feather metadata field '{path_col}' rejected: '{extracted_value}' (reason: {reason})")
        
        # Get artifact type. Records rarely carry an 'artifact' column
        # directly (parsers don't stamp it), so we fall back to the
        # feather_metadata's artifact_type — the metadata that the
        # feather generator wrote at build time. Without this fallback
        # the artifact-specific mappings never fire and every log
        # record falls through to the generic walker, which picks
        # 'Source' / 'Provider' (channel-level metadata) instead of
        # the actual entity being audited.
        artifact_type = record.get('artifact', '')
        if not artifact_type and feather_metadata:
            artifact_type = feather_metadata.get('artifact_type', '') or ''
        artifact_type_normalized = str(artifact_type).replace(' ', '')
        
        # Build lowercase key map for case-insensitive lookup - once for the
        # rows of a table (their columns are the same), not for every row
        # (D152-CEBAR4). It is only read.
        columns = tuple(record)
        cached = getattr(self, '_keys_lower_cache', None)
        if cached is None:
            cached = self._keys_lower_cache = {}
        record_keys_lower = cached.get(columns)
        if record_keys_lower is None:
            if len(cached) > 256:
                cached.clear()
            record_keys_lower = cached[columns] = {k.lower(): k for k in columns}
        
        # STEP 1: Try artifact-specific field mappings if name/path not found yet
        # Requirements: 8.5 - Field prioritization
        if artifact_type_normalized in self.artifact_field_mappings:
            mapping = self.artifact_field_mappings[artifact_type_normalized]
            
            # Extract name using artifact-specific fields (prioritized order)
            for field in mapping.get('name', []):
                # Try exact match first
                if field in record and record[field]:
                    extracted_value = str(record[field])
                    is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=field)
                    extraction_attempts.append((field, extracted_value, is_valid, reason))
                    
                    if is_valid:
                        name = extracted_value
                        break
                    elif self.debug_mode:
                        logger.info(f"[Identity Engine] [WARN] Rejected field '{field}': '{extracted_value}' (reason: {reason})")
                    continue
                    
                # Try case-insensitive match
                if field.lower() in record_keys_lower:
                    actual_key = record_keys_lower[field.lower()]
                    if record.get(actual_key):
                        extracted_value = str(record[actual_key])
                        is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=actual_key)
                        extraction_attempts.append((actual_key, extracted_value, is_valid, reason))
                        
                        if is_valid:
                            name = extracted_value
                            break
                        elif self.debug_mode:
                            logger.info(f"[Identity Engine] [WARN] Rejected field '{actual_key}': '{extracted_value}' (reason: {reason})")
            
            # Extract path using artifact-specific fields
            for field in mapping.get('path', []):
                if field in record and record[field]:
                    extracted_value = str(record[field])
                    is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=field)
                    extraction_attempts.append((field, extracted_value, is_valid, reason))
                    
                    if is_valid:
                        path = extracted_value
                        break
                    elif self.debug_mode:
                        logger.info(f"[Identity Engine] [WARN] Rejected field '{field}': '{extracted_value}' (reason: {reason})")
                    continue
                    
                if field.lower() in record_keys_lower:
                    actual_key = record_keys_lower[field.lower()]
                    if record.get(actual_key):
                        extracted_value = str(record[actual_key])
                        is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=actual_key)
                        extraction_attempts.append((actual_key, extracted_value, is_valid, reason))
                        
                        if is_valid:
                            path = extracted_value
                            break
                        elif self.debug_mode:
                            logger.info(f"[Identity Engine] [WARN] Rejected field '{actual_key}': '{extracted_value}' (reason: {reason})")
            
            # Extract hash using artifact-specific fields
            for field in mapping.get('hash', []):
                if field in record and record[field]:
                    extracted_value = str(record[field])
                    is_valid, reason = self.identity_validator.is_valid_identity(extracted_value)
                    extraction_attempts.append((field, extracted_value, is_valid, reason))
                    
                    if is_valid:
                        hash_value = extracted_value
                        break
                    elif self.debug_mode:
                        logger.info(f"[Identity Engine] [WARN] Rejected field '{field}': '{extracted_value}' (reason: {reason})")
                    continue
                    
                if field.lower() in record_keys_lower:
                    actual_key = record_keys_lower[field.lower()]
                    if record.get(actual_key):
                        extracted_value = str(record[actual_key])
                        is_valid, reason = self.identity_validator.is_valid_identity(extracted_value)
                        extraction_attempts.append((actual_key, extracted_value, is_valid, reason))
                        
                        if is_valid:
                            hash_value = extracted_value
                            break
                        elif self.debug_mode:
                            logger.info(f"[Identity Engine] [WARN] Rejected field '{actual_key}': '{extracted_value}' (reason: {reason})")
        
        # STEP 2: Fall back to generic patterns with prioritization
        # Requirements: 8.5 - Prioritize fields in order
        if not name:
            name = self._extract_with_prioritization(record, record_keys_lower, self.name_field_patterns, extraction_attempts)
        
        if not path:
            path = self._extract_with_prioritization(record, record_keys_lower, self.path_field_patterns, extraction_attempts)
        
        if not hash_value:
            hash_value = self._extract_with_prioritization(record, record_keys_lower, self.hash_field_patterns, extraction_attempts)
        
        # STEP 3: Smart field discovery - look for fields containing key terms
        if not name:
            name = self._smart_field_discovery(record, record_keys_lower, 'name')
        
        if not path:
            path = self._smart_field_discovery(record, record_keys_lower, 'path')
        
        # STEP 4: Extract filename from path if path is too generic
        # Requirements: 8.3 - Path-to-filename extraction for generic paths
        if path and not name:
            name = self._extract_filename_from_path(path)
        
        # STEP 5: Extract executable from command line
        # Requirements: 8.4 - Command-line-to-executable extraction
        if path and self._is_command_line(path):
            executable = self._extract_executable_from_command_line(path)
            if executable:
                if not name:
                    name = executable
                # Update path to just the executable path
                path = executable
        
        # STEP 6: Final validation of extracted values
        # Requirements: 8.2 - Apply validation rules
        if name:
            validated_name = self.identity_validator.validate_and_filter(
                name, 
                log_filtered=self.debug_mode
            )
            if validated_name is None:
                name = "" # Clear invalid name
        
        if path:
            validated_path = self.identity_validator.validate_and_filter(
                path,
                log_filtered=self.debug_mode
            )
            if validated_path is None:
                path = "" # Clear invalid path
        
        if hash_value:
            validated_hash = self.identity_validator.validate_and_filter(
                hash_value,
                log_filtered=self.debug_mode
            )
            if validated_hash is None:
                hash_value = "" # Clear invalid hash
        
        # STEP 7: Check if all fields are invalid - skip record
        # Requirements: 8.6 - Skip records with all-invalid fields
        if not any([name, path, hash_value]):
            # Log validation failure with field details
            # Requirements: 8.8 - Validation logging with field names and reasons
            if self.debug_mode:
                logger.info(f"[Identity Engine] [WARN] Skipped record: No valid identity fields")
                logger.info(f" Artifact: {artifact_type}")
                logger.info(f" Extraction attempts:")
                for field_name, value, is_valid, reason in extraction_attempts[:5]: # Show first 5
                    status = "[OK]" if is_valid else "[FAIL]"
                    logger.info(f" {status} {field_name}: '{value[:50]}...' {f'({reason})' if not is_valid else ''}")
            
            # Return empty values to signal skip
            return "", "", "", "name"
        
        # Determine identity type based on available fields
        identity_type = self._determine_identity_type(name, path, hash_value)
        
        if self.debug_mode:
            logger.info(f"[DEBUG] Extracted identity: name='{name}', path='{path}', hash='{hash_value}', type='{identity_type}' (artifact={artifact_type})")
        
        return name, path, hash_value, identity_type
    
    def _smart_field_discovery(self, record: Dict[str, Any], record_keys_lower: Dict[str, str], field_type: str) -> str:
        """
        Smart field discovery - find fields by analyzing field names for key terms.
        
        Args:
            record: The record to search
            record_keys_lower: Lowercase key mapping
            field_type: 'name' or 'path'
        
        Returns:
            Extracted value or empty string
        """
        # Key terms that indicate name fields
        name_terms = ['name', 'file', 'exe', 'app', 'program', 'process', 'source', 'target', 'image', 'binary', 'module']
        # Key terms that indicate path fields
        path_terms = ['path', 'location', 'directory', 'folder', 'dir', 'full', 'reconstructed']
        
        terms = name_terms if field_type == 'name' else path_terms
        
        # Score each field by how likely it contains identity info
        candidates = []
        for key_lower, actual_key in record_keys_lower.items():
            value = record.get(actual_key)
            if not value or not isinstance(value, str):
                continue
            
            value_str = str(value).strip()
            if not value_str or value_str.lower() in ('none', 'null', 'n/a', '', '[unknown]', 'unknown'):
                continue
            
            # Score based on field name
            score = 0
            for term in terms:
                if term in key_lower:
                    score += 10
            
            # For name fields, prefer values that look like filenames
            if field_type == 'name':
                if value_str.endswith('.exe') or value_str.endswith('.dll') or value_str.endswith('.sys'):
                    score += 20
                elif '.' in value_str and len(value_str) < 100:
                    score += 5
                # Avoid paths
                if '\\' in value_str or '/' in value_str:
                    score -= 10
            
            # For path fields, prefer values that look like paths
            if field_type == 'path':
                if '\\' in value_str or '/' in value_str:
                    score += 20
                if value_str.startswith('C:') or value_str.startswith('/'):
                    score += 10
            
            if score > 0:
                candidates.append((score, value_str))
        
        # Return highest scoring candidate
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
        
        return ""
    
    def _extract_name_from_path(self, path: str) -> str:
        """Extract filename from a path string."""
        if not path:
            return ""
        
        # Normalize path separators
        normalized = path.replace('\\', '/')
        
        # Get the last component
        parts = normalized.rstrip('/').split('/')
        if parts:
            filename = parts[-1]
            # Only return if it looks like a filename
            if '.' in filename or filename.endswith('.exe') or filename.endswith('.dll'):
                return filename
        
        return ""
    
    def _extract_with_prioritization(self, record: Dict[str, Any], record_keys_lower: Dict[str, str], 
                                    field_patterns: List[str], extraction_attempts: List) -> str:
        """
        Extract value from record using prioritized field patterns with validation.
        
        ENHANCED: Now passes field names to validator for context-aware validation.
        
        Requirements: 8.5 - Field prioritization
        
        Args:
            record: Record to extract from
            record_keys_lower: Lowercase key mapping
            field_patterns: List of field patterns in priority order
            extraction_attempts: List to track extraction attempts
        
        Returns:
            Extracted and validated value, or empty string
        """
        for field_pattern in field_patterns:
            # Try exact match
            if field_pattern in record and record[field_pattern]:
                extracted_value = str(record[field_pattern])
                is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=field_pattern)
                extraction_attempts.append((field_pattern, extracted_value, is_valid, reason))
                
                if is_valid:
                    return extracted_value
                elif self.debug_mode:
                    logger.info(f"[Identity Engine] [WARN] Rejected field '{field_pattern}': '{extracted_value}' (reason: {reason})")
                continue
                
            # Try case-insensitive match
            if field_pattern.lower() in record_keys_lower:
                actual_key = record_keys_lower[field_pattern.lower()]
                if record.get(actual_key):
                    extracted_value = str(record[actual_key])
                    is_valid, reason = self.identity_validator.is_valid_identity(extracted_value, field_name=actual_key)
                    extraction_attempts.append((actual_key, extracted_value, is_valid, reason))
                    
                    if is_valid:
                        return extracted_value
                    elif self.debug_mode:
                        logger.info(f"[Identity Engine] [WARN] Rejected field '{actual_key}': '{extracted_value}' (reason: {reason})")
        
        return ""
    
    def _extract_filename_from_path(self, path: str) -> str:
        """
        Extract filename from a path, handling generic paths.
        
        Requirements: 8.3 - Path-to-filename extraction for generic paths
        
        Args:
            path: File path
        
        Returns:
            Extracted filename or empty string
        """
        if not path:
            return ""
        
        # First check if this is a command line - if so, extract executable first
        if self._is_command_line(path):
            executable = self._extract_executable_from_command_line(path)
            if executable:
                # Now extract filename from the executable path
                path = executable
        
        # Normalize path separators
        normalized = path.replace('\\', '/')
        
        # Get the last component
        parts = normalized.rstrip('/').split('/')
        if parts:
            filename = parts[-1]
            
            # Check if it looks like a filename (has extension or known executable names)
            if '.' in filename:
                return filename
            
            # Check for known executable patterns without extension
            known_executables = ['cmd', 'powershell', 'explorer', 'svchost', 'rundll32', 
                               'taskmgr', 'notepad', 'regedit', 'services']
            if filename.lower() in known_executables:
                return filename
        
        return ""
    
    def _is_command_line(self, path: str) -> bool:
        """
        Check if a path looks like a command line (contains arguments).
        
        Requirements: 8.4 - Command-line detection
        
        Args:
            path: Path string to check
        
        Returns:
            True if looks like command line, False otherwise
        """
        if not path:
            return False
        
        # Command lines typically have:
        # - Spaces followed by dashes (arguments like -flag or /flag)
        # - Multiple quoted sections
        # - Common argument patterns
        
        indicators = [
            ' -', # Unix-style flags
            ' /', # Windows-style flags
            ' --', # Long flags
            '" "', # Multiple quoted sections
            '.exe ', # Executable with arguments
            '.bat ', # Batch file with arguments
            '.cmd ', # Command file with arguments
            '.ps1 ', # PowerShell script with arguments
        ]
        
        return any(indicator in path for indicator in indicators)
    
    def _extract_executable_from_command_line(self, command_line: str) -> str:
        """
        Extract executable path from a command line string.
        
        Requirements: 8.4 - Command-line-to-executable extraction
        
        Args:
            command_line: Command line string
        
        Returns:
            Extracted executable path or empty string
        """
        if not command_line:
            return ""
        
        # Handle quoted executables: "C:\Program Files\app.exe" -arg1 -arg2
        if command_line.startswith('"'):
            end_quote = command_line.find('"', 1)
            if end_quote > 0:
                return command_line[1:end_quote]
        
        # Handle unquoted executables: C:\Windows\System32\cmd.exe /c command
        # Split on first space and take the first part
        parts = command_line.split(' ', 1)
        if parts:
            potential_exe = parts[0].strip()
            
            # Validate it looks like an executable path
            if any(potential_exe.lower().endswith(ext) for ext in ['.exe', '.bat', '.cmd', '.ps1', '.com', '.dll']):
                return potential_exe
            
            # If no extension but looks like a path, return it
            if '\\' in potential_exe or '/' in potential_exe:
                return potential_exe
        
        return ""
    
    def _determine_identity_type(self, name: str, path: str, hash_value: str) -> str:
        """
        Determine identity type based on available fields.
        
        Args:
            name: Application name
            path: File path
            hash_value: File hash
        
        Returns:
            Identity type: "hash", "path", "name", or "composite"
        """
        has_name = bool(name)
        has_path = bool(path)
        has_hash = bool(hash_value)
        
        # Priority: hash > path > name > composite
        if has_hash:
            return "hash"
        elif has_path:
            return "path"
        elif has_name:
            return "name"
        elif has_name or has_path:
            return "composite"
        else:
            return "name" # Default fallback
    
    def get_or_create_identity(self, record: Dict[str, Any]) -> Identity:
        """
        Get existing identity or create new one from record.
        
        Uses hash-based index for O(1) lookup performance.
        
        Args:
            record: Forensic record dictionary
        
        Returns:
            Identity object (existing or newly created)
        
        Requirements: 1.1, 1.2, 5.1
        """
        # Extract identity information
        name, path, hash_value, identity_type = self.extract_identity_info(record)
        
        # Generate normalized key
        identity_key = self.normalize_identity_key(name, path, hash_value)
        
        # Check if identity already exists
        if identity_key in self.identity_index:
            return self.identity_index[identity_key]
        
        # Create new identity
        identity = Identity(
            identity_type=identity_type,
            identity_value=path if path else name, # Prefer path over name
            primary_name=name,
            normalized_name=self.normalize_identity_key(name, "", ""),
            confidence=1.0,
            match_method="exact"
        )
        
        # Store in index
        self.identity_index[identity_key] = identity
        
        if self.debug_mode:
            logger.info(f"[DEBUG] Created new identity: {identity.identity_id} (key={identity_key})")
        
        return identity
    
    def extract_primary_name(self, name: str, path: str) -> str:
        """
        Extract primary display name from name or path.
        
        IMPROVED: Better normalization to group related files under same identity.
        - Removes file extensions (.exe, .lnk, .dll, etc.)
        - Removes version numbers and copy indicators like (1), (2), v1, v2
        - Normalizes spaces and special characters
        
        Args:
            name: Application name
            path: File path
        
        Returns:
            Primary display name (normalized application name)
        """
        raw_name = ""
        
        # If we have a direct name, use it
        if name:
            # Clean up the name - extract just the filename if it looks like a path
            if '\\' in name or '/' in name:
                extracted = Path(name.replace('\\', '/')).name
                if extracted:
                    raw_name = extracted
                else:
                    raw_name = name
            else:
                raw_name = name
        # Extract from path
        elif path:
            # Normalize path separators
            normalized_path = path.replace('\\', '/')
            # Extract filename from path
            extracted = Path(normalized_path).name
            if extracted:
                raw_name = extracted
        
        if not raw_name:
            return "Unknown"
        
        # Normalize the name
        normalized = self._normalize_application_name(raw_name)
        
        return normalized if normalized else raw_name
    
    def _normalize_application_name(self, name: str) -> str:
        """
        Normalize application name for better grouping with AGGRESSIVE normalization.
        
        ENHANCED: Groups similar identities together by:
        - Removing ~ and everything after it
        - Removing ALL numbers
        - Removing ALL spaces, hyphens, underscores, dots, parentheses, brackets
        - Converting to lowercase
        - Removing file extensions (.exe, .lnk, .dll, etc.)
        - Removing copy indicators: (1), (2), (3), - Copy, _copy
        - Removing version indicators: v1, v2, v1.0, 1.0.0
        
        Examples:
        - "Chrome.exe", "chrome.exe", "CHROME_EXE", "chrome-exe" → all become "chrome"
        - "Microsoft Edge.exe", "MicrosoftEdge", "microsoft_edge" → all become "microsoftedge"
        - "app~123", "app~456" → all become "app"
        - "file123.exe", "file456.exe" → all become "file"
        
        The original name is preserved separately for display purposes.
        
        Args:
            name: Raw application name
        
        Returns:
            Aggressively normalized name for identity grouping
        """
        if not name:
            return ""
        
        import re
        
        result = name.strip()
        
        # Step -1: Handle Prefetch filenames (APPNAME.EXE HASH.pf)
        # Extract just the APPNAME.EXE part before the hash
        # Pattern: ends with space + 8 hex chars + .pf
        # Examples: "BRAVE.EXE 3118B3E3.pf" → "BRAVE.EXE"
        # "chrome.exe AF43252D.pf" → "chrome.exe"
        if result.lower().endswith('.pf'):
            # Check if there's a space followed by hex hash before .pf
            match = re.match(r'^(.+?)\s+[0-9A-Fa-f]{8}\.pf$', result, re.IGNORECASE)
            if match:
                result = match.group(1) # Extract just the app name part
        
        # Step 0: Remove ~ and everything after it (FIRST - before any other processing)
        # This handles cases like "CHROME~1.EXE", "file~123.txt"
        if '~' in result:
            result = result.split('~')[0]
        
        # Step 1: Remove common file extensions (case-insensitive)
        # Do this BEFORE other processing
        extensions = [
            '.exe', '.lnk', '.dll', '.msi', '.bat', '.cmd', '.ps1', '.vbs', '.js',
            '.com', '.scr', '.pif', '.application', '.gadget', '.msp', '.hta',
            '.cpl', '.msc', '.jar', '.py', '.pyc', '.pyw'
        ]
        lower_result = result.lower()
        for ext in extensions:
            if lower_result.endswith(ext):
                result = result[:-len(ext)]
                lower_result = result.lower() # Update for next checks
                break
        
        # Step 2: Remove copy indicators like (1), (2), (3), etc.
        # Do this BEFORE aggressive normalization
        result = re.sub(r'[\s_]*\(\d+\)\s*$', '', result)
        
        # Step 3: Remove " - Copy", "_copy", " copy" at the end
        # Do this BEFORE aggressive normalization
        # Handle both "Copy" and "Copy N" patterns
        result = re.sub(r'[\s_]*[-_]?\s*[Cc]opy\s*\d*\s*$', '', result)
        result = re.sub(r'[\s_]*\([Cc]opy\s*\d*\)\s*$', '', result) # Handle (Copy) and (Copy 2)
        
        # Step 4: Remove version patterns like v1, v2, v1.0, 1.0.0 at the end
        # Do this BEFORE aggressive normalization
        # FIXED: More specific pattern - requires space/underscore OR 'v' prefix
        # This prevents removing numbers that are part of the name (e.g., "chrome1")
        result = re.sub(r'[\s_]+[vV]?\d+(\.\d+)*\s*$', '', result) # Requires space/underscore
        result = re.sub(r'[vV]\d+(\.\d+)*\s*$', '', result) # OR explicit v prefix without space
        
        # Step 5: AGGRESSIVE NORMALIZATION for grouping
        # Convert to lowercase first
        result = result.lower()
        
        # Remove ALL spaces, hyphens, underscores, dots, parentheses, brackets
        result = re.sub(r'[\s\-_\.\(\)\[\]]+', '', result)
        
        # Remove any remaining special characters except alphanumeric
        result = re.sub(r'[^a-z0-9]', '', result)
        
        # Step 6: Remove ALL numbers for better grouping
        # This ensures "chrome1", "chrome2", "chrome123" all become "chrome"
        result = re.sub(r'\d+', '', result)
        
        # If result is empty after all processing, fall back to original
        if not result:
            # Fall back to simpler normalization (keep some characters)
            result = name.strip().lower()
            if '~' in result:
                result = result.split('~')[0]
            result = re.sub(r'[\s\-_\.\(\)\[\]]+', '', result)
            result = re.sub(r'[^a-z0-9]', '', result)
            # Don't remove numbers in fallback to avoid empty result
        
        return result.strip()
    
    def _get_display_name(self, raw_name: str) -> str:
        """
        Get a clean, readable display name from the raw name.
        
        This is used for the primary_name field to show a user-friendly version
        while the aggressive normalization is used for grouping.
        
        Removes:
        - Tilde and everything after it (~1, ~123)
        - File extensions (.exe, .lnk, etc.)
        - Copy indicators: (1), (2), - Copy
        - Version indicators: v1, v2, v1.0
        
        Preserves:
        - Original capitalization
        - Spaces and readable formatting
        
        Examples:
        - "Chrome.exe" → "Chrome"
        - "CHROME~1.EXE" → "CHROME"
        - "Microsoft Edge.exe" → "Microsoft Edge"
        - "chrome-browser (1).exe" → "chrome-browser"
        
        Args:
            raw_name: Original application name
        
        Returns:
            Clean, readable display name
        """
        if not raw_name:
            return "Unknown"
        
        import re
        
        result = raw_name.strip()
        
        # Step -1: Handle Prefetch filenames (APPNAME.EXE HASH.pf)
        # Extract just the APPNAME.EXE part before the hash
        # Pattern: ends with space + 8 hex chars + .pf
        # Examples: "BRAVE.EXE 3118B3E3.pf" → "BRAVE.EXE"
        # "chrome.exe AF43252D.pf" → "chrome.exe"
        if result.lower().endswith('.pf'):
            # Check if there's a space followed by hex hash before .pf
            match = re.match(r'^(.+?)\s+[0-9A-Fa-f]{8}\.pf$', result, re.IGNORECASE)
            if match:
                result = match.group(1) # Extract just the app name part
        
        # Step 0: Remove ~ and everything after it (FIRST)
        if '~' in result:
            result = result.split('~')[0]
        
        # Step 1: Remove common file extensions (case-insensitive)
        extensions = [
            '.exe', '.lnk', '.dll', '.msi', '.bat', '.cmd', '.ps1', '.vbs', '.js',
            '.com', '.scr', '.pif', '.application', '.gadget', '.msp', '.hta',
            '.cpl', '.msc', '.jar', '.py', '.pyc', '.pyw'
        ]
        lower_result = result.lower()
        for ext in extensions:
            if lower_result.endswith(ext):
                result = result[:-len(ext)]
                break
        
        # Step 2: Remove copy indicators like (1), (2), (3), etc.
        result = re.sub(r'[\s_]*\(\d+\)\s*$', '', result)
        
        # Step 3: Remove " - Copy", "_copy", " copy" at the end
        result = re.sub(r'[\s_]*[-_]?\s*[Cc]opy\s*\d*\s*$', '', result)
        
        # Step 4: Remove version patterns like v1, v2, v1.0, 1.0.0 at the end
        # FIXED: More specific pattern - requires space/underscore OR 'v' prefix
        # This prevents removing numbers that are part of the name (e.g., "chrome1")
        result = re.sub(r'[\s_]+[vV]?\d+(\.\d+)*\s*$', '', result) # Requires space/underscore
        result = re.sub(r'[vV]\d+(\.\d+)*\s*$', '', result) # OR explicit v prefix without space
        
        # Step 5: Clean up trailing special characters
        result = result.rstrip(' _-.')
        
        # Step 6: Normalize multiple spaces to single space
        result = re.sub(r'\s+', ' ', result)
        
        return result.strip()
    
    def clear_index(self):
        """Clear the identity index for new correlation run."""
        self.identity_index.clear()
        if self.debug_mode:
            logger.info("[DEBUG] Identity index cleared")


class IdentityMatcher:
    """
    Flexible identity matching with multiple strategies.
    
    Implements exact match, partial path match, hash match, and fuzzy name matching.
    """
    
    def __init__(self, debug_mode: bool = False):
        """
        Initialize identity matcher.
        
        Args:
            debug_mode: Enable debug logging
        """
        self.debug_mode = debug_mode
    
    def calculate_path_similarity(self, path1: str, path2: str) -> float:
        """
        Calculate similarity between two file paths.
        
        Uses component-based matching for partial path similarity.
        
        Args:
            path1: First file path
            path2: Second file path
        
        Returns:
            Similarity score between 0.0 and 1.0
        
        Requirements: 5.2
        """
        if not path1 or not path2:
            return 0.0
        
        # Normalize paths
        p1 = path1.replace("\\", "/").lower().strip("/")
        p2 = path2.replace("\\", "/").lower().strip("/")
        
        # Exact match
        if p1 == p2:
            return 1.0
        
        # Split into components
        components1 = p1.split("/")
        components2 = p2.split("/")
        
        # Calculate component overlap
        matching_components = 0
        total_components = max(len(components1), len(components2))
        
        for c1 in components1:
            if c1 in components2:
                matching_components += 1
        
        similarity = matching_components / total_components if total_components > 0 else 0.0
        
        return similarity
    
    def calculate_edit_distance(self, str1: str, str2: str) -> int:
        """
        Calculate Levenshtein edit distance between two strings.
        
        Args:
            str1: First string
            str2: Second string
        
        Returns:
            Edit distance (number of edits needed)
        
        Requirements: 5.4
        """
        if not str1:
            return len(str2)
        if not str2:
            return len(str1)
        
        # Create distance matrix
        m, n = len(str1), len(str2)
        dp = [[0] * (n + 1) for _ in range(m + 1)]
        
        # Initialize base cases
        for i in range(m + 1):
            dp[i][0] = i
        for j in range(n + 1):
            dp[0][j] = j
        
        # Fill matrix
        for i in range(1, m + 1):
            for j in range(1, n + 1):
                if str1[i-1] == str2[j-1]:
                    dp[i][j] = dp[i-1][j-1]
                else:
                    dp[i][j] = 1 + min(
                        dp[i-1][j], # deletion
                        dp[i][j-1], # insertion
                        dp[i-1][j-1] # substitution
                    )
        
        return dp[m][n]



class IdentityBasedCorrelationEngine:
    """
    Complete Identity-Based Correlation Engine.
    
    Implements the full correlation workflow:
    1. Identity extraction and clustering
    2. Temporal anchor clustering
    3. Primary/secondary/supporting evidence classification
    4. Semantic enrichment
    5. Results generation
    
    This is the main engine that ties all components together.
    """
    
    def __init__(self, time_window_minutes: int = 180, debug_mode: bool = False, 
                 semantic_mapper: Optional[Any] = None, scoring_engine: Optional[Any] = None,
                 semantic_rule_evaluator: Optional[SemanticRuleEvaluator] = None):
        """
        Initialize Identity-Based Correlation Engine.
        
        Args:
            time_window_minutes: Time window for anchor clustering (default 180 minutes, matches Wing default)
            debug_mode: Enable debug logging
            semantic_mapper: Optional semantic mapping integration for enriching evidence
            scoring_engine: Optional weighted scoring engine for calculating match scores
            semantic_rule_evaluator: Optional semantic rule evaluator for identity-level semantic results
        """
        self.time_window_minutes = time_window_minutes
        self.debug_mode = debug_mode
        
        # Core components
        self.identity_engine = IdentityCorrelationEngine(debug_mode=debug_mode)
        self.identity_matcher = IdentityMatcher(debug_mode=debug_mode)
        
        # Integration components (optional)
        self.semantic_mapper = semantic_mapper
        self.scoring_engine = scoring_engine
        
        # Semantic rule evaluator for advanced semantic rules
        self.semantic_rule_evaluator = semantic_rule_evaluator or SemanticRuleEvaluator(debug_mode=debug_mode)
        
        # Wing-specific semantic rules (set during execution)
        self.wing_semantic_rules: List[Dict] = []
        self.wing_id: Optional[str] = None
        self.pipeline_id: Optional[str] = None
        
        # Cancellation support
        self.cancellation_manager = EnhancedCancellationManager(debug_mode=debug_mode)
        self._cancelled = False # Legacy flag for backward compatibility
        
        # Correlation state
        self.identities: Dict[str, Identity] = {} # identity_key -> Identity
        self.correlation_results: Optional[CorrelationResults] = None
        
        # Statistics tracking
        self.stats = CorrelationStatistics()
        self.start_time: Optional[datetime] = None
    
    def request_cancellation(self, reason: str = "User requested"):
        """
        Request cancellation of the current correlation operation.
        
        Args:
            reason: Reason for cancellation
        """
        self.cancellation_manager.request_cancellation(reason=reason, requested_by="User")
        self._cancelled = True # Set legacy flag
    
    def is_cancelled(self) -> bool:
        """Check if cancellation has been requested"""
        return self.cancellation_manager.is_cancelled() or self._cancelled
    
    def check_cancellation(self):
        """
        Check for cancellation and raise exception if cancelled.
        
        Raises:
            Exception: If operation was cancelled
        """
        if self.is_cancelled():
            raise Exception("Operation cancelled by user")
    
    def correlate_records(self, records: List[Dict[str, Any]], 
                         wing_name: str = "Unknown Wing",
                         wing_id: str = "unknown") -> CorrelationResults:
        """
        Main correlation method - processes all records and returns correlation results.
        
        Args:
            records: List of forensic records to correlate
            wing_name: Name of the Wing being processed
            wing_id: ID of the Wing being processed
        
        Returns:
            CorrelationResults with all identities, anchors, and statistics
        """
        self.start_time = datetime.now()
        
        logger.info(f"[Identity Engine] Starting correlation with time_window={self.time_window_minutes} minutes")
        
        # Count records per feather
        feather_counts = {}
        for record in records:
            fid = record.get('feather_id', 'unknown')
            feather_counts[fid] = feather_counts.get(fid, 0) + 1
        logger.info(f"[Identity Engine] Records per feather:")
        for fid, count in sorted(feather_counts.items(), key=lambda x: x[1], reverse=True):
            logger.info(f" • {fid}: {count:,}")
        
        # Initialize results
        self.correlation_results = CorrelationResults(
            wing_name=wing_name,
            wing_id=wing_id,
            execution_timestamp=self.start_time
        )
        
        try:
            # Check for cancellation before starting
            self.check_cancellation()
            
            # Step 1: Identity Extraction and Clustering
            self._extract_and_cluster_identities(records)
            logger.info(f"[Identity Engine] Step 1: Extracted {len(self.identities)} unique identities")
            
            # Check for cancellation after identity extraction
            self.check_cancellation()
            
            # Step 2: Temporal Anchor Clustering
            self._create_temporal_anchors()
            logger.info(f"[Identity Engine] Step 2: Created {self.stats.total_anchors} anchors")
            
            # Check for cancellation after anchor creation
            self.check_cancellation()
            
            # Step 3: Primary Anchor Selection
            self._select_primary_anchors()
            logger.info(f"[Identity Engine] Step 3: Selected primary evidence")
            
            # Check for cancellation after primary selection
            self.check_cancellation()
            
            # Step 4: Semantic Enrichment (if available)
            self._enrich_semantic_data()
            if self.semantic_mapper:
                logger.info(f"[Identity Engine] Step 4: Applied semantic enrichment")
            
            # Check for cancellation after semantic enrichment
            self.check_cancellation()
            
            # Step 5: Apply Weighted Scoring (if available)
            self._apply_scoring_weights()
            if self.scoring_engine:
                logger.info(f"[Identity Engine] Step 5: Applied weighted scoring")
            
            # Check for cancellation after scoring
            self.check_cancellation()
            
            # Step 6: Generate Final Results
            self._generate_results()
            logger.info(f"[Identity Engine] Step 6: Generated results")
            
            # Calculate final statistics
            self._calculate_final_statistics()
            
            # Print summary of multi-feather identities
            multi_feather_identities = 0
            for identity in self.identities.values():
                feathers = set()
                for evidence in identity.all_evidence:
                    if hasattr(evidence, 'feather_id'):
                        feathers.add(evidence.feather_id)
                if len(feathers) > 1:
                    multi_feather_identities += 1
            
            logger.info(f"[Identity Engine] Identities with evidence from multiple feathers: {multi_feather_identities}")
            
        except Exception as e:
            # Check if this was a cancellation
            if self.is_cancelled():
                logger.info(f"[Identity Engine] [WARN] Correlation cancelled - saving partial results...")
                
                # Generate partial results
                self._generate_results()
                self._calculate_final_statistics()
                
                # Mark as cancelled
                if self.correlation_results:
                    self.correlation_results.status = "Cancelled"
                    self.correlation_results.cancellation_timestamp = datetime.now()
                    self.correlation_results.warnings.append("Execution was cancelled by user")
                    self.correlation_results.warnings.append(f"Partial results saved: {len(self.identities)} identities, {self.stats.total_anchors} anchors")
                
                logger.info(f"[Identity Engine] [OK] Partial results saved: {len(self.identities)} identities")
            else:
                # Re-raise if not a cancellation
                raise
        
        return self.correlation_results
    
    def _extract_and_cluster_identities(self, records: List[Dict[str, Any]]):
        """
        Task 7.2 & 7.3: Extract identities from records and cluster them.
        
        FIXED: Uses ONLY the normalized application name as the identity key
        to ensure records from different feathers with the same application
        are grouped together into the same identity.
        
        IMPROVED: Better per-feather extraction statistics tracking.
        """
        self.identities.clear()
        processed_count = 0
        skipped_no_identity = 0
        
        # Track feather contribution per identity for debugging
        identity_feathers = {}
        
        # IMPROVED: Track extraction success per feather (lightweight)
        feather_extraction_stats = {} # feather_id -> {total, extracted, failed, filtered, artifact_type}
        
        for record in records:
            try:
                # Track which feather this record is from
                feather_id = record.get('feather_id', 'unknown')
                artifact_type = record.get('artifact', 'Unknown')
                
                # Initialize stats for this feather
                if feather_id not in feather_extraction_stats:
                    feather_extraction_stats[feather_id] = {
                        'total': 0,
                        'extracted': 0,
                        'failed': 0,
                        'filtered': 0,
                        'artifact_type': artifact_type
                    }
                
                feather_extraction_stats[feather_id]['total'] += 1
                
                # Extract identity information
                name, path, hash_value, identity_type = self.identity_engine.extract_identity_info(record)
                
                # Check if identity was filtered during extraction
                # The validator tracks filtered identities, so we can check if extraction returned empty values
                pre_extraction_filtered_count = self.identity_engine.identity_validator.filtered_count
                
                # Skip records without sufficient identity information
                if not any([name, path, hash_value]):
                    skipped_no_identity += 1
                    feather_extraction_stats[feather_id]['failed'] += 1
                    
                    # Check if this was due to filtering (validator count increased)
                    post_extraction_filtered_count = self.identity_engine.identity_validator.filtered_count
                    if post_extraction_filtered_count > pre_extraction_filtered_count:
                        feather_extraction_stats[feather_id]['filtered'] += 1
                    
                    continue
                
                # Get the RAW name (before normalization) for display purposes
                raw_name = name if name else (Path(path.replace('\\', '/')).name if path else "Unknown")
                
                # FIXED: Use ONLY the normalized application name as the identity key
                # This ensures records from different feathers with the same app are grouped together
                normalized_name = self.identity_engine.extract_primary_name(name, path)
                identity_key = normalized_name.lower().strip()
                
                # Skip empty identity keys
                if not identity_key:
                    skipped_no_identity += 1
                    feather_extraction_stats[feather_id]['failed'] += 1
                    continue
                
                # Track successful extraction
                feather_extraction_stats[feather_id]['extracted'] += 1
                
                # Get or create identity
                if identity_key not in self.identities:
                    # IMPROVED: Use a clean display name (not fully normalized)
                    # Remove extension and version, but keep readable format with spaces/caps
                    display_name = self._get_display_name(raw_name)
                    
                    # Use display name as primary_name for the identity group
                    # The aggressive normalization is only used for the identity_key
                    identity = Identity(
                        identity_type=identity_type,
                        identity_value=path if path else name,
                        primary_name=display_name, # Clean, readable display name
                        normalized_name=identity_key, # Aggressively normalized for grouping
                        confidence=1.0,
                        match_method="exact"
                    )
                    self.identities[identity_key] = identity
                    identity_feathers[identity_key] = set()
                
                identity = self.identities[identity_key]
                
                # Track which feathers contribute to this identity
                identity_feathers[identity_key].add(feather_id)
                
                # Create evidence row
                evidence = self._create_evidence_row(record, identity)
                
                # Add evidence to identity
                identity.add_evidence(evidence)
                
                processed_count += 1
            except Exception as e:
                if self.debug_mode:
                    logger.info(f"[ERROR] Failed to process record: {e}")
        
        # Log extraction stats per feather with success rate and sample fields for failures
        logger.info(f"\n[Identity Engine] Identity Extraction Summary:")
        logger.info(f" Total Records Processed: {processed_count:,}")
        logger.info(f" Records Skipped (no identity): {skipped_no_identity:,}")
        logger.info(f" Unique Identities Found: {len(self.identities):,}")
        
        # Report filtering statistics with validation details
        # Requirements: 8.7 - Validation logging with counts
        filter_stats = self.identity_engine.identity_validator.get_statistics()
        if filter_stats['total_filtered'] > 0:
            logger.info(f"\n[Identity Engine] Validation: {filter_stats['total_filtered']} invalid identities filtered")
            logger.info(f" Breakdown by reason:")
            for reason, count in sorted(filter_stats['reasons'].items(), key=lambda x: x[1], reverse=True):
                reason_display = {
                    'boolean_string': 'Boolean strings (true/false)',
                    'numeric_value': 'Numeric values (1, 1.0, etc.)',
                    'empty_value': 'Empty values',
                    'whitespace_only': 'Whitespace-only strings',
                    'too_short': 'Too short (< 2 chars)',
                    'no_alphanumeric': 'No alphanumeric characters'
                }.get(reason, reason)
                logger.info(f" • {reason_display}: {count}")
        
        # Calculate validation rate
        # Requirements: 8.7 - Show validation statistics
        total_attempts = processed_count + skipped_no_identity
        valid_count = processed_count
        invalid_count = skipped_no_identity
        validation_rate = (valid_count / total_attempts * 100) if total_attempts > 0 else 0
        
        logger.info(f"\n[Identity Engine] Validation: {valid_count:,} valid, {invalid_count:,} invalid, {skipped_no_identity:,} skipped")
        logger.info(f" Validation rate: {validation_rate:.1f}%")
        
        # Store feather extraction stats in correlation_results for later use
        # Requirements: 7.1, 7.2
        if not hasattr(self.correlation_results, 'feather_extraction_stats'):
            self.correlation_results.feather_extraction_stats = {}
        self.correlation_results.feather_extraction_stats = feather_extraction_stats
        
        logger.info(f"\n[Identity Engine] Extraction Statistics by Feather:")
        feathers_with_issues = []
        
        # Track identities per feather
        identities_per_feather = {} # feather_id -> set of identity_keys
        for identity_key, feather_set in identity_feathers.items():
            for fid in feather_set:
                if fid not in identities_per_feather:
                    identities_per_feather[fid] = set()
                identities_per_feather[fid].add(identity_key)
        
        for fid, stats in sorted(feather_extraction_stats.items(), key=lambda x: x[1]['total'], reverse=True):
            success_rate = (stats['extracted'] / stats['total'] * 100) if stats['total'] > 0 else 0
            status_icon = "[OK]" if success_rate >= 90 else "+" if success_rate >= 50 else "!" if success_rate > 0 else "[FAIL]"
            
            # Get unique identities from this feather
            unique_identities = len(identities_per_feather.get(fid, set()))
            
            logger.info(f" {status_icon} {fid} ({stats['artifact_type']})")
            logger.info(f" Records: {stats['extracted']}/{stats['total']} extracted ({success_rate:.1f}%)")
            logger.info(f" Identities: {unique_identities} unique")
            
            # Show top identities from this feather
            if unique_identities > 0:
                # Count evidence per identity for this feather
                identity_counts = {}
                for identity_key in identities_per_feather.get(fid, set()):
                    if identity_key in self.identities:
                        # Count evidence from this specific feather
                        count = sum(1 for ev in self.identities[identity_key].all_evidence 
                                  if ev.feather_id == fid)
                        identity_counts[identity_key] = count
                
                # Show top 3
                top_identities = sorted(identity_counts.items(), key=lambda x: x[1], reverse=True)[:3]
                if top_identities:
                    top_str = ", ".join([f"{self.identities[k].primary_name} ({v})" for k, v in top_identities])
                    logger.info(f" Top: {top_str}")
            
            # Track feathers with low extraction rates for detailed logging
            if success_rate < 50 and stats['total'] > 0:
                feathers_with_issues.append((fid, stats, success_rate))
        
        # Show cross-feather correlation summary
        logger.info(f"\n[Identity Engine] Cross-Feather Correlations:")
        multi_feather_identities = [(k, v) for k, v in identity_feathers.items() if len(v) > 1]
        multi_feather_identities.sort(key=lambda x: len(x[1]), reverse=True)
        
        if multi_feather_identities:
            for identity_key, feather_set in multi_feather_identities[:10]: # Top 10
                identity = self.identities[identity_key]
                feather_names = [f.split('_')[0] for f in sorted(feather_set)] # Shorten names
                logger.info(f" {identity.primary_name}: Found in {len(feather_set)} feathers ({', '.join(feather_names)})")
        else:
            logger.info(f" No identities found across multiple feathers")
        
        # Show sample fields for feathers with low extraction rates
        if feathers_with_issues:
            logger.info(f"\n[Identity Engine] [WARN] Feathers with Low Extraction Rates:")
            sample_records_by_feather = {}
            for record in records[:1000]: # Check first 1000 records for samples
                fid = record.get('feather_id', 'unknown')
                if fid not in sample_records_by_feather:
                    sample_records_by_feather[fid] = record
            
            for fid, stats, rate in feathers_with_issues:
                logger.info(f" ! {fid} ({stats['artifact_type']}): {rate:.1f}% extraction rate")
                if fid in sample_records_by_feather:
                    sample = sample_records_by_feather[fid]
                    # Show field names and sample values
                    fields_preview = []
                    for key, value in list(sample.items())[:8]:
                        if key not in ('feather_id', 'artifact', 'table', 'row_id'):
                            val_str = str(value)[:25] if value else 'None'
                            fields_preview.append(f"{key}={val_str}")
                    logger.info(f" Available fields: {', '.join(fields_preview)}")
                    logger.info(f" Suggestion: Add artifact-specific field mapping or check field names")
        
        # Log identity-feather mapping for debugging
        multi_feather_count = sum(1 for feathers in identity_feathers.values() if len(feathers) > 1)
        logger.info(f"\n[Identity Engine] Identities with multiple feathers: {multi_feather_count}/{len(self.identities)}")
        
        # Show top identities with multiple feathers (limit to 5)
        if multi_feather_count > 0:
            logger.info(f"[Identity Engine] Top multi-feather identities:")
            count = 0
            for identity_key, feathers in sorted(identity_feathers.items(), 
                                                  key=lambda x: len(x[1]), 
                                                  reverse=True):
                if len(feathers) > 1:
                    logger.info(f" - {identity_key}: {', '.join(sorted(feathers))}")
                    count += 1
                    if count >= 5:
                        break
        
        if skipped_no_identity > 0:
            logger.info(f"[Identity Engine] Skipped {skipped_no_identity} records with no identity info")
        
        self.stats.total_identities = len(self.identities)
        self.stats.total_evidence = processed_count
    
    def _create_evidence_row(self, record: Dict[str, Any], identity: Identity) -> EvidenceRow:
        """
        Create an EvidenceRow from a forensic record.
        
        Args:
            record: Original forensic record
            identity: Identity this evidence belongs to
        
        Returns:
            EvidenceRow with enhanced fields
        """
        # Extract basic fields
        artifact = record.get('artifact', 'Unknown')
        table = record.get('table', 'unknown_table')
        row_id = record.get('row_id', 0)
        
        # Extract timestamp using multiple field patterns. Read the
        # record's source_timezone tag (set at load time by the engine
        # adapter); falls back to "UTC" for records loaded by paths that
        # don't tag (preserves legacy behavior).
        source_tz = record.get('_source_timezone', 'UTC')
        timestamp = None

        # First try the 'timestamp' field directly
        timestamp_field = record.get('timestamp')
        if timestamp_field:
            timestamp = self._parse_timestamp_value(timestamp_field, source_tz)

        # If no timestamp found, try artifact-specific timestamp fields
        if timestamp is None:
            for field_pattern in self.identity_engine.timestamp_field_patterns:
                if field_pattern in record and record[field_pattern]:
                    timestamp = self._parse_timestamp_value(record[field_pattern], source_tz)
                    if timestamp:
                        break
                # Also try case-insensitive match
                for key in record.keys():
                    if key.lower() == field_pattern.lower() and record[key]:
                        timestamp = self._parse_timestamp_value(record[key], source_tz)
                        if timestamp:
                            break
                if timestamp:
                    break
        
        # Determine if evidence has anchor (has timestamp)
        has_anchor = timestamp is not None
        
        # Create evidence row
        evidence = EvidenceRow(
            artifact=artifact,
            table=table,
            row_id=row_id,
            timestamp=timestamp,
            semantic=record.copy(), # Store original semantic data
            feather_id=record.get('feather_id', f"{artifact}_{row_id}"),
            anchor_id=None, # Will be set during anchor clustering
            is_primary=False, # Will be determined during anchor selection
            has_anchor=has_anchor,
            role="secondary", # Default role, will be updated
            match_reason="identity_extraction",
            match_method="exact",
            similarity_score=1.0,
            confidence=1.0,
            original_data=record.copy(),
            semantic_data={} # Will be populated during semantic enrichment
        )
        
        # Apply semantic mapping if available
        if self.semantic_mapper:
            try:
                semantic_data = self.semantic_mapper.map_record(record, artifact, table)
                if semantic_data:
                    evidence.semantic_data = semantic_data
                    if self.debug_mode:
                        logger.info(f"[DEBUG] Applied semantic mapping: {semantic_data.get('category', 'unknown')}")
            except Exception as e:
                if self.debug_mode:
                    logger.info(f"[DEBUG] Semantic mapping failed: {e}")
        
        return evidence
    
    def _to_naive_utc(self, dt: datetime, source_timezone: str = "UTC") -> datetime:
        """Convert a possibly-naive datetime to naive UTC.

        If dt is naive and source_timezone != "UTC", attach the source tz
        before converting; otherwise treat naive as UTC (legacy behavior).
        If dt is aware, convert to UTC and strip tzinfo. Result is always
        naive-UTC so downstream comparison stays consistent."""
        if dt.tzinfo is None:
            if not source_timezone or source_timezone == "UTC":
                return dt
            try:
                from zoneinfo import ZoneInfo
                dt = dt.replace(tzinfo=ZoneInfo(source_timezone))
            except Exception:
                # Unknown tz — fall back to legacy "assume UTC" behavior
                return dt
        from datetime import timezone as _tz
        return dt.astimezone(_tz.utc).replace(tzinfo=None)

    def _parse_timestamp_value(self, value: Any, source_timezone: str = "UTC") -> Optional[datetime]:
        """
        Parse a timestamp value from various formats.

        Always returns timezone-naive UTC datetime so downstream comparison
        works regardless of how the source encoded the time. Naive strings
        are localized using `source_timezone` (default "UTC" — legacy behavior).
        """
        if value is None:
            return None

        if isinstance(value, datetime):
            return self._to_naive_utc(value, source_timezone)

        timestamp_str = str(value).strip()
        if not timestamp_str or timestamp_str.lower() in ('none', 'null', 'n/a', ''):
            return None

        # Try ISO format first
        try:
            parsed = datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))
            return self._to_naive_utc(parsed, source_timezone)
        except Exception:
            pass

        # Try common formats
        formats = [
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y/%m/%d %H:%M:%S",
            "%d/%m/%Y %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%dT%H:%M:%S.%f",
            "%Y-%m-%d",
        ]

        for fmt in formats:
            try:
                parsed = datetime.strptime(timestamp_str, fmt)
                if 1970 <= parsed.year <= 2100:
                    return self._to_naive_utc(parsed, source_timezone)
            except Exception:
                continue

        # Try numeric timestamps. Unix epoch is tz-agnostic so we anchor at
        # UTC explicitly — `datetime.fromtimestamp(x)` without `tz=` returns
        # the *machine's local* time, which was a bug for analysts running
        # the engine in non-UTC environments.
        try:
            from datetime import timezone as _tz
            numeric_value = float(timestamp_str)
            if numeric_value > 10000000000000: # Windows FILETIME
                unix_timestamp = (numeric_value - 116444736000000000) / 10000000
                parsed = datetime.fromtimestamp(unix_timestamp, tz=_tz.utc)
            elif numeric_value > 10000000000: # Milliseconds
                parsed = datetime.fromtimestamp(numeric_value / 1000, tz=_tz.utc)
            elif numeric_value > 0: # Seconds
                parsed = datetime.fromtimestamp(numeric_value, tz=_tz.utc)
            else:
                return None

            if 1970 <= parsed.year <= 2100:
                return parsed.replace(tzinfo=None)
        except Exception:
            pass

        return None
    
    def _create_temporal_anchors(self):
        """
        Task 7.4: Create temporal anchors by clustering timestamped evidence.
        
        IMPROVED APPROACH: Cluster ALL evidence by time windows FIRST, then group by identity.
        This ensures anchors contain evidence from multiple feathers when they occur
        within the same time window.
        """
        logger.info(f"[Identity Engine] Creating temporal anchors with {self.time_window_minutes} minute window")
        
        try:
            # Step 1: Collect ALL timestamped evidence across ALL identities
            all_timestamped_evidence = []
            identity_map = {} # evidence_id -> identity
            
            for identity in self.identities.values():
                for evidence in identity.all_evidence:
                    if evidence.timestamp is not None:
                        # Ensure timestamp is timezone-naive for consistent comparison
                        try:
                            if hasattr(evidence.timestamp, 'tzinfo') and evidence.timestamp.tzinfo is not None:
                                # Create new timezone-naive datetime
                                evidence.timestamp = evidence.timestamp.replace(tzinfo=None)
                            # Verify it's a valid datetime object
                            if not isinstance(evidence.timestamp, datetime):
                                logger.info(f"[Identity Engine] Warning: Invalid timestamp type {type(evidence.timestamp)}, skipping")
                                evidence.role = "supporting"
                                evidence.has_anchor = False
                                continue
                        except Exception as e:
                            logger.info(f"[Identity Engine] Warning: Failed to normalize timestamp ({e}), skipping")
                            evidence.role = "supporting"
                            evidence.has_anchor = False
                            continue
                        
                        # Create a unique ID for this evidence
                        evidence_id = id(evidence)
                        all_timestamped_evidence.append(evidence)
                        identity_map[evidence_id] = identity
                    else:
                        # Mark non-timestamped evidence as supporting
                        evidence.role = "supporting"
                        evidence.has_anchor = False
            
            if not all_timestamped_evidence:
                logger.info(f"[Identity Engine] No timestamped evidence found")
                self.stats.total_anchors = 0
                return
            
            # Step 2: Sort ALL evidence by timestamp (with safety check)
            try:
                all_timestamped_evidence.sort(key=lambda e: e.timestamp)
            except TypeError as sort_error:
                logger.info(f"[Identity Engine] Warning: Sort failed ({sort_error}), filtering invalid timestamps")
                # Filter out any problematic timestamps
                valid_evidence = []
                for evidence in all_timestamped_evidence:
                    try:
                        # Test if timestamp is comparable
                        _ = evidence.timestamp < datetime.now()
                        valid_evidence.append(evidence)
                    except Exception as e:
                        logger.info(f"[Identity Engine] Removing evidence with incomparable timestamp: {type(evidence.timestamp)}")
                        evidence.role = "supporting"
                        evidence.has_anchor = False
                
                all_timestamped_evidence = valid_evidence
                if not all_timestamped_evidence:
                    logger.info(f"[Identity Engine] No valid timestamped evidence after filtering")
                    self.stats.total_anchors = 0
                    return
                
                # Try sorting again
                all_timestamped_evidence.sort(key=lambda e: e.timestamp)
                # Filter out any remaining problematic timestamps
                all_timestamped_evidence = [e for e in all_timestamped_evidence 
                                           if e.timestamp is not None and isinstance(e.timestamp, datetime)]
                all_timestamped_evidence.sort(key=lambda e: e.timestamp)
            
            logger.info(f"[Identity Engine] Clustering {len(all_timestamped_evidence)} timestamped records")
            
            # Step 3: Create time-based clusters (global time windows)
            time_clusters = []
            current_cluster = []
            cluster_start_time = None
            
            for evidence in all_timestamped_evidence:
                if not current_cluster:
                    # Start new cluster
                    current_cluster = [evidence]
                    cluster_start_time = evidence.timestamp
                else:
                    # Check if evidence fits in current cluster's time window
                    try:
                        time_diff = (evidence.timestamp - cluster_start_time).total_seconds() / 60.0
                    except TypeError:
                        # Skip this evidence if timestamp comparison fails
                        continue
                    
                    if time_diff <= self.time_window_minutes:
                        # Add to current cluster
                        current_cluster.append(evidence)
                    else:
                        # Save current cluster and start new one
                        if current_cluster:
                            time_clusters.append(current_cluster)
                        current_cluster = [evidence]
                        cluster_start_time = evidence.timestamp
            
            # Don't forget the last cluster
            if current_cluster:
                time_clusters.append(current_cluster)
            
            logger.info(f"[Identity Engine] Created {len(time_clusters)} time clusters")
            
        except Exception as e:
            logger.info(f"[Identity Engine] ERROR in temporal anchor creation: {type(e).__name__}: {str(e)}")
            import traceback
            traceback.print_exc()
            self.stats.total_anchors = 0
            return
        
        # Step 4: Within each time cluster, group by identity and create anchors
        total_anchors = 0
        multi_feather_anchors = 0
        
        for cluster in time_clusters:
            # Group evidence in this cluster by identity
            identity_groups = {}
            for evidence in cluster:
                evidence_id = id(evidence)
                identity = identity_map.get(evidence_id)
                if identity:
                    if identity.identity_id not in identity_groups:
                        identity_groups[identity.identity_id] = {
                            'identity': identity,
                            'evidence': []
                        }
                    identity_groups[identity.identity_id]['evidence'].append(evidence)
            
            # Create an anchor for each identity in this time cluster
            for identity_id, group in identity_groups.items():
                identity = group['identity']
                evidence_list = group['evidence']
                
                if not evidence_list:
                    continue
                
                # Sort evidence by timestamp within the group
                evidence_list.sort(key=lambda e: e.timestamp)
                
                # Create anchor
                anchor = Anchor(
                    identity_id=identity_id,
                    start_time=evidence_list[0].timestamp,
                    end_time=evidence_list[-1].timestamp
                )
                
                # Add all evidence to anchor
                feathers_in_anchor = set()
                for evidence in evidence_list:
                    anchor.add_evidence(evidence)
                    evidence.anchor_id = anchor.anchor_id
                    if hasattr(evidence, 'feather_id'):
                        feathers_in_anchor.add(evidence.feather_id)
                
                # Store feathers in anchor
                anchor.feather_ids = list(feathers_in_anchor)
                if len(feathers_in_anchor) > 1:
                    multi_feather_anchors += 1
                
                # Add anchor to identity
                identity.anchors.append(anchor)
                identity.total_anchors = len(identity.anchors)
                total_anchors += 1
        
        self.stats.total_anchors = total_anchors
        
        logger.info(f"[Identity Engine] Created {total_anchors} anchors, {multi_feather_anchors} with multiple feathers ({multi_feather_anchors * 100 // max(total_anchors, 1)}%)")
    
    def _cluster_evidence_by_time(self, evidence_list: List[EvidenceRow], identity_id: str) -> List[Anchor]:
        """
        Cluster evidence by time windows to create anchors.
        
        Args:
            evidence_list: Sorted list of timestamped evidence
            identity_id: ID of the identity this evidence belongs to
        
        Returns:
            List of Anchor objects
        """
        if not evidence_list:
            return []
        
        anchors = []
        current_anchor = None
        
        for evidence in evidence_list:
            if current_anchor is None:
                # Start new anchor
                current_anchor = Anchor(
                    identity_id=identity_id,
                    start_time=evidence.timestamp,
                    end_time=evidence.timestamp
                )
                current_anchor.add_evidence(evidence)
            else:
                # Check if evidence fits in current anchor's time window
                time_diff = (evidence.timestamp - current_anchor.end_time).total_seconds() / 60.0
                
                if time_diff <= self.time_window_minutes:
                    # Add to current anchor
                    current_anchor.add_evidence(evidence)
                else:
                    # Close current anchor and start new one
                    anchors.append(current_anchor)
                    current_anchor = Anchor(
                        identity_id=identity_id,
                        start_time=evidence.timestamp,
                        end_time=evidence.timestamp
                    )
                    current_anchor.add_evidence(evidence)
        
        # Add final anchor
        if current_anchor:
            anchors.append(current_anchor)
        
        return anchors
    
    def _select_primary_anchors(self):
        """
        Task 7.5: Select primary evidence within each anchor.
        Determines which evidence is primary vs secondary within each anchor.
        """
        primary_count = 0
        secondary_count = 0
        
        for identity in self.identities.values():
            for anchor in identity.anchors:
                if not anchor.rows:
                    continue
                
                # Select primary evidence (earliest timestamp with highest priority artifact)
                primary_evidence = self._select_primary_evidence(anchor.rows)
                
                # Mark evidence roles
                for evidence in anchor.rows:
                    if evidence == primary_evidence:
                        evidence.role = "primary"
                        evidence.is_primary = True
                        primary_count += 1
                    else:
                        evidence.role = "secondary"
                        evidence.is_primary = False
                        secondary_count += 1
                
                # Update anchor metadata
                anchor.primary_artifact = primary_evidence.artifact
                anchor.primary_row_id = primary_evidence.row_id
        
        # Update statistics
        self.stats.evidence_by_role["primary"] = primary_count
        self.stats.evidence_by_role["secondary"] = secondary_count
        
        # Count supporting evidence
        supporting_count = 0
        for identity in self.identities.values():
            supporting_count += len([e for e in identity.all_evidence if e.role == "supporting"])
        self.stats.evidence_by_role["supporting"] = supporting_count
        
        self.stats.evidence_with_anchors = primary_count + secondary_count
        self.stats.evidence_without_anchors = supporting_count
    
    def _select_primary_evidence(self, evidence_list: List[EvidenceRow]) -> EvidenceRow:
        """
        Select the primary evidence from a list of evidence in an anchor.
        
        Priority order:
        1. Prefetch (execution evidence)
        2. Event Logs (system events)
        3. Registry (persistence)
        4. Other artifacts
        5. Earliest timestamp as tiebreaker
        
        Args:
            evidence_list: List of evidence to choose from
        
        Returns:
            Primary evidence row
        """
        if len(evidence_list) == 1:
            return evidence_list[0]
        
        # Define artifact priority (higher = more primary)
        artifact_priority = {
            'prefetch': 100,
            'srum': 90,
            'amcache': 85,
            'shimcache': 80,
            'security_logs': 75,
            'system_logs': 70,
            'application_logs': 65,
            'registry': 60,
            'mft': 55,
            'usn_journal': 50,
            'browser_history': 45,
            'lnk_files': 40
        }
        
        # Sort by priority, then by timestamp
        def priority_key(evidence):
            artifact_name = evidence.artifact.lower()
            priority = artifact_priority.get(artifact_name, 0)
            timestamp = evidence.timestamp or datetime.min
            return (priority, timestamp)
        
        sorted_evidence = sorted(evidence_list, key=priority_key, reverse=True)
        return sorted_evidence[0]
    
    def _generate_results(self):
        """
        Task 7.7: Generate final correlation results.
        Packages all identities, anchors, and evidence into final results.
        """
        # Add all identities to results
        for identity in self.identities.values():
            self.correlation_results.add_identity(identity)
        
        # Update artifacts processed
        artifacts = set()
        for identity in self.identities.values():
            artifacts.update(identity.artifacts_involved)
        self.stats.artifacts_processed = list(artifacts)
        
        # Update identity type breakdown
        for identity in self.identities.values():
            if identity.identity_type not in self.stats.identities_by_type:
                self.stats.identities_by_type[identity.identity_type] = 0
            self.stats.identities_by_type[identity.identity_type] += 1
    
    def _apply_scoring_weights(self, wing_config: Optional[Any] = None):
        """
        Apply weighted scoring to anchors if scoring engine is available.
        
        Calculates match scores based on:
        - Feather weights (tier-based scoring)
        - Evidence quality (primary vs secondary)
        - Temporal clustering quality
        - Cross-feather correlation strength
        
        Args:
            wing_config: Optional wing configuration with scoring weights
        """
        if not self.scoring_engine:
            if self.debug_mode:
                logger.info("[DEBUG] No scoring engine available, skipping weighted scoring")
            return
        
        scored_anchors = 0
        
        for identity in self.identities.values():
            for anchor in identity.anchors:
                try:
                    # Prepare anchor data for scoring
                    anchor_data = {
                        'feather_ids': getattr(anchor, 'feather_ids', []),
                        'evidence_count': anchor.evidence_count,
                        'primary_count': anchor.primary_count,
                        'secondary_count': anchor.secondary_count,
                        'duration_minutes': anchor.duration_minutes,
                        'artifacts': [e.artifact for e in anchor.rows]
                    }
                    
                    # Calculate weighted score
                    score_result = self.scoring_engine.calculate_anchor_score(
                        anchor_data, 
                        wing_config
                    )
                    
                    # Store score in anchor metadata
                    if score_result:
                        anchor.metadata['weighted_score'] = score_result.get('score', 0.0)
                        anchor.metadata['score_breakdown'] = score_result.get('breakdown', {})
                        anchor.metadata['score_tier'] = score_result.get('tier', 'unknown')
                        anchor.confidence = score_result.get('confidence', anchor.confidence)
                        scored_anchors += 1
                        
                        if self.debug_mode:
                            logger.info(f"[DEBUG] Scored anchor {anchor.anchor_id}: {score_result.get('score', 0.0):.2f}")
                
                except Exception as e:
                    if self.debug_mode:
                        logger.info(f"[DEBUG] Failed to score anchor {anchor.anchor_id}: {e}")
        
        if scored_anchors > 0:
            logger.info(f"[Identity Engine] Applied weighted scoring to {scored_anchors} anchors")
    
    def _enrich_semantic_data(self):
        """
        Enrich all evidence with semantic mappings if semantic mapper is available.
        Also applies semantic rules for identity-level semantic results.
        
        This method processes evidence that wasn't enriched during initial creation,
        updates anchor semantic summaries, and evaluates semantic rules.
        """
        if not self.semantic_mapper:
            if self.debug_mode:
                logger.info("[DEBUG] No semantic mapper available, skipping semantic enrichment")
        
        enriched_count = 0
        
        for identity in self.identities.values():
            # Enrich evidence that doesn't have semantic data yet
            for evidence in identity.all_evidence:
                if not evidence.semantic_data and self.semantic_mapper:
                    try:
                        semantic_data = self.semantic_mapper.map_record(
                            evidence.original_data,
                            evidence.artifact,
                            evidence.table
                        )
                        if semantic_data:
                            evidence.semantic_data = semantic_data
                            enriched_count += 1
                    except Exception as e:
                        if self.debug_mode:
                            logger.info(f"[DEBUG] Failed to enrich evidence: {e}")
            
            # Create semantic summaries for anchors
            for anchor in identity.anchors:
                try:
                    # Aggregate semantic data from all evidence in anchor
                    categories = set()
                    meanings = set()
                    severities = []
                    
                    for evidence in anchor.rows:
                        if evidence.semantic_data:
                            if 'category' in evidence.semantic_data:
                                categories.add(evidence.semantic_data['category'])
                            if 'meaning' in evidence.semantic_data:
                                meanings.add(evidence.semantic_data['meaning'])
                            if 'severity' in evidence.semantic_data:
                                severities.append(evidence.semantic_data['severity'])
                    
                    # Store summary in anchor
                    anchor.semantic_summary = {
                        'categories': list(categories),
                        'meanings': list(meanings),
                        'max_severity': max(severities) if severities else 'low',
                        'evidence_with_semantics': sum(1 for e in anchor.rows if e.semantic_data)
                    }
                    
                except Exception as e:
                    if self.debug_mode:
                        logger.info(f"[DEBUG] Failed to create semantic summary for anchor: {e}")
        
        if enriched_count > 0:
            logger.info(f"[Identity Engine] Enriched {enriched_count} evidence records with semantic data")
        
        # Apply semantic rules for identity-level results
        self._apply_semantic_rules()
    
    def _apply_semantic_rules(self):
        """
        Apply semantic rules to all identities for identity-level semantic results.
        
        This evaluates advanced semantic rules (with AND/OR logic, wildcards, etc.)
        against each identity and stores the results in the identity data.
        """
        if not self.semantic_rule_evaluator:
            if self.debug_mode:
                logger.info("[DEBUG] No semantic rule evaluator available, skipping rule evaluation")
            return
        
        # Reset evaluator statistics
        self.semantic_rule_evaluator.reset_statistics()
        
        identities_with_results = 0
        total_matches = 0
        
        for identity_key, identity in self.identities.items():
            try:
                # Build identity data dict for evaluation
                identity_data = self._build_identity_data_for_evaluation(identity)
                
                # Evaluate semantic rules
                results = self.semantic_rule_evaluator.evaluate_identity(
                    identity_data,
                    wing_id=self.wing_id,
                    pipeline_id=self.pipeline_id,
                    wing_rules=self.wing_semantic_rules
                )
                
                if results:
                    identities_with_results += 1
                    total_matches += len(results)
                    
                    # Store results in identity
                    if not hasattr(identity, 'semantic_rule_results'):
                        identity.semantic_rule_results = []
                    identity.semantic_rule_results = [r.to_dict() for r in results]
                    
                    # Also update anchor semantic_data with rule results
                    for anchor in identity.anchors:
                        if not hasattr(anchor, 'semantic_data') or anchor.semantic_data is None:
                            anchor.semantic_data = {}
                        
                        # Add rule results to anchor semantic_data
                        anchor.semantic_data['identity_semantic_results'] = [r.to_dict() for r in results]
                        
                        # Set primary semantic value from first result
                        if results:
                            anchor.semantic_data['semantic_value'] = results[0].semantic_value
                            anchor.semantic_data['rule_name'] = results[0].rule_name
                    
                    if self.debug_mode:
                        logger.info(f"[DEBUG] Identity '{identity_key}' matched {len(results)} semantic rules")
                        
            except Exception as e:
                if self.debug_mode:
                    logger.info(f"[DEBUG] Failed to evaluate semantic rules for identity '{identity_key}': {e}")
        
        # Log summary
        stats = self.semantic_rule_evaluator.get_statistics()
        if stats.rules_matched > 0:
            logger.info(f"[Identity Engine] Applied semantic rules: {identities_with_results} identities matched {total_matches} rules")
            if self.debug_mode:
                logger.info(f"[DEBUG] Semantic rule stats: {stats.to_dict()}")
    
    def _build_identity_data_for_evaluation(self, identity: Identity) -> Dict[str, Any]:
        """
        Build identity data dictionary for semantic rule evaluation.
        
        Args:
            identity: Identity object
            
        Returns:
            Dictionary with identity data suitable for rule evaluation
        """
        identity_data = {
            'identity_key': identity.identity_key,
            'identity_type': identity.identity_type,
            'anchors': [],
            'evidence': [],
            'feather_records': {}
        }
        
        # Add anchor data
        for anchor in identity.anchors:
            anchor_dict = {
                'anchor_id': anchor.anchor_id,
                'start_time': str(anchor.start_time) if anchor.start_time else None,
                'end_time': str(anchor.end_time) if anchor.end_time else None,
                'feather_id': anchor.primary_feather_id if hasattr(anchor, 'primary_feather_id') else None,
                'evidence_rows': []
            }
            
            # Add evidence rows
            for evidence in anchor.rows:
                evidence_dict = {
                    'feather_id': evidence.feather_id,
                    'artifact': evidence.artifact,
                    'data': evidence.original_data or {}
                }
                anchor_dict['evidence_rows'].append(evidence_dict)
                
                # Also add to feather_records for direct access
                if evidence.feather_id and evidence.feather_id not in identity_data['feather_records']:
                    identity_data['feather_records'][evidence.feather_id] = evidence.original_data or {}
            
            identity_data['anchors'].append(anchor_dict)
        
        # Add all evidence
        for evidence in identity.all_evidence:
            evidence_dict = {
                'feather_id': evidence.feather_id,
                'artifact': evidence.artifact,
                'data': evidence.original_data or {}
            }
            identity_data['evidence'].append(evidence_dict)
            
            # Also add to feather_records
            if evidence.feather_id and evidence.feather_id not in identity_data['feather_records']:
                identity_data['feather_records'][evidence.feather_id] = evidence.original_data or {}
        
        return identity_data
    
    def set_execution_context(self, wing_id: Optional[str] = None,
                              pipeline_id: Optional[str] = None,
                              wing_semantic_rules: Optional[List[Dict]] = None):
        """
        Set execution context for semantic rule evaluation.
        
        Args:
            wing_id: Wing ID for wing-specific rules
            pipeline_id: Pipeline ID for pipeline-specific rules
            wing_semantic_rules: Wing-specific semantic rules from WingConfig
        """
        self.wing_id = wing_id
        self.pipeline_id = pipeline_id
        self.wing_semantic_rules = wing_semantic_rules or []
        
        # Clear rule cache when context changes
        if self.semantic_rule_evaluator:
            self.semantic_rule_evaluator.clear_cache()
    
    def _calculate_final_statistics(self):
        """
        Calculate final performance and quality statistics.
        """
        if self.start_time:
            duration = (datetime.now() - self.start_time).total_seconds()
            self.stats.execution_duration_seconds = duration
            if duration > 0:
                self.stats.records_per_second = self.stats.total_evidence / duration
        
        # Calculate and log total feather data size
        total_feather_data_size = 0
        if self.identities:
            import json
            for identity in self.identities.values():
                for evidence in identity.all_evidence:
                    if hasattr(evidence, 'original_data') and evidence.original_data:
                        try:
                            evidence_json = json.dumps(evidence.original_data)
                            total_feather_data_size += len(evidence_json.encode('utf-8'))
                        except Exception as e:
                            pass # Skip if data can't be serialized
            
            # Log feather data size
            size_mb = total_feather_data_size / (1024 * 1024)
            if size_mb > 100:
                logger.info(f"[Identity Engine] [WARN] Large feather data size: {size_mb:.2f} MB")
                if self.correlation_results:
                    self.correlation_results.warnings.append(f"Large feather data size: {size_mb:.2f} MB")
            elif self.debug_mode:
                logger.info(f"[Identity Engine] Total feather data size: {size_mb:.2f} MB")
        
        # Update correlation results with final statistics
        self.correlation_results.statistics = self.stats


class CorrelationExecutor:
    """
    High-level executor for identity-based correlation.
    Provides a simple interface for running correlation on forensic data.
    """
    
    def __init__(self, time_window_minutes: int = 180, debug_mode: bool = False):
        """
        Initialize correlation executor.
        
        Args:
            time_window_minutes: Time window for anchor clustering (default 180 minutes)
            debug_mode: Enable debug logging
        """
        self.engine = IdentityBasedCorrelationEngine(
            time_window_minutes=time_window_minutes,
            debug_mode=debug_mode
        )
    
    def execute_correlation(self, records: List[Dict[str, Any]], 
                          wing_name: str = "Unknown Wing",
                          wing_id: str = "unknown") -> CorrelationResults:
        """
        Execute identity-based correlation on forensic records.
        
        Args:
            records: List of forensic records to correlate
            wing_name: Name of the Wing being processed
            wing_id: ID of the Wing being processed
        
        Returns:
            CorrelationResults with all identities and statistics
        """
        return self.engine.correlate_records(records, wing_name, wing_id)
    
    def get_statistics(self) -> Optional[CorrelationStatistics]:
        """Get correlation statistics from last execution."""
        if self.engine.correlation_results:
            return self.engine.correlation_results.statistics
        return None


# Convenience function for simple correlation
def correlate_forensic_records(records: List[Dict[str, Any]], 
                             time_window_minutes: int = 180,
                             wing_name: str = "Unknown Wing",
                             wing_id: str = "unknown",
                             debug_mode: bool = False) -> CorrelationResults:
    """
    Convenience function to correlate forensic records.
    
    Args:
        records: List of forensic records to correlate
        time_window_minutes: Time window for anchor clustering (default 180 minutes)
        wing_name: Name of the Wing being processed
        wing_id: ID of the Wing being processed
        debug_mode: Enable debug logging
    
    Returns:
        CorrelationResults with all identities and statistics
    """
    executor = CorrelationExecutor(time_window_minutes, debug_mode)
    return executor.execute_correlation(records, wing_name, wing_id)



# ============================================================================
# Adapter for BaseCorrelationEngine Interface
# ============================================================================

class IdentityBasedEngineAdapter:
    """
    Adapter that wraps IdentityBasedCorrelationEngine to support BaseCorrelationEngine interface.
    
    This adapter:
    1. Inherits from BaseCorrelationEngine
    2. Supports FilterConfig for time period and identity filtering
    3. Wraps the existing IdentityBasedCorrelationEngine
    4. Provides standardized execute() interface
    
    Example:
        from .base_engine import FilterConfig
        
        engine = IdentityBasedEngineAdapter(
            config=pipeline_config,
            filters=FilterConfig(
                time_period_start=datetime(2024, 1, 1),
                identity_filters=["chrome.exe", "*.dll"]
            )
        )
        result = engine.execute([wing])
    """
    
    def __init__(self, config: Any, filters: Optional['FilterConfig'] = None, 
                 time_window_minutes: int = 180, debug_mode: bool = False,
                 scoring_integration: Optional['IScoringIntegration'] = None,
                 mapping_integration: Optional['ISemanticMappingIntegration'] = None):
        """
        Initialize Identity-Based Engine Adapter.
        
        Args:
            config: Pipeline configuration object
            filters: Optional filter configuration
            time_window_minutes: Time window for anchor clustering (default 180 minutes)
            debug_mode: Enable debug logging
            scoring_integration: Optional scoring integration (for dependency injection)
            mapping_integration: Optional semantic mapping integration (for dependency injection)
        """
        # Import here to avoid circular dependency
        from .base_engine import BaseCorrelationEngine, EngineMetadata, FilterConfig

        # Store configuration
        self.config = config
        self.filters = filters or FilterConfig()
        self.debug_mode = debug_mode

        # Per-feather source_timezone lookup, used at record-load time to
        # tag rows so _parse_timestamp_value can localize naive strings
        # correctly. Same shape as TimeWindowScanningEngine's lookup.
        self._feather_tz_map = self._build_feather_tz_map(
            getattr(config, 'feather_configs', None)
        )
        
        # Get or create integrations
        if scoring_integration is None:
            from ..integration.weighted_scoring_integration import WeightedScoringIntegration
            scoring_integration = WeightedScoringIntegration(getattr(config, 'config_manager', None))
        
        if mapping_integration is None:
            from ..integration.semantic_mapping_integration import SemanticMappingIntegration
            mapping_integration = SemanticMappingIntegration(getattr(config, 'config_manager', None))
        
        # Create internal identity engine with injected integrations
        self.engine = IdentityBasedCorrelationEngine(
            time_window_minutes=time_window_minutes,
            debug_mode=debug_mode,
            semantic_mapper=mapping_integration,
            scoring_engine=scoring_integration
        )
        
        # Store last result
        self.last_result = None
        
        # Progress listener (for GUI updates)
        self.progress_listener = None
        
        # Streaming support - output directory and execution ID for database streaming
        self._output_dir = None
        self._execution_id = None

    @staticmethod
    def _build_feather_tz_map(feather_configs) -> Dict[str, str]:
        """Build a feather-identifier -> source_timezone map from a list of
        FeatherConfigs. Mirrors TimeWindowScanningEngine._build_feather_tz_map
        so both engines look up source_timezone the same way (config_name +
        feather_name + lowercase variants). Returns {} when no configs are
        available (e.g., engine constructed with a non-PipelineConfig)."""
        tz_map: Dict[str, str] = {}
        for fc in feather_configs or []:
            tz = getattr(fc, 'source_timezone', 'UTC') or 'UTC'
            for key in (
                getattr(fc, 'config_name', '') or '',
                getattr(fc, 'feather_name', '') or '',
            ):
                if not key:
                    continue
                tz_map[key] = tz
                tz_map[key.lower()] = tz
        return tz_map

    def set_output_directory(self, output_dir: str, execution_id: int = None):
        """
        Set output directory for streaming results to database.
        
        Args:
            output_dir: Directory where correlation_results.db will be created
            execution_id: Optional execution ID for database records
        """
        self._output_dir = output_dir
        self._execution_id = execution_id

    def build_file_links(self, artifacts_dir: Optional[str] = None, rules=None, cancel=None,
                         progress=None):
        """The case's file and program links (round CE48-ID: "the
        correlation agent works the Identity engine of the file or apps
        interaction") into this run's correlation_results.db: proven links
        stored with their link_kind, the run windows and changes nearby
        links are computed from (engine/file_links.py). The pipeline calls
        it after the Wings, when the case's Target_Artifacts folder is
        known. A re-run adds only new rows. `progress(done, total)` hears
        the rows read (D152-CEBAR3)."""
        from .file_links import build_for_engine
        return build_for_engine(self, artifacts_dir, rules=rules, cancel=cancel, progress=progress)

    def register_progress_listener(self, listener):
        """
        Register a progress listener for GUI updates.
        
        Args:
            listener: Callable that receives progress events
        """
        self.progress_listener = listener
    
    @property
    def metadata(self):
        """Get engine metadata"""
        from .base_engine import EngineMetadata
        
        return EngineMetadata(
            name="Identity-Based Correlation",
            version="2.0.0",
            description="Identity-first clustering with temporal anchors",
            complexity="O(N log N)",
            best_for=[
                "Large datasets (>1,000 records)",
                "Production environments",
                "Identity tracking",
                "Performance-critical analysis",
                "Relationship mapping"
            ],
            supports_identity_filter=True
        )
    
    def execute(self, wing_configs: List[Any]) -> Dict[str, Any]:
        """
        Execute correlation with time period AND identity filtering.
        
        Args:
            wing_configs: List of Wing configuration objects
            
        Returns:
            Dictionary containing:
                - 'result': CorrelationResults object
                - 'engine_type': 'identity_based'
                - 'filters_applied': Dictionary of applied filters
        """
        try:
            if not wing_configs:
                raise ValueError("No wing configurations provided")
            
            wing = wing_configs[0]
            logger.info(f"[Identity Engine] Starting execution for wing: {wing.wing_name}")
            
            # Set execution context for semantic rule evaluation
            wing_semantic_rules = getattr(wing, 'semantic_rules', [])
            self.engine.set_execution_context(
                wing_id=wing.wing_id,
                pipeline_id=getattr(wing, 'pipeline_id', None),
                wing_semantic_rules=wing_semantic_rules
            )
            if self.debug_mode:
                logger.info(f"[Identity Engine] Semantic context: wing={wing.wing_id}, rules={len(wing_semantic_rules)}")
            
            # Load records from wing
            logger.info(f"[Identity Engine] Loading records from wing...")
            records = self._load_records_from_wing(wing)
            logger.info(f"[Identity Engine] Loaded {len(records)} records")
            
            # Apply time period filter
            if self.filters.time_period_start or self.filters.time_period_end:
                if self.debug_mode:
                    logger.info(f"[Identity Engine] Applying time period filter:")
                    if self.filters.time_period_start:
                        logger.info(f" Start: {self.filters.time_period_start}")
                    if self.filters.time_period_end:
                        logger.info(f" End: {self.filters.time_period_end}")
                
                records = self._apply_time_period_filter(records)
                logger.info(f"[Identity Engine] After time filter: {len(records)} records")
            
            # Apply identity filter (IDENTITY ENGINE ONLY)
            if self.filters.identity_filters:
                if self.debug_mode:
                    logger.info(f"[Identity Engine] Applying identity filters:")
                    for pattern in self.filters.identity_filters:
                        logger.info(f" • {pattern}")
                
                records = self._apply_identity_filter(records)
                logger.info(f"[Identity Engine] After identity filter: {len(records)} records")
            
            # Execute correlation
            logger.info(f"[Identity Engine] Starting correlation...")
            result = self.engine.correlate_records(
                records,
                wing_name=wing.wing_name,
                wing_id=wing.wing_id
            )
            logger.info(f"[Identity Engine] Correlation complete")
            
            # Store result
            self.last_result = result
            
            # Return standardized format
            return {
                'result': result,
                'engine_type': 'identity_based',
                'filters_applied': {
                    'time_period_start': self.filters.time_period_start.isoformat() if self.filters.time_period_start else None,
                    'time_period_end': self.filters.time_period_end.isoformat() if self.filters.time_period_end else None,
                    'identity_filters': self.filters.identity_filters
                }
            }
        except Exception as e:
            logger.info(f"[Identity Engine] ERROR: {type(e).__name__}: {str(e)}")
            import traceback
            traceback.print_exc()
            raise
    
    def get_results(self) -> Any:
        """Get correlation results from last execution"""
        return self.last_result
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get correlation statistics from last execution"""
        if not self.last_result or not self.last_result.statistics:
            return {}
        
        stats = self.last_result.statistics
        return {
            'execution_time': stats.execution_duration_seconds,
            'record_count': stats.total_evidence,
            'match_count': stats.total_identities,
            'duplicate_rate': 0, # Identity engine has very low duplicate rate
            'identities_found': stats.total_identities,
            'anchors_created': stats.total_anchors,
            'evidence_with_anchors': stats.evidence_with_anchors,
            'evidence_without_anchors': stats.evidence_without_anchors
        }
    
    def _load_records_from_wing(self, wing) -> List[Dict[str, Any]]:
        """
        Load records from all feathers in wing.
        
        Args:
            wing: Wing configuration object
            
        Returns:
            List of all records from all feathers
        """
        from .feather_loader import FeatherLoader
        
        all_records = []
        
        for feather_spec in wing.feathers:
            # Get database path
            db_path = None
            if hasattr(feather_spec, 'database_path') and feather_spec.database_path:
                db_path = feather_spec.database_path
            elif hasattr(feather_spec, 'feather_path') and feather_spec.feather_path:
                db_path = feather_spec.feather_path
            
            if not db_path:
                continue
            
            # Load records
            try:
                loader = FeatherLoader(db_path)
                loader.connect()
                records = loader.get_all_records()

                # Add feather metadata to each record.
                # The _source_timezone tag is read by _parse_timestamp_value
                # so naive timestamp strings from local-time exports get
                # localized correctly. Falls back to "UTC" (legacy behavior).
                # Wing's feather_id is often a short alias ("prefetch") while
                # the FeatherConfig is keyed by config_name/feather_name; also
                # try feather_config_name which the wing JSON carries.
                feather_config_name = getattr(feather_spec, 'feather_config_name', '') or ''
                source_tz = (
                    self._feather_tz_map.get(feather_spec.feather_id)
                    or self._feather_tz_map.get(feather_config_name)
                    or self._feather_tz_map.get(feather_config_name.lower())
                    or "UTC"
                )
                for record in records:
                    record['feather_id'] = feather_spec.feather_id
                    record['artifact'] = feather_spec.artifact_type
                    record['_source_timezone'] = source_tz

                all_records.extend(records)
                loader.disconnect()

            except Exception as e:
                if self.debug_mode:
                    logger.info(f"[ERROR] Failed to load feather {feather_spec.feather_id}: {e}")

        return all_records
    
    def _apply_time_period_filter(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Apply time period filter to records.
        
        Args:
            records: List of records to filter
            
        Returns:
            Filtered list of records
        """
        filtered = []
        skipped_invalid = 0
        skipped_before_start = 0
        skipped_after_end = 0
        
        for record in records:
            timestamp = self._parse_timestamp(record.get('timestamp'))
            
            if not timestamp:
                skipped_invalid += 1
                continue
            
            # Check start time
            if self.filters.time_period_start and timestamp < self.filters.time_period_start:
                skipped_before_start += 1
                continue
            
            # Check end time
            if self.filters.time_period_end and timestamp > self.filters.time_period_end:
                skipped_after_end += 1
                continue
            
            filtered.append(record)
        
        # Log filter statistics
        if len(filtered) < len(records):
            logger.info(f"[Time Period Filter] {len(records)} → {len(filtered)} records")
            if skipped_invalid > 0:
                logger.info(f" • Skipped {skipped_invalid} records with invalid timestamps")
            if skipped_before_start > 0:
                logger.info(f" • Skipped {skipped_before_start} records before start time")
            if skipped_after_end > 0:
                logger.info(f" • Skipped {skipped_after_end} records after end time")
        
        return filtered
    
    def _apply_identity_filter(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Apply identity filter to records.
        
        Filters records to only include those matching specified identities.
        Supports wildcards (* and ?) and case-insensitive matching.
        
        Args:
            records: List of records to filter
            
        Returns:
            Filtered list of records
        """
        if not self.filters.identity_filters:
            return records
        
        import fnmatch
        
        filtered = []
        matched_identities = set()
        
        for record in records:
            # Extract identity from record
            name, path, hash_value, _ = self.engine.identity_engine.extract_identity_info(record)
            
            # Check if any filter matches
            matched = False
            for filter_pattern in self.filters.identity_filters:
                # Normalize for comparison
                if not self.filters.case_sensitive:
                    filter_pattern_lower = filter_pattern.lower()
                    name_lower = name.lower() if name else ""
                    path_lower = path.lower() if path else ""
                    hash_lower = hash_value.lower() if hash_value else ""
                else:
                    filter_pattern_lower = filter_pattern
                    name_lower = name if name else ""
                    path_lower = path if path else ""
                    hash_lower = hash_value if hash_value else ""
                
                # Check if filter matches name, path, or hash
                if (fnmatch.fnmatch(name_lower, filter_pattern_lower) or
                    fnmatch.fnmatch(path_lower, filter_pattern_lower) or
                    fnmatch.fnmatch(hash_lower, filter_pattern_lower)):
                    matched = True
                    matched_identities.add(name or path or hash_value)
                    break
            
            if matched:
                filtered.append(record)
        
        # Log filter statistics
        logger.info(f"[Identity Filter] {len(records)} → {len(filtered)} records")
        logger.info(f" • Matched {len(matched_identities)} unique identities")
        if self.debug_mode and matched_identities:
            logger.info(f" • Identities: {', '.join(list(matched_identities)[:10])}")
        
        return filtered
    
    def execute_wing(self, wing: Any, feather_paths: Dict[str, str]) -> Any:
        """
        Execute correlation for a single wing (backward compatibility method).
        
        This method provides backward compatibility with code that calls execute_wing directly.
        It wraps the execute() method to provide the same interface as CorrelationEngine.
        
        Args:
            wing: Wing configuration object
            feather_paths: Dictionary mapping feather_id to database path
            
        Returns:
            CorrelationResult-like object with correlation results
        """
        from .correlation_result import CorrelationResult, CorrelationMatch
        import uuid
        
        logger.info(f"[Identity Engine] execute_wing called for: {wing.wing_name}")
        logger.info(f"[Identity Engine] Available feather_paths keys: {list(feather_paths.keys())[:10]}...")
        
        # Get time window from wing's correlation rules (default 180 minutes)
        time_window = 180 # Default: 3 hours for better correlation accuracy
        if hasattr(wing, 'correlation_rules') and hasattr(wing.correlation_rules, 'time_window_minutes'):
            time_window = wing.correlation_rules.time_window_minutes
        logger.info(f"[Identity Engine] Using time window from wing: {time_window} minutes")
        
        # Update the engine's time window
        self.engine.time_window_minutes = time_window
        
        try:
            # Load records from feather databases
            all_records = []
            feathers_loaded = []
            feathers_failed = []
            
            for feather_spec in wing.feathers:
                feather_id = feather_spec.feather_id
                
                # Try multiple ways to find the database path
                db_path = None
                resolution_method = None
                
                # Method 1: Direct feather_id match
                if feather_id in feather_paths:
                    db_path = feather_paths[feather_id]
                    resolution_method = "feather_id"
                
                # Method 2: feather_config_name match
                if not db_path and hasattr(feather_spec, 'feather_config_name') and feather_spec.feather_config_name:
                    config_name = feather_spec.feather_config_name
                    if config_name in feather_paths:
                        db_path = feather_paths[config_name]
                        resolution_method = "config_name"
                    # Also try lowercase
                    elif config_name.lower() in feather_paths:
                        db_path = feather_paths[config_name.lower()]
                        resolution_method = "config_name_lower"
                
                # Method 3: Try lowercase feather_id
                if not db_path and feather_id.lower() in feather_paths:
                    db_path = feather_paths[feather_id.lower()]
                    resolution_method = "feather_id_lower"
                
                # Method 4: Try database_path directly from feather_spec
                if not db_path and hasattr(feather_spec, 'database_path') and feather_spec.database_path:
                    from pathlib import Path
                    if Path(feather_spec.database_path).exists():
                        db_path = feather_spec.database_path
                        resolution_method = "direct_path"
                
                if not db_path:
                    logger.info(f"[Identity Engine] [FAIL] No path for feather: {feather_id}")
                    if hasattr(feather_spec, 'feather_config_name'):
                        logger.info(f" config_name: {feather_spec.feather_config_name}")
                    feathers_failed.append(feather_id)
                    continue
                
                # Load records from database
                try:
                    from .feather_loader import FeatherLoader
                    loader = FeatherLoader(db_path)
                    loader.connect()
                    records = loader.get_all_records()

                    # Add feather metadata to each record; the
                    # _source_timezone tag is read by _parse_timestamp_value
                    # so naive timestamps get localized per-feather.
                    # Wing's feather_id is often a short alias; also try
                    # feather_config_name which the wing JSON carries.
                    artifact_type = feather_spec.artifact_type if hasattr(feather_spec, 'artifact_type') else 'Unknown'
                    feather_config_name = getattr(feather_spec, 'feather_config_name', '') or ''
                    source_tz = (
                        self._feather_tz_map.get(feather_id)
                        or self._feather_tz_map.get(feather_config_name)
                        or self._feather_tz_map.get(feather_config_name.lower())
                        or "UTC"
                    )
                    for record in records:
                        record['feather_id'] = feather_id
                        record['artifact'] = artifact_type
                        record['_source_timezone'] = source_tz

                    all_records.extend(records)
                    loader.disconnect()
                    feathers_loaded.append((feather_id, len(records), artifact_type))
                    logger.info(f"[Identity Engine] [OK] Loaded {len(records):,} records from {feather_id} ({artifact_type}) via {resolution_method}")
                    
                except Exception as e:
                    logger.info(f"[Identity Engine] [FAIL] Error loading {feather_id}: {e}")
                    feathers_failed.append(feather_id)
            
            logger.info(f"[Identity Engine] Summary: {len(feathers_loaded)} feathers loaded, {len(feathers_failed)} failed")
            logger.info(f"[Identity Engine] Total records loaded: {len(all_records):,}")
            
            # Build feather metadata from loaded records and extraction stats
            # Requirements: 7.1, 7.2
            feather_metadata = {}
            # `correlation_results` was never defined in this method (NameError).
            extraction_stats = getattr(getattr(self, 'correlation_results', None),
                                       'feather_extraction_stats', None) or {}
            
            # Calculate unique identities per feather
            # This is needed because extraction_stats['extracted'] counts records, not unique identities
            identities_per_feather = {} # feather_id -> set of identity_keys
            for identity_key, identity in self.identities.items():
                for evidence in identity.all_evidence:
                    feather_id = evidence.feather_id
                    if feather_id not in identities_per_feather:
                        identities_per_feather[feather_id] = set()
                    identities_per_feather[feather_id].add(identity_key)
            
            for fid, count, artifact in feathers_loaded:
                # Get extraction stats for this feather
                fid_stats = extraction_stats.get(fid, {})
                
                # Get unique identity count for this feather
                unique_identities = len(identities_per_feather.get(fid, set()))
                
                feather_metadata[fid] = {
                    'feather_name': fid,
                    'records_processed': count,
                    'total_records': count, # Add for backward compatibility with database_persistence.py
                    'artifact_type': artifact,
                    'identities_extracted': unique_identities, # FIXED: Use unique identity count, not record count
                    'identities_filtered': fid_stats.get('filtered', 0),
                    'identities_final': unique_identities, # Final = unique identities (after filtering)
                    'matches_created': 0, # Will be updated after match creation
                    'extraction_success_rate': (fid_stats.get('extracted', 0) / count * 100) if count > 0 else 0
                }
            
            if not all_records:
                logger.info(f"[Identity Engine] ERROR: No records loaded from any feather!")
                result = CorrelationResult(wing_id=wing.wing_id, wing_name=wing.wing_name)
                result.errors.append("No records loaded from any feather")
                return result
            
            # Apply time period filter if configured
            if self.filters.time_period_start or self.filters.time_period_end:
                all_records = self._apply_time_period_filter(all_records)
                logger.info(f"[Identity Engine] After time filter: {len(all_records)} records")
            
            # Apply identity filter if configured
            if self.filters.identity_filters:
                all_records = self._apply_identity_filter(all_records)
                logger.info(f"[Identity Engine] After identity filter: {len(all_records)} records")
            
            # Execute correlation
            correlation_results = self.engine.correlate_records(
                all_records,
                wing_name=wing.wing_name,
                wing_id=wing.wing_id
            )
            
            # Store result
            self.last_result = correlation_results
            
            # Print feather contribution summary (will be updated after match creation)
            logger.info(f"[Identity Engine] Feather records loaded:")
            for fid, meta in sorted(feather_metadata.items(), key=lambda x: x[1]['records_processed'], reverse=True):
                logger.info(f" • {fid}: {meta['records_processed']:,} records, {meta['identities_extracted']} identities extracted")
            
            # Convert to CorrelationResult format for compatibility
            result = CorrelationResult(
                wing_id=wing.wing_id,
                wing_name=wing.wing_name
            )
            
            # Set feathers processed info with full metadata
            result.feathers_processed = len(feathers_loaded)
            result.feather_metadata = feather_metadata # Use the detailed metadata
            
            # Copy statistics
            if correlation_results.statistics:
                result.total_records_scanned = correlation_results.statistics.total_evidence
                result.execution_duration_seconds = correlation_results.statistics.execution_duration_seconds
            
            # Get minimum_matches from wing configuration (default 1)
            min_feathers_required = 1
            if hasattr(wing, 'correlation_rules') and hasattr(wing.correlation_rules, 'minimum_matches'):
                # The corroboration floor, shared with the time-window engine
                # so one wing config means one thing in both.
                min_feathers_required = wing.correlation_rules.required_feather_count()
            logger.info(f"[Identity Engine] Minimum feathers required per match: {min_feathers_required}")
            
            # Count total anchors that meet criteria (for statistics)
            total_anchors = sum(len(identity.anchors) for identity in correlation_results.identities)
            logger.info(f"[Identity Engine] Total anchors to process: {total_anchors:,}")
            
            # Check if we should use streaming mode (for large result sets)
            # Streaming writes matches directly to database instead of holding in memory
            use_streaming = total_anchors > 5000 # Stream if more than 5000 anchors
            db_writer = None
            result_id = None
            
            if use_streaming and hasattr(self, '_output_dir') and self._output_dir:
                try:
                    from .database_persistence import StreamingMatchWriter
                    from pathlib import Path as PathLib
                    db_path = PathLib(self._output_dir) / "correlation_results.db"
                    db_writer = StreamingMatchWriter(str(db_path), batch_size=1000)
                    
                    # Create result record with execution_id=0 (placeholder)
                    # The actual execution_id will be set when save_result() is called
                    # by the pipeline executor's _generate_report() method
                    result_id = db_writer.create_result(
                        0, # Placeholder execution_id - will be updated by save_result()
                        wing.wing_id, 
                        wing.wing_name,
                        feathers_processed=len(feathers_loaded),
                        total_records_scanned=correlation_results.statistics.total_evidence if correlation_results.statistics else 0
                    )
                    result.enable_streaming(db_writer, result_id)
                    logger.info(f"[Identity Engine] Streaming mode enabled - writing directly to database (result_id={result_id})")
                except Exception as e:
                    logger.info(f"[Identity Engine] Could not enable streaming: {e}")
                    use_streaming = False
                    db_writer = None
            
            # Convert identities to CorrelationMatch objects
            # In streaming mode, matches are written directly to database
            feather_contribution = {} # Track which feathers contributed
            feather_matches_created = {} # Track matches created per feather (Requirements: 7.2)
            feather_identities_in_matches = {} # Track unique identities that participated in matches per feather
            matches_created = 0
            matches_skipped = 0
            
            # Progress tracking for large datasets
            total_identities = len(correlation_results.identities)
            identities_processed = 0
            last_progress_log = 0
            progress_interval = max(1, total_identities // 20) # Log every 5%
            
            logger.info(f"[Identity Engine] Processing {total_identities:,} identities into matches...")
            
            for identity in correlation_results.identities:
                # Track if this identity created any matches
                identity_created_match = False
                
                for anchor in identity.anchors:
                    # Build feather_records from anchor rows
                    feather_records = {}
                    feather_rows = {} # feather_id -> list of rows
                    
                    for row in anchor.rows:
                        feather_id = row.feather_id if hasattr(row, 'feather_id') else 'unknown'
                        
                        if feather_id not in feather_rows:
                            feather_rows[feather_id] = []
                        
                        # Get row data - only store essential fields to save memory
                        row_data = {}
                        if hasattr(row, 'original_data') and row.original_data:
                            # Only keep essential fields
                            for key in ['timestamp', 'name', 'path', 'hash', 'artifact']:
                                if key in row.original_data:
                                    row_data[key] = row.original_data[key]
                            # Keep first 5 other fields
                            other_keys = [k for k in row.original_data.keys() if k not in row_data][:5]
                            for key in other_keys:
                                row_data[key] = row.original_data[key]
                        
                        feather_rows[feather_id].append(row_data)
                        
                        # Track feather contribution
                        if feather_id not in feather_contribution:
                            feather_contribution[feather_id] = 0
                        feather_contribution[feather_id] += 1
                    
                    # Convert to feather_records format - only store first row per feather
                    # Use first row's data as representative, but include count
                    for feather_id, rows in feather_rows.items():
                        if rows:
                            feather_records[feather_id] = rows[0]
                            feather_records[feather_id]['_evidence_count'] = len(rows)
                    
                    # Check if anchor meets minimum feathers requirement from wing config
                    if len(feather_records) < min_feathers_required:
                        matches_skipped += 1
                        continue
                    
                    matches_created += 1
                    identity_created_match = True
                    
                    # Track matches created per feather (Requirements: 7.2)
                    for feather_id in feather_records.keys():
                        if feather_id not in feather_matches_created:
                            feather_matches_created[feather_id] = 0
                        feather_matches_created[feather_id] += 1
                    
                    # Calculate time spread
                    time_spread = 0.0
                    if anchor.start_time and anchor.end_time:
                        time_spread = (anchor.end_time - anchor.start_time).total_seconds()
                    
                    # Create proper CorrelationMatch object
                    match = CorrelationMatch(
                        match_id=str(uuid.uuid4()),
                        timestamp=anchor.start_time.isoformat() if anchor.start_time else "",
                        feather_records=feather_records,
                        match_score=1.0, # Identity matches are high confidence
                        feather_count=len(feather_records),
                        time_spread_seconds=time_spread,
                        anchor_feather_id=anchor.rows[0].feather_id if anchor.rows and hasattr(anchor.rows[0], 'feather_id') else 'unknown',
                        anchor_artifact_type=anchor.primary_artifact or 'Unknown',
                        matched_application=identity.primary_name,
                        matched_file_path=identity.identity_value if identity.identity_type == 'path' else None,
                        confidence_score=1.0,
                        confidence_category="High",
                        semantic_data={
                            'identity_id': identity.identity_id,
                            'identity_type': identity.identity_type,
                            'anchor_id': anchor.anchor_id,
                            'evidence_count': len(anchor.rows),
                            'feathers_in_anchor': list(feather_records.keys())
                        }
                    )
                    result.add_match(match) # This streams to DB if streaming mode is enabled
                
                # Track which identities participated in matches (for identities_found calculation)
                if identity_created_match:
                    for evidence in identity.all_evidence:
                        feather_id = evidence.feather_id if hasattr(evidence, 'feather_id') else None
                        if feather_id:
                            if feather_id not in feather_identities_in_matches:
                                feather_identities_in_matches[feather_id] = set()
                            feather_identities_in_matches[feather_id].add(identity.identity_id)
                
                # Progress logging after each identity
                identities_processed += 1
                if identities_processed - last_progress_log >= progress_interval:
                    progress_pct = (identities_processed / total_identities) * 100
                    print(f"[Identity Engine] Progress: {progress_pct:.0f}% ({identities_processed:,}/{total_identities:,} identities, {matches_created:,} matches)")
                    
                    # Force GUI update to prevent freezing
                    pump_gui()  # GUI thread only; a worker must not run GUI events
                    
                    last_progress_log = identities_processed
            
            # Final progress log
            logger.info(f"[Identity Engine] [OK] Processing complete: {identities_processed:,} identities → {matches_created:,} matches")
            
            # Update feather_metadata with matches_created counts (Requirements: 7.2)
            # Also update identities_found to reflect only identities that participated in matches
            for fid in feather_metadata:
                feather_metadata[fid]['matches_created'] = feather_matches_created.get(fid, 0)
                # FIXED: Use identities that actually participated in matches, not all identities with evidence
                feather_metadata[fid]['identities_found'] = len(feather_identities_in_matches.get(fid, set()))
            
            # Finalize streaming if enabled
            if use_streaming and db_writer:
                logger.info(f"[Identity Engine] Finalizing database write...")
                result.finalize_streaming()
                db_writer.update_result_count(
                    result_id, 
                    matches_created,
                    execution_duration=correlation_results.statistics.execution_duration_seconds if correlation_results.statistics else 0,
                    feather_metadata=feather_metadata
                )
                db_writer.close()
                logger.info(f"[Identity Engine] [OK] Streaming complete - {matches_created:,} matches written to database")
            
            # Log feather contribution
            logger.info(f"[Identity Engine] Feather contribution in results:")
            for fid, count in sorted(feather_contribution.items(), key=lambda x: x[1], reverse=True):
                logger.info(f" • {fid}: {count:,} evidence rows")
            
            logger.info(f"[Identity Engine] Correlation complete:")
            logger.info(f" • Matches created: {matches_created:,}")
            logger.info(f" • Matches skipped (< {min_feathers_required} feathers): {matches_skipped:,}")
            logger.info(f" • Total matches stored: {result.total_matches:,}")
            if use_streaming:
                logger.info(f" • Storage mode: Database streaming (memory-efficient)")
            else:
                logger.info(f" • Storage mode: In-memory")
            
            return result
            
        except Exception as e:
            logger.info(f"[Identity Engine] ERROR in execute_wing: {type(e).__name__}: {str(e)}")
            import traceback
            traceback.print_exc()
            
            # Return empty result with error
            result = CorrelationResult(
                wing_id=wing.wing_id,
                wing_name=wing.wing_name
            )
            result.errors.append(f"Identity engine error: {str(e)}")
            return result
    
    def _parse_timestamp(self, value: Any) -> Optional[datetime]:
        """
        Parse timestamp from various formats.
        
        Always returns timezone-naive datetime to avoid comparison issues.
        """
        if not value:
            return None
        
        if isinstance(value, datetime):
            # Remove timezone info if present
            if value.tzinfo is not None:
                return value.replace(tzinfo=None)
            return value
        
        timestamp_str = str(value).strip()
        
        if not timestamp_str or timestamp_str.lower() in ('none', 'null', 'n/a', ''):
            return None
        
        # Try numeric timestamps
        try:
            numeric_value = float(timestamp_str)
            
            if numeric_value > 10000000000000: # Windows FILETIME
                unix_timestamp = (numeric_value - 116444736000000000) / 10000000
                parsed_time = datetime.fromtimestamp(unix_timestamp)
            elif numeric_value > 10000000000: # Milliseconds
                parsed_time = datetime.fromtimestamp(numeric_value / 1000)
            elif numeric_value > 0: # Seconds
                parsed_time = datetime.fromtimestamp(numeric_value)
            else:
                return None
            
            if 1970 <= parsed_time.year <= 2100:
                return parsed_time
            return None
            
        except (ValueError, OSError, OverflowError):
            pass
        
        # Try ISO format
        try:
            parsed = datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))
            # Remove timezone info to make it naive
            if parsed.tzinfo is not None:
                parsed = parsed.replace(tzinfo=None)
            return parsed
        except Exception as e:
            pass
        
        return None