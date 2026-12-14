"""Round RAM48-R2 (level 1): the planted processes,
the oracles that say what Windows holds for them, a hook that sees every
process handle opened, and the server's write rule as a reference.

THE PLANTED PROCESSES are this file run as a script by the BASE Python
interpreter (never the venv launcher, which would put a second process in
between), with -I -S so that it imports the standard library only:

  parent    starts `listener` and `victim` from the spec the test wrote,
            then idles
  listener  loads a uniquely named copy of python3.dll, listens on
            127.0.0.1:<ephemeral> (loopback only: no firewall prompt), and
            carries a known command line with planted secrets in it
  victim    idles until the test kills it

Each writes `<role>.json` (pid, and for the listener the port and the DLL)
when it is ready, and exits by itself when `stop` appears in its folder or
after MAX_LIFE seconds, so nothing outlives a crashed test run. The test
kills all three in its teardown.

THE ORACLES use means the collector does not: psutil (outside the snapshot),
`whoami` (SID, user and integrity level by its SID), ProcessIdToSessionId,
IsUserAnAdmin, the service manager through psutil, and
subprocess.list2cmdline for the exact command line Windows was given. None
of them opens a protected process: protection is expected from well-known
names (System, smss, csrss, wininit, services), never read by the test.

EVERY SNAPSHOT (`snaprun`) runs in a child interpreter that first puts
itself in a job object capped at MEMORY_LIMIT and proves the cap bites; the
test kills the child's whole tree after CHILD_TIMEOUT. A collector that grows
without bound dies in its child, never in the test or the machine.

THE HOOK (`snaprun` with hook) is installed in that child: it patches ntdll's own
syscall stubs for NtOpenProcess, NtGetNextProcess, NtOpenProcessToken and
NtOpenProcessTokenEx, which every user-mode route to a process or token
handle passes through (kernel32/kernelbase, _winapi, psutil, pywin32), and
records the access mask each call asks for. A stub that is not the known
x64 shape is not patched, and the test skips with the bytes it found. The
child first runs the collector, then a control that opens the listener
with PROCESS_VM_READ itself, which proves the hook sees such an open.

INJECTED FAULTS (`snaprun` with faults; the review pins of 12-10) use the
same stub patching, in the snapshot child only, on planted pids only, and
only while the collector's call runs: a reused pid in SystemProcessInformation
(NtQuerySystemInformation), refused image names and a module walk cut
part-way (NtQueryVirtualMemory), and a failing UDP table
(iphlpapi!GetExtendedUdpTable returns ERROR_NOT_SUPPORTED). Each counts what
it did, so a control proves it bit.
"""
import base64
import ctypes
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
CROW_EYE = os.path.dirname(os.path.dirname(HERE))
MAX_LIFE = 600
CREATE_NO_WINDOW = 0x08000000
# Every snapshot runs in a child capped here, so a collector that grows
# without bound dies in its child instead of taking the machine's memory.
MEMORY_LIMIT = 384 << 20
CHILD_TIMEOUT = 180

# What the light snapshot may ask for (design 2.1.2): QUERY_LIMITED per
# process, QUERY_INFORMATION for the module walk, SYNCHRONIZE. Anything else -
# VM_READ (0x10) above all, MAXIMUM_ALLOWED, GENERIC_*, ALL_ACCESS - fails.
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
SYNCHRONIZE = 0x00100000
PROCESS_VM_READ = 0x0010
ALLOWED_PROCESS_ACCESS = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION | SYNCHRONIZE
TOKEN_QUERY = 0x0008
ALLOWED_TOKEN_ACCESS = TOKEN_QUERY
PROCESS_OPENS = ("NtOpenProcess", "NtGetNextProcess")
TOKEN_OPENS = ("NtOpenProcessToken", "NtOpenProcessTokenEx")

# Protected on every Windows 8.1+ machine, by name (design 4, "PPL"). The
# test never opens them; the collector's own rows are judged.
KNOWN_PROTECTED = {"smss.exe": "PPL", "csrss.exe": "PPL", "wininit.exe": "PPL", "services.exe": "PPL"}
SYSTEM_PID, SYSTEM_PROTECTION = 4, "PP"

INTEGRITY_BY_SID = {"S-1-16-0": "untrusted", "S-1-16-4096": "low", "S-1-16-8192": "medium",
                    "S-1-16-8448": "medium_plus", "S-1-16-12288": "high", "S-1-16-16384": "system"}

TIME_RE = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"


class Missing(Exception):
    """This machine cannot run the fixture (the reason says why)."""


