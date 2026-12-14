"""
Volume Shadow Copy Service (VSS) access strategy implementation.

This module implements the VSSAccessStrategy which accesses files through
VSS snapshots. This is useful for accessing locked system files on live systems.
"""

import logging
import os
import re
import shutil
import subprocess
import time
import locale
from datetime import datetime
from typing import List, Optional, TYPE_CHECKING

from .access_strategy import FileAccessStrategy
from .shadow_copy import ShadowCopy
from . import source_read as _source_read

if TYPE_CHECKING:
    from .access_result import AccessResult

# Configure logging
logger = logging.getLogger(__name__)

try:
    from utils import custody as _custody
except Exception:                                   # standalone Crow-Claw
    _custody = None

# How old a shadow copy may be and still stand in for the live file.
#
# The strategy used to take the newest snapshot on the volume whatever its
# age. On a machine with System Restore on, that can be weeks old - and a
# "live" collection then returns the SYSTEM hive, the event logs or the SRUM
# database as they were weeks ago, with nothing saying so. Older than this, a
# snapshot is not used: a fresh one is created when that is allowed, and
# otherwise the next method (raw disk, or the live hive export) reads the
# current file.
STALE_AFTER_SECONDS = 30 * 60

_USED_EXISTING = set()     # existing snapshots already written to the custody record


_SHARED_IDS = set()     # snapshots the run's collector made for every worker


# Windows allows at most 64 shadow copies per volume; creating the 65th fails.
MAX_SHADOW_COPIES_PER_VOLUME = 64
# Refuse to create a copy once a volume already holds this many, leaving two
# slots free. A crowded volume (System Restore plus other tools) is left as it
# is rather than pushed over the edge: 62 is where one runaway collection on
# WORKSTATION-02 had driven the volume before a create failed. A real run
# makes at most one copy per volume (see _CREATION_ATTEMPTED), so this is a
# backstop, not the throttle.
CREATE_REFUSE_AT = MAX_SHADOW_COPIES_PER_VOLUME - 2

# "Already tried to create a copy for this volume" is per PROCESS, not per
# VSSAccessStrategy instance. live_hive_access and SRUM_Claw build a
# FileAccessor - and so a fresh VSSAccessStrategy - per file, so a per-instance
# flag reset on every file and each file made its own copy: one collection
# cycle on WORKSTATION-02 created 62. Keyed by normalized volume ("C:").
_CREATION_ATTEMPTED: dict[str, bool] = {}


def reset_creation_attempted():
    """Forget which volumes a create was tried for (a new collection run, or a test)."""
    _CREATION_ATTEMPTED.clear()


# Process cache of Win32_ShadowCopy InstallDate times, short TTL, so per-file
# enumerations do not each shell to PowerShell.
_WMI_TIMES = {"at": 0.0, "map": {}}


def _sort_epoch(shadow_copy):
    """A POSIX timestamp for sorting shadow copies, or -inf when the time is unknown.

    vssadmin times are naive local and WMI times are aware UTC; .timestamp()
    reduces both to a comparable float, so a list that mixes the two kinds sorts
    without the TypeError that comparing a naive to an aware datetime raises.
    """
    t = getattr(shadow_copy, "creation_time", None)
    if t is None:
        return float("-inf")
    try:
        return t.timestamp()
    except (OverflowError, OSError, ValueError):
        return float("-inf")


def _wmi_shadow_times():
    """{SHADOW_ID_UPPER: aware-UTC datetime} from Win32_ShadowCopy.InstallDate.

    vssadmin prints the locale's date, and a non-US locale can defeat every
    strptime format, leaving the creation time unknown - which then reads as an
    unknown age. Win32_ShadowCopy.InstallDate carries the same time
    locale-independently. Reuses volume_layout._wmi_copies (the partition bar's
    proven shadow-copy reader). Empty when WMI is unavailable (standalone
    Crow-Claw, or no privilege).
    """
    now = time.time()
    if now - _WMI_TIMES["at"] < 30.0 and _WMI_TIMES["map"]:
        return _WMI_TIMES["map"]
    out = {}
    try:
        import datetime as _dt
        from Artifacts_Collectors.volume_layout import _wmi_copies
        for cid, row in (_wmi_copies() or {}).items():
            at = row.get("At")
            if not at:
                continue
            try:
                out[str(cid).upper()] = _dt.datetime.strptime(
                    at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc)
            except ValueError:
                continue
    except Exception:
        return _WMI_TIMES["map"] or {}
    _WMI_TIMES["at"], _WMI_TIMES["map"] = now, out
    return out


def register_shared_snapshots(ids):
    """A pool worker: trust the snapshot(s) the collector created for this run.

    They count as this run's own (fresh whatever their age - a long parse can
    outlast the 30-minute rule), and the worker never deletes them: the
    collector that created them does.
    """
    _SHARED_IDS.update(i.lower() for i in (ids or []) if i)


def _created_ids():
    try:
        from .shadow_copy_manager import created_shadow_copy_ids
        return {i.lower() for i in created_shadow_copy_ids()} | _SHARED_IDS
    except Exception:
        return set(_SHARED_IDS)


