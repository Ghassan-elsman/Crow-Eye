import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Union

class PathUtils:
    """
    Utility class for forensic path manipulation and OS compatibility.
    Handles case-sensitivity issues, path separators, and forensic image path mapping.
    """

    @staticmethod
    def normalize_path(path: str) -> str:
        """
        Normalizes path separators to the current OS standard.
        """
        if not path:
            return ""
        return os.path.normpath(path.replace('\\', '/'))

    @staticmethod
    def to_forensic_path(path: str) -> str:
        """
        Converts a path to a forensic-standard path (using forward slashes).
        Useful for internal consistency regardless of host OS.
        """
        if not path:
            return "/"
        return path.replace('\\', '/').replace('//', '/')

    @staticmethod
    def get_case_insensitive_path(base_path: str, target_name: str) -> Optional[str]:
        """
        Searches for target_name within base_path case-insensitively on the local file system.
        Supports multi-level nested paths correctly.
        """
        if not os.path.exists(base_path):
            return None
        
        current_path = base_path
        # Normalize slashes and split
        target_name = target_name.replace('\\', '/').strip('/')
        parts = [p for p in target_name.split('/') if p]
        
        for part in parts:
            part_lower = part.lower()
            found_match = False
            try:
                for entry in os.listdir(current_path):
                    if entry.lower() == part_lower:
                        current_path = os.path.join(current_path, entry)
                        found_match = True
                        break
            except Exception:
                return None
                
            if not found_match:
                return None
                
        return current_path

    @staticmethod
    def join_forensic(*args) -> str:
        """
        Joins path components using forward slashes for forensic image consistency.
        """
        joined = "/".join(str(arg).strip("/") for arg in args if arg)
        return "/" + joined if args and str(args[0]).startswith("/") else joined

    @staticmethod
    def is_windows_path(path: str) -> bool:
        r"""
        Detects if a path follows Windows conventions (e.g., C:\ or \Device\).
        """
        if re.match(r'^[a-zA-Z]:\\', path):
            return True
        if path.startswith('\\\\'):
            return True
        return False

    @staticmethod
    def convert_windows_to_posix(path: str) -> str:
        r"""
        Converts Windows-style paths (C:\Windows) to POSIX-style (/C/Windows).
        Useful for mapping Windows artifacts when running on Linux.
        """
        # Remove drive letter colon
        path = re.sub(r'^([a-zA-Z]):', r'/\1', path)
        return path.replace('\\', '/')

    @staticmethod
    def get_registry_path_parts(reg_path: str) -> List[str]:
        """
        Splits a registry path correctly regardless of which slash is used.
        Registry paths technically use backslashes.
        """
        # Normalize to backslash first as it's the registry standard
        norm_path = reg_path.replace('/', '\\')
        return [p for p in norm_path.split('\\') if p]

    @staticmethod
    def get_app_root() -> Path:
        """
        Returns the root directory of the application.
        Handles both normal Python execution and PyInstaller bundled EXE execution.
        Use this for accessing bundled assets (icons, default configs, etc.).
        """
        if getattr(sys, 'frozen', False):
            # Running as a bundled EXE
            return Path(sys._MEIPASS)
        else:
            # Running as a script (assumes this file is in project_root/utils/)
            return Path(__file__).resolve().parent.parent

    @staticmethod
    def get_executable_dir() -> Path:
        """
        Returns the directory where the actual executable resides.
        Use this for saving user data, logs, and custom configurations.
        """
        if getattr(sys, 'frozen', False):
            # Path where the .exe file is located
            return Path(sys.executable).parent
        else:
            # When running as script, this is the same as app root
            return PathUtils.get_app_root()

    # ------------------------------------------------------------------
    # Frozen-executable resolvers (EXE build).
    # These mirror get_app_root()/get_executable_dir() but return plain
    # os.path strings via *path_parts, which is what the bundled code and
    # the module-level helpers below expect.
    # ------------------------------------------------------------------
    @staticmethod
    def get_resource_path(*path_parts):
        """
        Get absolute path to a read-only bundled resource. Works in dev and
        in the PyInstaller frozen executable (resolves against sys._MEIPASS).
        Use for schemas, icons, default configs, .qss, react dist, etc.
        """
        try:
            # PyInstaller creates a temp folder and stores its path in _MEIPASS
            base_path = sys._MEIPASS
        except Exception:
            # Resolve to the project root (this file lives in <root>/utils/)
            base_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_path, *path_parts)

    # ------------------------------------------------------------------
    # Where the app writes.
    #
    # The installed app (frozen) writes per-user, never into its install
    # folder: %APPDATA%\CrowEye (LOCALAPPDATA when APPDATA is not set), the
    # folder whose config/ (config/case_history_manager.default_config_dir())
    # keeps global_config.json and the case history. It wrote config/, configs/ and cases/ beside
    # CrowEye.exe and into _internal, because os.access(W_OK) on Windows only
    # reads the read-only attribute and an elevated process can write under
    # Program Files anyway. Bundled defaults are still READ from _MEIPASS
    # (get_resource_path).
    #
    # Run from the source tree, the app keeps writing where it always has:
    # the checkout's own config/ and configs/ (or the per-user folder when the
    # checkout is not writable). A developer's working settings stay with the
    # checkout and apart from an installed EXE's on the same machine.
    # ------------------------------------------------------------------
    @staticmethod
    def get_user_data_dir() -> str:
        """Crow-Eye's per-user folder: %APPDATA%\\CrowEye (created on demand).

        config.case_history_manager.default_config_dir() is its config/, so
        the case history, global settings and the Eye's settings follow it.
        Never raises: when a folder cannot be made (APPDATA on a drive that is
        gone, a profile redirected to a share that is offline), it falls back
        in order to %LOCALAPPDATA%\\CrowEye, ~/.crow-eye and the user's own
        folder in the temp folder (CrowEye-<user>, _temp_folder_name), with
        one WARNING naming the folder it used. Crow
        Eye.py calls this at import, so a raise here would stop the app before
        its window. In the installed app, the first call copies what earlier
        versions wrote beside the EXE (migrate_legacy_user_data)."""
        appdata = os.environ.get('APPDATA')
        local = os.environ.get('LOCALAPPDATA')
        home = os.path.expanduser('~')
        temp_dir = tempfile.gettempdir()
        temp_name = _temp_folder_name()
        key = (appdata, local, home, temp_dir, temp_name, bool(getattr(sys, 'frozen', False)))
        if key in _USER_DIRS:
            return _USER_DIRS[key]

        candidates = []
        if appdata:
            candidates.append(os.path.join(appdata, 'CrowEye'))
        if local:
            candidates.append(os.path.join(local, 'CrowEye'))
        if home and home != '~':
            candidates.append(os.path.join(home, '.crow-eye'))
        # The last resort is the user's own folder in the temp folder, never a
        # name every user of a shared temp folder would share.
        candidates.append(os.path.join(temp_dir, temp_name))

        temp_candidate = candidates[-1]
        base, refused = None, []
        for candidate in candidates:
            try:
                os.makedirs(candidate, exist_ok=True)
            except OSError as exc:
                refused.append("%s (%s)" % (candidate, exc.strerror or exc))
                continue
            if candidate == temp_candidate and not _owned_by_current_user(candidate):
                # In a shared temp folder another user could have made
                # CrowEye-<user> first; makedirs(exist_ok=True) never asks.
                # A fresh folder no one can guess is made instead.
                refused.append("%s (another account owns it)" % candidate)
                break
            base = candidate
            break
        if base is None:
            # The per-user temp folder is someone else's, or a file stands in
            # its place: a fresh folder no one can guess, made for this user.
            try:
                base = tempfile.mkdtemp(prefix=temp_name + "-", dir=temp_dir)
            except OSError as exc:
                refused.append("a fresh folder in %s (%s)" % (temp_dir, exc.strerror or exc))
                base = temp_dir  # exists by definition; nothing is made
        if refused:
            logging.getLogger(__name__).warning(
                "Crow-Eye's per-user folder could not be made or used at %s; using %s instead",
                "; ".join(refused), base)
        _USER_DIRS[key] = base
        if getattr(sys, 'frozen', False):
            try:
                migrate_legacy_user_data(base)
            except Exception as exc:  # never stop the start for a copy
                logging.getLogger(__name__).warning(
                    "Copying earlier settings into %s stopped: %s", base, exc)
        return base

    @staticmethod
    def get_user_configs_dir() -> Path:
        """Where the app's own writable configs go (custom semantic rules,
        the correlation engine's integrated_config.json, cases/, saved
        feathers, wings and pipelines). Installed: <user data>\\configs.
        From source: the checkout's configs/, as before."""
        if getattr(sys, 'frozen', False):
            return Path(PathUtils.get_user_data_dir()) / "configs"
        return PathUtils.get_app_root() / "configs"

    @staticmethod
    def get_data_path(*path_parts):
        """
        Get a writable data path. Use for files the app must modify at
        runtime (user configs, logs, history, status).

        Installed (frozen): always the per-user folder (get_user_data_dir),
        never the install folder. From source: the project directory when
        writable, otherwise the per-user folder.
        """
        if getattr(sys, 'frozen', False):
            return os.path.join(PathUtils.get_user_data_dir(), *path_parts)

        base_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if not os.access(base_path, os.W_OK):
            base_path = PathUtils.get_user_data_dir()
        return os.path.join(base_path, *path_parts)