# ======================================================================
#  The design's tables (the design, 2.1.1)
# ======================================================================
COLUMNS = {
    "process_snapshots": [
        "snapshot_id", "taken_at", "finished_at", "trigger", "trigger_ref", "boot_time", "os_build",
        "process_count", "module_count", "connection_count", "not_read_count", "throttle_level",
        "duration_ms", "collector_version", "not_read", "parsed_at"],
    "processes": [
        "pid", "ppid", "process_create_time", "parent_create_time", "image_path", "image_name",
        "command_line", "command_line_state", "user_sid", "user_name", "logon_session_id", "session_id",
        "integrity_level", "elevated", "architecture", "protection", "services", "thread_count",
        "handle_count", "working_set_bytes", "private_bytes", "not_read", "parsed_at"],
    "process_modules": [
        "pid", "process_create_time", "module_path", "base_address", "size_bytes", "mapped_as", "parsed_at"],
    "process_connections": [
        "pid", "process_create_time", "protocol", "local_address", "local_port", "remote_address",
        "remote_port", "state", "connection_create_time", "parsed_at"],
}
# Review ruling 12-10: `owning_module` is dropped (it was always NULL; it
# comes back if it is ever computed), and process_snapshots gains `not_read`
# for what the snapshot as a whole could not read (`connections:<reason>`).
TABLES = tuple(COLUMNS)
IDENTITY = {
    "process_snapshots": ("snapshot_id",),
    "processes": ("pid", "process_create_time"),
    "process_modules": ("pid", "process_create_time", "module_path", "base_address"),
    "process_connections": ("pid", "process_create_time", "protocol", "local_address", "local_port",
                            "remote_address", "remote_port"),
}
INTEGER_COLUMNS = {
    "process_snapshots": ("process_count", "module_count", "connection_count", "not_read_count",
                          "throttle_level", "duration_ms"),
    "processes": ("pid", "ppid", "session_id", "elevated", "thread_count", "handle_count",
                  "working_set_bytes", "private_bytes"),
    "process_modules": ("pid", "size_bytes"),
    "process_connections": ("pid", "local_port", "remote_port"),
}
TIME_COLUMNS = {
    "process_snapshots": ("taken_at", "finished_at", "boot_time", "parsed_at"),
    "processes": ("process_create_time", "parent_create_time", "parsed_at"),
    "process_modules": ("process_create_time", "parsed_at"),
    "process_connections": ("process_create_time", "connection_create_time", "parsed_at"),
}
# Counters that move while a process sits idle. The server's write rule
# compares every column, so these would make a new row per snapshot: kept OUT
# of the "unchanged" comparison here, pending the lead's ruling (contract,
# question 1).
VOLATILE = {"processes": ("thread_count", "handle_count", "working_set_bytes", "private_bytes")}
COMMAND_LINE_SETTING = "processes_command_lines"

# Review ruling 12-10 (L2, L4): the vocabulary, fixed before the server stores it.
#   command_line_state `none`: the process has no command line at all (System
#       and the minimal processes, Registry and Memory Compression). Not a
#       refusal: no `command_line:` item, and it does not count toward
#       not_read_count.
#   reason `isolated`: a secure (VBS / IUM) process, ProcessExtendedBasic-
#       Information IsSecureProcess. What it refuses says `isolated`, never
#       not_found / unavailable / access_denied.
#   reason `exited`: the pid now belongs to another process (its creation
#       time is not the list's): nothing more is read (M2).
#   mapped_as `image_unnamed`: GetMappedFileNameW failed; `image_no_file`
#       only when Windows says the file is gone.
#   `modules:partial`: the module walk stopped part-way.
NO_COMMAND_LINE = {"system": SYSTEM_PID, "registry": None, "memory compression": None}
SECURE_PROCESSES = ("secure system", "lsaiso.exe")
MAPPED_AS = ("image", "image_no_file", "image_unnamed")
# A FILETIME long before any planted process started (2022-06): the create
# time the rewritten list gives a live process (M2's injected pid reuse).
OLD_CREATE_FILETIME = 133000000000000000


# ======================================================================
#  The server's write rule, as a reference (sentinel-schema-server.js `rule`)
# ======================================================================
def server_rule(latest, arriving, key, ignore=("parsed_at",)):
    """The rule, quoted: compare with the row for the same identity carrying
    the latest parsed_at; identical -> touch last_seen_at, no new row;
    different in any column -> a new row; the identity absent from a
    COMPLETE run -> a tombstone. `latest` and `arriving` are lists of dicts
    from two complete runs. Returns (new, touched, tombstoned) as lists of
    identity tuples. `ignore` are the columns outside the comparison."""
    def ident(r):
        return tuple(r[k] for k in key)

    def body(r):
        return {k: v for k, v in r.items() if k not in ignore and k != "id"}

    before = {ident(r): body(r) for r in latest}
    after = {ident(r): body(r) for r in arriving}
    new = [k for k, b in after.items() if k not in before or before[k] != b]
    touched = [k for k, b in after.items() if k in before and before[k] == b]
    tombstoned = [k for k in before if k not in after]
    return new, touched, tombstoned


