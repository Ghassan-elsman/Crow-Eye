"""
Plain-English rendering helpers — everything a manager or HR reviewer sees
goes through here so wording stays consistent and non-technical.
"""

import json
import math
import ntpath
import os
import re
from datetime import datetime
from typing import Optional

from uba.utils.timeparse import to_datetime

# Known-folder labels a non-technical reader understands.
_FOLDER_LABELS = [
    (re.compile(r"\$recycle\.bin", re.I), "the Recycle Bin"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]desktop", re.I), "the Desktop"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]documents", re.I), "the Documents folder"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]downloads", re.I), "the Downloads folder"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]pictures", re.I), "the Pictures folder"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]videos", re.I), "the Videos folder"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]music", re.I), "the Music folder"),
    (re.compile(r"[\\/]users[\\/][^\\/]+[\\/]onedrive", re.I), "the OneDrive folder"),
    (re.compile(r"[\\/]windows[\\/]winsxs", re.I), "the Windows system area"),
    (re.compile(r"[\\/]windows[\\/]", re.I), "the Windows system area"),
    (re.compile(r"[\\/]program files( \(x86\))?[\\/]", re.I), "the installed-programs area"),
    (re.compile(r"[\\/]programdata[\\/]", re.I), "a shared application-data area"),
    (re.compile(r"[\\/]appdata[\\/]", re.I), "an application data area"),
    (re.compile(r"[\\/]temp[\\/]|[\\/]tmp[\\/]", re.I), "a temporary folder"),
]

_WINDOWS_WORDS = "the Windows system area"

_USER_AREA_RE = re.compile(
    r"[\\/]users[\\/][^\\/]+[\\/](desktop|documents|downloads|pictures|videos|music|onedrive)",
    re.I)

# Common NTFS 8.3 short names -> their long form, so reconstructed paths (which
# use short names) read as real folders instead of "unknown".
_SHORT_NAME_MAP = {
    "PROGRA~1": "Program Files", "PROGRA~2": "Program Files (x86)",
    "PROGRA~3": "ProgramData", "PROGRAMD~1": "ProgramData",
    "APPLIC~1": "Application Data", "COMMON~1": "Common Files",
    "DOCUME~1": "Documents", "DOWNLO~1": "Downloads", "MICROS~1": "Microsoft",
    "WINDOW~1": "Windows", "SYSTEM~1": "System", "DEFAUL~1": "Default",
}
_NTFS_META_RE = re.compile(r"[\\/]\$[a-z]", re.I)


_VOLUME_ROOT_RE = re.compile(r"^(?:\\\\[?.]\\|\\\?\?\\)?(?:([A-Za-z]):|\\?device\\harddiskvolume\d+|\\?volume\{[^}\\]*\})?",
                             re.I)


def _from_volume_root(raw: str):
    """(drive, steps) of a path: its drive letter ('d:', '' when the path
    names none) and its steps below its volume's root, lower case.
    'D:\\Windows\\x.dll' is ('d:', ['windows', 'x.dll']); './$Extend/$UsnJrnl'
    and '\\Device\\HarddiskVolume3\\$MFT' have no drive."""
    s = str(raw or "").strip().strip('"').replace("/", "\\")
    if s.startswith(".\\"):
        s = s[1:]
    m = _VOLUME_ROOT_RE.match(s)
    drive = (m.group(1).lower() + ":") if m and m.group(1) else ""
    s = s[m.end():] if m else s
    return drive, [_SHORT_NAME_MAP.get(seg.upper(), seg).lower() for seg in s.split("\\") if seg]


def _ntfs_root_file(raw: str) -> bool:
    """Whether a path is one of NTFS's own files by the full edition's _metafile's
    exact structure: a metafile at its volume's root ($MFT, $LogFile, $Secure,
    $Extend ...) or a real child of $Extend ($UsnJrnl, $ObjId, $Quota,
    $Reparse, $RmMetadata). 'C:\\$MFT', 'E:\\$Extend\\$ObjId' and
    './$Extend/$UsnJrnl' are; C:\\$Quota (a folder so named at a root),
    C:\\$MFT\\x.exe, C:\\$Extend\\evil\\x.exe and C:\\Users\\alice\\$Extend are
    not (round UBA-R2, revision 6, LOW-4)."""
    from uba.engine import path_geometry
    steps = _from_volume_root(raw)[1]
    if path_geometry._metafile(steps):
        return True
    # a file in one of NTFS's own metafile folders ($Extend\\$RmMetadata and
    # its $TxfLog and $Txf): its folder is the file system's (revision 7,
    # LOW-B). Never $Extend\\$Deleted: a file there is one deleted while
    # still open (a program that deletes itself while running lands there),
    # a file event of its own (Windows' maintained-files list), never the
    # computer's by its folder (the lead's corrected LOW-B ruling)
    folder = [s.split(":", 1)[0] for s in steps[:-1]]
    return len(steps) >= 2 and tuple(folder) in _METAFILE_FOLDERS and path_geometry._metafile(folder)