# What earlier versions of the installed app wrote outside the per-user folder,
# as (where, what, where it goes now under the per-user folder). `where`:
# "exe" is the EXE's folder, "bundle" its _internal (sys._MEIPASS). Only what
# the app itself wrote is listed - the bundle's shipped files (knowledge base,
# schemas) are read from the bundle, not copied.
_LEGACY_USER_DATA = (
    ("exe", "config", "config"),                       # last_case.json, case_<name>.json
    ("exe", "forensic_deps_status.json", "forensic_deps_status.json"),
    ("exe", os.path.join("configs", "semantic_rules_custom.json"),
     os.path.join("configs", "semantic_rules_custom.json")),
    ("exe", "cases", os.path.join("configs", "cases")),  # the case services' relative "cases"
    ("bundle", os.path.join("configs", "integrated_config.json"),
     os.path.join("configs", "integrated_config.json")),
    ("bundle", os.path.join("configs", "cases"), os.path.join("configs", "cases")),
    ("bundle", os.path.join("configs", "feathers"), os.path.join("configs", "feathers")),
    ("bundle", os.path.join("configs", "wings"), os.path.join("configs", "wings")),
    ("bundle", os.path.join("configs", "pipelines"), os.path.join("configs", "pipelines")),
    ("bundle", os.path.join("configs", "weighted_scoring.json"),
     os.path.join("configs", "weighted_scoring.json")),
    ("bundle", os.path.join("configs", "semantic_mapping.json"),
     os.path.join("configs", "semantic_mapping.json")),
)
_MIGRATION_MARK = "legacy_data_copied.json"
_MIGRATED = set()
_USER_DIRS = {}