# ======================================================================
#  Oracles
# ======================================================================
def utc_text(epoch):
    return datetime.datetime.fromtimestamp(int(epoch), datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_text(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def create_time(pid):
    import psutil
    return utc_text(psutil.Process(pid).create_time())


class _SPI(ctypes.Structure):
    """SYSTEM_PROCESS_INFORMATION up to UniqueProcessId (x64 and x86)."""
    _fields_ = [("NextEntryOffset", ctypes.c_ulong), ("NumberOfThreads", ctypes.c_ulong),
                ("WorkingSetPrivateSize", ctypes.c_longlong), ("HardFaultCount", ctypes.c_ulong),
                ("NumberOfThreadsHighWatermark", ctypes.c_ulong), ("CycleTime", ctypes.c_ulonglong),
                ("CreateTime", ctypes.c_longlong), ("UserTime", ctypes.c_longlong),
                ("KernelTime", ctypes.c_longlong), ("NameLength", ctypes.c_ushort),
                ("NameMax", ctypes.c_ushort), ("NameBuffer", ctypes.c_void_p), ("BasePriority", ctypes.c_long),
                ("UniqueProcessId", ctypes.c_void_p)]


SPI_CREATE = _SPI.CreateTime.offset
SPI_PID = _SPI.UniqueProcessId.offset


def filetime_text(ft):
    return (datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=int(ft) // 10)).strftime(
        "%Y-%m-%d %H:%M:%S")


def listed_create_filetime(pid):
    """The CreateTime SystemProcessInformation lists for `pid` (a list, no
    process opened), or None."""
    nt = ctypes.WinDLL("ntdll")
    nt.NtQuerySystemInformation.restype = ctypes.c_long
    nt.NtQuerySystemInformation.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                            ctypes.POINTER(ctypes.c_ulong)]
    size = 1 << 20
    for _ in range(8):
        buf = ctypes.create_string_buffer(size)
        need = ctypes.c_ulong(0)
        st = nt.NtQuerySystemInformation(5, buf, size, ctypes.byref(need)) & 0xFFFFFFFF
        if st == 0xC0000004:
            size = max(size * 2, need.value + (256 << 10))
            continue
        if st:
            return None
        off = 0
        while True:
            if (ctypes.c_void_p.from_buffer(buf, off + SPI_PID).value or 0) == pid:
                return ctypes.c_longlong.from_buffer(buf, off + SPI_CREATE).value
            nxt = ctypes.c_ulong.from_buffer(buf, off).value
            if not nxt:
                return None
            off += nxt
    return None


def _whoami(*args):
    out = subprocess.run(["whoami"] + list(args) + ["/fo", "csv", "/nh"], capture_output=True, text=True,
                         timeout=30, creationflags=CREATE_NO_WINDOW)
    if out.returncode != 0:
        raise Missing("whoami failed: %s" % out.stderr.strip())
    import csv
    return list(csv.reader(out.stdout.splitlines()))


def current_user():
    """(user name as DOMAIN\\user, SID) of this process's token."""
    row = _whoami("/user")[0]
    return row[0], row[1]


def current_integrity():
    for row in _whoami("/groups"):
        if len(row) >= 3 and row[2] in INTEGRITY_BY_SID:
            return INTEGRITY_BY_SID[row[2]]
    raise Missing("whoami /groups names no integrity level")


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def session_of(pid):
    sid = ctypes.c_uint32()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.c_uint32(pid), ctypes.byref(sid)):
        raise Missing("ProcessIdToSessionId(%d) failed" % pid)
    return sid.value


def service_pid(name):
    import psutil
    try:
        return psutil.win_service_get(name).pid()
    except Exception:
        return None


def stable_pids():
    """(pid -> create time) for every process psutil sees, Idle left out."""
    import psutil
    out = {}
    for p in psutil.process_iter():
        if p.pid == 0:
            continue
        try:
            out[p.pid] = p.create_time()
        except Exception:
            out[p.pid] = None
    return out


def secure_pids():
    """The pids of the secure (VBS) processes psutil names (by name only:
    nothing is opened)."""
    import psutil
    out = []
    for p in psutil.process_iter(["name"]):
        if str(p.info.get("name") or "").lower() in SECURE_PROCESSES:
            out.append(p.pid)
    return sorted(out)


def base_python():
    exe = getattr(sys, "_base_executable", None) or sys.executable
    if not os.path.isfile(exe):
        raise Missing("no base Python interpreter at %s" % exe)
    return exe


def secrets_for(marker):
    tag = marker.replace("-", "")
    return {
        "password": "PwRam48%sZ" % tag[-8:],
        "api_key": "KeyRam48%sZ" % tag[-8:],
        "url": "UrlPw%sZ" % tag[-8:],
        "pwd": "ConnPw%sZ" % tag[-8:],
    }


def encoded_command(marker):
    return base64.b64encode(("Write-Output '%s planted'" % marker).encode("utf-16-le")).decode("ascii")


