"""Process snapshot collector (live only): what was running, as Windows lists it.

One snapshot
writes four tables into Target_Artifacts/processes.db:

  process_snapshots    one row per snapshot: when, why (trigger), how many
  processes            one row per process, identity (pid, process_create_time)
  process_modules      the images mapped into each process
  process_connections  the TCP and UDP endpoints each process owns

There is no offline form: a process list exists only on a running machine.

WHY ctypes AND NOT psutil (design 2.1.2). The access rights a collector asks
for decide what an EDR sees and what a protected process refuses. psutil picks
its own rights, and its command-line read has used PEB reads. So every handle
here is opened by this module, with these rights and no others:

  * the list itself: NtQuerySystemInformation(SystemProcessInformation), one
    call, no process opened - so protected and other users' processes are
    listed too;
  * per process: PROCESS_QUERY_LIMITED_INFORMATION only, which Windows grants
    even on protected (PPL) processes. It gives the image path, the command
    line (NtQueryInformationProcess(ProcessCommandLineInformation), Windows
    8.1+, read by the kernel: no PEB read, no PROCESS_VM_READ), the
    protection level, the architecture and the token (TOKEN_QUERY only);
  * modules: PROCESS_QUERY_INFORMATION, to walk the address space with
    NtQueryVirtualMemory and name each MEM_IMAGE allocation with
    GetMappedFileNameW. EnumProcessModulesEx and Toolhelp32 are NOT used:
    they read the PEB loader list with PROCESS_VM_READ, and VM_READ opened
    against every process - lsass above all - is the credential-theft
    pattern EDRs alert on. A protected process is not asked at all: its row
    says `modules:protected`.

PROCESS_VM_READ is never asked for, by any route. A refusal is recorded in
`not_read` as `field:reason` and never retried with more rights.

PID REUSE. The list is taken first, the four connection tables right after
it (before any process is opened or walked, so the gap is short), and each
process opened after, so a pid may be freed and given to a new process in
between. After every open (the
QUERY_LIMITED one, and again the QUERY_INFORMATION one for the module walk)
the process's own creation time (GetProcessTimes) is compared with the
list's. On a mismatch the row keeps the list's identity, says `exited`
(`command_line:exited`, `modules:exited`, ...) and nothing more is read: what
the handle reaches is another process. Its pid's connection rows are dropped
too (they would belong to the new process), and the snapshot's own
`not_read` says `connections:exited`.

THE WORDS. `command_line_state` `none`: the process has no command line at
all - Windows answers not_found AND its extended basic information shows a
NULL PebBaseAddress (System, and the minimal processes Registry and Memory
Compression) - not a refusal, so no `command_line:` item. A process with a
PEB that answers not_found was not read: `not_read:not_found`. Reason
`isolated`: a secure (VBS / IUM) process such as Secure System or LsaIso; it
is not asked for its command line or modules, and its command_line, modules
and image_path items say `isolated` (`modules:protected` stays: its
protection level, also true). Every other item of it (token, protection,
architecture, ...) keeps its real reason. Module rows are `image`, `image_no_file` (Windows says the mapped
file is gone) or `image_unnamed` (Windows would not name it);
`modules:partial` means the address-space walk stopped part-way, and the
images found before that are kept. A connection table that cannot be read
(TCP or UDP, v4 or v6, each on its own) leaves the others' rows in place,
puts `connections:<reason>` in the snapshot's `not_read`, and makes
`connection_count` NULL: unknown, never a count that looks complete.

Times are naive UTC 'YYYY-MM-DD HH:MM:SS' (utils/time_utils); `parsed_at` is
the one bookkeeping column, last in every table. Rows are written through
utils/dedupe_insert.insert_new on each table's identity, so a second snapshot
into the same case database adds only what is new: an unchanged process stays
ONE row. Its volatile counters (thread_count, handle_count, working_set_bytes,
private_bytes) are therefore the values at first sight; they are outside the
identity, and the Sentinel server keeps them outside its row hash too, so an
idle process is not a new row at every snapshot.

Command lines follow the setting `processes_command_lines` (Settings ->
Parsing -> Processes): `redacted` (the default; utils/redaction.
redact_command_line), `full` or `off`. An unknown value is `redacted`, never
`full`, and an explicit argument beats the setting (the Sentinel agent maps its
signed `processes.command_lines` onto it).

Standard library only.
"""
import ctypes
import datetime
import logging
import os
import socket
import sqlite3
import struct
import sys
import time
import uuid

logger = logging.getLogger(__name__)

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)
if _root not in sys.path:
    sys.path.insert(0, _root)

from utils.dedupe_insert import Tally, ensure_identity_index, insert_new  # noqa: E402
from utils.redaction import redact_command_line  # noqa: E402
from utils.time_utils import filetime_to_datetime, format_forensic_timestamp  # noqa: E402

DB_NAME = "processes.db"
COLLECTOR_VERSION = "1.0.0"
SETTING = "processes_command_lines"
MODES = ("full", "redacted", "off")
DEFAULT_MODE = "redacted"

# ----------------------------------------------------------------- schema
# One literal statement per table, in this file: a schema reader
# reads the endpoint schema out of this source.
DDL = {
    "process_snapshots": """
        CREATE TABLE IF NOT EXISTS process_snapshots (
            snapshot_id TEXT,
            taken_at TEXT,
            finished_at TEXT,
            trigger TEXT,
            trigger_ref TEXT,
            boot_time TEXT,
            os_build TEXT,
            process_count INTEGER,
            module_count INTEGER,
            connection_count INTEGER,
            not_read_count INTEGER,
            throttle_level INTEGER,
            duration_ms INTEGER,
            collector_version TEXT,
            not_read TEXT,
            parsed_at TEXT
        )""",
    "processes": """
        CREATE TABLE IF NOT EXISTS processes (
            pid INTEGER,
            ppid INTEGER,
            process_create_time TEXT,
            parent_create_time TEXT,
            image_path TEXT,
            image_name TEXT,
            command_line TEXT,
            command_line_state TEXT,
            user_sid TEXT,
            user_name TEXT,
            logon_session_id TEXT,
            session_id INTEGER,
            integrity_level TEXT,
            elevated INTEGER,
            architecture TEXT,
            protection TEXT,
            services TEXT,
            thread_count INTEGER,
            handle_count INTEGER,
            working_set_bytes INTEGER,
            private_bytes INTEGER,
            not_read TEXT,
            parsed_at TEXT
        )""",
    "process_modules": """
        CREATE TABLE IF NOT EXISTS process_modules (
            pid INTEGER,
            process_create_time TEXT,
            module_path TEXT,
            base_address TEXT,
            size_bytes INTEGER,
            mapped_as TEXT,
            parsed_at TEXT
        )""",
    "process_connections": """
        CREATE TABLE IF NOT EXISTS process_connections (
            pid INTEGER,
            process_create_time TEXT,
            protocol TEXT,
            local_address TEXT,
            local_port INTEGER,
            remote_address TEXT,
            remote_port INTEGER,
            state TEXT,
            connection_create_time TEXT,
            parsed_at TEXT
        )""",
}
TABLES = tuple(DDL)


