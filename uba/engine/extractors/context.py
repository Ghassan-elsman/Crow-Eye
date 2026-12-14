"""Shared state handed to every extractor."""

import bisect
import logging
import ntpath
import re
from typing import Dict, List, Optional, Tuple

from uba.utils import log_parser
from uba.utils.timeparse import epoch_seconds, normalize_ts

logger = logging.getLogger(__name__)

# The system log's power transitions: (event ID, a word of its provider) ->
# "start" (the computer started or resumed) or "stop" (it shut down, slept or
# hibernated). Round D152-UBANOISE.
POWER_EVENTS = {
    (12, "kernel-general"): "start", (6005, "eventlog"): "start", (20, "kernel-boot"): "start",
    (27, "kernel-boot"): "start", (107, "kernel-power"): "start", (1, "power-troubleshooter"): "start",
    (13, "kernel-general"): "stop", (6006, "eventlog"): "stop", (6008, "eventlog"): "stop",
    (1074, "user32"): "stop", (42, "kernel-power"): "stop", (41, "kernel-power"): "stop",
    (109, "kernel-power"): "stop",
}


# Real boots of the computer (never a resume): Kernel-General 12 and
# EventLog 6005 (round D152-UBANOISE review, #10)
BOOT_EVENTS = {(12, "kernel-general"), (6005, "eventlog")}

# Crow-Eye's own temporary folders: the collectors' tempfile.mkdtemp
# prefixes. A folder is Crow-Eye's only in the shape mkdtemp makes - the
# prefix and 8 random characters, directly in a user's Temp folder - and only
# on a case Crow-Eye collected live (round D152-UBANOISE review, #5)
OWN_TEMP_PREFIXES = (
    "crow_ai_", "crow_app_hives_", "crow_browser_", "crow_codex_", "crow_eye_any_host_", "crow_eye_hive_",
    "crow_eye_hives_", "crow_eye_replay_", "crow_regf_replay_", "crow_usn_relabel_", "amcache_carve_",
    "amcache_live_", "srum_parse_", "srum_recovery_")
OWN_TEMP_RE = re.compile(
    r"^users/[^/]+/appdata/local/temp/(?:%s)[a-z0-9_]{8}(?:/|$)"
    % "|".join(re.escape(x) for x in OWN_TEMP_PREFIXES))