class Planted:
    """The three planted processes, their exact command lines and secrets."""

    def __init__(self, workdir):
        self.workdir = workdir
        self.marker = "ram48r2-" + uuid.uuid4().hex[:12]
        self.secrets = secrets_for(self.marker)
        self.b64 = encoded_command(self.marker)
        self.b64_sha256 = hashlib.sha256(self.b64.encode("ascii")).hexdigest()
        py = base_python()
        src_dll = os.path.join(os.path.dirname(py), "python3.dll")
        if not os.path.isfile(src_dll):
            raise Missing("no python3.dll beside %s to plant as a module" % py)
        self.dll = os.path.realpath(os.path.join(workdir, "ram48_r2_%s.dll" % uuid.uuid4().hex[:10]))
        shutil.copyfile(src_dll, self.dll)
        me = os.path.abspath(__file__)
        self.parent_args = [py, "-I", "-S", me, "parent", workdir, self.marker]
        self.listener_args = [
            py, "-I", "-S", me, "listener", workdir, self.marker,
            "--password", self.secrets["password"],
            "--api-key=" + self.secrets["api_key"],
            "-EncodedCommand", self.b64,
            "https://ram48user:%s@example.invalid/path" % self.secrets["url"],
            "Server=db.example.invalid;Database=ram48;Pwd=%s;" % self.secrets["pwd"]]
        self.victim_args = [py, "-I", "-S", me, "victim", workdir, self.marker]
        self.listener_cmdline = subprocess.list2cmdline(self.listener_args)
        self.parent_cmdline = subprocess.list2cmdline(self.parent_args)
        self.victim_cmdline = subprocess.list2cmdline(self.victim_args)
        with open(os.path.join(workdir, "spec.json"), "w", encoding="utf-8") as f:
            json.dump({"listener": self.listener_args, "victim": self.victim_args, "dll": self.dll}, f)
        self.proc = subprocess.Popen(self.parent_args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        try:
            ready = self._wait(("parent", "listener", "victim"))
        except Exception:
            self.stop()
            raise
        self.parent_pid = ready["parent"]["pid"]
        self.listener_pid = ready["listener"]["pid"]
        self.victim_pid = ready["victim"]["pid"]
        self.port = ready["listener"]["port"]
        if self.parent_pid != self.proc.pid:
            self.stop()
            raise Missing("the planted parent is not the process started (a launcher in between?)")

    def _wait(self, roles, timeout=45):
        deadline = time.time() + timeout
        out = {}
        while time.time() < deadline:
            for r in roles:
                p = os.path.join(self.workdir, r + ".json")
                if r not in out and os.path.isfile(p):
                    try:
                        with open(p, encoding="utf-8") as f:
                            out[r] = json.load(f)
                    except ValueError:
                        pass
            if len(out) == len(roles):
                return out
            if self.proc.poll() is not None:
                raise Missing("the planted parent exited with %s" % self.proc.returncode)
            time.sleep(0.1)
        raise Missing("the planted processes were not ready in %d s: %s" % (timeout, sorted(out)))

    def secret_values(self):
        return list(self.secrets.values()) + [self.b64]

    def pids(self):
        return {"parent": self.parent_pid, "listener": self.listener_pid, "victim": self.victim_pid}

    def kill_victim(self):
        import psutil
        try:
            p = psutil.Process(self.victim_pid)
            p.kill()
            p.wait(15)
        except psutil.NoSuchProcess:
            pass

    def stop(self):
        try:
            open(os.path.join(self.workdir, "stop"), "w").close()
        except OSError:
            pass
        try:
            import psutil
            procs = []
            try:
                root = psutil.Process(self.proc.pid)
                procs = root.children(recursive=True) + [root]
            except psutil.NoSuchProcess:
                pass
            for pid in (getattr(self, "listener_pid", None), getattr(self, "victim_pid", None)):
                if pid:
                    try:
                        procs.append(psutil.Process(pid))
                    except psutil.NoSuchProcess:
                        pass
            for p in procs:
                try:
                    if self.marker in " ".join(p.cmdline()):
                        p.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            psutil.wait_procs(procs, timeout=15)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def database_bytes(db_path):
    """Every byte SQLite keeps for this database: the file, its WAL and journal."""
    out = b""
    for suffix in ("", "-wal", "-journal", "-shm"):
        p = db_path + suffix
        if os.path.isfile(p):
            with open(p, "rb") as f:
                out += f.read()
    return out


# ======================================================================
#  The hook (runs only inside the `snaprun` child)
# ======================================================================
_STUB_HEAD = bytes.fromhex("4C8BD1B8")                                   # mov r10,rcx; mov eax,SSN
_STUB_TAIL = bytes.fromhex("F604250803FE7F01" "7503" "0F05" "C3" "CD2E" "C3")
_LOG = []
_REC = [False]
_KEEP = []


class HookUnavailable(Exception):
    pass


def _k32():
    import ctypes.wintypes as W
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetModuleHandleW.restype = ctypes.c_void_p
    k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    k.GetProcAddress.restype = ctypes.c_void_p
    k.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    k.VirtualAlloc.restype = ctypes.c_void_p
    k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, W.DWORD, W.DWORD]
    k.VirtualProtect.restype = W.BOOL
    k.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, W.DWORD, ctypes.POINTER(W.DWORD)]
    k.FlushInstructionCache.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetProcessId.restype = W.DWORD
    k.GetProcessId.argtypes = [ctypes.c_void_p]
    k.OpenProcess.restype = ctypes.c_void_p
    k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    return k


def _x64_only():
    import platform
    if ctypes.sizeof(ctypes.c_void_p) != 8 or platform.machine().upper() not in ("AMD64", "X86_64"):
        raise HookUnavailable("the hook needs x64 Python on x64 Windows (%s)" % platform.machine())


def _write_code(k, addr, code, name):
    import ctypes.wintypes as W
    old = W.DWORD()
    if not k.VirtualProtect(addr, len(code), 0x40, ctypes.byref(old)):
        raise HookUnavailable("VirtualProtect refused on %s" % name)
    ctypes.memmove(addr, code, len(code))
    k.VirtualProtect(addr, len(code), old.value, ctypes.byref(old))
    k.FlushInstructionCache(k.GetCurrentProcess(), addr, len(code))


_ECX, _EDX, _R8D = b"\x83\xF9", b"\x83\xFA", b"\x41\x83\xF8"   # cmp ecx / edx / r8d, imm8
THREAD_ONLY = (None, ())