def _ddl_columns(ddl):
    body = ddl[ddl.index("(") + 1:ddl.rindex(")")]
    return [part.split()[0] for part in body.split(",") if part.strip()]


COLUMNS = {t: _ddl_columns(ddl) for t, ddl in DDL.items()}
IDENTITY = {
    "process_snapshots": ("snapshot_id",),
    "processes": ("pid", "process_create_time"),
    "process_modules": ("pid", "process_create_time", "module_path", "base_address"),
    "process_connections": ("pid", "process_create_time", "protocol", "local_address", "local_port",
                            "remote_address", "remote_port"),
}
# Values that move while a process sits idle: kept in the row as seen first,
# never part of what makes a row new (the Sentinel server's row hash leaves
# them out the same way).
VOLATILE = ("thread_count", "handle_count", "working_set_bytes", "private_bytes")

# ----------------------------------------------------------------- Win32
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008

STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
STATUS_BUFFER_TOO_SMALL = 0xC0000023
STATUS_BUFFER_OVERFLOW = 0x80000005
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_MORE_DATA = 234

SystemProcessInformation = 5
SystemProcessIdInformation = 88
ProcessCommandLineInformation = 60
ProcessProtectionInformation = 61
MemoryBasicInformation = 0
MemoryImageInformation = 6
MEM_IMAGE = 0x1000000

TokenUser, TokenStatistics, TokenElevation, TokenIntegrityLevel = 1, 10, 20, 25

_PTR = ctypes.c_void_p
_DWORD = ctypes.c_uint32


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", _PTR)]


class _ProcessInfo(ctypes.Structure):
    """SYSTEM_PROCESS_INFORMATION, up to the fields read here."""
    _fields_ = [
        ("NextEntryOffset", ctypes.c_ulong), ("NumberOfThreads", ctypes.c_ulong),
        ("WorkingSetPrivateSize", ctypes.c_longlong), ("HardFaultCount", ctypes.c_ulong),
        ("NumberOfThreadsHighWatermark", ctypes.c_ulong), ("CycleTime", ctypes.c_ulonglong),
        ("CreateTime", ctypes.c_longlong), ("UserTime", ctypes.c_longlong), ("KernelTime", ctypes.c_longlong),
        ("ImageName", _UnicodeString), ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", _PTR), ("InheritedFromUniqueProcessId", _PTR),
        ("HandleCount", ctypes.c_ulong), ("SessionId", ctypes.c_ulong), ("UniqueProcessKey", _PTR),
        ("PeakVirtualSize", ctypes.c_size_t), ("VirtualSize", ctypes.c_size_t),
        ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t), ("PrivatePageCount", ctypes.c_size_t),
    ]


class _ProcessIdInfo(ctypes.Structure):
    _fields_ = [("ProcessId", _PTR), ("ImageName", _UnicodeString)]


if ctypes.sizeof(_PTR) == 8:
    class _MemoryBasic(ctypes.Structure):
        _fields_ = [("BaseAddress", _PTR), ("AllocationBase", _PTR), ("AllocationProtect", _DWORD),
                    ("PartitionId", ctypes.c_ushort), ("RegionSize", ctypes.c_size_t), ("State", _DWORD),
                    ("Protect", _DWORD), ("Type", _DWORD)]
else:
    class _MemoryBasic(ctypes.Structure):
        _fields_ = [("BaseAddress", _PTR), ("AllocationBase", _PTR), ("AllocationProtect", _DWORD),
                    ("RegionSize", ctypes.c_size_t), ("State", _DWORD), ("Protect", _DWORD), ("Type", _DWORD)]


class _BasicInfo(ctypes.Structure):
    _fields_ = [("ExitStatus", ctypes.c_long), ("PebBaseAddress", _PTR), ("AffinityMask", ctypes.c_size_t),
                ("BasePriority", ctypes.c_long), ("UniqueProcessId", _PTR),
                ("InheritedFromUniqueProcessId", _PTR)]


class _ExtendedBasicInfo(ctypes.Structure):
    """PROCESS_EXTENDED_BASIC_INFORMATION (ProcessBasicInformation with Size
    set): Flags bit 7 is IsSecureProcess."""
    _fields_ = [("Size", ctypes.c_size_t), ("BasicInfo", _BasicInfo), ("Flags", ctypes.c_ulong)]


IS_SECURE_PROCESS = 0x80


class _MemoryImage(ctypes.Structure):
    _fields_ = [("ImageBase", _PTR), ("SizeOfImage", ctypes.c_size_t), ("ImageFlags", ctypes.c_ulong)]


class _SystemInfo(ctypes.Structure):
    _fields_ = [("wProcessorArchitecture", ctypes.c_ushort), ("wReserved", ctypes.c_ushort),
                ("dwPageSize", _DWORD), ("lpMinimumApplicationAddress", _PTR),
                ("lpMaximumApplicationAddress", _PTR), ("dwActiveProcessorMask", ctypes.c_size_t),
                ("dwNumberOfProcessors", _DWORD), ("dwProcessorType", _DWORD),
                ("dwAllocationGranularity", _DWORD), ("wProcessorLevel", ctypes.c_ushort),
                ("wProcessorRevision", ctypes.c_ushort)]


class _OsVersion(ctypes.Structure):
    _fields_ = [("dwOSVersionInfoSize", _DWORD), ("dwMajorVersion", _DWORD), ("dwMinorVersion", _DWORD),
                ("dwBuildNumber", _DWORD), ("dwPlatformId", _DWORD), ("szCSDVersion", ctypes.c_wchar * 128)]


_MODULE_INFO = ctypes.c_ulonglong * 16


class _Tcp4Row(ctypes.Structure):
    _fields_ = [("dwState", _DWORD), ("dwLocalAddr", _DWORD), ("dwLocalPort", _DWORD),
                ("dwRemoteAddr", _DWORD), ("dwRemotePort", _DWORD), ("dwOwningPid", _DWORD),
                ("liCreateTimestamp", ctypes.c_longlong), ("OwningModuleInfo", _MODULE_INFO)]