# NTFS's own metafile folders whose files are the file system's, by their
# steps below the volume root ($Extend\\$Deleted is not one: see above)
_METAFILE_FOLDERS = frozenset((("$extend", "$rmmetadata"), ("$extend", "$rmmetadata", "$txflog"),
                               ("$extend", "$rmmetadata", "$txf")))


def _recycle_bin(raw: str) -> bool:
    """Whether a path is the Recycle Bin: the exact $Recycle.Bin folder at a
    volume's root, or inside it. Documents\\$Recycle.Bin.bak,
    Desktop\\my$recycle.bin and Users\\alice\\$Recycle.Bin are ordinary folders
    (round UBA-R2, revision 6, LOW-5)."""
    steps = _from_volume_root(raw)[1]
    return bool(steps) and steps[0] == "$recycle.bin"


def _case_windows_folder(raw: str, rules=None, volume=None) -> bool:
    """Whether a path lies in the case's own Windows folder: Windows at the
    root of the case's system drive (its recorded SystemRoot's drive, read
    from the case's rules). A folder merely named Windows elsewhere
    (Users\\Public\\Windows, Users\\alice\\Windows) is not, nor is D:\\Windows on
    a C: case (round UBA-R2, revision 6, the older item). The drive is the
    path's own, or the journal volume it was recorded on; with no case rules
    a Windows folder at a root is the system's, as before."""
    drive, steps = _from_volume_root(raw)
    if not steps or steps[0] != "windows":
        return False
    if rules is None:
        return True
    system = str(getattr(rules, "system_drive", "") or "c:").lower()
    if not drive and volume:
        v = str(volume).strip().lower()
        if re.match(r"^[a-z]:?$", v):
            drive = v[0] + ":"
    return drive == system


def _normalize_path(path: str) -> str:
    """Reconstructed paths look like './Users/analyst/APPLIC~1'. Strip the leading
    './', unify slashes and expand common 8.3 short names."""
    p = str(path).strip().lstrip(".").replace("\\", "/")
    parts = [_SHORT_NAME_MAP.get(seg.upper(), seg) for seg in p.split("/") if seg]
    return "/".join(parts)


UNKNOWN_FOLDER = "an unknown folder"


def folder_label(path: Optional[str], rules=None, volume=None) -> str:
    """Map a filesystem path onto the folder the reader should see.

    Prefers a friendly known-folder name; otherwise returns the **real**
    folder path (8.3-expanded, truncated) rather than 'unknown location'.
    rules are the case's rules (ctx.case_rules) and volume the
    journal volume a relative path was recorded on: with them "the Windows
    system area" is only the case's own Windows folder.
    """
    # "The drive root" only for the root itself. A missing path, a bare file
    # name, or a folder the MFT and journal could not name is "an unknown
    # folder": on one case 141,398 records were said to be created in the
    # drive root because their folder had simply not been read.
    if not path or str(path).strip() == "" or str(path).startswith("["):
        return UNKNOWN_FOLDER
    if str(path).strip() in (".", "/", "./"):
        return "the drive root"
    raw = str(path)
    # The Recycle Bin first, then NTFS's own files only at a volume's root
    # ($MFT, $LogFile, $Extend and what it holds ...): a $-named folder
    # anywhere else is an ordinary folder (round UBA-R2, revision 4, register
    # item 1); both by the volume's own structure (revision 6, LOW-4, LOW-5)
    if _recycle_bin(raw):
        return _FOLDER_LABELS[0][1]
    if _ntfs_root_file(raw):
        return "the NTFS system area"
    norm = _normalize_path(raw)          # e.g. "Users/analyst/Application Data/..."
    slashed = "/" + norm                 # anchor so the [\\/] patterns match
    windows = _case_windows_folder(raw, rules, volume)
    for pattern, label in _FOLDER_LABELS[1:]:
        if label == _WINDOWS_WORDS:
            # only the case's own Windows folder (revision 6, the older item)
            if windows:
                return label
            continue
        if pattern.search(slashed):
            return label
    # Fallback: show the actual folder (drop the filename, cap depth ~4).
    parts = norm.split("/")
    if len(parts) <= 1:
        if str(path).startswith(("./", "/", ".\\", "\\")):
            return "the drive root"      # a file directly in the root
        return UNKNOWN_FOLDER            # bare filename - folder not recorded
    parts = parts[:-1]                    # directory portion
    if len(parts) > 4:
        parts = parts[-4:]
    return "/".join(parts)