def _gate(tid, reg, classes, python, original):
    """x64 code in front of a Python callback: only calls made on thread
    `tid` with an information class (in `reg`) among `classes` reach Python;
    every other call - the loader's worker threads above all, which must
    never wait for the GIL - goes straight to the original stub. With
    `reg` None, every call on thread `tid` reaches Python."""
    if tid >= 1 << 31:
        raise HookUnavailable("thread id %d does not fit the gate's compare" % tid)
    code = bytearray(b"\x65\x48\x8B\x04\x25\x48\x00\x00\x00")      # mov rax, gs:[0x48] (TEB thread id)
    code += b"\x48\x3D" + tid.to_bytes(4, "little")                 # cmp rax, tid
    jne_at = len(code)
    code += b"\x75\x00"                                             # jne original
    je_at = []
    if reg is None:
        je_at.append(len(code))
        code += b"\xEB\x00"                                         # jmp python
    for c in (classes if reg is not None else ()):
        code += reg + bytes([c])
        je_at.append(len(code))
        code += b"\x74\x00"                                         # je python
    orig_at = len(code)
    code += b"\x48\xB8" + original.to_bytes(8, "little") + b"\xFF\xE0"
    py_at = len(code)
    code += b"\x48\xB8" + python.to_bytes(8, "little") + b"\xFF\xE0"
    code[jne_at + 1] = orig_at - (jne_at + 2)
    for at in je_at:
        code[at + 1] = py_at - (at + 2)
    return bytes(code)


def _hook_stubs(stubs):
    """stubs: {ntdll name: (WINFUNCTYPE, make_cb[, (reg, classes)])};
    make_cb(original) returns the Python callback. With (reg, classes), a
    gate (above) lets only this thread's calls of those classes reach it.
    Every stub is checked before any is patched."""
    _x64_only()
    k = _k32()
    k.GetCurrentThreadId.restype = ctypes.c_uint32
    tid = k.GetCurrentThreadId()
    nt = k.GetModuleHandleW("ntdll.dll")
    plan = []
    for name, spec in stubs.items():
        addr = k.GetProcAddress(nt, name.encode())
        if not addr:
            raise HookUnavailable("ntdll has no %s" % name)
        code = ctypes.string_at(addr, 24)
        if code[:4] != _STUB_HEAD or code[8:24] != _STUB_TAIL:
            raise HookUnavailable("%s is not the known x64 syscall stub: %s" % (name, code.hex()))
        plan.append((name, spec, addr, code))
    for name, spec, addr, code in plan:
        proto, make_cb = spec[0], spec[1]
        tramp = k.VirtualAlloc(None, 4096, 0x3000, 0x40)
        if not tramp:
            raise HookUnavailable("VirtualAlloc failed for the %s trampoline" % name)
        ctypes.memmove(tramp, code, 24)
        original = proto(tramp)
        cb = make_cb(original)
        thunk = proto(cb)
        _KEEP.extend([thunk, original, cb])
        dest = ctypes.cast(thunk, ctypes.c_void_p).value
        if len(spec) > 2:
            gate = _gate(tid, spec[2][0], spec[2][1], dest, tramp)
            ctypes.memmove(tramp + 64, gate, len(gate))
            dest = tramp + 64
        _write_code(k, addr, b"\x48\xB8" + dest.to_bytes(8, "little") + b"\xFF\xE0", name)   # mov rax; jmp rax
    return k


def install_hooks():
    """Patch the four syscall stubs; each call is logged as (function,
    access mask, target pid) while _REC[0] is true, then passed on."""
    k = _k32()
    L, H = ctypes.c_long, ctypes.c_void_p
    U = ctypes.c_ulong

    def logger(name, how):
        def make(original):
            def cb(*args):
                if _REC[0]:
                    target = None
                    try:
                        if how == "cid":
                            if args[3]:
                                target = ctypes.cast(args[3], ctypes.POINTER(ctypes.c_size_t))[0]
                        elif args[0]:
                            target = k.GetProcessId(args[0])
                    except Exception:
                        target = -1
                    _LOG.append([name, int(args[1]) & 0xFFFFFFFF, target])
                return original(*args)
            return cb
        return make

    _hook_stubs({
        "NtOpenProcess": (ctypes.WINFUNCTYPE(L, H, U, H, H), logger("NtOpenProcess", "cid")),
        "NtGetNextProcess": (ctypes.WINFUNCTYPE(L, H, U, U, U, H), logger("NtGetNextProcess", "handle")),
        "NtOpenProcessToken": (ctypes.WINFUNCTYPE(L, H, U, H), logger("NtOpenProcessToken", "handle")),
        "NtOpenProcessTokenEx": (ctypes.WINFUNCTYPE(L, H, U, U, H), logger("NtOpenProcessTokenEx", "handle")),
    })


# ---------------------------------------------------------------- injected faults (review pins)
# Each fault acts only while _REC[0] is true (during the collector's call),
# only on the planted pid it names, and counts what it did in _FAULTS, so a
# control can prove it bit. Nothing outside the child's own memory changes.
_FAULTS = {"reuse_rewritten": 0, "names_refused": 0, "walk_refused": 0, "walk_images_seen": 0,
           "udp_patched": False, "udp_after": None, "token_refused": 0, "command_line_not_found": 0,
           "order": {"list": [], "net": [], "open": [], "walk": []}}