class _Tcp6Row(ctypes.Structure):
    _fields_ = [("ucLocalAddr", ctypes.c_ubyte * 16), ("dwLocalScopeId", _DWORD), ("dwLocalPort", _DWORD),
                ("ucRemoteAddr", ctypes.c_ubyte * 16), ("dwRemoteScopeId", _DWORD), ("dwRemotePort", _DWORD),
                ("dwState", _DWORD), ("dwOwningPid", _DWORD), ("liCreateTimestamp", ctypes.c_longlong),
                ("OwningModuleInfo", _MODULE_INFO)]


class _Udp4Row(ctypes.Structure):
    _fields_ = [("dwLocalAddr", _DWORD), ("dwLocalPort", _DWORD), ("dwOwningPid", _DWORD),
                ("liCreateTimestamp", ctypes.c_longlong), ("dwFlags", ctypes.c_int),
                ("OwningModuleInfo", _MODULE_INFO)]


class _Udp6Row(ctypes.Structure):
    _fields_ = [("ucLocalAddr", ctypes.c_ubyte * 16), ("dwLocalScopeId", _DWORD), ("dwLocalPort", _DWORD),
                ("dwOwningPid", _DWORD), ("liCreateTimestamp", ctypes.c_longlong), ("dwFlags", ctypes.c_int),
                ("OwningModuleInfo", _MODULE_INFO)]


class _ServiceStatusProcess(ctypes.Structure):
    _fields_ = [("lpServiceName", ctypes.c_wchar_p), ("lpDisplayName", ctypes.c_wchar_p),
                ("dwServiceType", _DWORD), ("dwCurrentState", _DWORD), ("dwControlsAccepted", _DWORD),
                ("dwWin32ExitCode", _DWORD), ("dwServiceSpecificExitCode", _DWORD), ("dwCheckPoint", _DWORD),
                ("dwWaitHint", _DWORD), ("dwProcessId", _DWORD), ("dwServiceFlags", _DWORD)]


_TCP_STATES = {1: "CLOSED", 2: "LISTEN", 3: "SYN_SENT", 4: "SYN_RCVD", 5: "ESTABLISHED", 6: "FIN_WAIT1",
               7: "FIN_WAIT2", 8: "CLOSE_WAIT", 9: "CLOSING", 10: "LAST_ACK", 11: "TIME_WAIT", 12: "DELETE_TCB"}
_SIGNERS = {0: "None", 1: "Authenticode", 2: "CodeGen", 3: "Antimalware", 4: "Lsa", 5: "Windows",
            6: "WinTcb", 7: "WinSystem", 8: "App"}
_MACHINES = {0x8664: "x64", 0x014C: "x86", 0xAA64: "arm64", 0x01C4: "arm"}
# A refusal's reason as a word (`not_read` items are `field:reason`). 1168 is
# what System and the minimal processes (Registry, Memory Compression) answer
# for a command line they do not have; 299 a process with no readable one,
# typically one still starting or already ending.
_WIN32_REASONS = {5: "access_denied", 87: "exited", 6: "invalid_handle", 1: "unsupported", 50: "unsupported",
                  2: "not_found", 3: "not_found", 1168: "not_found", 299: "partial_copy", 31: "unavailable",
                  1314: "privilege_not_held"}


class _Api(object):
    """The Win32 and native calls, bound once with their own argtypes (never
    the shared ctypes.windll objects another module may have re-typed)."""

    def __init__(self):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        n = ctypes.WinDLL("ntdll")
        ip = ctypes.WinDLL("iphlpapi")
        H, D, P, B = _PTR, _DWORD, _PTR, ctypes.c_int
        PD = ctypes.POINTER(_DWORD)

        def bind(lib, name, res, args, optional=False):
            try:
                f = getattr(lib, name)
            except AttributeError:
                if optional:
                    return None
                raise
            f.restype, f.argtypes = res, args
            return f

        self.OpenProcess = bind(k, "OpenProcess", H, [D, B, D])
        self.CloseHandle = bind(k, "CloseHandle", B, [H])
        self.QueryFullProcessImageNameW = bind(k, "QueryFullProcessImageNameW", B,
                                               [H, D, ctypes.c_wchar_p, PD])
        self.IsWow64Process2 = bind(k, "IsWow64Process2", B, [H, ctypes.POINTER(ctypes.c_ushort),
                                                             ctypes.POINTER(ctypes.c_ushort)], optional=True)
        self.IsWow64Process = bind(k, "IsWow64Process", B, [H, ctypes.POINTER(B)])
        self.GetMappedFileNameW = bind(k, "K32GetMappedFileNameW", D, [H, P, ctypes.c_wchar_p, D])
        self.QueryDosDeviceW = bind(k, "QueryDosDeviceW", D, [ctypes.c_wchar_p, ctypes.c_wchar_p, D])
        self.GetLogicalDrives = bind(k, "GetLogicalDrives", D, [])
        self.GetFileAttributesW = bind(k, "GetFileAttributesW", D, [ctypes.c_wchar_p])
        self.GetTickCount64 = bind(k, "GetTickCount64", ctypes.c_ulonglong, [])
        PU = ctypes.POINTER(ctypes.c_ulonglong)
        self.GetProcessTimes = bind(k, "GetProcessTimes", B, [H, PU, PU, PU, PU])
        self.GetSystemInfo = bind(k, "GetNativeSystemInfo", None, [ctypes.POINTER(_SystemInfo)])
        self.NtQuerySystemInformation = bind(n, "NtQuerySystemInformation", ctypes.c_long,
                                             [ctypes.c_ulong, P, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)])
        self.NtQueryInformationProcess = bind(n, "NtQueryInformationProcess", ctypes.c_long,
                                              [H, ctypes.c_ulong, P, ctypes.c_ulong,
                                               ctypes.POINTER(ctypes.c_ulong)])
        self.NtQueryVirtualMemory = bind(n, "NtQueryVirtualMemory", ctypes.c_long,
                                         [H, P, ctypes.c_ulong, P, ctypes.c_size_t,
                                          ctypes.POINTER(ctypes.c_size_t)])
        self.RtlNtStatusToDosError = bind(n, "RtlNtStatusToDosError", ctypes.c_ulong, [ctypes.c_long])
        self.RtlGetVersion = bind(n, "RtlGetVersion", ctypes.c_long, [ctypes.POINTER(_OsVersion)])
        self.OpenProcessToken = bind(a, "OpenProcessToken", B, [H, D, ctypes.POINTER(H)])
        self.GetTokenInformation = bind(a, "GetTokenInformation", B, [H, B, P, D, PD])
        self.LookupAccountSidW = bind(a, "LookupAccountSidW", B,
                                      [ctypes.c_wchar_p, P, ctypes.c_wchar_p, PD, ctypes.c_wchar_p, PD,
                                       ctypes.POINTER(B)])
        self.OpenSCManagerW = bind(a, "OpenSCManagerW", H, [ctypes.c_wchar_p, ctypes.c_wchar_p, D])
        self.CloseServiceHandle = bind(a, "CloseServiceHandle", B, [H])
        self.EnumServicesStatusExW = bind(a, "EnumServicesStatusExW", B,
                                          [H, B, D, D, P, D, PD, PD, PD, ctypes.c_wchar_p])
        self.GetExtendedTcpTable = bind(ip, "GetExtendedTcpTable", D, [P, PD, B, ctypes.c_ulong, B, ctypes.c_ulong])
        self.GetExtendedUdpTable = bind(ip, "GetExtendedUdpTable", D, [P, PD, B, ctypes.c_ulong, B, ctypes.c_ulong])


