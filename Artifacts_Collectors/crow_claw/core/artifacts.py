"""
Artifact Definitions and Configuration
========================================

Defines all forensic artifact types collectible from Windows systems
with their default paths, validation rules, and metadata.

Phase 1: Core Data Model
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import List, Optional
import os
import glob

try:
    from Artifacts_Collectors.browser_paths import BROWSER_SKIP_DIRS, BROWSER_CACHE_DIRS, browser_dir_skipped, browser_root_excluded  # noqa: F401
except ImportError:  # run with Artifacts_Collectors itself on sys.path
    import sys as _sys
    _ac = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _ac not in _sys.path:
        _sys.path.insert(0, _ac)
    from browser_paths import BROWSER_SKIP_DIRS, BROWSER_CACHE_DIRS, browser_dir_skipped, browser_root_excluded  # noqa: F401

try:
    from Artifacts_Collectors.user_artifact_paths import PER_USER_TYPES, UserFolderPlacer  # noqa: F401
except ImportError:
    from user_artifact_paths import PER_USER_TYPES, UserFolderPlacer  # noqa: F401


class ArtifactType(Enum):
    """Enumeration of all collectible forensic artifact types."""
    REGISTRY_HIVES = "Registry"
    PREFETCH = "Prefetch"
    AMCACHE = "AmCache"
    JUMPLISTS_LNK = "link_jumplist"
    MFT = "MFT"
    USN_JOURNAL = "USN"
    RECYCLE_BIN = "RecycleBin"
    EVENT_LOGS = "EVTX"
    SRUM_DATABASE = "SRUM"
    SHIMCACHE = "ShimCache"
    PARTITION_INFO = "PartitionInfo"
    BROWSER = "Browser"
    AI_AGENTS = "AIAgents"


@dataclass
class Artifact:
    """
    Represents a single forensic artifact type.

    Attributes:
        name: Human-readable artifact name
        artifact_type: ArtifactType enum value
        default_paths: List of default Windows paths for this artifact
        custom_paths: User-customized paths
        enabled: Whether this artifact is enabled for collection
        description: Detailed description of the artifact
        required_admin: Whether admin privileges required
        estimated_size: Estimated total size in bytes
    """
    name: str
    artifact_type: ArtifactType
    default_paths: List[str]
    description: str
    required_admin: bool = False
    estimated_size: int = 0
    custom_paths: List[str] = field(default_factory=list)
    enabled: bool = True
    # Keep each collected file at its path relative to the volume root instead
    # of flattening it into one folder per type. Browser profiles need this:
    # every profile has its own "History", and the user / browser / profile a
    # file belongs to is encoded only in where it sits.
    preserve_tree: bool = False
    # Collected only when the caller asks for caches (the browser cache toggle).
    cache_paths: List[str] = field(default_factory=list)

    def get_all_paths(self) -> List[str]:
        """Return all paths (default + custom) for this artifact."""
        return self.default_paths + self.custom_paths

    def add_custom_path(self, path: str) -> None:
        """Add a custom path to this artifact."""
        if path and path not in self.custom_paths:
            self.custom_paths.append(path)

    def remove_custom_path(self, path: str) -> None:
        """Remove a custom path from this artifact."""
        if path in self.custom_paths:
            self.custom_paths.remove(path)

    def clear_custom_paths(self) -> None:
        """Clear all custom paths."""
        self.custom_paths.clear()

    def validate_paths(self) -> tuple[List[str], List[str]]:
        """
        Validate all paths for this artifact.

        Returns:
            Tuple of (valid_paths, invalid_paths)
        """
        valid_paths = []
        invalid_paths = []

        for path in self.get_all_paths():
            try:
                expanded_path = os.path.expandvars(path)
                if os.path.exists(expanded_path):
                    valid_paths.append(path)
                else:
                    invalid_paths.append(path)
            except Exception:
                invalid_paths.append(path)

        return valid_paths, invalid_paths

    def expand_wildcards(self, windows_partition: str = "C:") -> List[str]:
        """
        Expand wildcard paths to actual file list.

        Args:
            windows_partition: Windows partition letter (e.g., "C:")

        Returns:
            List of expanded file paths
        """
        expanded = []
        for path in self.get_all_paths():
            # Replace partition placeholder if present
            expanded_path = path.replace("{PARTITION}", windows_partition)
            expanded_path = os.path.expandvars(expanded_path)

            if "*" in expanded_path or "?" in expanded_path:
                # Expand wildcards
                matches = glob.glob(expanded_path, recursive=True)
                expanded.extend(matches)
            else:
                expanded.append(expanded_path)

        return expanded

    def to_dict(self) -> dict:
        """Convert artifact to dictionary for JSON serialization."""
        return {
            "name": self.name,
            "type": self.artifact_type.value,
            "default_paths": self.default_paths,
            "custom_paths": self.custom_paths,
            "enabled": self.enabled,
            "description": self.description,
            "required_admin": self.required_admin,
            "estimated_size": self.estimated_size
        }


def create_registry_artifact() -> Artifact:
    """Create Registry Hives artifact configuration."""
    return Artifact(
        name="Registry Hives",
        artifact_type=ArtifactType.REGISTRY_HIVES,
        default_paths=[
            r"{PARTITION}\Windows\System32\config\SYSTEM",
            r"{PARTITION}\Windows\System32\config\SOFTWARE",
            r"{PARTITION}\Windows\System32\config\SAM",
            r"{PARTITION}\Windows\System32\config\SECURITY",
            # HKU\.DEFAULT - the profile that applies before anyone logs on,
            # which makes it a persistence location, and it was never collected.
            r"{PARTITION}\Windows\System32\config\DEFAULT",
            # The transaction logs. A hive Windows had open is mid-transaction
            # and its outstanding changes live here; without them an offline
            # parse reports a stale registry. Every one of this machine's
            # hives was dirty when checked.
            r"{PARTITION}\Windows\System32\config\SYSTEM.LOG1",
            r"{PARTITION}\Windows\System32\config\SYSTEM.LOG2",
            r"{PARTITION}\Windows\System32\config\SOFTWARE.LOG1",
            r"{PARTITION}\Windows\System32\config\SOFTWARE.LOG2",
            r"{PARTITION}\Windows\System32\config\SAM.LOG1",
            r"{PARTITION}\Windows\System32\config\SAM.LOG2",
            r"{PARTITION}\Windows\System32\config\SECURITY.LOG1",
            r"{PARTITION}\Windows\System32\config\SECURITY.LOG2",
            r"{PARTITION}\Windows\System32\config\DEFAULT.LOG1",
            r"{PARTITION}\Windows\System32\config\DEFAULT.LOG2",
            # COMPONENTS is the servicing store - installed packages, update
            # and component history - and at some fifty megabytes it is the
            # second largest hive on a stock machine; DRIVERS carries
            # third-party driver installs. Neither was collected, so an offline
            # case could not carve their deleted keys however hard it tried.
            r"{PARTITION}\Windows\System32\config\COMPONENTS",
            r"{PARTITION}\Windows\System32\config\DRIVERS",
            r"{PARTITION}\Windows\System32\config\BBI",
            r"{PARTITION}\Windows\System32\config\ELAM",
            r"{PARTITION}\Windows\System32\config\COMPONENTS.LOG1",
            r"{PARTITION}\Windows\System32\config\COMPONENTS.LOG2",
            r"{PARTITION}\Windows\System32\config\DRIVERS.LOG1",
            r"{PARTITION}\Windows\System32\config\DRIVERS.LOG2",
            r"{PARTITION}\Windows\System32\config\BBI.LOG1",
            r"{PARTITION}\Windows\System32\config\BBI.LOG2",
            r"{PARTITION}\Windows\System32\config\ELAM.LOG1",
            r"{PARTITION}\Windows\System32\config\ELAM.LOG2",
            # RegBack holds an older copy of the same hives. Empty by default
            # since Windows 10 1803, but present on earlier builds and free
            # to ask for.
            r"{PARTITION}\Windows\System32\config\RegBack\SYSTEM",
            r"{PARTITION}\Windows\System32\config\RegBack\SOFTWARE",
            r"{PARTITION}\Windows\System32\config\RegBack\SAM",
            r"{PARTITION}\Windows\System32\config\RegBack\SECURITY",
        ],
        description="Windows Registry hives containing system configuration, software installations, user activity, and security settings",
        required_admin=True,
        # COMPONENTS alone measured 53 MB on the machine this was revised
        # against, and DRIVERS 10 MB.
        estimated_size=165_000_000  # ~165 MB average
    )


def create_ntuser_artifact() -> Artifact:
    """Create NTUSER.DAT artifact configuration (per-user)."""
    return Artifact(
        name="User Registry (NTUSER.DAT)",
        artifact_type=ArtifactType.REGISTRY_HIVES,
        default_paths=[
            r"{PARTITION}\Users\*\NTUSER.DAT",
            r"{PARTITION}\Users\*\NTUSER.DAT.LOG1",
            r"{PARTITION}\Users\*\NTUSER.DAT.LOG2",
            # The service accounts have profiles too, under ServiceProfiles
            # rather than Users. The live parser reads them through
            # HKEY_USERS - LocalService and NetworkService each carry a Run
            # entry on a stock machine - so an offline case needs them
            # collected or it cannot report the same persistence.
            r"{PARTITION}\Windows\ServiceProfiles\LocalService\NTUSER.DAT",
            r"{PARTITION}\Windows\ServiceProfiles\NetworkService\NTUSER.DAT",
            # Their logs too. These hives were added for the Run entries the
            # service accounts carry; a stale read of those is a missed
            # persistence mechanism.
            r"{PARTITION}\Windows\ServiceProfiles\LocalService\NTUSER.DAT.LOG1",
            r"{PARTITION}\Windows\ServiceProfiles\LocalService\NTUSER.DAT.LOG2",
            r"{PARTITION}\Windows\ServiceProfiles\NetworkService\NTUSER.DAT.LOG1",
            r"{PARTITION}\Windows\ServiceProfiles\NetworkService\NTUSER.DAT.LOG2",
        ],
        description="Per-user registry hive containing user-specific settings, recent files, run history, and user activity artifacts",
        required_admin=False,
        estimated_size=20_000_000  # ~20 MB per user
    )


def create_usrclass_artifact() -> Artifact:
    """Create UsrClass.dat artifact configuration (per-user)."""
    return Artifact(
        name="User Class Registry (UsrClass.dat)",
        artifact_type=ArtifactType.REGISTRY_HIVES,
        default_paths=[
            r"{PARTITION}\Users\*\AppData\Local\Microsoft\Windows\UsrClass.dat",
            r"{PARTITION}\Users\*\AppData\Local\Microsoft\Windows\UsrClass.dat.LOG1",
            r"{PARTITION}\Users\*\AppData\Local\Microsoft\Windows\UsrClass.dat.LOG2",
        ],
        description="Per-user registry hive containing Windows Explorer ShellBags (folder access history), file associations, and COM registrations. Critical for complete ShellBags analysis.",
        required_admin=False,
        estimated_size=10_000_000  # ~10 MB per user
    )


def create_prefetch_artifact() -> Artifact:
    """Create Prefetch artifact configuration."""
    return Artifact(
        name="Prefetch Files",
        artifact_type=ArtifactType.PREFETCH,
        default_paths=[
            r"{PARTITION}\Windows\Prefetch\*.pf",
        ],
        description="Prefetch files containing program execution history, launch timestamps, and execution count for each application",
        required_admin=False,
        estimated_size=10_000_000  # ~10 MB
    )


def create_amcache_artifact() -> Artifact:
    """Create AmCache artifact configuration."""
    return Artifact(
        name="AmCache Database",
        artifact_type=ArtifactType.AMCACHE,
        default_paths=[
            r"{PARTITION}\Windows\AppCompat\Programs\Amcache.hve",
            # Amcache.hve is a registry hive and Windows keeps it open, so it
            # is dirty like any other and its outstanding changes live here.
            # Collected without these, it can never be replayed - and this is
            # execution evidence, which is the last place to accept a stale
            # read.
            r"{PARTITION}\Windows\AppCompat\Programs\Amcache.hve.LOG1",
            r"{PARTITION}\Windows\AppCompat\Programs\Amcache.hve.LOG2",
        ],
        description="Application Compatibility Cache containing program execution history, installation records, and execution timestamps",
        required_admin=False,
        estimated_size=50_000_000  # ~50 MB
    )


def create_jumplists_lnk_artifact() -> Artifact:
    """Create Jump Lists and LNK files artifact configuration."""
    return Artifact(
        name="Jump Lists & LNK Files",
        artifact_type=ArtifactType.JUMPLISTS_LNK,
        default_paths=[
            r"{PARTITION}\Users\*\**\*.lnk",
            r"{PARTITION}\Users\*\AppData\Roaming\Microsoft\Windows\Recent\AutomaticDestinations\*",
            r"{PARTITION}\Users\*\AppData\Roaming\Microsoft\Windows\Recent\CustomDestinations\*",
        ],
        description="Shortcut files (.lnk) and Jump Lists tracking recently accessed files, shortcuts, and application usage patterns",
        required_admin=False,
        estimated_size=30_000_000  # ~30 MB
    )


def create_mft_artifact() -> Artifact:
    """Create MFT artifact configuration."""
    return Artifact(
        name="Master File Table (MFT)",
        artifact_type=ArtifactType.MFT,
        default_paths=[
            r"\\.\{PARTITION}\$MFT",  # FIXED: Removed colon after {PARTITION} to avoid double colon
            # Who owns each file: $Secure's $SDS stream, read raw after the
            # $MFT and saved beside it as "$Secure_$SDS" (the name KAPE gives
            # it), so an offline parse names the owners (ntfs_secure.py).
            r"\\.\{PARTITION}\$Secure:$SDS",
        ],
        description="NTFS Master File Table containing complete file system timeline, file metadata, and deleted file recovery data",
        required_admin=True,
        estimated_size=500_000_000  # ~500 MB (varies by drive size)
    )


def create_usn_journal_artifact() -> Artifact:
    """Create USN Journal artifact configuration."""
    return Artifact(
        name="USN Journal",
        artifact_type=ArtifactType.USN_JOURNAL,
        default_paths=[
            r"{PARTITION}\$Extend\$UsnJrnl:$J",  # Via raw disk
        ],
        description="NTFS Update Sequence Number Journal containing detailed file system change log with timestamps for all file operations",
        required_admin=True,
        estimated_size=200_000_000  # ~200 MB
    )


def create_recycle_bin_artifact() -> Artifact:
    """Create Recycle Bin artifact configuration."""
    return Artifact(
        name="Recycle Bin",
        artifact_type=ArtifactType.RECYCLE_BIN,
        default_paths=[
            r"{PARTITION}\$Recycle.Bin\S-1-5-*",
            r"{PARTITION}\$Recycle.Bin\S-1-5-*\$I*",
            r"{PARTITION}\$Recycle.Bin\S-1-5-*\$R*",
        ],
        description="Deleted files and metadata stored in Recycle Bin with original paths and deletion timestamps",
        required_admin=False,
        estimated_size=100_000_000  # ~100 MB average
    )


def create_event_logs_artifact() -> Artifact:
    """Create Event Logs artifact configuration."""
    return Artifact(
        name="Event Logs",
        artifact_type=ArtifactType.EVENT_LOGS,
        default_paths=[
            r"{PARTITION}\Windows\System32\winevt\Logs\System.evtx",
            r"{PARTITION}\Windows\System32\winevt\Logs\Application.evtx",
            r"{PARTITION}\Windows\System32\winevt\Logs\Security.evtx",
            # Device evidence: when a disk arrived and left,
            # with its model and serial. The DriverFrameworks channel is off by
            # default, so on most machines that file is absent or empty.
            r"{PARTITION}\Windows\System32\winevt\Logs\Microsoft-Windows-Partition%4Diagnostic.evtx",
            r"{PARTITION}\Windows\System32\winevt\Logs\Microsoft-Windows-DriverFrameworks-UserMode%4Operational.evtx",
            # The device-installation log and its rotated copies: when a
            # device was first installed (setupapi_dev_log).
            r"{PARTITION}\Windows\INF\setupapi.dev*.log",
        ],
        description="Windows Event Logs (System, Application, Security, and the Partition/Diagnostic and DriverFrameworks-UserMode device channels) containing system events, warnings, errors, security-relevant activities and storage devices connected",
        required_admin=True,
        estimated_size=150_000_000  # ~150 MB total
    )


def create_srum_artifact() -> Artifact:
    """Create SRUM Database artifact configuration."""
    return Artifact(
        name="SRUM Database",
        artifact_type=ArtifactType.SRUM_DATABASE,
        default_paths=[
            r"{PARTITION}\Windows\System32\sru\SRUDB.dat",
            # The ESE checkpoint, flush map and transaction logs. Collected with
            # the database so a dirty SRUDB.dat can be soft-recovered (logs
            # replayed) instead of only repaired with esentutl /p, which discards
            # damaged pages. Wildcards so only the files that exist are taken.
            r"{PARTITION}\Windows\System32\sru\SRUDB.jfm",
            r"{PARTITION}\Windows\System32\sru\SRU*.chk",
            r"{PARTITION}\Windows\System32\sru\SRU*.log",
            r"{PARTITION}\Windows\System32\sru\SRU*.jrs",
        ],
        description="System Resource Usage Monitor database tracking application network usage, power usage, and resource consumption history",
        required_admin=True,
        estimated_size=50_000_000  # ~50 MB
    )


def create_shimcache_artifact() -> Artifact:
    """Create ShimCache artifact configuration (registry-based)."""
    return Artifact(
        name="ShimCache (AppCompat Cache)",
        artifact_type=ArtifactType.SHIMCACHE,
        default_paths=[
            # ShimCache is extracted via Registry parsing
            r"{PARTITION}\Windows\System32\config\SYSTEM",
        ],
        description="Application Compatibility Shim Cache in registry containing program execution history with timestamps and file metadata",
        required_admin=True,
        estimated_size=10_000_000  # ~10 MB
    )


def create_browser_artifact() -> Artifact:
    """Create Web Browsers artifact configuration (Chromium, Gecko, Electron).

    Paths are the browser ROOT folders, copied with their tree preserved
    (``preserve_tree``) so the parser can still tell users and profiles apart.
    Patterns are generic on purpose - any Chromium ``User Data`` root, any Gecko
    vendor root, any Electron app storage - so a browser the parser labels by
    folder name is collected without being listed here.
    """
    u = r"{PARTITION}\Users\*\AppData"
    electron_stores = ("Local Storage", "Session Storage", "IndexedDB", "Service Worker",
                       "Local Extension Settings", "Sync Extension Settings",
                       "Managed Extension Settings")
    electron = []
    for base in ("Roaming", "Local"):
        for depth in (r"*", r"*\*"):
            for store in electron_stores:
                electron.append(u + "\\" + base + "\\" + depth + "\\" + store)
    return Artifact(
        name="Web Browsers",
        artifact_type=ArtifactType.BROWSER,
        default_paths=[
            # Chromium family: every "User Data" root (Chrome, Edge, Brave, Vivaldi,
            # Yandex, CEF hosts ...), plus Opera, whose profile IS the vendor folder.
            u + r"\Local\*\User Data",
            u + r"\Local\*\*\User Data",
            u + r"\Roaming\*\User Data",
            u + r"\Roaming\Opera Software\*",
            # Gecko family: the vendor roots hold profiles.ini and Profiles\.
            u + r"\Roaming\Mozilla",
            u + r"\Roaming\librewolf",
            u + r"\Roaming\LibreWolf",
            u + r"\Roaming\Waterfox",
            u + r"\Roaming\Moonchild Productions",
        ] + electron,
        cache_paths=[
            # Firefox keeps its HTTP cache under AppData\Local at the mirror path.
            u + r"\Local\Mozilla\Firefox\Profiles",
            u + r"\Local\librewolf\Profiles",
            u + r"\Local\LibreWolf\Profiles",
            u + r"\Local\Waterfox\Profiles",
            u + r"\Local\Moonchild Productions\Pale Moon\Profiles",
        ],
        description="Web browser and Electron app profiles (history, downloads, cookies, sessions, storage, extensions, cache) for Chromium, Firefox-family browsers and Electron apps",
        required_admin=False,
        estimated_size=500_000_000,  # ~500 MB per user with cache (varies widely)
        preserve_tree=True,
    )


def create_ai_agents_artifact() -> Artifact:
    """Create the AI agent session records artifact (Claude Code, Gemini CLI, Codex).

    Copied with the tree preserved, like browser profiles: the parser takes the
    owner of each record from the profile folder it sits in. Inside these roots
    only the records the parser reads are copied
    (``ai_agent_paths.ai_agent_file_wanted``) - never a credential file.
    """
    try:
        from Artifacts_Collectors.ai_agent_paths import AI_AGENT_ROOT_PATTERNS
    except ImportError:
        from ai_agent_paths import AI_AGENT_ROOT_PATTERNS
    return Artifact(
        name="AI Agent Sessions",
        artifact_type=ArtifactType.AI_AGENTS,
        default_paths=[r"{PARTITION}\Users\*" + p for p in AI_AGENT_ROOT_PATTERNS],
        description="AI coding agent session records (Claude Code, Gemini CLI, Codex): prompts, "
                    "commands run, files changed and tool calls, per user",
        required_admin=False,
        estimated_size=200_000_000,  # ~200 MB per heavy user (varies widely)
        preserve_tree=True,
    )


def create_partition_info_artifact() -> Artifact:
    """Create Partition Information artifact configuration."""
    return Artifact(
        name="Partition & Disk Information",
        artifact_type=ArtifactType.PARTITION_INFO,
        default_paths=[],  # No file paths - this is system analysis
        description="Complete disk and partition layout analysis including partition types, file systems, sizes, boot configuration, and hidden partitions",
        required_admin=False,  # Can run without admin but gets more info with admin
        estimated_size=1_000_000  # ~1 MB (database file)
    )


# Define all default artifacts in collection order
DEFAULT_ARTIFACTS: List[Artifact] = [
    create_partition_info_artifact(),  # Collect partition info first
    create_registry_artifact(),
    create_ntuser_artifact(),
    create_usrclass_artifact(),  # NEW: Collect UsrClass.dat from all users
    create_event_logs_artifact(),
    create_prefetch_artifact(),
    create_amcache_artifact(),
    create_jumplists_lnk_artifact(),
    create_shimcache_artifact(),
    create_srum_artifact(),
    create_recycle_bin_artifact(),
    create_mft_artifact(),
    create_usn_journal_artifact(),
    # Last: the largest and least bounded artifact (every user's profiles,
    # caches included) must not fill the drive before $MFT and $UsnJrnl.
    create_browser_artifact(),
    create_ai_agents_artifact(),
]


def get_all_artifacts() -> List[Artifact]:
    """
    Get all available artifacts.

    Returns:
        List of all Artifact objects
    """
    return DEFAULT_ARTIFACTS.copy()


def get_artifact_by_type(artifact_type: ArtifactType) -> Optional[Artifact]:
    """
    Get artifact by type.

    Args:
        artifact_type: ArtifactType enum value

    Returns:
        Artifact object or None if not found
    """
    for artifact in DEFAULT_ARTIFACTS:
        if artifact.artifact_type == artifact_type:
            return artifact
    return None


def get_artifacts_by_type(artifact_type: ArtifactType) -> List[Artifact]:
    """
    Get all artifacts of a specific type (some types have multiple artifacts).

    Args:
        artifact_type: ArtifactType enum value

    Returns:
        List of matching Artifact objects
    """
    return [a for a in DEFAULT_ARTIFACTS if a.artifact_type == artifact_type]


def get_admin_required_artifacts() -> List[Artifact]:
    """
    Get all artifacts that require admin privileges.

    Returns:
        List of Artifact objects requiring admin
    """
    return [a for a in DEFAULT_ARTIFACTS if a.required_admin]


def get_enabled_artifacts() -> List[Artifact]:
    """
    Get all enabled artifacts.

    Returns:
        List of enabled Artifact objects
    """
    return [a for a in DEFAULT_ARTIFACTS if a.enabled]