STATUS_ACCESS_DENIED = -1073741790          # 0xC0000022
STATUS_UNSUCCESSFUL = -1073741823           # 0xC0000001
STATUS_NOT_FOUND = -1073741275              # 0xC0000225 (Win32 1168, ERROR_NOT_FOUND)
MEM_IMAGE = 0x1000000
PARTIAL_AFTER_IMAGES = 3
UDP_FAILURE = 50                            # ERROR_NOT_SUPPORTED
PROCESS_COMMAND_LINE_INFORMATION = 60
FILE_DEVICE_NETWORK = 0x12                  # the device type of the NSI (and AFD) control codes
ORDER_CAP = 40


class _MBI(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", ctypes.c_uint32), ("PartitionId", ctypes.c_ushort),
                ("RegionSize", ctypes.c_size_t), ("State", ctypes.c_uint32), ("Protect", ctypes.c_uint32),
                ("Type", ctypes.c_uint32)]


def install_faults(faults):
    """faults: {"reuse_pid": pid}       SystemProcessInformation lists `pid`
                                          with OLD_CREATE_FILETIME (its pid
                                          "reused" between the list and the open)
               {"unnamed_pid": pid}     MemoryMappedFilenameInformation (what
                                          GetMappedFileNameW asks) refused for `pid`
               {"partial_pid": pid}     MemoryBasicInformation refused for `pid`
                                          after PARTIAL_AFTER_IMAGES image bases
               {"udp": True}            iphlpapi!GetExtendedUdpTable returns
                                          ERROR_NOT_SUPPORTED (every UDP read)
               {"token_denied_pids": [pid, ...]}
                                        opening these processes' tokens is
                                          refused (STATUS_ACCESS_DENIED)
               {"command_line_not_found_pid": pid}
                                        ProcessCommandLineInformation answers
                                          STATUS_NOT_FOUND for `pid` (a user-mode
                                          process, whose PEB is not NULL)
               {"order": True}          nothing is changed; the order of the
                                          process list (class 5), the network
                                          control calls (NSI, NtDeviceIoControlFile),
                                          the opens of other processes and the
                                          walks of their address spaces is noted
                                          in _FAULTS["order"] as sequence numbers"""
    k = _k32()
    L, H, U = ctypes.c_long, ctypes.c_void_p, ctypes.c_ulong
    own = os.getpid()
    stubs = {}
    order = bool(faults.get("order"))
    seq = [0]

    def note(kind, value=None):
        seq[0] += 1
        o = _FAULTS["order"]
        if kind == "list":
            if len(o["list"]) < ORDER_CAP:
                o["list"].append(seq[0])
        elif o["list"] and len(o[kind]) < ORDER_CAP:
            o[kind].append([seq[0], value])

    reuse = faults.get("reuse_pid")
    if reuse or order:
        def make_list(original):
            def cb(cls, buf, length, ret):
                st = original(cls, buf, length, ret)
                if _REC[0] and cls == 5 and order:
                    note("list")
                if _REC[0] and cls == 5 and reuse and st == 0 and buf:
                    off = 0
                    while True:
                        if (ctypes.c_void_p.from_address(buf + off + SPI_PID).value or 0) == reuse:
                            ctypes.c_longlong.from_address(buf + off + SPI_CREATE).value = OLD_CREATE_FILETIME
                            _FAULTS["reuse_rewritten"] += 1
                        nxt = ctypes.c_ulong.from_address(buf + off).value
                        if not nxt:
                            break
                        off += nxt
                return st
            return cb
        stubs["NtQuerySystemInformation"] = (ctypes.WINFUNCTYPE(L, U, H, U, H), make_list, (_ECX, (5,)))
    unnamed, partial = faults.get("unnamed_pid"), faults.get("partial_pid")
    if unnamed or partial or order:
        def make_vm(original):
            def cb(handle, base, cls, info, length, ret):
                if _REC[0] and cls in (0, 2):
                    pid = k.GetProcessId(handle) if handle else 0
                    if order and cls == 0 and pid and pid != own:
                        note("walk", pid)
                    if cls == 2 and unnamed and pid == unnamed:
                        _FAULTS["names_refused"] += 1
                        return STATUS_ACCESS_DENIED
                    if cls == 0 and partial and pid == partial:
                        if _FAULTS["walk_images_seen"] >= PARTIAL_AFTER_IMAGES:
                            _FAULTS["walk_refused"] += 1
                            return STATUS_UNSUCCESSFUL
                        st = original(handle, base, cls, info, length, ret)
                        if st == 0 and info and length >= ctypes.sizeof(_MBI):
                            m = _MBI.from_address(info)
                            if m.Type == MEM_IMAGE and m.BaseAddress and m.BaseAddress == m.AllocationBase:
                                _FAULTS["walk_images_seen"] += 1
                        return st
                return original(handle, base, cls, info, length, ret)
            return cb
        stubs["NtQueryVirtualMemory"] = (ctypes.WINFUNCTYPE(L, H, H, U, H, ctypes.c_size_t, H), make_vm,
                                         (_R8D, (0, 2)))
    if order:
        def make_open(original):
            def cb(handle, access, attributes, cid):
                if _REC[0] and cid:
                    pid = ctypes.cast(cid, ctypes.POINTER(ctypes.c_size_t))[0]
                    if pid != own:
                        note("open", int(pid))
                return original(handle, access, attributes, cid)
            return cb
        stubs["NtOpenProcess"] = (ctypes.WINFUNCTYPE(L, H, U, H, H), make_open, THREAD_ONLY)

        def make_ioctl(original):
            def cb(handle, event, apc, context, iosb, code, inb, inlen, outb, outlen):
                if _REC[0]:
                    note("net", int(code) & 0xFFFFFFFF)
                return original(handle, event, apc, context, iosb, code, inb, inlen, outb, outlen)
            return cb
        stubs["NtDeviceIoControlFile"] = (ctypes.WINFUNCTYPE(L, H, H, H, H, H, U, H, U, H, U), make_ioctl,
                                          THREAD_ONLY)
    denied = set(int(p) for p in (faults.get("token_denied_pids") or ()))
    if denied:
        def make_token(original):
            def cb(*args):
                if _REC[0] and args[0] and k.GetProcessId(args[0]) in denied:
                    _FAULTS["token_refused"] += 1
                    return STATUS_ACCESS_DENIED
                return original(*args)
            return cb
        stubs["NtOpenProcessToken"] = (ctypes.WINFUNCTYPE(L, H, U, H), make_token, THREAD_ONLY)
        stubs["NtOpenProcessTokenEx"] = (ctypes.WINFUNCTYPE(L, H, U, U, H), make_token, THREAD_ONLY)
    no_cmd = faults.get("command_line_not_found_pid")
    if no_cmd:
        def make_info(original):
            def cb(handle, cls, info, length, ret):
                if _REC[0] and cls == PROCESS_COMMAND_LINE_INFORMATION and handle \
                        and k.GetProcessId(handle) == no_cmd:
                    _FAULTS["command_line_not_found"] += 1
                    return STATUS_NOT_FOUND
                return original(handle, cls, info, length, ret)
            return cb
        stubs["NtQueryInformationProcess"] = (ctypes.WINFUNCTYPE(L, H, U, H, U, H), make_info,
                                              (_EDX, (PROCESS_COMMAND_LINE_INFORMATION,)))
    if stubs:
        _hook_stubs(stubs)
    if faults.get("udp"):
        _x64_only()
        k.LoadLibraryW.restype = ctypes.c_void_p
        k.LoadLibraryW.argtypes = [ctypes.c_wchar_p]
        lib = k.LoadLibraryW("iphlpapi.dll")
        addr = k.GetProcAddress(lib, b"GetExtendedUdpTable") if lib else None
        if not addr:
            raise HookUnavailable("iphlpapi has no GetExtendedUdpTable")
        _write_code(k, addr, b"\xB8" + UDP_FAILURE.to_bytes(4, "little") + b"\xC3",   # mov eax,50; ret
                    "GetExtendedUdpTable")
        _FAULTS["udp_patched"] = True