def _status(value):
    return int(value) & 0xFFFFFFFF


def _reason_win32(code):
    return _WIN32_REASONS.get(int(code), "error_%d" % int(code))


def _reason_nt(api, status):
    if _status(status) == 0xC0000022:
        return "access_denied"
    try:
        return _reason_win32(api.RtlNtStatusToDosError(status))
    except Exception:
        return "error"


def _utc_filetime(value):
    try:
        value = int(value)
        if value <= 0:
            return None
        return format_forensic_timestamp(filetime_to_datetime(value))
    except (ValueError, OverflowError):
        return None


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def _text(dt):
    return format_forensic_timestamp(dt)


# ----------------------------------------------------------------- paths
class _Paths(object):
    """NT device paths (\\Device\\HarddiskVolume3\\...) to DOS paths (C:\\...)."""

    def __init__(self, api):
        self.api = api
        self.devices = []
        mask = api.GetLogicalDrives()
        buf = ctypes.create_unicode_buffer(1024)
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = "%s:" % chr(ord("A") + i)
            if api.QueryDosDeviceW(letter, buf, 1024):
                target = buf.value
                if target and not target.startswith("\\??\\"):
                    self.devices.append((target.lower().rstrip("\\") + "\\", letter + "\\"))
        self.devices.sort(key=lambda d: -len(d[0]))
        self._gone = {}

    def dos(self, nt_path):
        if not nt_path:
            return nt_path
        low = nt_path.lower()
        for device, letter in self.devices:
            if low.startswith(device):
                return letter + nt_path[len(device):]
        if low.startswith("\\device\\mup\\"):
            return "\\\\" + nt_path[len("\\device\\mup\\"):]
        if low.startswith("\\??\\"):
            return nt_path[4:]
        if low.startswith("\\systemroot\\"):
            return os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), nt_path[len("\\systemroot\\"):])
        if low.startswith("\\device\\"):
            # A volume with no drive letter: still a path Windows opens.
            return "\\\\?\\GLOBALROOT" + nt_path
        return nt_path

    def gone(self, path):
        """True only when Windows says the file is not there (a refusal is
        not absence: WindowsApps and other ACL'd folders deny the stat)."""
        if path in self._gone:
            return self._gone[path]
        attrs = self.api.GetFileAttributesW(path)
        missing = attrs == 0xFFFFFFFF and ctypes.get_last_error() in (2, 3)
        self._gone[path] = missing
        return missing


# ----------------------------------------------------------------- readers
def _process_list(api):
    """[dict] from SystemProcessInformation: one call, no process opened."""
    size = 1 << 20
    for _attempt in range(8):
        buf = ctypes.create_string_buffer(size)
        need = ctypes.c_ulong(0)
        st = _status(api.NtQuerySystemInformation(SystemProcessInformation, buf, size, ctypes.byref(need)))
        if st == STATUS_INFO_LENGTH_MISMATCH:
            size = max(size * 2, need.value + (256 << 10))
            continue
        if st != 0:
            raise OSError("NtQuerySystemInformation(SystemProcessInformation) failed: 0x%08X" % st)
        break
    else:
        raise OSError("the process list kept growing past %d bytes" % size)
    out, offset = [], 0
    while True:
        info = _ProcessInfo.from_buffer(buf, offset)
        name = ""
        if info.ImageName.Buffer and info.ImageName.Length:
            name = ctypes.wstring_at(info.ImageName.Buffer, info.ImageName.Length // 2)
        pid = info.UniqueProcessId or 0
        out.append({
            "pid": int(pid), "ppid": int(info.InheritedFromUniqueProcessId or 0),
            "create": int(info.CreateTime), "name": name,
            "session_id": int(info.SessionId), "threads": int(info.NumberOfThreads),
            "handles": int(info.HandleCount), "working_set": int(info.WorkingSetSize),
            "private": int(info.PrivatePageCount),
        })
        if not info.NextEntryOffset:
            break
        offset += info.NextEntryOffset
    return out


def _image_by_pid(api, pid):
    """The NT image path from SystemProcessIdInformation, no process opened:
    the fallback when QueryFullProcessImageNameW is refused."""
    chars = 512
    for _attempt in range(3):
        text = ctypes.create_unicode_buffer(chars)
        info = _ProcessIdInfo()
        info.ProcessId = pid
        info.ImageName.Length = 0
        info.ImageName.MaximumLength = chars * 2
        info.ImageName.Buffer = ctypes.addressof(text)
        st = _status(api.NtQuerySystemInformation(SystemProcessIdInformation, ctypes.byref(info),
                                                  ctypes.sizeof(info), None))
        if st == STATUS_INFO_LENGTH_MISMATCH and info.ImageName.MaximumLength > chars * 2:
            chars = info.ImageName.MaximumLength // 2 + 1
            continue
        if st != 0 or not info.ImageName.Length:
            return None
        return ctypes.wstring_at(ctypes.addressof(text), info.ImageName.Length // 2)
    return None


def _command_line(api, handle):
    """(text, None) or (None, reason): ProcessCommandLineInformation."""
    size = 4096
    for _attempt in range(4):
        buf = ctypes.create_string_buffer(size)
        need = ctypes.c_ulong(0)
        st = api.NtQueryInformationProcess(handle, ProcessCommandLineInformation, buf, size, ctypes.byref(need))
        if _status(st) in (STATUS_INFO_LENGTH_MISMATCH, STATUS_BUFFER_TOO_SMALL, STATUS_BUFFER_OVERFLOW):
            size = max(size * 2, need.value + 64)
            continue
        if st != 0:
            return None, _reason_nt(api, st)
        us = _UnicodeString.from_buffer(buf)
        if not us.Buffer or not us.Length:
            return "", None
        return ctypes.wstring_at(us.Buffer, us.Length // 2), None
    return None, "too_large"


def _protection(api, handle):
    level = ctypes.c_ubyte(0)
    st = api.NtQueryInformationProcess(handle, ProcessProtectionInformation, ctypes.byref(level), 1, None)
    if st != 0:
        return None, _reason_nt(api, st)
    kind = level.value & 7
    if kind == 0:
        return "none", None
    return "%s %s" % ("PPL" if kind == 1 else "PP", _SIGNERS.get(level.value >> 4, str(level.value >> 4))), None


def _same_process(api, handle, listed_create):
    """True when the opened process is the one the list named: its own
    creation time (GetProcessTimes, QUERY_LIMITED is enough) equals the
    list's. False when the pid now belongs to another process. A creation
    time Windows will not give is not proof of reuse: True."""
    if not listed_create:
        return True
    created, exited, kernel, user = (ctypes.c_ulonglong(0) for _ in range(4))
    if not api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel),
                               ctypes.byref(user)):
        return True
    return int(created.value) == int(listed_create)


def _basic_info(api, handle):
    """(secure, no_peb) from ProcessBasicInformation asked in its extended
    form: `secure` when it sets IsSecureProcess (VBS / IUM), `no_peb` when
    PebBaseAddress is NULL (System, Registry, Memory Compression: no user
    mode, so no command line at all). Both False when it is not answered."""
    info = _ExtendedBasicInfo()
    info.Size = ctypes.sizeof(info)
    st = api.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info), None)
    if st != 0:
        return False, False
    return bool(info.Flags & IS_SECURE_PROCESS), not info.BasicInfo.PebBaseAddress


