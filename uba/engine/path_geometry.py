"""Path geometry: how a recorded path reads, with no attribution in it.

The one reading of a recorded path the desktop keeps public: where a path
lies (locate: the case's system drive, another drive, a device or volume the
case's volume map places), its key (path_key), its area (area_of), the
program a command line starts with (command_program), a local file: URL's
path, and what is left of a value once its invisible characters go.

Crow-Eye Sentinel's own predicate (standard library only, which
Sentinel's server copies) keeps its own copy of these readings beside the
attribution it decides; where it is present the engine reads it, so both
copies answer alike. Here they serve the desktop edition, which ships
without it (uba/edition.py).

A case's geometry is its system drive and volume map only (Geometry); any
object with `system_drive` and `volumes` is read as one.

Standard library only.
"""

import json
import re

AREAS = ("user", "app_data", "program_data", "program_files", "windows", "ntfs", "temp", "")

_PROGRAM_KEYS = ("executable", "program_path", "process_path", "image_path", "app_path", "program",
                 "application")
_SHORT_NAMES = {"progra~1": "program files", "progra~2": "program files (x86)", "progra~3": "programdata",
                "programd~1": "programdata", "applic~1": "application data", "window~1": "windows",
                "docume~1": "documents", "downlo~1": "downloads"}

# The engine's own words for an area (uba/engine/description.py folder_label),
# so rows that carry only the words read the same as a path.
_AREA_WORDS = (
    (re.compile(r"\bthe recycle bin\b"), "user"),
    (re.compile(r"\ban application data area\b"), "app_data"),
    (re.compile(r"\ba shared application-data area\b"), "program_data"),
    (re.compile(r"\bthe installed-programs area\b"), "program_files"),
    (re.compile(r"\bthe windows system area\b"), "windows"),
    (re.compile(r"\bthe windows .* area\b"), "windows"),
    (re.compile(r"\bthe ntfs system area\b"), "ntfs"),
    # the engine's words for a folder named temp or tmp outside the real
    # temp roots (those read as the Windows or the application data area):
    # a folder a person made, never the computer's (the re-review)
    (re.compile(r"\ba temporary folder\b"), "user"),
    (re.compile(r"\bthe (desktop|documents folder|downloads folder|pictures folder|videos folder|"
                r"music folder|onedrive folder)\b"), "user"),
)
_USER_FOLDERS = ("desktop", "documents", "my documents", "downloads", "pictures", "videos", "music", "onedrive",
                 "favorites", "contacts", "links", "saved games", "searches", "3d objects")


def _drive(text):
    """'c:' of 'C:', 'c', 'C:\\Windows' or '\\\\?\\C:\\'; '' when none reads."""
    s = str(text or "").strip().strip('"').lower().replace("\\", "/")
    s = re.sub(r"^(//[?.]/|/\?\?/|/)", "", s)
    return s[0] + ":" if s[:1].isalpha() and (len(s) == 1 or s[1] == ":") else ""


def _volume_key(text):
    """The volume map's key of a device or volume name: 'harddiskvolume3',
    'volume{guid}' (lower case, no slashes); '' for anything else."""
    s = str(text or "").strip().strip('"').lower().replace("\\", "/").strip("/")
    s = re.sub(r"^(\?\?/|[?.]/|globalroot/)", "", s)
    s = re.sub(r"^device/", "", s)
    m = re.match(r"^(harddiskvolume\d+|volume\{[^}/]*\})$", s)
    return m.group(1) if m else ""


class Geometry(object):
    """A case's system drive ('c:' when none is known) and volume map
    ({'harddiskvolume3': 'd:'}), the two things a path is placed by."""

    def __init__(self, system_drive=None, volumes=None):
        self.system_drive = _drive(system_drive) or "c:"
        self.volumes = {}
        for k, v in (volumes or {}).items():
            key, drive = _volume_key(k), _drive(v)
            if key and drive:
                self.volumes[key] = drive

    def for_case(self, system_drive=None, volumes=None, *_args, **_ignored):
        """The geometry of a case with this system drive and volume map."""
        return Geometry(system_drive, volumes)


_DEFAULT = Geometry()

# the version of these readings: a store of path keys made under another
# reading is rebuilt (correlation_engine file_links)
RULES_VERSION = "geometry-1"


def for_case(system_drive=None, volumes=None, **_ignored):
    """A case's geometry: its system drive and volume map (C: and none when
    not given); a case's other fields are not geometry and are ignored."""
    return Geometry(system_drive, volumes if isinstance(volumes, dict) else None)


def load(system_drive=None, volumes=None, **_ignored):
    """The geometry of a case with this system drive and volume map."""
    return for_case(system_drive, volumes)


def _rules(rules):
    """The case's geometry: the object given when it has one, else C: with
    no volume map."""
    if hasattr(rules, "system_drive") and hasattr(rules, "volumes"):
        return rules
    return _DEFAULT