def is_user_document_area(path: Optional[str]) -> bool:
    return bool(path) and bool(_USER_AREA_RE.search(str(path)))


def app_display_name(path_or_name: Optional[str]) -> str:
    """'C:\\...\\WINWORD.EXE' / weird UserAssist entries -> 'winword'. A
    recorded path's quote characters are not part of the program's name: a
    quoted spelling gives the plain one's (round AUD-E revision 3, R3-Q),
    and a value that starts with a quoted path is named by that path alone,
    never its arguments (revision 4, R4-A)."""
    if not path_or_name:
        return UNKNOWN_PROGRAM
    from uba.engine.path_geometry import is_invisible, no_path, quoted_part, visible_text
    # a forward slash is a separator too, turned before the strip (revision
    # 6, R6-L5: 'C:/dir/' is dir, as 'C:\\dir\\' is); a value that holds no
    # path by the one test (the full edition's no_path) names no program
    # (revisions 5 to 9)
    name = str(quoted_part(path_or_name)).replace('"', "").replace("/", "\\")
    if no_path(name):
        return UNKNOWN_PROGRAM
    # invisible characters at either end (whitespace, separators, format
    # characters: the full edition's is_invisible) are no part of the name
    start, end = 0, len(name)
    while start < end and is_invisible(name[start]):
        start += 1
    while end > start and is_invisible(name[end - 1]):
        end -= 1
    name = name[start:end]
    # a bare number of a Steam app id's shape is a Steam game (round UBA-R4,
    # revision 2, E: SRUM names a Steam game by its app id); a number inside
    # a path is not
    if _STEAM_APP_RE.match(name):
        return "a Steam game (app {})".format(name)
    # UserAssist paths often look like '{GUID}\\app.exe' or package ids.
    name = ntpath.basename(name)
    if "!" in name:                       # UWP AppUserModelId
        # by its package's friendly name, never its app id ('App'): round
        # UBA-R4, revision 7, ruling 8 b
        name = aumid_display_name(name) or name.split("!")[-1] or name
    if name.lower().endswith((".exe", ".lnk", ".msi")):
        name = name[:-4]
    # the final name, after every strip and split, is no program when
    # nothing visible is left or what is visible is only '.' or '..' (a
    # folder's own name or its parent's: revision 8, R8-I4; revision 9,
    # R9-F3/F4/F7, the lead's ruling)
    visible = visible_text(name)
    if not visible or visible in (".", ".."):
        return UNKNOWN_PROGRAM
    return package_display_name(name) or name


# What app_display_name gives a value that names no program
UNKNOWN_PROGRAM = "an unknown program"
# A Steam app id: a bare number (no folder), 3 to 8 digits, no leading zero
_STEAM_APP_RE = re.compile(r"^[1-9]\d{2,7}$")

# A Store package's full name (Name_Version_Architecture_ResourceId_PublisherId)
# and its family name (Name_PublisherId), round UBA-R4, R4-10 (c)
_PACKAGE_FULL_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9.\-]*)_(\d+(?:\.\d+){1,3})_([A-Za-z0-9]*)_([^_]*)_([a-z0-9]{13})$")
_PACKAGE_FAMILY_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9.\-]*)_([a-z0-9]{13})$")
PACKAGE_NAMES_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config",
                                  "package_names.json")
_PACKAGE_NAMES = {}


def package_names(path=None) -> dict:
    """{package name (lower case, no version or publisher id): its friendly
    name} from uba/config/package_names.json; {} when it is not there."""
    path = path or PACKAGE_NAMES_FILE
    if path not in _PACKAGE_NAMES:
        out = {}
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            for key, value in (data.get("packages") or {}).items():
                if str(value or "").strip():
                    out[str(key).strip().lower()] = str(value).strip()
        except (OSError, ValueError, AttributeError):
            out = {}
        _PACKAGE_NAMES[path] = out
    return _PACKAGE_NAMES[path]