class ExtractorContext:
    """Read-only services: DB pool, actor resolver, session index and a
    lazily-built Security 4688 index used for artifact↔log time-delta
    correlation."""

    def __init__(self, db_pool, resolver, sessions, stats: Optional[dict] = None):
        self.pool = db_pool
        self.resolver = resolver
        self.sessions = sessions
        self.stats = stats if stats is not None else {}
        self._index_4688: Optional[List[Tuple[float, str, int]]] = None
        # each 4688 row's parent process name, by rowid (round UBA-R3, L1)
        self._parent_4688: Dict[int, str] = {}

    # ------------------------------------------------------------------ #
    def session_context(self, ts: Optional[str], sid: Optional[str] = None) -> str:
        """'during <user>'s <sign-in>', the event's own account's session
        first when ``sid`` names one (SessionIndex.session_at)."""
        return self.sessions.context_for(epoch_seconds(ts), sid=sid or None) if ts else ""

    def bump(self, key: str, n: int = 1):
        self.stats[key] = self.stats.get(key, 0) + n

    # ------------------------------------------------------------------ #
    def _build_4688_index(self) -> List[Tuple[float, str, int]]:
        index: List[Tuple[float, str, int]] = []
        conn = self.pool.get("logs")
        if conn is None or not self.pool.has_table("logs", "SecurityLogs"):
            return index
        try:
            for rowid, ts, keywords, desc in conn.execute(
                    "SELECT rowid, EventTimestampUTC, Keywords, EventDescription "
                    "FROM SecurityLogs WHERE EventID = 4688"):
                info = log_parser.parse_payload(4688, keywords, desc)
                proc = info.get("new_process_name", "")
                epoch = epoch_seconds(normalize_ts(ts))
                if proc and epoch is not None:
                    basename = ntpath.basename(proc.replace("/", "\\")).lower()
                    index.append((epoch, basename, rowid))
                    parent = str(info.get("parent_process_name") or "").strip()
                    if parent and parent != "-":
                        self._parent_4688[rowid] = (parent, str(proc))
        except Exception as e:
            logger.warning("UBA: 4688 index build failed (%s)", type(e).__name__)
        index.sort()
        return index

    def find_4688(self, exe_name: Optional[str], ts: Optional[str],
                  delta_seconds: int = 5) -> List[int]:
        """rowids of 4688 process-creation events for exe_name within
        ±delta_seconds of ts. Empty list = no corroboration."""
        if not exe_name or not ts:
            return []
        if self._index_4688 is None:
            self._index_4688 = self._build_4688_index()
        center = epoch_seconds(ts)
        if center is None or not self._index_4688:
            return []
        needle = ntpath.basename(str(exe_name).replace("/", "\\")).lower()
        if not needle.endswith(".exe"):
            needle_alt = needle + ".exe"
        else:
            needle_alt = needle
        # The index is sorted by time, so jump straight to the window instead
        # of walking every 4688 row before it - called once per UserAssist,
        # BAM and Prefetch run, that walk was quadratic on a busy log.
        index = self._index_4688
        lo = bisect.bisect_left(index, (center - delta_seconds,))
        hits = []
        upper = center + delta_seconds
        for i in range(lo, len(index)):
            epoch, basename, rowid = index[i]
            if epoch > upper:
                break
            if basename in (needle, needle_alt):
                hits.append(rowid)
        return hits

    # ------------------------------------------------------------------ #
    def machine_zone(self):
        """The evidence machine's own zone (case_time_zone, read from the
        case's registry), as a workday.Zone, or None when the case records
        none. For a time the machine stored in its local clock (a network
        profile's DateLastConnected): round D152-UBANOISE, #1. Read once."""
        if getattr(self, "_machine_zone_read", False):
            return getattr(self, "_machine_zone", None)
        zone = None
        try:
            from uba.engine import case_time_zone, workday
            found = case_time_zone.case_time_zone(self.pool)
            if isinstance(found, dict) and found.get("known"):
                zone = workday.Zone(dict(found, kind="machine"))
        except Exception as e:
            logger.debug("UBA: the machine's zone was not read (%s)", type(e).__name__)
            zone = None
        self._machine_zone, self._machine_zone_read = zone, True
        return zone

    def local_to_utc(self, local_ts: Optional[str]) -> Optional[str]:
        """A 'YYYY-MM-DD HH:MM:SS' the machine wrote in its local clock, as
        UTC text by the machine's zone; None when there is no time or no
        zone (a local time is never passed off as UTC)."""
        ts = normalize_ts(local_ts) if local_ts else None
        zone = self.machine_zone()
        if not ts or zone is None:
            return None
        from datetime import datetime
        try:
            return zone.to_utc(datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    def power_marks(self) -> List[Tuple[float, str]]:
        """[(epoch, "start" | "stop")] of the system log's power transitions,
        oldest first, read once (round D152-UBANOISE, #8, #10, #12): the
        computer starting or resuming (Kernel-General 12, EventLog 6005,
        Kernel-Boot 20 and 27, Kernel-Power 107, Power-Troubleshooter 1) and
        stopping, sleeping or hibernating (Kernel-General 13, EventLog 6006
        and 6008, User32 1074, Kernel-Power 42, 41 and 109)."""
        cached = getattr(self, "_power_marks", None)
        if cached is not None:
            return cached
        marks: List[Tuple[float, str]] = []
        conn = self.pool.get("logs")
        if conn is not None and self.pool.has_table("logs", "SystemLogs"):
            ids = sorted({eid for eid, _src in POWER_EVENTS})
            try:
                for eid, ts, source in conn.execute(
                        "SELECT EventID, EventTimestampUTC, Source FROM SystemLogs WHERE EventID IN ({})".format(
                            ",".join(str(i) for i in ids))):
                    src = str(source or "").lower()
                    kind = next((k for (e, s), k in POWER_EVENTS.items() if e == eid and s in src), None)
                    epoch = epoch_seconds(normalize_ts(ts)) if kind else None
                    if epoch is not None:
                        marks.append((epoch, kind))
            except Exception as e:
                logger.warning("UBA: the power records were not read (%s)", type(e).__name__)
        marks.sort()
        self._power_marks = marks
        return marks

    def starts(self) -> List[float]:
        """The epochs the computer started or resumed (power_marks)."""
        cached = getattr(self, "_starts", None)
        if cached is None:
            cached = [e for e, kind in self.power_marks() if kind == "start"]
            self._starts = cached
        return cached

    def boots(self) -> List[float]:
        """The epochs the computer BOOTED (BOOT_EVENTS), oldest first: never a
        resume from sleep or hibernation, which re-detects no device."""
        cached = getattr(self, "_boots", None)
        if cached is not None:
            return cached
        boots: List[float] = []
        conn = self.pool.get("logs")
        if conn is not None and self.pool.has_table("logs", "SystemLogs"):
            try:
                for eid, ts, source in conn.execute(
                        "SELECT EventID, EventTimestampUTC, Source FROM SystemLogs WHERE EventID IN (12, 6005)"):
                    src = str(source or "").lower()
                    if any(e == eid and word in src for e, word in BOOT_EVENTS):
                        epoch = epoch_seconds(normalize_ts(ts))
                        if epoch is not None:
                            boots.append(epoch)
            except Exception as e:
                logger.warning("UBA: the boot records were not read (%s)", type(e).__name__)
        boots.sort()
        self._boots = boots
        return boots

    def boot_before(self, ts: Optional[str], window_s: float = 120.0, lead_s: float = 5.0) -> Optional[float]:
        """The boot a time falls just after - within `window_s` after it, or
        `lead_s` before it (one start-up's records are written seconds apart)
        - as its epoch; None when the time is in no boot window. Windows
        re-detects its devices and rewrites some records at every boot
        (round D152-UBANOISE, #10, #12). A resume is no boot."""
        epoch = epoch_seconds(ts) if ts else None
        boots = self.boots()
        if epoch is None or not boots:
            return None
        i = bisect.bisect_right(boots, epoch + lead_s)
        if i == 0:
            return None
        boot = boots[i - 1]
        return boot if epoch - boot <= window_s else None

    def case_folder(self) -> str:
        """The case folder: the folder holding Target_Artifacts."""
        artifacts = str(getattr(self.pool, "artifacts_dir", "") or "")
        return ntpath.dirname(artifacts.replace("/", "\\").rstrip("\\")) if artifacts else ""

    def is_live_case(self) -> bool:
        """True only for a case KNOWN to be live: Crow-Eye's own rule (the
        case's parse record, ParseStatusStore.modes(), holds a "live" run
        and no "offline" or "image" run - the same rule Crow Eye.py applies
        before it reads this computer's MFT into a case). Read once; False
        when the record cannot be read."""
        cached = getattr(self, "_is_live_case", None)
        if cached is not None:
            return cached
        live = False
        case = self.case_folder()
        if case:
            try:
                from utils.parse_status import ParseStatusStore
                modes = ParseStatusStore(case).modes()
                live = "live" in modes and not modes & {"offline", "image"}
            except Exception:
                live = False
        self._is_live_case = live
        return live

    def own_output(self) -> List[Tuple[str, str]]:
        """[(drive 'c:' or '', folder below the volume root, lower case,
        '/'-separated, ending '/')] of Crow-Eye's OWN output for this case:
        the case folder (the folder holding Target_Artifacts) and all below
        it - the collector's copies, the parse's databases, its tmp and state
        folders (round D152-UBANOISE, #5). A live collection writes them onto
        the very volume it reads, so its file-system records show them."""
        cached = getattr(self, "_own_output", None)
        if cached is not None:
            return cached
        out = []
        drive, rest = ntpath.splitdrive(self.case_folder())
        rest = rest.replace("\\", "/").strip("/").lower()
        # never a volume's root: a case folder is a folder of its own
        if rest:
            out.append((drive.lower(), rest + "/"))
        self._own_output = out
        return out

    def _record_drive(self, path_drive, volume) -> Optional[str]:
        """The drive ('c:') a file-system record is on: its volume as a
        letter, or a device or volume name through the case's volume map;
        '' when the record names no volume; None when it names one this case
        cannot place (then nothing is Crow-Eye's own on it)."""
        vol = str(volume or "").strip()
        if not vol:
            return path_drive or ""
        letter = vol.strip("\\/").rstrip(":").lower()
        if len(letter) == 1 and letter.isalpha():
            return letter + ":"
        try:
            from uba.engine.path_geometry import _volume_key
            key = _volume_key(vol)
        except Exception:
            key = ""
        mapped = {str(k).lower(): str(v).lower() for k, v in (getattr(self, "volumes", None) or {}).items()}
        drive = mapped.get(key) if key else None
        return drive[:2] if drive else None

    def is_own_output(self, path, volume=None) -> bool:
        """True for a path inside Crow-Eye's own output (own_output) on the
        case's drive, or - on a case Crow-Eye collected live - one of its own
        temporary folders (OWN_TEMP_RE) on the system drive. A record on a
        volume the case cannot place is never Crow-Eye's own. Only Crow-Eye's
        own paths: nothing is dropped for its time."""
        p = str(path or "").replace("\\", "/").strip()
        if not p:
            return False
        if p.startswith("./"):
            p = p[2:]
        drive = ""
        if len(p) > 1 and p[1] == ":":
            drive, p = p[:2].lower(), p[2:]
        p = p.lstrip("/").lower()
        vol = self._record_drive(drive, volume)
        if vol is None:
            return False
        for case_drive, folder in self.own_output():
            if (p + "/").startswith(folder) and (not case_drive or not vol or vol == case_drive):
                return True
        if not self.is_live_case() or not OWN_TEMP_RE.match(p):
            return False
        system = str(getattr(self, "system_drive", "") or "c:").lower()[:2]
        return not vol or vol == system

    def parent_of_4688(self, rowids, path: str = "") -> str:
        """The parent process the first of these 4688 rows names (round
        UBA-R3, L1), '' when none names one; find_4688 builds the index.
        Only a 4688 whose new process is the run's own file counts: by the
        full path where both sides have one (round UBA-R3, revision 2, L-e),
        so a Temp NOTEPAD.EXE takes no parent from C:\\Apps\\notepad.exe's."""
        if self._index_4688 is None:
            self._index_4688 = self._build_4688_index()
        want = _full_key(path)
        for rowid in rowids or ():
            hit = self._parent_4688.get(rowid)
            if not hit:
                continue
            parent, proc = hit
            got = _full_key(proc)
            # the case's system drive and volume map, the own-work rules'
            # own (round UBA-R3, revision 6, Lows 1 and 3)
            if want[1] and got[1] and not _same_file(want, got, getattr(self, "system_drive", None) or "c:",
                                                     getattr(self, "volumes", None)):
                continue
            return parent
        return ""


_DRIVE_KEY = re.compile(r"^([a-z]):(\\.*)$")
_DEVICE_KEY = re.compile(r"^\\(?:device\\(harddiskvolume\d+)|(volume\{[^}\\]*\}))(\\.*)$")


def _full_key(path):
    """(volume, path below the volume root) of a full path, compared as
    Windows compares it; ("", "") for a bare name. `\\\\?\\` is stripped, and
    \\Device\\HarddiskVolumeN\\ and Prefetch's \\VOLUME{...}\\ are read below
    their root (round UBA-R3, revision 3, H-B); the volume is the drive
    letter ('c:') or the device's name."""
    s = str(path or "").strip().strip('"').replace("/", "\\")
    if "\\" not in s:
        return "", ""
    low = ntpath.normcase(s)
    for prefix in ("\\\\?\\", "\\??\\", "\\\\.\\"):
        if low.startswith(prefix):
            low = low[len(prefix):]
            # \\?\GLOBALROOT\Device\... and \\?\Volume{GUID}\... (round
            # UBA-R3, revision 4, L-b): the device or volume below its root
            if low.startswith("globalroot\\"):
                low = "\\" + low[len("globalroot\\"):]
            elif low.startswith("volume{"):
                low = "\\" + low
            break
    m = _DRIVE_KEY.match(low)
    if m:
        return m.group(1) + ":", ntpath.normpath(m.group(2))
    m = _DEVICE_KEY.match(low)
    if m:
        return m.group(1) or m.group(2), ntpath.normpath(m.group(3))
    return "", ntpath.normpath(low)


def _same_file(a, b, system_drive="c:", volumes=None) -> bool:
    """Whether two full paths name one file: equal below the volume root, on
    the same drive, or one a device or volume path and the other a path on
    the system drive (round UBA-R3, revision 4, L-a: another drive's file
    never). The device side counts only where the case's volume map
    (`volumes`, {device or volume name: drive}, the full edition's Rules.volumes)
    places it on the system drive, or places it nowhere while placing no
    volume on the system drive (revision 5's L2); a volume the map places
    elsewhere never (revision 6, Low 3)."""
    va, ra = a
    vb, rb = b
    if ra != rb:
        return False
    if va == vb:
        return True
    if va.endswith(":") == vb.endswith(":"):
        return False
    system = str(system_drive or "c:").lower()
    drive, device = (va, vb) if va.endswith(":") else (vb, va)
    if drive != system:
        return False
    from uba.engine import path_geometry
    placed = {}
    # a map that is not a {volume: drive} dict reads as no map (round
    # UBA-R3, revision 7, R5)
    for k, v in (volumes if isinstance(volumes, dict) else {}).items():
        key, where = path_geometry._volume_key(k), path_geometry._drive(v)
        if key and where:
            placed[key] = where
    if device in placed:
        return placed[device] == system
    return system not in placed.values()