def _architecture(api, handle):
    if api.IsWow64Process2 is not None:
        proc, native = ctypes.c_ushort(0), ctypes.c_ushort(0)
        if api.IsWow64Process2(handle, ctypes.byref(proc), ctypes.byref(native)):
            machine = proc.value or native.value
            return _MACHINES.get(machine, "0x%04x" % machine), None
        return None, _reason_win32(ctypes.get_last_error())
    wow = ctypes.c_int(0)
    if api.IsWow64Process(handle, ctypes.byref(wow)):
        if wow.value:
            return "x86", None
        return ("x64" if struct.calcsize("P") == 8 else "x86"), None
    return None, _reason_win32(ctypes.get_last_error())


def _sid_text(psid):
    """S-1-... from a SID's own bytes (no LocalFree to forget)."""
    head = ctypes.string_at(psid, 8)
    count = head[1]
    auth = int.from_bytes(head[2:8], "big")
    subs = struct.unpack("<%dI" % count, ctypes.string_at(psid + 8, 4 * count)) if count else ()
    return "S-%d-%d%s" % (head[0], auth, "".join("-%d" % s for s in subs)), subs


def _integrity(rid):
    if rid >= 0x5000:
        return "protected"
    if rid >= 0x4000:
        return "system"
    if rid >= 0x3000:
        return "high"
    if rid >= 0x2100:
        return "medium_plus"
    if rid >= 0x2000:
        return "medium"
    if rid >= 0x1000:
        return "low"
    return "untrusted"


class _Token(object):
    """The token facts of one process, read with TOKEN_QUERY only."""

    def __init__(self, api, names):
        self.api, self.names = api, names
        self.buf = ctypes.create_string_buffer(512)

    def _info(self, token, cls, exact=None):
        """`exact`: the classes that refuse any length but their structure's
        own (TokenElevation answers ERROR_BAD_LENGTH to a larger buffer)."""
        need = _DWORD(0)
        if self.api.GetTokenInformation(token, cls, self.buf, exact or len(self.buf), ctypes.byref(need)):
            return self.buf
        err = ctypes.get_last_error()
        if err == ERROR_INSUFFICIENT_BUFFER and need.value > len(self.buf):
            self.buf = ctypes.create_string_buffer(need.value + 64)
            if self.api.GetTokenInformation(token, cls, self.buf, len(self.buf), ctypes.byref(need)):
                return self.buf
            err = ctypes.get_last_error()
        raise OSError(err)

    def _name(self, psid, sid):
        if sid in self.names:
            return self.names[sid]
        name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        n, d, use = _DWORD(256), _DWORD(256), ctypes.c_int(0)
        if self.api.LookupAccountSidW(None, psid, name, ctypes.byref(n), domain, ctypes.byref(d),
                                      ctypes.byref(use)):
            value = ("%s\\%s" % (domain.value, name.value)) if domain.value else name.value
        else:
            value = None
        self.names[sid] = value
        return value

    def read(self, handle, row, not_read):
        token = _PTR()
        if not self.api.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            reason = _reason_win32(ctypes.get_last_error())
            not_read.append("token:%s" % reason)
            return
        try:
            try:
                buf = self._info(token, TokenUser)
                psid = _PTR.from_buffer(buf).value
                sid, _subs = _sid_text(psid)
                row["user_sid"] = sid
                row["user_name"] = self._name(psid, sid)
                if row["user_name"] is None:
                    not_read.append("user_name:not_mapped")
            except OSError as e:
                not_read.append("user:%s" % _reason_win32(e.args[0] if e.args else 0))
            try:
                buf = self._info(token, TokenIntegrityLevel)
                _sid, subs = _sid_text(_PTR.from_buffer(buf).value)
                row["integrity_level"] = _integrity(subs[-1] if subs else 0)
            except OSError as e:
                not_read.append("integrity_level:%s" % _reason_win32(e.args[0] if e.args else 0))
            try:
                buf = self._info(token, TokenElevation, exact=4)
                row["elevated"] = 1 if _DWORD.from_buffer(buf).value else 0
            except OSError as e:
                not_read.append("elevated:%s" % _reason_win32(e.args[0] if e.args else 0))
            try:
                buf = self._info(token, TokenStatistics)
                low, high = struct.unpack_from("<Ii", buf.raw, 8)
                row["logon_session_id"] = "0x%x" % ((high << 32) | low)
            except OSError as e:
                not_read.append("logon_session_id:%s" % _reason_win32(e.args[0] if e.args else 0))
        finally:
            self.api.CloseHandle(token)