_ENV_FOLDERS = {
    "systemroot": "/windows", "windir": "/windows", "programdata": "/programdata", "allusersprofile": "/programdata",
    "programfiles": "/program files", "programfiles(x86)": "/program files (x86)", "programw6432": "/program files",
    "commonprogramfiles": "/program files/common files",
    "commonprogramfiles(x86)": "/program files (x86)/common files",
    "temp": "/users/%user%/appdata/local/temp", "tmp": "/users/%user%/appdata/local/temp",
    "localappdata": "/users/%user%/appdata/local", "appdata": "/users/%user%/appdata/roaming",
    "userprofile": "/users/%user%", "public": "/users/public", "systemdrive": "",
}


def _clean(p):
    parts = [_SHORT_NAMES.get(seg, seg) for seg in p.split("/") if seg]
    return "/" + "/".join(parts)


def locate(raw, rules=None):
    """(where, root, path) of a recorded path: the one reading of a path
    every copy of this module shares (_locate is it without the root).

    where is 'name' (a bare name, no folder), 'system' (on the case's system
    drive), 'other' (another drive), or 'unknown' (a relative or
    root-relative path, a share, an unknown variable, a device or volume path
    the case's volume map does not resolve); path is
    '/windows/system32/svchost.exe' from the volume root, lower case, 8.3
    short folder names written long, '' for a bare name.

    root is what the path lies under, kept so that C:\\a.exe and D:\\a.exe
    are never one file (round CE48-1): the drive ('c:') when the path names
    one, a variable names the system drive, or the volume map places its
    device; the volume's own key ('harddiskvolume9', 'volume{guid}') for a
    device or volume path the map does not place; '' otherwise.

    Path geometry, not attribution: the slim desktop UBA keeps it public."""
    low = str(raw or "").strip().strip('"').lower().replace("\\", "/")
    if "/" not in low:
        return "name", "", ""
    m = re.match(r"^%([a-z0-9_()]+)%(/.*)?$", low)
    if m:
        if m.group(1) not in _ENV_FOLDERS:
            return "unknown", "", _clean(m.group(2) or "/")
        return "system", _rules(rules).system_drive, _clean(_ENV_FOLDERS[m.group(1)] + (m.group(2) or "/"))
    if low.startswith("/systemroot/"):
        return "system", _rules(rules).system_drive, _clean("/windows/" + low[len("/systemroot/"):])
    r = _rules(rules)
    body = re.sub(r"^(//[?.]/|/\?\?/)", "", low)
    if re.match(r"^/[a-z]:/", body):          # a URL-style /c:/
        body = body[1:]
    m = re.match(r"^([a-z]):(/.*)?$", body)
    if m:
        drive = m.group(1) + ":"
        return ("system" if drive == r.system_drive else "other"), drive, _clean(m.group(2) or "/")
    m = re.match(r"^/?(?:globalroot/)?(?:device/)?(harddiskvolume\d+|volume\{[^}/]*\})(/.*)?$", body)
    if m:
        drive = r.volumes.get(m.group(1))
        if not drive:
            return "unknown", m.group(1), _clean(m.group(2) or "/")
        return ("system" if drive == r.system_drive else "other"), drive, _clean(m.group(2) or "/")
    return "unknown", "", _clean(body)


def _locate(raw, rules=None):
    """(where, path) of a recorded path: where is 'name' (a bare name, no
    folder), 'system' (on the case's system drive), 'other' (another drive),
    or 'unknown' (a relative or root-relative path, a share, a device or
    volume path the case's volume map does not resolve); path is
    '/windows/system32/svchost.exe' from the volume root, lower case, ''
    for a bare name. Only 'system' is ever a home or a Windows target (the
    fresh review, F1): D:\\Windows\\System32 is a folder anyone can make.
    locate() is the same reading with the drive kept."""
    where, _root, path = locate(raw, rules)
    return where, path


def _words_area(text):
    low = str(text or "").lower()
    for pattern, area in _AREA_WORDS:
        if pattern.search(low):
            return area
    return ""


# NTFS's own files at a volume root, by their exact names, and the ones
# $Extend holds (and $RmMetadata's). $Quota, $ObjId and $Reparse are
# $Extend's: a folder so named at a root is an ordinary folder (round UBA-R2,
# revision 6, LOW-4); a bare name is still read as the file system's
_METAFILES = frozenset(("$mft", "$mftmirr", "$logfile", "$volume", "$attrdef", "$bitmap", "$boot", "$badclus",
                        "$secure", "$upcase", "$extend"))
# $Deleted is not among them: the engine's folder words name where files were
# changed, and a file in $Extend\\$Deleted is one deleted while still open (a
# program that deletes itself while running lands there), a file event of
# its own, never the computer's by its folder (revision 7, the lead's
# corrected LOW-B ruling)
_EXTEND_FILES = frozenset(("$usnjrnl", "$objid", "$quota", "$reparse", "$rmmetadata"))
_BARE_METAFILES = _METAFILES | frozenset(("$quota", "$objid", "$reparse"))
_RMMETADATA_FILES = frozenset(("$repair", "$txf", "$txflog", "$tops"))