def _created_utc(shadow_copy):
    """The snapshot's creation time in UTC (vssadmin prints local time)."""
    t = getattr(shadow_copy, "creation_time", None)
    if t is None:
        return None
    try:
        import datetime as _dt
        return t.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def snapshot_age_seconds(shadow_copy):
    """Seconds since the snapshot was taken, or None when unknown."""
    t = getattr(shadow_copy, "creation_time", None)
    if t is None:
        return None
    try:
        now = datetime.now(t.tzinfo) if t.tzinfo else datetime.now()
        return (now - t).total_seconds()
    except (OverflowError, ValueError, TypeError):
        return None


def is_fresh_enough(shadow_copy):
    """May this snapshot stand in for the live file?"""
    if (getattr(shadow_copy, "shadow_copy_id", "") or "").lower() in _created_ids():
        return True                      # taken by this run, moments ago
    age = snapshot_age_seconds(shadow_copy)
    # vssadmin prints the locale's short date, and 7/3 parsed month-first can
    # land in the future. A future time is an unknown age, not a fresh one.
    return age is not None and -300 <= age <= STALE_AFTER_SECONDS


class VSSAccessStrategy(FileAccessStrategy):
    """Access files via Volume Shadow Copy Service.
    
    This strategy accesses files through VSS snapshots, which is useful for
    collecting locked system files on live Windows systems. It requires
    administrator privileges and the VSS service to be running.
    
    Requirements:
        - 1.1: Attempt VSS access for locked files
        - 1.2: Enumerate and select most recent shadow copy
        - 1.3: Verify VSS service is running
        - 1.6: Require admin privileges
    """
    
    def __init__(self):
        """Initialize the VSS access strategy.
        
        Initializes the shadow copy cache and VSS availability flag.
        Shadow copies are enumerated on first use.
        """
        super().__init__()
        from .vss_diagnostics import VSSDiagnostics
        from .shadow_copy_manager import ShadowCopyManager
        from .vss_error_reporter import VSSErrorReporter
        
        self.diagnostics = VSSDiagnostics()
        self.shadow_manager = ShadowCopyManager(self.diagnostics)
        self.error_reporter = VSSErrorReporter()
        self.shadow_copies: List[ShadowCopy] = []
        self.vss_available: bool = False
        self._enumerated: bool = False
        # Per PROCESS, not per instance: shared across every VSSAccessStrategy so
        # one collection makes at most one create attempt per volume however many
        # files (and so FileAccessors) it opens. A test may rebind this to its own
        # dict for isolation; reset_creation_attempted() clears it between runs.
        self._creation_attempted = _CREATION_ATTEMPTED
        # May this strategy CREATE a shadow copy when none exists, or only use
        # the ones already there? True keeps the collector's behaviour, which is
        # what acquisition wants. A parse can turn it off: reading evidence and
        # writing to the machine holding it are different acts, and which one
        # the analyst agreed to is their call rather than this class's.
        self.allow_snapshot_creation: bool = True
    
    def _check_admin_privileges(self) -> bool:
        """Check if current process has administrator privileges.

        Returns:
            True if running with admin privileges, False otherwise
        """
        if os.name == 'nt':
            try:
                import ctypes
                return ctypes.windll.shell32.IsUserAnAdmin() != 0
            except Exception:
                return False
        else:
            try:
                return getattr(os, 'getuid', lambda: 1)() == 0
            except:
                return False
    
    def _parse_datetime_flexible(self, time_str: str) -> Optional[datetime]:
        """Parse datetime string with multiple format attempts.
        
        Tries various datetime formats to handle different Windows versions
        and locale settings.
        
        Args:
            time_str: Datetime string to parse
            
        Returns:
            Parsed datetime object, or None if parsing fails
        """
        if not time_str:
            return None
        
        time_str = time_str.strip()
        
        # List of datetime formats to try
        formats = [
            "%m/%d/%Y %I:%M:%S %p",      # 3/7/2026 3:48:13 AM
            "%m/%d/%Y %H:%M:%S",          # 3/7/2026 15:48:13
            "%d/%m/%Y %I:%M:%S %p",      # 7/3/2026 3:48:13 AM (European)
            "%d/%m/%Y %H:%M:%S",          # 7/3/2026 15:48:13 (European)
            "%Y-%m-%d %H:%M:%S",          # 2026-03-07 15:48:13 (ISO)
            "%Y/%m/%d %H:%M:%S",          # 2026/03/07 15:48:13
            "%m-%d-%Y %I:%M:%S %p",      # 03-07-2026 3:48:13 AM
            "%m-%d-%Y %H:%M:%S",          # 03-07-2026 15:48:13
            "%d.%m.%Y %H:%M:%S",          # 07.03.2026 15:48:13 (German)
            "%Y.%m.%d %H:%M:%S",          # 2026.03.07 15:48:13
        ]
        
        for fmt in formats:
            try:
                return datetime.strptime(time_str, fmt)
            except ValueError:
                continue
        
        # If all formats fail, try to extract components manually
        try:
            # Try to parse with dateutil if available
            from dateutil import parser
            return parser.parse(time_str)
        except:
            pass
        
        return None
    
    def _check_vss_service(self) -> bool:
        """Check if the VSS service is running.
        
        Verifies that the Volume Shadow Copy service is running before
        attempting to enumerate or access shadow copies.
        
        Returns:
            True if VSS service is running, False otherwise
            
        Requirements:
            - 1.3: Verify VSS service is running
        """
        try:
            # Try using win32serviceutil if available
            try:
                import win32serviceutil
                import win32service
                
                # Check if VSS service is running
                # Service name is "VSS" (Volume Shadow Copy)
                status = win32serviceutil.QueryServiceStatus("VSS")
                return status[1] == win32service.SERVICE_RUNNING
                
            except (ImportError, Exception):
                # Fall back to subprocess if win32serviceutil not available or fails
                result = subprocess.run(
                    ["sc", "query", "VSS"],
                    capture_output=True,
                    text=True,
                    timeout=5
                , creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                
                # Check if service is running
                if result.returncode == 0:
                    return "RUNNING" in result.stdout
                return False
                
        except Exception:
            # If we can't check the service, try to enumerate anyway
            # (vssadmin might still work)
            return True  # Changed from False to True - be optimistic
    
    def enumerate_shadow_copies(self) -> List[ShadowCopy]:
        """Enumerate available VSS snapshots.
        
        Uses vssadmin to list all available shadow copies on the system.
        Parses the output to extract shadow copy metadata.
        
        Returns:
            List of ShadowCopy objects, sorted by creation time (newest first)
            
        Requirements:
            - 1.2: Enumerate all available shadow copies
        """
        if self._enumerated:
            return self.shadow_copies
        
        self._enumerated = True
        shadow_copies = []
        
        try:
            # Check if VSS service is running first
            if not self._check_vss_service():
                self.vss_available = False
                return shadow_copies
            
            # Run vssadmin to list shadow copies
            result = subprocess.run(
                ["vssadmin", "list", "shadows"],
                capture_output=True,
                text=True,
                timeout=10
            , creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            
            if result.returncode != 0:
                self.vss_available = False
                return shadow_copies
            
            # Parse the output
            output = result.stdout
            
            # Split by "Contents of shadow copy set ID:" to get each set
            set_entries = re.split(r'Contents of shadow copy set ID:', output)
            
            for set_entry in set_entries:
                if not set_entry.strip():
                    continue
                
                # Extract creation time - try multiple formats
                set_time_match = None
                time_str = None
                
                # Format 1: "Contained X shadow copies at creation time: DATE"
                set_time_match = re.search(
                    r'Contained \d+ shadow cop(?:y|ies) at creation time:\s*([^\r\n]+)',
                    set_entry,
                    re.IGNORECASE
                )
                
                if set_time_match:
                    time_str = set_time_match.group(1).strip()
                
                # Split into individual shadow copy entries within this set
                # Each entry starts with "Shadow Copy ID:"
                shadow_entries = re.split(r'(?=Shadow Copy ID:)', set_entry)
                
                for entry in shadow_entries:
                    if not entry.strip() or 'Shadow Copy ID:' not in entry:
                        continue
                    
                    # Extract shadow copy ID
                    id_match = re.search(r'Shadow Copy ID:\s*(\{[^}]+\})', entry, re.IGNORECASE)
                    if not id_match:
                        continue
                    shadow_id = id_match.group(1)
                    
                    # Extract shadow copy volume path
                    volume_match = re.search(
                        r'Shadow Copy Volume:\s*([^\r\n]+)',
                        entry,
                        re.IGNORECASE
                    )
                    if not volume_match:
                        continue
                    shadow_volume = volume_match.group(1).strip()
                    
                    # Parse creation time - try multiple formats
                    creation_time = None
                    
                    # First try to find "Creation Time:" field in the entry itself
                    entry_time_match = re.search(
                        r'Creation Time:\s*([^\r\n]+)',
                        entry,
                        re.IGNORECASE
                    )
                    
                    if entry_time_match:
                        time_str = entry_time_match.group(1).strip()
                    
                    if time_str:
                        creation_time = self._parse_datetime_flexible(time_str)
                    
                    # An unparsed time stays None. It used to become "now",
                    # which made a snapshot of unknown age look brand new.
                    
                    # Extract original volume - try multiple formats
                    original_volume = None
                    
                    # Format 1: "Original Volume: (C:)\\?\Volume{...}"
                    orig_volume_match = re.search(
                        r'Original Volume:\s*\(([A-Z]:)\)',
                        entry,
                        re.IGNORECASE
                    )
                    
                    if orig_volume_match:
                        original_volume = orig_volume_match.group(1)
                    else:
                        # Format 2: "Original Volume: C:\" or similar
                        orig_volume_match = re.search(
                            r'Original Volume:\s*([A-Z]:)',
                            entry,
                            re.IGNORECASE
                        )
                        if orig_volume_match:
                            original_volume = orig_volume_match.group(1)
                        else:
                            # Format 3: Extract from full path
                            orig_volume_match = re.search(
                                r'Original Volume:\s*([^\r\n]+)',
                                entry,
                                re.IGNORECASE
                            )
                            if orig_volume_match:
                                vol_str = orig_volume_match.group(1).strip()
                                # Try to extract drive letter from various formats
                                drive_match = re.search(r'\(([A-Z]:)\)', vol_str)
                                if drive_match:
                                    original_volume = drive_match.group(1)
                                else:
                                    # Default to C: if we can't parse
                                    original_volume = "C:"
                    
                    if not original_volume:
                        # Default to C: if we can't determine the volume
                        original_volume = "C:"
                    
                    # Ensure format is "X:" without trailing backslash
                    if original_volume and not original_volume.endswith(':'):
                        original_volume = original_volume.rstrip('\\')
                    if original_volume and len(original_volume) > 2:
                        original_volume = original_volume[:2]
                    
                    # Create ShadowCopy object
                    shadow_copy = ShadowCopy(
                        shadow_copy_id=shadow_id,
                        shadow_copy_volume=shadow_volume,
                        creation_time=creation_time,
                        original_volume=original_volume
                    )
                    shadow_copies.append(shadow_copy)
            
            # Fill any time vssadmin's localised output defeated from
            # Win32_ShadowCopy.InstallDate (locale-independent), matched by
            # ShadowID, so an unknown age does not read as "unknown" when the
            # time is in fact knowable.
            if any(sc.creation_time is None for sc in shadow_copies):
                wmi_times = _wmi_shadow_times()
                if wmi_times:
                    for sc in shadow_copies:
                        if sc.creation_time is None:
                            t = wmi_times.get((sc.shadow_copy_id or "").upper())
                            if t is not None:
                                sc.creation_time = t

            # Sort newest first. _sort_epoch keeps naive (vssadmin, local) and
            # aware (WMI, UTC) times comparable; comparing the two kinds directly
            # would raise.
            shadow_copies.sort(key=_sort_epoch, reverse=True)
            
            self.shadow_copies = shadow_copies
            self.vss_available = len(shadow_copies) > 0
            
            # Debug logging
            logger.debug(f"[VSS] Enumerated {len(shadow_copies)} shadow copies")
            for sc in shadow_copies:
                logger.debug(f"[VSS]   - {sc.shadow_copy_id} for {sc.original_volume} at {sc.creation_time}")
            
        except Exception as e:
            # If enumeration fails, VSS is not available
            # Log the error for debugging
            import traceback
            logger.error(f"[VSS] Failed to enumerate shadow copies: {e}")
            logger.error(f"[VSS] Traceback: {traceback.format_exc()}")
            self.vss_available = False
        
        return shadow_copies
    
    def get_most_recent_shadow_copy(self, volume: str = "C:\\") -> Optional[ShadowCopy]:
        """Get the most recent shadow copy for a given volume.
        
        Args:
            volume: The volume to find a shadow copy for (e.g., "C:\\")
            
        Returns:
            The most recent ShadowCopy for the volume, or None if not found
            
        Requirements:
            - 1.2: Select the most recent snapshot
        """
        # Ensure shadow copies are enumerated
        if not self._enumerated:
            self.enumerate_shadow_copies()
        
        # Normalize volume format
        if not volume.endswith("\\"):
            volume = volume + "\\"
        
        # Among this volume's copies, prefer one this run registered
        # (register_shared_snapshots) or created, matched by ShadowID: vssadmin
        # lists the machine's own copies too, and when their times do not parse
        # they are indistinguishable by age from ours, so "newest" could return
        # a machine copy instead of the one just made. Fall back to the newest by
        # time (shadow_copies is sorted newest first), as before.
        own = _created_ids()
        fallback = None
        for shadow_copy in self.shadow_copies:
            orig_vol = shadow_copy.original_volume
            if not orig_vol.endswith("\\"):
                orig_vol = orig_vol + "\\"
            if orig_vol.upper() != volume.upper():
                continue
            if (shadow_copy.shadow_copy_id or "").lower() in own:
                return shadow_copy
            if fallback is None:
                fallback = shadow_copy

        return fallback

    def _shadow_copy_count(self, volume_normalized: str) -> int:
        """How many shadow copies this volume already has, from the last enumeration.

        vssadmin lists every volume's copies, so counting the ones whose original
        volume matches gives the true per-volume total the 64-copy ceiling limits.
        """
        if not self._enumerated:
            self.enumerate_shadow_copies()
        want = volume_normalized.rstrip('\\').upper()
        if want and not want.endswith(':'):
            want = want + ':'
        n = 0
        for sc in self.shadow_copies:
            ov = (sc.original_volume or "").rstrip('\\').upper()
            if ov and ov == want:
                n += 1
        return n

    def get_vss_path(self, file_path: str, shadow_copy: ShadowCopy) -> str:
        r"""Convert regular path to VSS path.
        
        Converts a standard file path to a VSS shadow copy path that can
        be used to access the file from the snapshot.
        
        Args:
            file_path: Regular file path (e.g., C:\Windows\System32\config\SYSTEM)
            shadow_copy: The shadow copy to use
            
        Returns:
            VSS path (e.g., \\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy1\Windows\System32\config\SYSTEM)
        """
        # Extract the path without the drive letter
        # C:\Windows\System32\config\SYSTEM -> \Windows\System32\config\SYSTEM
        if len(file_path) >= 2 and file_path[1] == ':':
            path_without_drive = file_path[2:]
        else:
            path_without_drive = file_path
        
        # Remove leading backslash if present
        if path_without_drive.startswith("\\"):
            path_without_drive = path_without_drive[1:]
        
        # Construct VSS path
        # Format: \\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy{N}\path
        vss_path = f"{shadow_copy.shadow_copy_volume}\\{path_without_drive}"
        
        return vss_path
    
    def create_temporary_shadow_copy(self, volume: str = "C:") -> Optional[ShadowCopy]:
        """Create a temporary shadow copy for the specified volume.
        
        Args:
            volume: The volume to create a shadow copy for (e.g., "C:")
            
        Returns:
            The newly created ShadowCopy, or None if creation fails
        """
        if not self.allow_snapshot_creation:
            logger.info("[VSS] Not creating a shadow copy for %s: creation is "
                        "disabled by the caller. Existing snapshots are still "
                        "used.", volume)
            return None

        # Ensure volume format is "C:"
        volume = volume.rstrip('\\')
        if len(volume) > 2:
            volume = volume[:2]
            
        try:
            # Command: vssadmin create shadow /for=C:
            logger.info(f"[VSS] Attempting to create shadow copy for {volume}")
            result = subprocess.run(
                ["vssadmin", "create", "shadow", f"/for={volume}"],
                capture_output=True,
                text=True,
                timeout=60 # Creating a shadow can take some time
            , creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            
            if result.returncode != 0:
                # Log the actual error from vssadmin
                logger.error(f"[VSS] Shadow copy creation failed with return code {result.returncode}")
                logger.error(f"[VSS] stdout: {result.stdout}")
                logger.error(f"[VSS] stderr: {result.stderr}")
                return None
            
            logger.info(f"[VSS] Shadow copy creation command succeeded")
            
            # Re-enumerate to find the new shadow copy
            self._enumerated = False
            self.enumerate_shadow_copies()
            
            # Return the most recent one (which should be the one we just created)
            return self.get_most_recent_shadow_copy(f"{volume}\\")
            
        except Exception as e:
            logger.error(f"[VSS] Exception during shadow copy creation: {e}")
            import traceback
            logger.error(f"[VSS] Traceback: {traceback.format_exc()}")
            return None

    def _attempt_shadow_creation_with_diagnostics(
        self,
        volume: str
    ) -> 'ShadowCopyCreationResult':
        """Attempt shadow copy creation with full diagnostic support.
        
        Checks if creation has already been attempted for this volume in the current
        session. If not, delegates to ShadowCopyManager to create a shadow copy with
        comprehensive diagnostics and error reporting.
        
        Args:
            volume: Drive letter to create shadow copy for (e.g., "C:" or "C")
            
        Returns:
            ShadowCopyCreationResult with detailed information about the attempt
            
        Requirements:
            - 8.1: Attempt shadow copy creation when none exist
            - 8.4: Log attempt, duration, and outcome
            - 8.5: Only attempt automatic shadow copy creation once per volume per collection session
        """
        import logging
        import time
        from .shadow_copy_manager import ShadowCopyCreationResult, PreCreationCheckResult, VssAdminResult, VssAdminError
        
        logger = logging.getLogger(__name__)
        
        # Normalize volume format to "X:" (no trailing backslash)
        volume_normalized = volume.rstrip('\\')
        if not volume_normalized.endswith(':'):
            volume_normalized = volume_normalized + ':'
        
        logger.info(f"[VSSAccessStrategy] Attempting shadow copy creation for volume {volume_normalized}")
        
        # Check if creation already attempted for this volume
        if volume_normalized in self._creation_attempted:
            logger.warning(
                f"[VSSAccessStrategy] Shadow copy creation already attempted for volume {volume_normalized} "
                "in this session - skipping to prevent repeated failures"
            )
            
            # Return a failed result indicating we won't retry
            return ShadowCopyCreationResult(
                success=False,
                shadow_copy=None,
                duration_seconds=0.0,
                pre_creation_checks=PreCreationCheckResult(
                    all_passed=False,
                    checks={"already_attempted": False},
                    blocking_issues=[
                        f"Shadow copy creation already attempted for volume {volume_normalized} in this session"
                    ],
                    warnings=[],
                    auto_fix_attempted=False,
                    auto_fix_results=None
                ),
                vssadmin_result=VssAdminResult(
                    returncode=-1,
                    stdout="",
                    stderr="",
                    duration_seconds=0.0,
                    command=""
                ),
                error=VssAdminError(
                    error_code=-1,
                    error_category="session_limit",
                    error_message="Creation already attempted for this volume",
                    technical_details=f"Shadow copy creation was already attempted for {volume_normalized}",
                    user_friendly_message=(
                        f"Shadow copy creation was already attempted for volume {volume_normalized} in this session. "
                        "To prevent repeated failures, we only attempt creation once per volume per session."
                    ),
                    remediation_steps=[
                        "Restart the collection to reset attempt tracking",
                        f"Manually create a shadow copy using: vssadmin create shadow /for={volume_normalized}",
                        "Check if a shadow copy already exists: vssadmin list shadows"
                    ],
                    is_retryable=False
                ),
                diagnostics=None,
                remediation_steps=[
                    "Restart the collection to reset attempt tracking",
                    f"Manually create a shadow copy using: vssadmin create shadow /for={volume_normalized}"
                ]
            )
        
        if not self.allow_snapshot_creation:
            logger.info("[VSSAccessStrategy] Not creating a shadow copy for %s: "
                        "creation is disabled by the caller.", volume_normalized)
            return None

        # Refuse when the volume is already near Windows' 64-copy ceiling:
        # creating the 65th fails, and a crowded volume should be left as it is
        # rather than pushed over. Counted from the enumeration done before this.
        existing = self._shadow_copy_count(volume_normalized)
        if existing >= CREATE_REFUSE_AT:
            logger.warning(
                "[VSSAccessStrategy] Not creating a shadow copy for %s: the volume "
                "already holds %d shadow copies (ceiling %d). Leaving it as it is.",
                volume_normalized, existing, MAX_SHADOW_COPIES_PER_VOLUME
            )
            self._creation_attempted[volume_normalized] = True
            msg = (
                "Volume %s already holds %d of at most %d shadow copies; creating "
                "another risks the 65th failing. Not created - the next method reads "
                "the current file." % (volume_normalized, existing, MAX_SHADOW_COPIES_PER_VOLUME)
            )
            return ShadowCopyCreationResult(
                success=False,
                shadow_copy=None,
                duration_seconds=0.0,
                pre_creation_checks=PreCreationCheckResult(
                    all_passed=False,
                    checks={"below_copy_ceiling": False},
                    blocking_issues=[msg],
                    warnings=[],
                    auto_fix_attempted=False,
                    auto_fix_results=None
                ),
                vssadmin_result=VssAdminResult(
                    returncode=-1, stdout="", stderr="", duration_seconds=0.0, command=""
                ),
                error=VssAdminError(
                    error_code=-1,
                    error_category="volume_full",
                    error_message="Volume at the shadow copy ceiling",
                    technical_details=(
                        "Volume %s holds %d shadow copies; the refusal threshold is %d "
                        "(ceiling %d)." % (volume_normalized, existing, CREATE_REFUSE_AT,
                                           MAX_SHADOW_COPIES_PER_VOLUME)
                    ),
                    user_friendly_message=msg,
                    remediation_steps=[
                        "No copy was created; the next access method reads the current file",
                        "Review the volume's shadow copies: vssadmin list shadows",
                    ],
                    is_retryable=False
                ),
                diagnostics=None,
                remediation_steps=[
                    "No copy was created on %s; the next access method reads the current file"
                    % volume_normalized
                ]
            )

        # Mark volume as attempted BEFORE calling create_shadow_copy
        # This ensures we track the attempt even if the manager's internal tracking fails
        self._creation_attempted[volume_normalized] = True
        logger.debug(f"[VSSAccessStrategy] Marked volume {volume_normalized} as attempted")
        
        # Delegate to ShadowCopyManager for actual creation with diagnostics
        logger.info(f"[VSSAccessStrategy] Delegating to ShadowCopyManager for volume {volume_normalized}")
        start_time = time.time()
        
        result = self.shadow_manager.create_shadow_copy(volume=volume_normalized, timeout=120)
        
        duration = time.time() - start_time
        
        # Log the outcome
        if result.success:
            logger.info(
                f"[VSSAccessStrategy] Shadow copy creation succeeded for volume {volume_normalized} "
                f"(duration: {duration:.2f}s)"
            )
        else:
            logger.error(
                f"[VSSAccessStrategy] Shadow copy creation failed for volume {volume_normalized} "
                f"(duration: {duration:.2f}s): {result.error.error_message if result.error else 'Unknown error'}"
            )
        
        return result

    def can_handle(self, file_path: str, artifact_type: str) -> bool:
            """
            Return True if administrator privileges exist.
            Do NOT enumerate shadow copies here - that happens in access_file().

            Args:
                file_path: Path to the file to access
                artifact_type: Type of artifact (not used for VSS)

            Returns:
                True if administrator privileges exist
            """
            return self._check_admin_privileges()


    def access_file(self, file_path: str, dest_path: str) -> 'AccessResult':
        """Attempt to access and copy the file via VSS.
        
        Enhanced with diagnostic-driven shadow copy creation.
        
        Process:
        1. Enumerate shadow copies if not already done
        2. If shadow copy exists, use it
        3. If no shadow copy exists:
           a. Run diagnostics to check if creation is possible
           b. Attempt automatic shadow copy creation
           c. If creation succeeds, retry access
           d. If creation fails, return detailed error report
        
        Args:
            file_path: Source file path
            dest_path: Destination file path
            
        Returns:
            AccessResult containing success status, VSS details, and any errors
            
        Requirements:
            - 8.1: Attempt shadow copy creation when none exist
            - 8.2: Re-enumerate and retry on successful creation
            - 8.3: Report failure with diagnostic information
            - 9.3: Enumerate shadow copies on first access_file() call
            - 9.4: Cache enumeration results
        """
        from .access_result import AccessResult
        
        start_time = time.time()
        
        # Enumerate shadow copies if not already done (lazy enumeration)
        if not self._enumerated:
            self.enumerate_shadow_copies()
        
        # Extract volume from file path
        if len(file_path) >= 2 and file_path[1] == ':':
            volume_letter = file_path[0:2]
            volume = volume_letter + "\\"
        else:
            duration = time.time() - start_time
            error_msg = "Invalid file path format (no drive letter)"
            logger.error(
                f"[VSSAccessStrategy] {error_msg}: {file_path}"
            )
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                error=error_msg,
                duration_seconds=duration,
                status="failed"
            )
        
        # Get shadow copy for this volume
        shadow_copy = self.get_most_recent_shadow_copy(volume)
        
        # Debug logging
        logger.debug(f"[VSS] Attempting to access: {file_path}")
        logger.debug(f"[VSS] Volume: {volume}")
        logger.debug(f"[VSS] Shadow copy found: {shadow_copy is not None}")
        if shadow_copy:
            logger.debug(f"[VSS] Shadow copy ID: {shadow_copy.shadow_copy_id}")

        # A snapshot taken long before this run holds the file as it was then.
        stale = None
        if shadow_copy and not is_fresh_enough(shadow_copy):
            stale, shadow_copy = shadow_copy, None
            age = snapshot_age_seconds(stale)
            when = _created_utc(stale) or "an unknown time"
            logger.warning("[VSS] Newest shadow copy of %s (%s) was taken %s - too old to "
                           "stand in for the live file", volume_letter, stale.shadow_copy_id,
                           when if age is None else "%s (%.0f min ago)" % (when, age / 60.0))
            if not self.allow_snapshot_creation or volume_letter in self._creation_attempted:
                msg = ("The newest shadow copy of %s was taken %s; reading it would return "
                       "the file as it was then, not now. Not used - the next method reads "
                       "the current file." % (volume_letter, when))
                if _custody is not None:
                    _custody.warn("Shadow copy %s on %s (taken %s) was not used: older than %d "
                                  "minutes." % (stale.shadow_copy_id, volume_letter, when,
                                                STALE_AFTER_SECONDS // 60))
                return AccessResult(
                    success=False, source_path=file_path, dest_path=dest_path,
                    strategy_used="vss", error=msg,
                    duration_seconds=time.time() - start_time, status="failed")

        # If no shadow copy exists, attempt diagnostic-driven creation
        if not shadow_copy:
            logger.warning(f"[VSS] No shadow copy found for volume {volume_letter}, attempting diagnostic-driven creation...")
            creation_result = self._attempt_shadow_creation_with_diagnostics(volume_letter)
            if creation_result is None:
                # Creation is switched off (a parse that may only read). There
                # is nothing to fall back to here; the next method takes over.
                return AccessResult(
                    success=False, source_path=file_path, dest_path=dest_path,
                    strategy_used="vss",
                    error="No usable shadow copy of %s, and creating one is turned off"
                          % volume_letter,
                    duration_seconds=time.time() - start_time, status="failed")

            if creation_result.success:
                # Creation succeeded - re-enumerate and get the new shadow copy
                logger.info(f"[VSS] Shadow copy created successfully for volume {volume_letter}")
                self._enumerated = False
                self.enumerate_shadow_copies()
                shadow_copy = self.get_most_recent_shadow_copy(volume)
                if shadow_copy and not is_fresh_enough(shadow_copy):
                    # The listing's newest is not the one just made (a clock or
                    # locale oddity): never fall back to the stale one.
                    shadow_copy = None

                if shadow_copy:
                    logger.info(f"[VSS] Using newly created shadow copy: {shadow_copy.shadow_copy_id}")
            else:
                # Creation failed - generate detailed error report with RED logging
                error_msg = creation_result.error.error_message if creation_result.error else 'Unknown error'
                logger.error(f"[VSS] Shadow copy creation FAILED for volume {volume_letter}: {error_msg}")
                
                # Log detailed diagnostic information
                if creation_result.pre_creation_checks and not creation_result.pre_creation_checks.all_passed:
                    logger.error(f"[VSS] Pre-creation checks FAILED:")
                    for issue in creation_result.pre_creation_checks.blocking_issues:
                        logger.error(f"[VSS]   - {issue}")
                
                # Log vssadmin command output if available
                if creation_result.vssadmin_result:
                    logger.error(f"[VSS] vssadmin return code: {creation_result.vssadmin_result.returncode}")
                    if creation_result.vssadmin_result.stderr:
                        logger.error(f"[VSS] vssadmin stderr: {creation_result.vssadmin_result.stderr}")
                
                # Generate structured error report
                error_report = self.error_reporter.generate_error_report(
                    creation_result,
                    context={
                        'volume': volume_letter,
                        'file_path': file_path,
                        'artifact_type': 'locked_file'
                    }
                )
                
                # Log remediation steps
                if error_report.remediation_steps:
                    logger.error(f"[VSS] Recommended actions to fix VSS issues:")
                    for step in error_report.remediation_steps[:3]:  # Top 3 steps
                        logger.error(f"[VSS]   {step.step_number}. {step.description}")
                        if step.command:
                            logger.error(f"[VSS]      Command: {step.command}")
                
                # Format error for AccessResult
                error_message = error_report.user_friendly_message
                if error_report.remediation_steps:
                    error_message += "\n\nRecommended actions:\n"
                    for step in error_report.remediation_steps[:3]:  # Top 3 steps
                        error_message += f"  {step.step_number}. {step.description}\n"
                        if step.command:
                            error_message += f"     Command: {step.command}\n"
                
                duration = time.time() - start_time
                return AccessResult(
                    success=False,
                    source_path=file_path,
                    dest_path=dest_path,
                    strategy_used="vss",
                    error=error_message,
                    duration_seconds=duration,
                    status="failed"
                )
            
        if not shadow_copy:
            duration = time.time() - start_time
            error_msg = f"No shadow copy found or could be created for volume {volume_letter}"
            logger.error(
                f"[VSSAccessStrategy] {error_msg} (file: {file_path})"
            )
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                error=error_msg,
                duration_seconds=duration,
                status="failed"
            )
        
        # Convert to VSS path
        vss_path = self.get_vss_path(file_path, shadow_copy)
        
        # Debug logging
        logger.debug(f"[VSS] VSS path: {vss_path}")
        logger.debug(f"[VSS] Checking if VSS path exists...")
        vss_exists = os.path.exists(vss_path)
        logger.debug(f"[VSS] VSS path exists: {vss_exists}")
        
        try:
            # Ensure destination directory exists
            dest_dir = os.path.dirname(dest_path)
            if dest_dir and not os.path.exists(dest_dir):
                os.makedirs(dest_dir, exist_ok=True)
            
            # A plain binary copy, not shutil.copy2 (whose metadata copy
            # fails on VSS device paths), written to a temporary sibling that
            # takes the destination's name only once the whole file is
            # written (source_read.copy_source). A copy that fails part way
            # (a byte-range lock met mid-file, a full disk) removes its own
            # partial file and raises; an earlier run's copy at dest_path is
            # never overwritten or removed by a failed one, and nothing else
            # in the folder is touched. The browser tree records every file
            # under its folder as collected, so a truncated copy left there
            # became "collected" evidence. A shadow path is opened read-only,
            # with no access-time hold asked for (a snapshot has none to
            # move). The old `shutil.copy` fallback wrote to dest_path
            # directly and is gone: it met the same lock or full disk.
            _source_read.copy_source(vss_path, dest_path)

            # Get file size after successful copy
            file_size = os.path.getsize(dest_path)

            duration = time.time() - start_time

            sid = shadow_copy.shadow_copy_id
            if (_custody is not None and sid.lower() not in _created_ids()
                    and sid.lower() not in _USED_EXISTING):
                _USED_EXISTING.add(sid.lower())
                _custody.note_shadow_copy("used-existing", shadow_copy_id=sid,
                                          volume=volume_letter,
                                          created_utc=_created_utc(shadow_copy))

            return AccessResult(
                success=True,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                file_size=file_size,
                vss_shadow_copy_id=sid,
                vss_shadow_copy_created=_created_utc(shadow_copy),
                read_path=vss_path,
                duration_seconds=duration,
                status="success"
            )
            
        # The error each branch returns is the exception's class, Windows'
        # words and the WinError (source_read.error_words), never str(e) or
        # the shadow path: both name the user's folder and the examiner's
        # copy (D152-FIX2 M1). A full disk ends "disk full (code 112)", so
        # the tree walk stops on it here too (M2). The log keeps the paths.
        except FileNotFoundError as e:
            # File doesn't exist in shadow copy
            duration = time.time() - start_time
            error_msg = "Not in the shadow copy: %s" % _source_read.error_words(e)
            logger.error(
                f"[VSSAccessStrategy] {error_msg} (original: {file_path}, shadow_copy_id: {shadow_copy.shadow_copy_id})"
            )
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                error=error_msg,
                vss_shadow_copy_id=shadow_copy.shadow_copy_id,
                duration_seconds=duration,
                status="failed"
            )
            
        except PermissionError as e:
            # Still locked even in shadow copy (rare)
            duration = time.time() - start_time
            error_msg = "Shadow copy read refused: %s" % _source_read.error_words(e)
            logger.error(
                f"[VSSAccessStrategy] {error_msg} (file: {file_path}, vss_path: {vss_path}, shadow_copy_id: {shadow_copy.shadow_copy_id})"
            )
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                error=error_msg,
                vss_shadow_copy_id=shadow_copy.shadow_copy_id,
                duration_seconds=duration,
                status="failed"
            )
            
        except OSError as e:
            # Other OS errors
            duration = time.time() - start_time
            error_msg = "Shadow copy read failed: %s" % _source_read.error_words(e)
            logger.error(
                f"[VSSAccessStrategy] {error_msg} (file: {file_path}, vss_path: {vss_path}, shadow_copy_id: {shadow_copy.shadow_copy_id})"
            )
            
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                error=error_msg,
                vss_shadow_copy_id=shadow_copy.shadow_copy_id,
                duration_seconds=duration,
                status="failed"
            )
            
        except Exception as e:
            # Catch-all for unexpected errors
            duration = time.time() - start_time
            error_msg = "Unexpected error reading the shadow copy: %s" % \
                _source_read.error_words(e)
            logger.error(
                f"[VSSAccessStrategy] {error_msg} (file: {file_path}, vss_path: {vss_path}, shadow_copy_id: {shadow_copy.shadow_copy_id})",
                exc_info=True  # Include stack trace for unexpected errors
            )
            return AccessResult(
                success=False,
                source_path=file_path,
                dest_path=dest_path,
                strategy_used="vss",
                error=error_msg,
                vss_shadow_copy_id=shadow_copy.shadow_copy_id,
                duration_seconds=duration,
                status="failed"
            )
    
    def requires_admin(self) -> bool:
        """Check if this strategy requires administrator privileges.
        
        VSS access requires administrator privileges.
        
        Returns:
            True - VSS access requires admin privileges
            
        Requirements:
            - 1.6: Require admin privileges for VSS
        """
        return True