def _owned_by_current_user(path):
    """True when the current user owns `path`; False when another account
    does, or when the owner cannot be read (never trust what cannot be
    checked).

    Windows: the folder's owner SID (GetNamedSecurityInfoW) against the
    process token's user SID - or its default owner SID, which is what an
    elevated process's new folders get (the Administrators group) - with
    EqualSid, through ctypes alone. POSIX: st_uid against getuid()."""
    try:
        if os.name != "nt":
            return os.stat(path).st_uid == os.getuid()
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PVOID_P = ctypes.POINTER(ctypes.c_void_p)
        advapi32.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
            PVOID_P, PVOID_P, PVOID_P, PVOID_P, PVOID_P]
        advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        advapi32.EqualSid.restype = wintypes.BOOL
        advapi32.IsValidSid.argtypes = [ctypes.c_void_p]
        advapi32.IsValidSid.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION = 1, 0x1
        TOKEN_QUERY, TOKEN_USER, TOKEN_OWNER = 0x0008, 1, 4
        owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        if advapi32.GetNamedSecurityInfoW(
                str(path), SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION,
                ctypes.byref(owner), None, None, None, ctypes.byref(descriptor)) != 0:
            return False
        try:
            if not owner.value or not advapi32.IsValidSid(owner):
                return False
            token = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY,
                                             ctypes.byref(token)):
                return False
            try:
                for info in (TOKEN_USER, TOKEN_OWNER):
                    size = wintypes.DWORD(0)
                    advapi32.GetTokenInformation(token, info, None, 0, ctypes.byref(size))
                    if not size.value:
                        continue
                    buf = ctypes.create_string_buffer(size.value)
                    if not advapi32.GetTokenInformation(token, info, buf, size,
                                                        ctypes.byref(size)):
                        continue
                    # TOKEN_USER and TOKEN_OWNER both start with the SID pointer.
                    sid = ctypes.c_void_p.from_buffer(buf).value
                    if sid and advapi32.IsValidSid(sid) and advapi32.EqualSid(owner, sid):
                        return True
                return False
            finally:
                kernel32.CloseHandle(token)
        finally:
            kernel32.LocalFree(descriptor)
    except Exception:
        return False


def _safe_name(text):
    """A folder-name-safe form of a user name or identifier."""
    out = "".join(c if (c.isalnum() or c in "._-") else "_" for c in str(text)).strip("._ ")
    return out[:64]