def _metafile(segs):
    """Whether the path's steps from the volume root are NTFS's own files:
    $MFT, $Extend\\$UsnJrnl and the rest (a stream after ':' aside)."""
    names = [x.split(":", 1)[0] for x in segs]
    if not names or names[0] not in _METAFILES:
        return False
    if len(names) == 1:
        return True
    if names[0] != "$extend" or names[1] not in _EXTEND_FILES:
        return False
    if len(names) == 2:
        return True
    return names[1] == "$rmmetadata" and len(names) == 3 and names[2] in _RMMETADATA_FILES


def area_of(path_or_words, rules=None):
    """The area a path (or the engine's folder words) lies in: one of AREAS."""
    raw = str(path_or_words or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if "/" not in raw and "\\" not in raw:
        if low.startswith("$") and " " not in low:
            return "ntfs" if low.split(":", 1)[0] in _BARE_METAFILES else ""
        if re.match(r"^[a-z]:$", low):
            return "user"
        return _words_area(raw)
    where, p = _locate(raw, rules)
    segs = [s for s in p.split("/") if s]
    if not segs:
        return ""
    # The file system's own files, by their exact names at a volume root, on
    # any drive; any other '$' name is not theirs (the lead's ruling)
    if _metafile(segs):
        return "ntfs"
    # Off the case's system drive, or where the case cannot place the path
    # (an unmapped device path, a relative or root-relative one), every folder
    # is the person's (the fresh review, F1 and F8): E:\\Windows, E:\\Program
    # Files and E:\\$stash are folders anyone can make
    if where != "system":
        return "user"
    if segs[0] == "$recycle.bin":
        return "user"
    if segs[0].startswith("$"):
        # any other '$' name is no file system's own (the lead's ruling 4)
        return "user"
    profile = segs[0] in ("users", "documents and settings")
    # Only the real temp roots are temp: AppData\Local\Temp, %TEMP%,
    # Documents and Settings\<user>\Local Settings\Temp and C:\Windows\Temp
    # (the review, round UA). A folder a person named temp or tmp anywhere
    # else (C:\Temp, E:\Backup\temp, Documents\temp) is theirs, and one
    # inside an application's data is that application's data.
    if segs[0] == "windows" and len(segs) > 1 and segs[1] == "temp":
        return "temp"
    if profile and (segs[2:5] == ["appdata", "local", "temp"] or segs[2:4] == ["local settings", "temp"]):
        return "temp"
    if segs[0] == "windows":
        return "windows"
    # Program Files (Arm) is an application root like the other two (round
    # UBA-R4, revision 34, L2)
    if segs[0] in ("program files", "program files (x86)", "program files (arm)"):
        return "program_files"
    if segs[0] == "programdata":
        return "program_data"
    # AppData is a profile's own: Users\<user>\AppData, and Documents and
    # Settings\<user>\Application Data or Local Settings (F8); a folder a
    # person named AppData anywhere else is theirs
    if profile and len(segs) > 3 and (segs[2] in ("appdata", "application data")
                                      or segs[2:4] == ["local settings", "application data"]):
        return "app_data"
    if profile and len(segs) > 2 and segs[2] in _USER_FOLDERS:
        return "user"
    if profile:
        # a profile's own folder that is no known one (a project folder at
        # the profile root, a folder files were gathered into) is the
        # person's; a file in the profile root itself (NTUSER.DAT and its
        # logs, which carry an extension) is no one's by its place
        if len(segs) > 3 or (len(segs) == 3 and "." not in segs[2]):
            return "user"
        return ""
    return "user"


# --------------------------------------------------------- a row's subject
# The program a behaviour row is about, as the Behavioural engine's
# subject_path and subject_area (round CE48-1, Signal over noise step 1): a
# Behaviour Wing joined on subject_path fires only when every step names the
# same program. Path geometry, not attribution, read through locate() - the
# one normaliser - never a second one.

# A profile's folders subject_area tells apart from the rest of the person's
# ("user"); area_of, which decides lanes, keeps them "user"
_SUBJECT_FOLDERS = ("downloads", "desktop")
SUBJECT_AREAS = AREAS + _SUBJECT_FOLDERS


def path_key(raw, rules=None):
    """One file's key in every form a row records it: the drive and the path
    from its root, lower case, short names long ('c:\\users\\alice\\appdata\\
    local\\x\\update.exe'). A device path the volume map places reads as its
    drive; one it does not place keeps its own volume ('\\device\\
    harddiskvolume9\\...'), never guessed as a drive. None for what cannot be
    placed: a bare name, a relative or root-relative path, a share, an
    unknown variable, or a profile folder a variable names without the
    profile (%TEMP%): such a row never joins."""
    where, root, path = locate(raw, rules)
    if where == "name" or not root or not path or "%user%" in path:
        return None
    if root.endswith(":"):
        prefix = root
    elif root.startswith("harddiskvolume"):
        prefix = "\\device\\" + root
    else:
        prefix = "\\\\?\\" + root
    return prefix + path.replace("/", "\\")


def _command_program(cmd):
    """The program path a command line starts with, '' when it starts with
    a bare name or cannot be split safely: a quoted run (quoted_part), else
    the line up to its first program file when no switch comes before it
    ('C:\\Program Files\\X\\x.exe /s'), never 'C:\\Program'."""
    s = str(cmd or "").strip()
    if not s:
        return ""
    if s.startswith('"'):
        return str(quoted_part(s) or "").strip()
    tokens = _TOKEN_RE.findall(s)
    if not tokens or ("\\" not in tokens[0] and "/" not in tokens[0]):
        return ""
    m = _UNTERMINATED_PROGRAM_RE.match(s)
    if not m or any(t[:1] in ("-", "/") for t in m.group(1).split()[1:]):
        return ""
    return m.group(1)


def command_program(cmd):
    """The program path a recorded command starts with, its FIRST token only
    ('"C:\\X\\update.exe" --silent C:\\Windows\\notepad.exe' -> 'C:\\X\\
    update.exe'); '' when it starts with a bare name ('rundll32.exe C:\\X\\
    x.dll,Run' names no path: the DLL later in the line is never the
    program). The reading _command_program gives a command line."""
    return _command_program(cmd)


_PERCENT_RE = re.compile(r"(?:%[0-9A-Fa-f]{2})+")


# A file: URL naming a file on a drive of this machine: three slashes
# (file:///C:/...), two (file://C:/... or file://C:\\..., as some records
# write it) or the local host (file://localhost/C:/...; round CE48-5). A
# file://server/... URL names a share and is never matched.
_LOCAL_FILE_URL_RE = re.compile(r"(?i)^file://(?:localhost)?/?(?=[a-z]:[\\/])")


def _file_url_path(url):
    """A local file: URL's path ('file:///C:/Users/A%20B/x.exe' -> 'C:/Users/
    A B/x.exe'), percent escapes read as UTF-8 (standard library only); the
    text as it is when it is no local file: URL (a share stays a share)."""
    text = str(url)
    m = _LOCAL_FILE_URL_RE.match(text)
    if not m:
        return text

    def decode(m):
        raw = bytes(int(h, 16) for h in m.group(0).split("%")[1:])
        return raw.decode("utf-8", "replace")
    return _PERCENT_RE.sub(decode, text[m.end():])


def local_file_path(target):
    """A recorded target as the local file it names: a local file: URL's
    path (_file_url_path), any other text as it is."""
    return _file_url_path(str(target or "").strip())


def subject_paths(event):
    """The recorded paths a behaviour row names its program by, in order:
    its details' program keys (_PROGRAM_KEYS: Prefetch's program_path,
    SRUM's app_path, ...), its command line's program, its command's
    program (an auto-start's or a scheduled task's `command`, the FIRST
    token only: round CE48-2, the lead's ruling on Q7), then its app_name.
    Only paths: a bare name is no subject (two programs may share it), and a
    path later in a command's line never is.

    Two rows name their program elsewhere (round CE48-3, design 2.3): a
    browser download by its target path (before the browser, its app_name),
    a service install (7045) by its service file's program, the first token.
    Neither is a program key for the lanes: only the subject reads them.
    A download's target recorded as a local file: URL (three slashes, two,
    or the local host) is that file (round CE48-5); file://server/... is a
    share."""
    d = _details(event)
    out = []
    rule_id = str(event.get("rule_id") or "")
    own = []
    if rule_id.startswith("browser_download"):
        own.append(local_file_path(d.get("target_path")))
    elif rule_id == "service_installed":
        own.append(_command_program(d.get("file")))
    for v in own + [d.get(k) for k in _PROGRAM_KEYS] + [_command_program(d.get("command_line")),
                                                         _command_program(d.get("command")),
                                                         event.get("app_name")]:
        if v is None or isinstance(v, (dict, list, tuple)):
            continue
        s = str(quoted_part(str(v).strip()) or "").strip()
        if s and ("\\" in s or "/" in s) and s not in out:
            out.append(s)
    return out


def subject_area(raw, rules=None):
    """area_of a subject path, with a profile's Downloads and Desktop on the
    system drive told apart ('downloads', 'desktop'; SUBJECT_AREAS). '' for
    no path. area_of itself is unchanged: it decides lanes, where both are
    the person's ('user')."""
    s = str(raw or "").strip()
    if not s or ("\\" not in s and "/" not in s):
        return ""
    area = area_of(s, rules)
    if area != "user":
        return area
    where, _root, path = locate(s, rules)
    segs = [x for x in path.split("/") if x]
    if (where == "system" and len(segs) > 2 and segs[0] in ("users", "documents and settings")
            and segs[2] in _SUBJECT_FOLDERS):
        return segs[2]
    return area


def subject_of(event, rules=None):
    """(subject_path, subject_area) of a behaviour row: the first of its
    subject_paths that path_key places, and that path's area; with none
    placed, (None, the first path's area); with no path, (None, '')."""
    paths = subject_paths(event)
    for p in paths:
        key = path_key(p, rules)
        if key:
            return key, subject_area(p, rules)
    return None, (subject_area(paths[0], rules) if paths else "")


# ------------------------------------------------------------------ events
def _details(event):
    d = event.get("details")
    if isinstance(d, dict):
        return d
    raw = event.get("details_json")
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        out = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


# a command line's tokens: a quoted run keeps what follows it up to the next
# space ("C:\\x\\shell32.dll",Control_RunDLL is one operand)
_TOKEN_RE = re.compile(r'(?:"[^"]*"|[^\s"])+')
_TARGET_EXT = (".dll", ".exe", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".hta", ".sct", ".bat",
               ".cmd", ".cpl", ".ocx", ".msc")


def _json_list(text):
    if isinstance(text, list):
        return text
    try:
        out = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return out if isinstance(out, list) else []


def environment_of(rows):
    """{name (lower case): value} of a case's system_environment rows
    ({name, value, value_decoded}): the parser's decoded value, else the raw
    value where it holds no %VARIABLE%. The reading the engine's
    extractors._evidence_env makes, for every copy that has only the rows."""
    env = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        name, value, decoded = row.get("name"), row.get("value"), row.get("value_decoded")
        resolved = decoded or (value if value and "%" not in str(value) else "")
        if name and resolved:
            env[str(name).lower()] = str(resolved)
    return env


_DRIVE_VALUE_RE = re.compile(r"^([A-Za-z]):(\\|$)")


def _drive_path(text):
    """'D:' of a recorded value that is a drive path: an ASCII letter A-Z and
    a colon, alone or before a backslash ('D:\\Windows', '"E:\\WINNT"',
    '\\\\?\\C:\\Windows'); '' for anything else, a full-width or accented
    letter, a bare letter and a digit among them (round UBA-R3, revision 8,
    L2)."""
    s = str(text if text is not None else "").strip().strip('"').strip().replace("/", "\\")
    for prefix in ("\\\\?\\", "\\\\.\\", "\\??\\"):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    m = _DRIVE_VALUE_RE.match(s)
    return m.group(1).upper() + ":" if m else ""


def quoted_part(value):
    """The path a recorded command line starts with when it starts with a
    quote: the quoted run alone, its arguments never part of it
    ('"C:\\Program Files\\X\\x.exe" /arg' -> 'C:\\Program Files\\X\\x.exe').
    Any other value is returned as it is: an unquoted path with a space and
    arguments cannot be split safely (round AUD-E revision 4, R4-A). The
    reading of a quoted run for naming: a program's name
    (description.app_display_name) and SRUM's recorded paths use it; a
    registration's verdict reads an unterminated quote as Windows does
    (the full edition's reading of a registration's image, revision 6, R6-L3)."""
    if value is None:
        return value
    s = str(value).strip()
    if s.startswith('"'):
        inner = s[1:]
        if '"' in inner:
            return inner.split('"', 1)[0]
        # an unterminated quote (revision 5, R5-F3; revision 6, R6-L4): the
        # path runs to the end of its first program file - the first .exe,
        # .com, .bat, .cmd, .dll, .scr, .msi, .lnk, .sys or .cpl followed by
        # a blank or the end - and what follows is its arguments; with no
        # such file the rest is the path
        m = _UNTERMINATED_PROGRAM_RE.match(inner)
        return m.group(1) if m else inner
    return value


_UNTERMINATED_PROGRAM_RE = re.compile(
    r"(?i)^(.*?\.(?:exe|com|bat|cmd|dll|scr|msi|lnk|sys|cpl))(?=\s|$)")

# Characters that are no part of a path or a name by themselves (round AUD-E
# revision 9, R9-F3/F4/F7, the lead's ruling): quotes and both slashes, with
# NUL and U+034F (the combining grapheme joiner), written by code point so
# the source stays ASCII; whitespace and every Unicode format character
# (category Cf) are tested by class in is_invisible
_INVISIBLE_EXTRA = frozenset(['"', "\\", "/", chr(0x0000), chr(0x034F)])


def is_invisible(ch):
    """Whether one character is invisible: whitespace (str.isspace, Unicode's
    included), a quote, '\\' or '/', NUL, U+034F, or any character Python
    does not print (str.isprintable False: Unicode's "Other" categories -
    every format character, category Cf, the zero-width spaces and joiners,
    the direction marks, the soft hyphen, U+FEFF ... - with the controls,
    surrogates, private-use and unassigned code points, and the
    separators). The class is read through str.isprintable, not
    unicodedata, because this module imports only the standard-library
    modules its contract lists (Sentinel's server copies it; round UA's
    test_the_module_is_standard_library_only). The one definition no_path
    and description.app_display_name use (revision 9)."""
    return ch in _INVISIBLE_EXTRA or ch.isspace() or not ch.isprintable()


def visible_text(value):
    """What is left of a value once every invisible character goes."""
    return "".join(ch for ch in str(value or "") if not is_invisible(ch))


def no_path(value):
    """Whether a recorded value holds no path: nothing is left once every
    invisible character (is_invisible) is removed (round AUD-E revisions 7
    to 9, R7-F3, R8-I5 and R9-F3). The one emptiness test of SRUM's key,
    name and label and of a program's display name."""
    return not visible_text(value)


_SHORT_INVALID = frozenset('+,;=[]')


def short_name(name, n=1):
    """Windows' 8.3 short name for a long file or folder name, upper case:
    the first 6 valid characters of the name before its last dot with
    spaces and dots removed, '~n', and the first 3 of its extension ('Alice
    Smith' -> 'ALICES~1', 'alice.CONTOSO' -> 'ALICE~1.CON'). None when the
    name is already a valid 8.3 name (Windows gives it no short form) or
    has no valid character."""
    text = str(name or "").strip()
    if not text:
        return None
    base, dot, ext = text.rpartition(".")
    if not dot or not base:
        base, ext = text, ""

    def clean(part):
        return "".join("_" if c in _SHORT_INVALID else c for c in part if c not in " .")
    b, e = clean(base), clean(ext)
    if not b:
        return None
    if base == b and ext == e and len(b) <= 8 and len(e) <= 3:
        return None
    out = "%s~%d" % (b[:6].upper(), n)
    return out + ("." + e[:3].upper() if e else "")


MODULE_EXT = (".dll", ".exe", ".ocx", ".cpl", ".sys", ".drv", ".ax") + tuple(
    x for x in _TARGET_EXT if x not in (".dll", ".exe", ".cpl", ".ocx"))


def reader():
    """The module a caller reads a case's paths through: Crow-Eye Sentinel's
    predicate where it is present (its own copy of these readings, which
    also takes its rules object), else this module. Both answer alike."""
    from uba.edition import private_module
    computer_own = private_module("computer_own")
    if computer_own is None:
        import sys
        return sys.modules[__name__]
    return computer_own


# ---------------------------------------------------------- the case's layout
# A case's system drive and volume map, read from what the machine collected
# (round UBA-R3, revisions 7 to 11; round D152-SLIM2, H2). These are path
# geometry, not attribution: every copy places a device path by them, so a
# \Device\HarddiskVolumeN path keys as its drive path in both editions. The
# full edition's predicate keeps its own copy, which also reads the Windows
# list for the drive Windows' programs ran from; where it is present these
# names are its own objects (the end of this module), so both answer alike.
NOT_KNOWN = "the machine's volume layout isn't known yet"
_DEVICE_KEY_RE = re.compile(r"(?i)^(\\device\\harddiskvolume\d+)(\\.*)$")
_DRIVE_PATH_RE = re.compile(r"^([A-Za-z]):(\\.*)$")
_DRIVE_WORDS_RE = re.compile(r"\(Drive ([A-Za-z]):")


def _json_list(text):
    if isinstance(text, list):
        return text
    try:
        out = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return out if isinstance(out, list) else []


def volume_map(prefetch=None, partitions=None):
    """{"known", "system_drive", "volumes", "why", "determined",
    "sightings"}: one machine's volume map from what it collects. Prefetch
    pairs each run's _meta.app_id (\\Device\\HarddiskVolumeN\\...) with the
    same file's drive path in its referenced files, and names each volume it
    saw as "\\VOLUME{...} (Drive C: ...)" (or by its serial, which is the
    partitions row's volume_serial). Which drive Windows' programs ran from
    needs the Windows list, which this copy does not hold: it determines no
    system drive (`determined` False, no `sightings`), and the recorded
    SystemRoot or windir places it (system_drive_of). With no facts: not
    known, C:, no map, and the reason."""
    by_serial = {}
    for p in partitions or ():
        mount = _drive(p.get("mountpoint") or p.get("device"))
        serial = str(p.get("volume_serial") or "").strip().lower()
        if mount and serial:
            by_serial[serial] = mount.upper()
    volumes = {}
    for row in prefetch or ():
        resources = _json_list(row.get("resources"))
        app_id, paths = "", []
        for item in resources:
            if not isinstance(item, dict):
                continue
            meta = item.get("_meta")
            if isinstance(meta, dict) and meta.get("app_id"):
                app_id = str(meta.get("app_id"))
            if item.get("path"):
                paths.append(str(item.get("path")))
        m = _DEVICE_KEY_RE.match(app_id)
        if m:
            rest = m.group(2).lower()
            for p in paths:
                pm = _DRIVE_PATH_RE.match(p)
                if pm and pm.group(2).lower() == rest:
                    volumes[m.group(1)] = pm.group(1).upper() + ":"
        for v in _json_list(row.get("volumes")):
            if not isinstance(v, dict):
                continue
            name = str(v.get("device_name") or "").strip()
            key = name.split(" ")[0] if name else ""
            dm = _DRIVE_WORDS_RE.search(name)
            drive = dm.group(1).upper() + ":" if dm else by_serial.get(str(v.get("serial_number") or "").lower(), "")
            if key and drive:
                volumes[key] = drive
    known = bool(volumes)
    return {"known": known, "system_drive": "C:", "volumes": volumes,
            "why": "" if known else NOT_KNOWN, "determined": False, "sightings": {}}


def environment_of(rows):
    """{name (lower case): value} of a case's system_environment rows
    ({name, value, value_decoded}): the parser's decoded value, else the raw
    value where it holds no %VARIABLE%."""
    env = {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        name, value, decoded = row.get("name"), row.get("value"), row.get("value_decoded")
        resolved = decoded or (value if value and "%" not in str(value) else "")
        if name and resolved:
            env[str(name).lower()] = str(resolved)
    return env


_DRIVE_VALUE_RE = re.compile(r"^([A-Za-z]):(\\|$)")


def _drive_path(text):
    """'D:' of a recorded value that is a drive path: an ASCII letter A-Z and
    a colon, alone or before a backslash ('D:\\Windows', '"E:\\WINNT"',
    '\\\\?\\C:\\Windows'); '' for anything else."""
    s = str(text if text is not None else "").strip().strip('"').strip().replace("/", "\\")
    for prefix in ("\\\\?\\", "\\\\.\\", "\\??\\"):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    m = _DRIVE_VALUE_RE.match(s)
    return m.group(1).upper() + ":" if m else ""


def _network_path(text):
    """Whether a recorded value is a network path (\\\\server\\share, or
    \\\\?\\UNC\\...) rather than a drive path."""
    s = str(text if text is not None else "").strip().strip('"').replace("/", "\\")
    return s.startswith("\\\\") and not _drive_path(s)


# The kinds of problem a fall back to C: names: never the recorded value,
# which can carry a person's name
DRIVE_PROBLEMS = {
    "table": "the case has no system_environment table",
    "unreadable": "its system_environment table could not be read",
    "value": "no SystemRoot or windir value is recorded",
    "network": "its recorded SystemRoot or windir is a network path, not a drive path",
    "drive path": "its recorded SystemRoot or windir is not a drive path",
}


def map_disagrees(vm, drive):
    """Whether a volume map that determined a system drive names another
    than the one resolved (the recorded value outranked it)."""
    vm = vm if isinstance(vm, dict) else {}
    seen = _drive_path(vm.get("system_drive")) if vm.get("determined") else ""
    return bool(seen) and seen != _drive_path(drive)


def volume_trust(vm, drive):
    """Whose letters a volume map holds, against the resolved (recorded)
    system drive: "" where the map agrees (or determined nothing); "own"
    where it disagrees but also saw Windows' programs on the recorded drive
    (this machine's own letters); "collector" where it never saw Windows on
    the recorded drive (a mounted image, WinPE)."""
    vm = vm if isinstance(vm, dict) else {}
    if not map_disagrees(vm, drive):
        return ""
    recorded = _drive_path(drive)
    seen = dict((_drive_path(k), v) for k, v in (vm.get("sightings") or {}).items())
    return "own" if seen.get(recorded) else "collector"


def placed_volumes(volumes, drive, trust="", map_system=""):
    """The {device: drive} pairs a case judges with, by volume_trust's
    answer (`trust`, the map's own system letter `map_system`): the map's own
    pairs where it agrees or holds this machine's own letters; for a
    collector's letters, only the volumes at the map's system letter, moved
    to the recorded drive, and every other pair dropped. The one rule every
    copy places volumes by."""
    volumes = dict(volumes or {})
    if trust != "collector":
        return volumes
    recorded, at = _drive_path(drive), _drive_path(map_system)
    if not recorded or not at:
        return {}
    return dict((device, recorded) for device, letter in volumes.items() if _drive_path(letter) == at)


def trusted_volumes(vm, drive):
    """The {device: drive} pairs a case judges with, from its volume map and
    resolved system drive: placed_volumes by volume_trust."""
    vm = vm if isinstance(vm, dict) else {}
    return placed_volumes(vm.get("volumes"), drive, volume_trust(vm, drive), vm.get("system_drive"))


def system_drive_of(vm=None, env=None, table=True, readable=True):
    """(drive, problem): the case's system drive, by the one resolution every
    copy uses: the first usable recorded SystemRoot or windir (`env`,
    environment_of's keys), SystemRoot first, a usable value being an ASCII
    drive path; else the volume map's when the map determined one; else
    'C:'. The recorded value outranks the map. `problem` is '' when a drive
    was found, else the kind of problem (DRIVE_PROBLEMS' keys)."""
    vm = vm if isinstance(vm, dict) else {}
    env = env if isinstance(env, dict) else {}
    values = [env.get(k) for k in ("systemroot", "windir")]
    for value in values:
        drive = _drive_path(value) if value is not None else ""
        if drive:
            return drive, ""
    if vm.get("determined") and _drive_path(vm.get("system_drive")):
        return _drive_path(vm.get("system_drive")), ""
    present = [v for v in values if v is not None and str(v) != ""]
    if not table:
        return "C:", "table"
    if not readable:
        return "C:", "unreadable"
    if not present:
        return "C:", "value"
    if any(_network_path(v) for v in present):
        return "C:", "network"
    return "C:", "drive path"


# ------------------------------------------------------------- Store packages
# A Store (AppX) package's family, read from its name alone: syntactic, so
# both editions read a package alike (round D152-SLIM3, M2). Which families
# are Windows' own is the full edition's list, not a reading of the name.
_PACKAGE_FULL = re.compile(r"^([a-z0-9.\-]+)_[^_\\]*_[^_\\]*_[^_\\]*_([a-z0-9]{13})$")
_PACKAGE_FAMILY = re.compile(r"^([a-z0-9.\-]+)_([a-z0-9]{13})$")
# the Windows publisher's id: a family of it holds many of Windows' programs
WINDOWS_PUBLISHER = "cw5n1h2txyewy"


def package_parts(value):
    """(name, publisher id) of a bare value that names a package, lower case:
    its family (Name_PublisherId), its full name (Name_Version_Arch_
    ResourceId_PublisherId) or an AppID (Family_PublisherId!App, read by its
    family alone; what follows the '!' names an app, never a publisher);
    None for anything else."""
    s = str(value or "").strip().strip('"').lower()
    if not s:
        return None
    if "!" in s:
        # an app part that ends in .exe names a program file, not an app in
        # a package: no AppID
        if s.split("!", 1)[1].strip().endswith(".exe"):
            return None
        m = _PACKAGE_FAMILY.match(s.split("!", 1)[0])
    else:
        m = _PACKAGE_FULL.match(s) or _PACKAGE_FAMILY.match(s)
    return (m.group(1), m.group(2)) if m else None


def package_family(value):
    """The package family (name_publisherid, lower case) a bare package
    value names (package_parts), '' for anything else."""
    parts = package_parts(value)
    return parts[0] + "_" + parts[1] if parts else ""


def root_split(path):
    """(volume, the path below the volume's root) of a full path, lower case
    with "/": ("c:", "/program files/...") or ("harddiskvolume3", "/program
    files/..."); ("", "") for anything else."""
    s = str(path or "").strip().strip('"').replace("/", "\\").lower()
    if s.startswith("\\\\?\\"):
        s = s[4:]
    m = re.match(r"^([a-z]:)(\\.*)$", s)
    if m:
        return m.group(1), m.group(2).replace("\\", "/")
    m = re.match(r"^\\device\\(harddiskvolume\d+)(\\.*)$", s)
    if m:
        return m.group(1), m.group(2).replace("\\", "/")
    return "", ""


_FAMILY_MEMO = {}
_FAMILY_MEMO_MAX = 100000


def family_of(value, rules=None):
    """The AppX package family a value names: a family, a package full name,
    an AppID (by its family alone), or a path under the system drive's
    Program Files\\WindowsApps (its device form where the case's volume map
    does not place it on another drive); a WindowsApps folder anyone can
    make (Temp, Downloads, ProgramData, another drive) names none; else "".

    Read with no case geometry (C:, no volume map) the answer depends on the
    text alone, so it is kept per text: the slim edition asks it some 950,000
    times on a first open, for a few thousand window paths (D152-PERF2)."""
    if type(value) is str:
        r = _rules(rules)
        if r is _DEFAULT and r.system_drive == "c:" and not r.volumes:
            hit = _FAMILY_MEMO.get(value)
            if hit is None:
                hit = _family_of(value, rules)
                if len(_FAMILY_MEMO) >= _FAMILY_MEMO_MAX:
                    _FAMILY_MEMO.clear()
                _FAMILY_MEMO[value] = hit
            return hit
    return _family_of(value, rules)


def _family_of(value, rules=None):
    s = str(value or "").strip().strip('"').replace("/", "\\").lower()
    if not s:
        return ""
    if "\\" in s:
        vol, rest = root_split(s)
        if not rest.startswith("/program files/windowsapps/"):
            return ""
        r = _rules(rules)
        system = str(getattr(r, "system_drive", "c:") or "c:").lower()
        if vol.endswith(":"):
            if vol != system:
                return ""
        else:
            drive = (getattr(r, "volumes", None) or {}).get(vol)
            if drive is not None and drive != system:
                return ""
        parts = rest.split("/")
        return family_of(parts[3]) if len(parts) > 4 else ""
    return package_family(s)


# The full edition's predicate keeps its own copy of the case's layout, which
# also reads the Windows list: where it is present these names are its own
# objects, so every caller, in either module, places a case alike.
try:
    from uba.engine.computer_own import (  # noqa: E402,F401
        volume_map, environment_of, system_drive_of, placed_volumes, volume_trust, trusted_volumes,
        map_disagrees, DRIVE_PROBLEMS, NOT_KNOWN, package_parts, package_family)
except ImportError:
    pass