def _modules(api, handle, paths, max_address):
    """([(path, base, size, mapped_as)], partial) for every MEM_IMAGE
    allocation; `partial` is True when the walk stopped before the end of the
    address space (what it found is still returned).

    NtQueryVirtualMemory walks the regions (PROCESS_QUERY_INFORMATION, no
    VM_READ); MemoryImageInformation gives an image's whole size, so the walk
    steps over its sections in one go instead of one query per section.
    """
    mbi, mii = _MemoryBasic(), _MemoryImage()
    mbi_size, mii_size = ctypes.sizeof(mbi), ctypes.sizeof(mii)
    query = api.NtQueryVirtualMemory
    images = []
    addr, last_alloc = 0, None
    partial = False
    while addr < max_address:
        if query(handle, addr, MemoryBasicInformation, ctypes.byref(mbi), mbi_size, None) != 0:
            partial = True
            break
        rbase = mbi.BaseAddress or 0
        rsize = mbi.RegionSize
        if not rsize:
            partial = True
            break
        if mbi.Type == MEM_IMAGE:
            alloc = mbi.AllocationBase or 0
            if alloc == rbase:
                if query(handle, rbase, MemoryImageInformation, ctypes.byref(mii), mii_size, None) == 0 \
                        and mii.SizeOfImage:
                    size = (mii.SizeOfImage + 0xFFF) & ~0xFFF
                    images.append([rbase, size])
                    last_alloc = None
                    addr = rbase + max(size, rsize)
                    continue
                images.append([rbase, rsize])
                last_alloc = alloc
            elif alloc == last_alloc:
                images[-1][1] += rsize
        addr = rbase + rsize
    out = []
    name = ctypes.create_unicode_buffer(1024)
    for base, size in images:
        n = api.GetMappedFileNameW(handle, base, name, 1024)
        if n:
            path = paths.dos(name.value)
            out.append((path, base, size, "image_no_file" if paths.gone(path) else "image"))
        else:
            # Windows would not name it: that says nothing about the file.
            out.append((None, base, size, "image_unnamed"))
    return out, partial


def _services(api):
    """{pid: [service names]} for the running Win32 services.

    The engine's own reader (decision D1: the engine never imports the
    agent). The Sentinel agent's EnumServicesStatusExW reader in
    `Sentinel agent/sentinel_agent/facts.py` is the reference this follows;
    the agent can call this one later rather than keep two.
    """
    out = {}
    scm = api.OpenSCManagerW(None, None, 0x0004)            # SC_MANAGER_ENUMERATE_SERVICE
    if not scm:
        raise OSError(ctypes.get_last_error())
    try:
        resume, need, count = _DWORD(0), _DWORD(0), _DWORD(0)
        size = 64 << 10
        for _attempt in range(16):
            buf = ctypes.create_string_buffer(size)
            ok = api.EnumServicesStatusExW(scm, 0, 0x30, 0x1, buf, size, ctypes.byref(need),
                                           ctypes.byref(count), ctypes.byref(resume), None)
            err = 0 if ok else ctypes.get_last_error()
            if not ok and err != ERROR_MORE_DATA:
                raise OSError(err)
            rows = (_ServiceStatusProcess * count.value).from_buffer(buf)
            for r in rows:
                if r.dwProcessId and r.lpServiceName:
                    out.setdefault(int(r.dwProcessId), []).append(r.lpServiceName)
            if ok:
                break
            size = max(size, need.value + 4096)
    finally:
        api.CloseServiceHandle(scm)
    return out


def _table(fetch, af, cls):
    size = _DWORD(0)
    fetch(None, ctypes.byref(size), 0, af, cls, 0)
    for _attempt in range(8):
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = _DWORD(len(buf))
        rc = fetch(buf, ctypes.byref(size), 0, af, cls, 0)
        if rc == 0:
            return buf
        if rc != ERROR_INSUFFICIENT_BUFFER:
            raise OSError(rc)
    raise OSError(ERROR_INSUFFICIENT_BUFFER)


def _rows(buf, row_type):
    """The rows of a MIB_*TABLE_OWNER_MODULE: a DWORD count, then the rows at
    their own alignment (8: each holds a LARGE_INTEGER)."""
    count = _DWORD.from_buffer(buf).value
    return (row_type * count).from_buffer(buf, max(4, ctypes.alignment(row_type)))


def _port(value):
    return socket.ntohs(int(value) & 0xFFFF)


def _v4(value):
    return socket.inet_ntoa(struct.pack("<I", int(value)))


def _v6(arr):
    return socket.inet_ntop(socket.AF_INET6, bytes(arr))


def _tcp4(r):
    return (r.dwOwningPid, "tcp4", _v4(r.dwLocalAddr), _port(r.dwLocalPort), _v4(r.dwRemoteAddr),
            _port(r.dwRemotePort), _TCP_STATES.get(r.dwState, str(r.dwState)), r.liCreateTimestamp)


def _tcp6(r):
    return (r.dwOwningPid, "tcp6", _v6(r.ucLocalAddr), _port(r.dwLocalPort), _v6(r.ucRemoteAddr),
            _port(r.dwRemotePort), _TCP_STATES.get(r.dwState, str(r.dwState)), r.liCreateTimestamp)


def _udp4(r):
    return (r.dwOwningPid, "udp4", _v4(r.dwLocalAddr), _port(r.dwLocalPort), None, None, None, r.liCreateTimestamp)


def _udp6(r):
    return (r.dwOwningPid, "udp6", _v6(r.ucLocalAddr), _port(r.dwLocalPort), None, None, None, r.liCreateTimestamp)


def _connections(api):
    """([(pid, protocol, laddr, lport, raddr, rport, state, created)],
    [reason]) from the TCP and UDP owner tables (TCP_TABLE_OWNER_MODULE_ALL,
    UDP_TABLE_OWNER_MODULE). Each of the four tables is read on its own: one
    that fails gives a reason and leaves the others' rows in place."""
    out, failed = [], []
    for fetch, af, cls, row_type, make in (
            (api.GetExtendedTcpTable, socket.AF_INET, 8, _Tcp4Row, _tcp4),
            (api.GetExtendedTcpTable, socket.AF_INET6, 8, _Tcp6Row, _tcp6),
            (api.GetExtendedUdpTable, socket.AF_INET, 2, _Udp4Row, _udp4),
            (api.GetExtendedUdpTable, socket.AF_INET6, 2, _Udp6Row, _udp6)):
        try:
            buf = _table(fetch, af, cls)
            out.extend(make(r) for r in _rows(buf, row_type))
        except OSError as e:
            reason = _reason_win32(e.args[0] if e.args else 0)
            logger.warning("connection table %s not read: %s", make.__name__.strip("_"), reason)
            failed.append(reason)
    return out, failed