def package_display_name(value) -> str:
    """The friendly name of a Store package's full name or family (round
    UBA-R4, R4-10 c): 'Start' for Microsoft.Windows.StartMenuExperienceHost_
    10.0.26100.4768_neutral_neutral_cw5n1h2txyewy, never its version,
    architecture or publisher id. The data table names the known ones; any
    other full name reads by its package name's last part (WhatsAppDesktop
    of 5319275A.WhatsAppDesktop). A family name is read only when the table
    knows it (a program's own name can hold an underscore). '' for a value
    that is no package name."""
    s = str(value or "").strip()
    m = _PACKAGE_FULL_RE.match(s)
    family = False
    if not m:
        m = _PACKAGE_FAMILY_RE.match(s)
        family = True
    if not m:
        return ""
    name = m.group(1)
    known = package_names().get(name.lower())
    if known:
        return known
    if family:
        return ""
    last = [p for p in name.split(".") if p]
    return last[-1] if last else ""


def aumid_display_name(value) -> str:
    """The friendly name of a Store app's AppUserModelId (family!app id,
    as a jump list or Explorer's usage counter names it): the package's
    friendly name, else its package name's last part (Netflix of
    4DF9E0F8.Netflix_mcm4njqhnhss8!Netflix.App), else the app id's own name
    when it is not the generic 'App' (round UBA-R4, revision 7, ruling 8 b).
    '' for a value that is no AppUserModelId."""
    s = str(value or "").strip()
    if "!" not in s:
        return ""
    family, _, app_id = s.partition("!")
    name = package_display_name(family)
    if not name:
        m = _PACKAGE_FAMILY_RE.match(family) or _PACKAGE_FULL_RE.match(family)
        if m:
            parts = [p for p in m.group(1).split(".") if p]
            name = parts[-1] if parts else ""
    if not name:
        first = app_id.split(".")[0].strip()
        name = first if first.lower() not in ("", "app") else ""
    return name


def humanize_bytes(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "an unknown amount of data"
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "{:.0f} {}".format(n, unit) if unit == "bytes" else "{:.1f} {}".format(n, unit)
        n /= 1024.0
    return "a very large amount of data"


def _amount(value: float, decimals: int, unit: str) -> str:
    """'<n> <unit>' with no '.0' on a whole number, singular exactly for 1."""
    text = "{:,.{}f}".format(value, decimals)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "{} {}{}".format(text, unit, "" if text == "1" else "s")


def humanize_duration(seconds) -> str:
    """A span in words: '1 second', '45 minutes', '1.5 hours', '2 days', '9 weeks'.

    Short spans keep their units; from one day on the span reads in days, and in
    weeks once it is a couple of months, never in thousands of hours. Anything
    that is not a finite, non-negative number (a damaged timestamp gives
    infinity, NaN or an end before its start) reads "an unknown duration".
    """
    try:
        seconds = float(seconds)
    except (TypeError, ValueError, OverflowError):
        return "an unknown duration"
    if not math.isfinite(seconds) or seconds < 0:
        return "an unknown duration"
    if seconds < 60:
        return _amount(math.floor(seconds), 0, "second")
    if seconds < 3600:
        return _amount(math.floor(seconds / 60.0), 0, "minute")
    if seconds < 86400:
        return _amount(seconds / 3600.0, 1, "hour")
    if seconds < 14 * 86400:
        return _amount(seconds / 86400.0, 1, "day")
    if seconds < 8 * 7 * 86400:
        return _amount(seconds / 86400.0, 0, "day")
    return _amount(seconds / (7 * 86400.0), 0, "week")


def span_phrase(ts_start: Optional[str], ts_end: Optional[str]) -> str:
    """'within 4 minutes' phrasing for burst descriptions."""
    a, b = to_datetime(ts_start), to_datetime(ts_end)
    if not a or not b or b <= a:
        return ""
    return "within {}".format(humanize_duration((b - a).total_seconds()))


def day_phrase(ts: Optional[str]) -> str:
    dt = to_datetime(ts)
    if not dt:
        return ""
    return dt.strftime("%A, %B %d %Y")