def _temp_folder_name():
    """CrowEye-<user>: the per-user folder name for the temp fallback.

    The user name is getpass.getuser() (USERNAME, USER, LOGNAME, LNAME, then
    the password database). When none can be read: Windows asks the logon
    token (GetUserNameW), POSIX uses the numeric user id, and failing those a
    short hash of the home folder - stable for the user, never a fixed name
    shared by everyone."""
    name = ""
    try:
        import getpass
        name = getpass.getuser()
    except Exception:
        name = ""
    if not _safe_name(name) and os.name == "nt":
        try:
            import ctypes
            size = ctypes.c_ulong(257)
            buf = ctypes.create_unicode_buffer(size.value)
            if ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(size)):
                name = buf.value
        except Exception:
            name = ""
    if not _safe_name(name) and hasattr(os, "getuid"):
        try:
            name = "uid%d" % os.getuid()
        except Exception:
            name = ""
    if not _safe_name(name):
        import hashlib
        seed = os.path.expanduser("~") + "|" + os.environ.get("USERPROFILE", "")
        name = "u" + hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:12]
    return "CrowEye-" + _safe_name(name)


def copy_once(pairs, base, mark):
    """Copy each (src, dst) whose dst is missing, once. Returns (copied, failed).

    `mark` (a JSON file) records every destination already settled, as a path
    relative to `base`: copied, or found already there. A settled file is never
    copied again, so the user's edit stays and a file the user deleted is not
    brought back. A copy that failed is not settled, so the next call tries it
    again. The source is never moved or deleted, and nothing is overwritten."""
    import json
    import shutil
    try:
        with open(mark, "r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = {}
    settled = set(state.get("settled") or state.get("copied") or [])
    before = set(settled)
    copied, failed = [], []
    for src, dst in pairs:
        key = os.path.relpath(dst, base).replace(os.sep, "/")
        if key in settled:
            continue
        if os.path.exists(dst):
            settled.add(key)
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        except OSError:
            failed.append(key)
            try:
                if os.path.exists(dst):
                    os.remove(dst)  # no half-copied file is taken as done
            except OSError:
                pass
            continue
        settled.add(key)
        copied.append(key)
    if (not os.path.exists(mark) or settled != before
            or sorted(state.get("failed") or []) != sorted(failed)):
        try:
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            with open(mark, "w", encoding="utf-8") as fh:
                json.dump({"settled": sorted(settled), "failed": sorted(failed)}, fh, indent=1)
        except OSError:
            pass
    return copied, failed


def _files_under(old, new):
    """(src, dst) for a file, or for every file under a folder."""
    if os.path.isfile(old):
        return [(old, new)]
    pairs = []
    if os.path.isdir(old):
        for root, _dirs, files in os.walk(old):
            for name in files:
                src = os.path.join(root, name)
                pairs.append((src, os.path.join(new, os.path.relpath(src, old))))
    return pairs


def migrate_legacy_user_data(user_dir):
    """Copy what an earlier installed version wrote beside the EXE or into
    _internal, into the per-user folder. Existing users lose nothing.

    A file is copied only when the per-user folder has none of that name, and
    the old one is never moved or deleted (a downgrade still finds it). Each
    file is copied once (copy_once): a per-user file the user edits or
    deletes later is left as it is. A copy that failed (a file in use) is
    tried again at the next start; once nothing is left to retry, the start
    does not look again. One INFO line says what was copied."""
    key = os.path.normcase(os.path.abspath(user_dir))
    if key in _MIGRATED:
        return
    _MIGRATED.add(key)
    mark = os.path.join(user_dir, _MIGRATION_MARK)
    try:
        import json
        with open(mark, "r", encoding="utf-8") as fh:
            if not json.load(fh).get("failed"):
                return
    except (OSError, ValueError, AttributeError):
        pass
    roots = {"exe": os.path.dirname(os.path.abspath(sys.executable)),
             "bundle": getattr(sys, "_MEIPASS", None)}
    pairs = []
    for where, old_rel, new_rel in _LEGACY_USER_DATA:
        root = roots.get(where)
        if root:
            pairs.extend(_files_under(os.path.join(root, old_rel),
                                      os.path.join(user_dir, new_rel)))
    copied, failed = copy_once(pairs, user_dir, mark)
    log = logging.getLogger(__name__)
    if copied:
        log.info("Copied %d settings file(s) an earlier version kept in the install folder "
                 "to the per-user folder (the originals are left as they were)", len(copied))
    if failed:
        log.info("%d earlier settings file(s) could not be copied yet; the next start "
                 "tries again: %s", len(failed), ", ".join(failed[:10]))


# Module-level helpers exported for the EXE build. The bundled code imports
# these directly (e.g. `from utils.path_utils import get_resource_path, get_data_path`).
def get_resource_path(*path_parts):
    return PathUtils.get_resource_path(*path_parts)


def get_data_path(*path_parts):
    return PathUtils.get_data_path(*path_parts)


def get_user_data_dir():
    return PathUtils.get_user_data_dir()


def get_user_configs_dir():
    return PathUtils.get_user_configs_dir()