# ----------------------------------------------------------------- the mode
def command_line_mode(command_lines=None):
    """`full`, `redacted` or `off`: the argument, else the global setting,
    else `redacted`. Anything unknown is `redacted`, never `full`."""
    value = command_lines
    if value is None:
        try:
            from config.case_history_manager import read_global_setting
            value = read_global_setting(SETTING, DEFAULT_MODE)
        except Exception:
            value = DEFAULT_MODE
    value = str(value or "").strip().lower()
    return value if value in MODES else DEFAULT_MODE


# ----------------------------------------------------------------- the snapshot
def _dedupe(rows, key_idx):
    seen, out = set(), []
    for r in rows:
        k = tuple(r[i] for i in key_idx)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _exited(row, not_read, mode, fields):
    """The pid now names another process: record it, read nothing more."""
    if mode != "off":
        row["command_line_state"] = "not_read:exited"
    for field in fields:
        if field != "command_line" or mode != "off":
            not_read.append("%s:exited" % field)


# The items of a secure (VBS) process that its isolation explains.
_ISOLATED_FIELDS = ("command_line", "modules", "image_path")


def _read_process(api, tok, paths, p, mode, max_address, by_pid_create):
    """(row dict, modules, reused) for one process; `reused` is True when its
    pid was found to belong to another process (M2). Never raises."""
    pid = p["pid"]
    not_read = []
    row = {"pid": pid, "ppid": p["ppid"], "process_create_time": _utc_filetime(p["create"]),
           "parent_create_time": None, "image_path": None, "image_name": p["name"] or None,
           "command_line": None, "command_line_state": mode, "user_sid": None, "user_name": None,
           "logon_session_id": None, "session_id": p["session_id"], "integrity_level": None,
           "elevated": None, "architecture": None, "protection": None, "services": None,
           "thread_count": p["threads"], "handle_count": p["handles"], "working_set_bytes": p["working_set"],
           "private_bytes": p["private"]}
    # The process now holding ppid is the parent only if it started no later
    # than the child: a newer one is a reused pid, and the parent has exited.
    parent = by_pid_create.get(p["ppid"])
    child = row["process_create_time"]
    if parent is not None and p["ppid"] != pid and (child is None or parent <= child):
        row["parent_create_time"] = parent
    modules = []
    handle = api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
    if not handle:
        reason = _reason_win32(ctypes.get_last_error())
        nt = _image_by_pid(api, pid)
        if nt:
            row["image_path"] = paths.dos(nt)
        else:
            not_read.append("image_path:%s" % reason)
        if mode != "off":
            row["command_line_state"] = "not_read:%s" % reason
            not_read.append("command_line:%s" % reason)
        for field in ("protection", "architecture", "token", "modules"):
            not_read.append("%s:%s" % (field, reason))
        row["not_read"] = ";".join(not_read)
        return row, modules, False
    secure = False
    try:
        if not _same_process(api, handle, p["create"]):
            _exited(row, not_read, mode, ("image_path", "command_line", "protection", "architecture", "token",
                                          "modules"))
            row["not_read"] = ";".join(not_read)
            return row, modules, True
        secure, no_peb = _basic_info(api, handle)
        size = _DWORD(32768)
        text = ctypes.create_unicode_buffer(32768)
        if api.QueryFullProcessImageNameW(handle, 0, text, ctypes.byref(size)):
            row["image_path"] = text.value
        else:
            reason = _reason_win32(ctypes.get_last_error())
            nt = _image_by_pid(api, pid)
            if nt:
                row["image_path"] = paths.dos(nt)
            elif pid > 4:
                not_read.append("image_path:%s" % reason)
        if mode == "off":
            pass
        elif secure:
            # An isolated (VBS) process is not asked: its memory is out of
            # the normal kernel's reach.
            row["command_line_state"] = "not_read:isolated"
            not_read.append("command_line:isolated")
        else:
            cmd, reason = _command_line(api, handle)
            if reason == "not_found" and no_peb:
                # System and the minimal processes have no user mode (a NULL
                # PEB), so no command line at all: nothing was refused. A
                # process with a PEB answering not_found was not read.
                row["command_line_state"] = "none"
            elif reason:
                row["command_line_state"] = "not_read:%s" % reason
                not_read.append("command_line:%s" % reason)
            elif mode == "redacted":
                row["command_line"] = redact_command_line(cmd)
            else:
                row["command_line"] = cmd
        prot, reason = _protection(api, handle)
        row["protection"] = prot
        if reason:
            not_read.append("protection:%s" % reason)
        arch, reason = _architecture(api, handle)
        row["architecture"] = arch
        if reason:
            not_read.append("architecture:%s" % reason)
        tok.read(handle, row, not_read)
    finally:
        api.CloseHandle(handle)
    reused = False
    if prot and prot != "none":
        # A protected process refuses PROCESS_QUERY_INFORMATION to anything
        # not protected itself. It is not asked: the refusal is recorded, and
        # nothing is tried that would bypass it.
        not_read.append("modules:protected")
    elif secure:
        not_read.append("modules:isolated")
    else:
        qh = api.OpenProcess(PROCESS_QUERY_INFORMATION, 0, pid)
        if not qh:
            not_read.append("modules:%s" % _reason_win32(ctypes.get_last_error()))
        else:
            try:
                if not _same_process(api, qh, p["create"]):
                    # Reused between the two opens: what was read above was
                    # this process; the modules would be another's.
                    not_read.append("modules:exited")
                    reused = True
                else:
                    modules, partial = _modules(api, qh, paths, max_address)
                    if partial:
                        not_read.append("modules:partial")
            finally:
                api.CloseHandle(qh)
    if secure:
        # What VBS isolates - the command line, the modules, the image path -
        # says `isolated`. `modules:protected` is kept (the protection level,
        # also true, and why the modules were not asked for). Every other
        # item (the token, protection, architecture, ...) keeps its real
        # reason: isolation is not why it was refused.
        not_read = ["%s:isolated" % item.split(":", 1)[0]
                    if item.split(":", 1)[0] in _ISOLATED_FIELDS and not item.endswith(":protected") else item
                    for item in not_read]
    row["not_read"] = ";".join(not_read)
    return row, modules, reused