def _udp_control():
    """After the snapshot: GetExtendedUdpTable, called fresh, still fails."""
    ip = ctypes.WinDLL("iphlpapi")
    f = ip.GetExtendedUdpTable
    f.restype = ctypes.c_uint32
    f.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int, ctypes.c_ulong,
                  ctypes.c_int, ctypes.c_ulong]
    size = ctypes.c_uint32(0)
    return int(f(None, ctypes.byref(size), 0, 2, 2, 0))


def _jsonable(x):
    try:
        json.dumps(x)
        return x
    except TypeError:
        if isinstance(x, dict):
            return {str(k): _jsonable(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [_jsonable(v) for v in x]
        return repr(x)


class _Basic(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
                ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", ctypes.c_uint32), ("f", ctypes.c_size_t),
                ("g", ctypes.c_uint32), ("h", ctypes.c_uint32)]


class _Ext(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcess", ctypes.c_size_t), ("PeakJob", ctypes.c_size_t)]


def _cap_memory(limit):
    """Put this process in a job object whose process memory limit is
    `limit` bytes, and prove that it bites. Returns None, or why not."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job = k.CreateJobObjectW(None, None)
    info = _Ext()
    info.Basic.LimitFlags = 0x100                       # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    info.ProcessMemoryLimit = limit
    if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
        return "no job object here (error %d)" % ctypes.get_last_error()
    try:
        probe = bytearray(2 * limit)
        del probe
        return "the job object's memory limit does not bite here"
    except MemoryError:
        return None


def _peak_working_set():
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32)] + \
                   [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "a", "b", "c", "d",
                                                   "PagefileUsage", "PeakPagefileUsage")]
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(pmc)
    if k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return pmc.PeakWorkingSetSize
    return None


def _snaprun(out_json, spec_json):
    """One snapshot, in this child, capped at MEMORY_LIMIT; with `hook`, under
    the syscall hook and followed by the VM_READ control."""
    with open(spec_json, encoding="utf-8") as f:
        spec = json.load(f)
    out = {"skip": None, "error": None, "result": None, "cpu": None, "peak_working_set": None,
           "opens_snapshot": [], "opens_control": [], "psutil_loaded": None, "pyqt_loaded": None}
    why = _cap_memory(spec["memory_limit"])
    if why:
        out["skip"] = why
        _write(out_json, out)
        return
    hook = spec.get("hook")
    faults = spec.get("faults") or {}
    try:
        if hook:
            install_hooks()
        if faults:
            install_faults(faults)
    except HookUnavailable as e:
        out["skip"] = str(e)
        _write(out_json, out)
        return
    if CROW_EYE not in sys.path:
        sys.path.insert(0, CROW_EYE)
    os.chdir(CROW_EYE)
    try:
        from Artifacts_Collectors import Process_Claw
        fn = getattr(Process_Claw, spec["call"])
        cpu0 = time.process_time()
        _REC[0] = bool(hook or faults)
        try:
            res = fn(spec["target"], **spec["kwargs"])
        finally:
            _REC[0] = False
        out["cpu"] = time.process_time() - cpu0
        out["result"] = _jsonable(res)
        out["psutil_loaded"] = "psutil" in sys.modules
        out["pyqt_loaded"] = sorted(m for m in sys.modules if m.split(".")[0] in ("PyQt5", "PyQt6", "PySide6"))
    except BaseException:
        _REC[0] = False
        out["error"] = traceback.format_exc()[-4000:]
    out["peak_working_set"] = _peak_working_set()
    out["opens_snapshot"] = list(_LOG)
    del _LOG[:]
    if faults:
        if faults.get("udp"):
            _FAULTS["udp_after"] = _udp_control()
        out["faults"] = dict(_FAULTS)
    if not hook:
        _write(out_json, out)
        return
    listener_pid = int(spec["listener_pid"])
    # The control: the hook must see a VM_READ open through each route.
    k = _k32()
    _REC[0] = True
    try:
        h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, listener_pid)
        if h:
            tok = ctypes.c_void_p()
            adv = ctypes.WinDLL("advapi32")
            adv.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
            adv.OpenProcessToken(ctypes.c_void_p(h), TOKEN_QUERY, ctypes.byref(tok))
            if tok.value:
                k.CloseHandle(tok)
            k.CloseHandle(h)
        h = k.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, listener_pid)
        if h:
            k.CloseHandle(h)
        import _winapi
        try:
            h = _winapi.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, listener_pid)
            _winapi.CloseHandle(h)
        except OSError:
            pass
        try:
            import psutil
            psutil.Process(listener_pid).memory_maps()
        except Exception:
            pass
    finally:
        _REC[0] = False
    out["opens_control"] = list(_LOG)
    _write(out_json, out)


def _write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def kill_tree(pid):
    import psutil
    try:
        root = psutil.Process(pid)
        procs = root.children(recursive=True) + [root]
    except psutil.NoSuchProcess:
        return
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=15)


def run_snapshot(workdir, call, target, kwargs, appdata, hook=False, listener_pid=None, faults=None,
                 timeout=CHILD_TIMEOUT):
    """One snapshot in a child interpreter (this test's own, so the venv's
    packages are there), capped at MEMORY_LIMIT, its whole tree killed if it
    outlives `timeout`. `appdata` is the %APPDATA% the child sees (Crow-Eye's
    global settings). `faults` (install_faults) are injected around the
    call. Returns the child's JSON."""
    tag = uuid.uuid4().hex[:8]
    spec_json = os.path.join(workdir, "spec-%s.json" % tag)
    out_json = os.path.join(workdir, "out-%s.json" % tag)
    _write(spec_json, {"call": call, "target": target, "kwargs": kwargs, "hook": hook,
                       "listener_pid": listener_pid, "faults": faults or {}, "memory_limit": MEMORY_LIMIT})
    env = dict(os.environ)
    env["APPDATA"] = appdata
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "snaprun", out_json, spec_json],
                            cwd=CROW_EYE, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, creationflags=CREATE_NO_WINDOW)
    try:
        so, se = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        proc.communicate()
        raise AssertionError("the snapshot took more than %d s" % timeout)
    if not os.path.isfile(out_json):
        raise AssertionError("the snapshot child wrote nothing (exit %s; over %d MB dies): %s %s"
                             % (proc.returncode, MEMORY_LIMIT >> 20, (so or "")[-1500:], (se or "")[-1500:]))
    with open(out_json, encoding="utf-8") as f:
        return json.load(f)


# ======================================================================
#  The planted processes' own code (run as a script)
# ======================================================================
def _ready(workdir, role, **extra):
    extra["pid"] = os.getpid()
    _write(os.path.join(workdir, role + ".json"), extra)


def _idle(workdir):
    deadline = time.time() + MAX_LIFE
    stop = os.path.join(workdir, "stop")
    while time.time() < deadline and not os.path.exists(stop):
        time.sleep(0.5)


def _main(argv):
    role, workdir = argv[1], argv[2]
    if role == "snaprun":
        _snaprun(argv[2], argv[3])
        return
    if role == "parent":
        with open(os.path.join(workdir, "spec.json"), encoding="utf-8") as f:
            spec = json.load(f)
        kids = []
        for r in ("listener", "victim"):
            kids.append(subprocess.Popen(spec[r], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW))
        _ready(workdir, "parent")
        _idle(workdir)
        return
    if role == "listener":
        with open(os.path.join(workdir, "spec.json"), encoding="utf-8") as f:
            spec = json.load(f)
        ctypes.WinDLL(spec["dll"])
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        _ready(workdir, "listener", port=s.getsockname()[1], dll=spec["dll"])
        _idle(workdir)
        s.close()
        return
    if role == "victim":
        _ready(workdir, "victim")
        _idle(workdir)
        return
    raise SystemExit("unknown role %r" % role)


if __name__ == "__main__":
    _main(sys.argv)