def snapshot(db_path, command_lines=None, trigger="scheduled", trigger_ref=None, throttle_level=None):
    """Take one snapshot into `db_path`. Returns Tally.as_result() (records =
    processes) plus success and the snapshot_id."""
    if os.name != "nt":
        return {"success": False, "records": 0, "inserted": 0, "duplicates": 0,
                "error": "the live process snapshot is Windows only"}
    started = time.perf_counter()
    taken = _utc_now()
    mode = command_line_mode(command_lines)
    api = _Api()
    paths = _Paths(api)
    sysinfo = _SystemInfo()
    api.GetSystemInfo(ctypes.byref(sysinfo))
    max_address = int(sysinfo.lpMaximumApplicationAddress or 0x7FFEFFFF)

    procs = [p for p in _process_list(api) if p["pid"] != 0]   # pid 0 is the idle accounting, not a process
    # The connection tables right after the list, before any process is
    # opened or walked: the longer the gap, the likelier a listed pid is
    # reused and handed another process's sockets.
    connections, failed = _connections(api)
    by_pid_create = {p["pid"]: _utc_filetime(p["create"]) for p in procs}
    try:
        services = _services(api)
        services_error = None
    except OSError as e:
        services, services_error = {}, _reason_win32(e.args[0] if e.args else 0)

    tok = _Token(api, {})
    proc_rows, module_rows = [], []
    reused = set()
    for p in procs:
        row, modules, was_reused = _read_process(api, tok, paths, p, mode, max_address, by_pid_create)
        names = services.get(p["pid"])
        if was_reused:
            # The services the SCM lists for this pid are the new process's.
            reused.add(p["pid"])
        elif names:
            row["services"] = ",".join(sorted(set(names), key=str.lower))
        elif services_error:
            row["not_read"] = ";".join(x for x in (row["not_read"], "services:%s" % services_error) if x)
        proc_rows.append(row)
        ct = row["process_create_time"]
        for path, base, size, mapped_as in modules:
            module_rows.append((p["pid"], ct, path, "0x%x" % base, int(size), mapped_as))

    # What the snapshot as a whole could not read (`field:reason`). Any of it
    # leaves connection_count unknown (NULL), never a count that looks whole.
    snapshot_not_read = []
    conn_rows = []
    for reason in failed:
        snapshot_not_read.append("connections:%s" % reason)
    for pid, proto, laddr, lport, raddr, rport, state, created in connections:
        pid = int(pid)
        if pid in reused:
            continue                # the new process's socket, filed under nobody
        conn_rows.append((pid, by_pid_create.get(pid), proto, laddr, lport, raddr, rport, state,
                          _utc_filetime(created)))
    if reused:
        snapshot_not_read.append("connections:exited")
    snapshot_not_read = sorted(set(snapshot_not_read))

    parsed_at = _text(taken)
    pcols = COLUMNS["processes"]
    prows = _dedupe([tuple(r[c] for c in pcols[:-1]) + (parsed_at,) for r in proc_rows],
                    [pcols.index(k) for k in IDENTITY["processes"]])
    mcols = COLUMNS["process_modules"]
    mrows = _dedupe([r + (parsed_at,) for r in module_rows], [mcols.index(k) for k in IDENTITY["process_modules"]])
    ccols = COLUMNS["process_connections"]
    crows = _dedupe([r + (parsed_at,) for r in conn_rows],
                    [ccols.index(k) for k in IDENTITY["process_connections"]])
    not_read_idx = pcols.index("not_read")

    # Every count and time of the snapshot row is computed before anything
    # is written, so the row never records a value from before the work.
    snapshot_id = str(uuid.uuid4())
    # Boot time is the System process's start as the list gives it - the
    # same value as its row's process_create_time. The clock minus the tick
    # count drifts by seconds and is only the fallback.
    system = [p["create"] for p in procs if p["pid"] == 4 and p["create"]]
    boot_text = _utc_filetime(system[0]) if system else None
    if not boot_text:
        boot_text = _text(_utc_now() - datetime.timedelta(milliseconds=int(api.GetTickCount64())))
    version = _OsVersion()
    version.dwOSVersionInfoSize = ctypes.sizeof(version)
    os_build = None
    if api.RtlGetVersion(ctypes.byref(version)) == 0:
        os_build = "%d.%d.%d" % (version.dwMajorVersion, version.dwMinorVersion, version.dwBuildNumber)
    finished = _utc_now()
    snap = (snapshot_id, parsed_at, _text(finished), trigger or "scheduled", trigger_ref, boot_text, os_build,
            len(prows), len(mrows), None if snapshot_not_read else len(crows),
            sum(1 for r in prows if r[not_read_idx]),
            None if throttle_level is None else int(throttle_level),
            int((time.perf_counter() - started) * 1000), COLLECTOR_VERSION,
            ";".join(snapshot_not_read) or None, parsed_at)

    folder = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(folder, exist_ok=True)
    tally = Tally()
    conn = sqlite3.connect(db_path)
    try:
        for t in TABLES:
            conn.execute(DDL[t])
            ensure_identity_index(conn, t, IDENTITY[t])
        insert_new(conn, "processes", pcols, prows, key_cols=IDENTITY["processes"], tally=tally)
        insert_new(conn, "process_modules", mcols, mrows, key_cols=IDENTITY["process_modules"], tally=tally)
        insert_new(conn, "process_connections", ccols, crows, key_cols=IDENTITY["process_connections"],
                   tally=tally)
        insert_new(conn, "process_snapshots", COLUMNS["process_snapshots"], [snap],
                   key_cols=IDENTITY["process_snapshots"], tally=tally)
        conn.commit()
    finally:
        conn.close()
    print("[Processes] %d processes, %d modules, %d connections (%d with fields not read), command lines %s"
          % (len(prows), len(mrows), len(crows), snap[10], mode))
    return tally.as_result(primary="processes", success=True, snapshot_id=snapshot_id, db_path=db_path,
                           command_lines=mode)


def parse_process_data(case_artifacts_dir, command_lines=None, trigger="scheduled", trigger_ref=None,
                       throttle_level=None, windows_partition=None):
    """The live entry: one snapshot into <case_artifacts_dir>/processes.db
    (the folder is made when missing; nothing else creates Target_Artifacts).
    What the desktop's live runner and the Sentinel agent's parse child call.
    `windows_partition` is accepted for the runner's sake: a process list is
    the running system's, whatever partition is being parsed."""
    os.makedirs(case_artifacts_dir, exist_ok=True)
    return snapshot(os.path.join(case_artifacts_dir, DB_NAME), command_lines=command_lines, trigger=trigger,
                    trigger_ref=trigger_ref, throttle_level=throttle_level)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.getcwd(), "Target_Artifacts")
    print(parse_process_data(target))
