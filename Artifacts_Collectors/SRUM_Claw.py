"""
Crow Eye - SRUM (System Resource Usage Monitor) Forensic Parser
================================================================

Advanced Windows SRUM database parser for digital forensic investigations.
This module provides comprehensive analysis of Windows SRUDB.dat files,
extracting critical application resource usage, network connectivity, and
energy consumption data for timeline reconstruction and behavior analysis.

Features:
---------
- Multi-Version Support: Windows 8/8.1/10/11 and Server 2012/2016/2019/2022
- ESE Database Parsing: Native support for Extensible Storage Engine format
- Application Tracking: Resource usage metrics per application
- Network Analysis: Connectivity and data usage patterns
- Energy Monitoring: Power consumption and battery metrics
- User Attribution: Links activity to specific user accounts via SID resolution
- Database Integration: SQLite storage with indexed forensic metadata

Supported SRUM Tables:
---------------------
- Application Resource Usage: CPU time, I/O operations, memory usage
- Network Connectivity: Connection times, interface information
- Network Data Usage: Bytes sent/received per application
- Energy Usage: Battery consumption and charge levels

Forensic Value:
--------------
- Evidence of program execution with detailed resource metrics
- Network activity timeline reconstruction
- User behavior analysis and attribution
- Timeline correlation with other artifacts
- Identification of suspicious resource consumption patterns

Usage Examples:
--------------
# Parse live system SRUM
result = parse_srum_data(case_artifacts_dir)

# Parse with progress callback
result = parse_srum_data(case_artifacts_dir, progress_callback=update_ui)

Output:
-------
SQLite database (srum_data.db) containing:
- Application resource usage records
- Network connectivity data
- Network data usage statistics
- Energy consumption metrics
- User SID to username mappings
- Parsing metadata and statistics

Author: Ghassan Elsman
License: Open Source
Version: 1.0
Part of: Crow Eye Digital Forensics Suite
"""

import os
import re
import hashlib
import struct
import datetime
import sqlite3
import logging
import subprocess
import shutil
import tempfile
import csv
import ctypes
from ctypes import wintypes, POINTER, c_void_p, byref
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Tuple, Callable
from pathlib import Path
import sys

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.raw_file_copy import copy_locked_file_raw
from utils.dedupe_insert import Tally, ensure_identity_index, insert_new, table_is_empty
from utils.time_utils import (format_forensic_timestamp, get_current_forensic_timestamp,
                              get_current_utc, filetime_to_datetime, ensure_utc)

# Configure logging for forensic analysis
# Deliberately no logging.basicConfig() here. This module is imported into the
# PyQt app, and basicConfig at import time seeds the ROOT logger before any
# case exists - then silently does nothing once a case has added its own
# handlers, so the file it thinks it is writing never appears. The root
# configuration belongs to utils.logging_setup; this module just asks for a
# logger and lets its records propagate.
logger = logging.getLogger(__name__)


# ============================================================================
# FORMATTING HELPER FUNCTIONS
# ============================================================================

def _custody_sha256(path):
    """SHA-256 of a file when a custody record is open (else None, no read)."""
    try:
        from utils import custody
        if custody.active() is None:
            return None
        return custody.sha256_file(path)[0]
    except Exception:
        return None


def _custody_repair_note(path, before, ok):
    """esentutl /p rewrites the working copy before it is parsed and can
    discard pages it cannot recover: the parsed rows come from the repaired
    file, so the record says so, with the copy's hash before and after."""
    try:
        from utils import custody
        rec = custody.active()
        if rec is None:
            return
        after = custody.sha256_file(path)[0]
        rec.warn("SRUDB.dat working copy %s was repaired with esentutl /p (%s), which can discard "
                 "unrecoverable pages; the rows come from the repaired copy. SHA-256 before %s, "
                 "after %s." % (path, "succeeded" if ok else "failed", before, after))
    except Exception:
        pass


# Columns a run derives from another stored column rather than reads from
# SRUDB.dat; never part of a row's identity (see insert_srum_rows).
#
# pe_link_time and pe_checksum are split from the same AppId app_name comes
# from, and a case parsed before they existed holds NULL in both: in the
# identity, every timeline row of such a case would be stored a second time on
# its next parse.
# auto_inc_id is SRUDB.dat's own record number (Sentinel P4): kept with the row,
# but never its identity - a case parsed before it holds NULL there, and SRUM
# writes some records more than once under different numbers, which were always
# stored once (dedupe_exact).
SRUM_DERIVED_COLUMNS = frozenset(("user_name", "pe_link_time", "pe_checksum", "auto_inc_id"))

_INSERT_RE = re.compile(r"INSERT\s+INTO\s+(\w+)\s*\((.*?)\)\s*VALUES", re.S | re.I)


def insert_srum_rows(conn, sql, rows, tally, state):
    """Write the rows of one INSERT that are not in the table yet.

    A second parse of the same SRUDB.dat stored every row again: dedupe_exact
    only removes duplicates INSIDE one run's batch, so the database held 2x
    every usage, network and timeline row (457,593 rows, 230,848 distinct).
    Identity is the whole row (what dedupe_exact already compares), looked up
    through an index on (timestamp, app_name). A table that was empty when the
    run began takes the plain insert - dedupe_exact has already removed the
    batch's own duplicates - so a first parse costs nothing extra.

    ``state`` is a per-run dict: table -> was it empty when the run began.

    The identity is every stored column except ``user_name`` (the per-run
    ``id`` is never written by the INSERT). ``user_name`` is not evidence: it
    is this run's lookup of ``user_sid``, and the live parse resolves it
    (WORKSTATION-01\\analyst) where the offline parse of the same SRUDB.dat - Crow-Claw's
    collected copy - can only show the SID. With it in the identity a live
    parse followed by the offline import of the same database stored about
    half of every usage and timeline table again.
    """
    m = _INSERT_RE.search(sql)
    table = m.group(1)
    cols = [c.strip() for c in m.group(2).split(",") if c.strip()]
    ident_cols = [c for c in cols if c not in SRUM_DERIVED_COLUMNS]
    if table not in state:
        ident = [c for c in ("timestamp", "app_name") if c in cols] or cols[:2]
        ensure_identity_index(conn, table, ident)
        state[table] = table_is_empty(conn, table)
    # All or nothing: executemany is not atomic, and a caller that retries a
    # failed batch row by row (offline_SRUM_Claw._save_rows) stored the rows
    # before the bad one twice on a first parse. A savepoint undoes them.
    conn.execute("SAVEPOINT srum_batch")
    try:
        if state[table]:
            before = conn.total_changes
            conn.executemany(sql, rows)
            changed = conn.total_changes - before
        else:
            changed = None
            insert_new(conn, table, cols, rows, ident_cols, tally)
            _backfill_build(conn, table, cols, rows, ident_cols)
    except Exception:
        conn.execute("ROLLBACK TO srum_batch")
        conn.execute("RELEASE srum_batch")
        raise
    conn.execute("RELEASE srum_batch")
    if changed is not None:
        tally.add(table, len(rows), changed)


_BUILD_COLUMNS = ("pe_link_time", "pe_checksum")


def _backfill_build(conn, table, cols, rows, ident_cols):
    """Fill the build columns of rows stored before they existed.

    A case parsed before pe_link_time / pe_checksum holds NULL in both, and
    the re-parse finds every one of its rows already stored (the build is not
    part of the identity), so without this the columns would stay empty on
    every old row for the life of the case. The match is the same identity
    insert_new used, compared with IS so a NULL column still matches; only a
    NULL is ever overwritten, never a value.
    """
    if not all(c in cols for c in _BUILD_COLUMNS):
        return
    at = [cols.index(c) for c in _BUILD_COLUMNS]
    where = [cols.index(c) for c in ident_cols]
    sql = ("UPDATE %s SET pe_link_time = ?, pe_checksum = ? WHERE pe_link_time IS NULL AND %s"
           % (table, " AND ".join("%s IS ?" % c for c in ident_cols)))
    conn.executemany(sql, ([r[at[0]], r[at[1]]] + [r[i] for i in where]
                           for r in rows if r[at[0]] or r[at[1]]))


def dedupe_exact(rows, ignore_last=False):
    """Drop byte-for-byte identical row tuples, preserving order.

    SRUM writes some records more than once (notably energy rows, whose
    minute-truncated timestamp and NULL event_timestamp make distinct events
    collapse into identical tuples). A Python set compares None == None, so this
    catches NULL-bearing duplicates that a SQL UNIQUE index would miss. Only
    fully identical rows are removed - rows differing in any column are kept.

    Returns (deduped_rows, removed_count).
    """
    seen = set()
    out = []
    for r in rows:
        # ignore_last: the row ends with auto_inc_id, SRUDB.dat's record number,
        # which differs between copies of the same record
        key = tuple(r[:-1]) if ignore_last else tuple(r)
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out, len(rows) - len(out)


def _exact_value(v):
    # A tuple compares 1 == 1.0 == True; the fingerprint must too.
    if type(v) is bool:
        return int(v)
    if type(v) is float and v.is_integer():
        return int(v)
    return v


class ExactDeduper:
    """dedupe_exact for rows that arrive one at a time.

    Keeps a 16-byte fingerprint of each row seen instead of the row: a table
    of 250,000 usage rows is a few MB of fingerprints, where the set of
    tuples was the whole table a second time. The fingerprint is BLAKE2b
    over the row's repr, with the numbers a tuple comparison treats as equal
    (1, 1.0, True) written alike, so it drops exactly the rows dedupe_exact
    drops.
    """

    def __init__(self):
        self._seen = set()
        self.removed = 0

    def is_new(self, row):
        key = hashlib.blake2b(
            repr(tuple(_exact_value(v) for v in row)).encode('utf-8', 'surrogatepass'),
            digest_size=16).digest()
        if key in self._seen:
            self.removed += 1
            return False
        self._seen.add(key)
        return True


def format_bytes(bytes_value):
    """Format bytes into human-readable format (KB, MB, GB)"""
    try:
        bytes_value = int(bytes_value) if bytes_value else 0
        if bytes_value == 0:
            return "0 B"
        elif bytes_value < 1024:
            return f"{bytes_value} B"
        elif bytes_value < 1024 * 1024:
            return f"{bytes_value / 1024:.2f} KB"
        elif bytes_value < 1024 * 1024 * 1024:
            return f"{bytes_value / (1024 * 1024):.2f} MB"
        else:
            return f"{bytes_value / (1024 * 1024 * 1024):.2f} GB"
    except:
        return str(bytes_value)


def format_time_duration(seconds):
    """Format time duration into human-readable format (seconds, minutes, hours)"""
    try:
        seconds = int(seconds) if seconds else 0
        if seconds == 0:
            return "0s"
        elif seconds < 60:
            return f"{seconds}s"
        elif seconds < 3600:
            minutes = seconds // 60
            secs = seconds % 60
            return f"{minutes}m {secs}s"
        else:
            hours = seconds // 3600
            minutes = (seconds % 3600) // 60
            secs = seconds % 60
            if secs > 0:
                return f"{hours}h {minutes}m {secs}s"
            else:
                return f"{hours}h {minutes}m"
    except:
        return str(seconds)


def format_cpu_time(cycle_time):
    """Format a SRUM time stored in 100-nanosecond units (the application
    usage face_time) into a human-readable form, via milliseconds.

    The cycle columns (foreground_cycle_time, background_cycle_time) are CPU
    cycle counts, not times: they are shown with format_number.
    """
    try:
        cycle_time = int(cycle_time) if cycle_time else 0
        if cycle_time == 0:
            return "0 ms"
        
        # Convert from 100-nanosecond units to milliseconds
        milliseconds = cycle_time / 10000.0
        
        if milliseconds < 1000:
            return f"{milliseconds:.2f} ms"
        elif milliseconds < 60000:
            seconds = milliseconds / 1000.0
            return f"{seconds:.2f} s"
        elif milliseconds < 3600000:
            minutes = milliseconds / 60000.0
            return f"{minutes:.2f} min"
        else:
            hours = milliseconds / 3600000.0
            return f"{hours:.2f} hrs"
    except:
        return str(cycle_time)


def format_charge_level(value):
    """Format charge level (stored in mWh or as raw value)"""
    try:
        value = int(value) if value else 0
        if value == 0:
            return "0%"
        elif value <= 100:
            # Likely a percentage
            return f"{value}%"
        else:
            # Likely mWh - convert to Wh for readability
            wh = value / 1000.0
            return f"{wh:.2f} Wh"
    except:
        return str(value)


def format_number(value):
    """Format a number with thousand separators"""
    try:
        value = int(value) if value else 0
        return f"{value:,}"
    except:
        return str(value)

# Try to import win32security for SID resolution
try:
    import win32security
    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False
    logger.warning("win32security not available. SID resolution will use fallback.")

# Windows ESE API constants and types
try:
    if os.name == 'nt':
        esent = ctypes.windll.esent
        ESENT_AVAILABLE = True
        
        # JET API types
        JET_ERR = ctypes.c_long
        JET_INSTANCE = c_void_p
        JET_SESID = c_void_p
        JET_DBID = wintypes.DWORD
        JET_TABLEID = c_void_p
        JET_COLUMNID = wintypes.DWORD
        JET_GRBIT = wintypes.DWORD
    else:
        ESENT_AVAILABLE = False
        esent = None
        JET_ERR = JET_INSTANCE = JET_SESID = JET_DBID = JET_TABLEID = JET_COLUMNID = JET_GRBIT = None
    
    # Additional ctypes for Windows API
    c_wchar_p = ctypes.c_wchar_p
    
    # JET API return codes
    JET_errSuccess = 0
    JET_wrnColumnNull = 1004
    JET_wrnBufferTruncated = 1006
    
    # Column types
    JET_coltypNil = 0
    JET_coltypBit = 1
    JET_coltypUnsignedByte = 2
    JET_coltypShort = 3
    JET_coltypLong = 4
    JET_coltypCurrency = 5
    JET_coltypIEEESingle = 6
    JET_coltypIEEEDouble = 7
    JET_coltypDateTime = 8
    JET_coltypBinary = 9
    JET_coltypText = 10
    JET_coltypLongBinary = 11
    JET_coltypLongText = 12
    JET_coltypUnsignedLong = 14
    JET_coltypLongLong = 15
    JET_coltypGUID = 16
    JET_coltypUnsignedShort = 17
    
    logger.info("Windows ESE API (esent.dll) loaded successfully")
except Exception as e:
    ESENT_AVAILABLE = False
    logger.warning(f"Windows ESE API not available: {e}")


# SRUM Table GUID Mappings
def decode_binary_sid(blob: bytes) -> str:
    """A binary SID as S-1-... , decoded without pywin32.

    SRUM records the user as a raw SID structure. The parser resolved it through
    win32security and fell back to `blob.hex()`, which puts an unusable string
    where a SID belongs on any build without pywin32 - including a frozen EXE
    that does not bundle it.

    The structure is fixed, so no API is needed:
        0x00 revision (1) - 0x01 sub-authority count (1)
        0x02 identifier authority (6, big-endian)
        0x08 sub-authorities (4 each, little-endian)

    Verified against this machine's SRUM data: S-1-5-18, S-1-5-19, S-1-5-20 and
    S-1-5-90-0-1 all decode correctly.
    """
    try:
        if not blob or len(blob) < 8:
            return ""
        revision = blob[0]
        count = blob[1]
        authority = int.from_bytes(blob[2:8], "big")
        subs = []
        for i in range(count):
            start = 8 + (4 * i)
            if start + 4 > len(blob):
                break
            subs.append(struct.unpack_from("<I", blob, start)[0])
        if not subs:
            return "S-%d-%d" % (revision, authority)
        return "S-%d-%d-%s" % (revision, authority, "-".join(str(s) for s in subs))
    except Exception:
        return ""


def srum_filetime(value) -> Optional[datetime.datetime]:
    """Convert a SRUM Int64 timestamp column to a datetime.

    ESE stores TimeStamp as JET_coltypDateTime, which the reader already turns
    into a datetime. EventTimestamp, ConnectStartTime and EndTime are Int64
    columns holding a Windows FILETIME, so the reader hands back a plain int.
    Those were being tested with isinstance(datetime) and discarded, which is
    why three columns were empty on every row.

    A datetime is passed straight through, so a column that changes type does
    not silently start returning None.
    """
    if isinstance(value, datetime.datetime):
        return value
    if not isinstance(value, int) or value <= 0:
        return None
    try:
        converted = filetime_to_datetime(value)
    except (ValueError, OverflowError, OSError):
        return None
    # A wrong offset yields a plausible date rather than an exception, so bound
    # it to the range SRUM can actually describe instead of trusting the value.
    if not (1980 <= converted.year <= 2200):
        return None
    return converted


def parse_srum_app_id(raw: str) -> dict:
    """Split a SRUM application identity into (app_name, app_path, hosted_services).

    SRUM records an application three different ways, and all three land here:

      1. A device path, sometimes with a service group appended:
             \\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe [LocalService]
      2. The service-host form, '!!'-prefixed, with a bracketed service list:
             !!svchost.exe!2054/02/06:15:19:25!1642e![netsvcs] [Winmgmt]
      3. The modern Store / timeline form - a '!'-delimited composite of the
         package family name, the PRAID, the executable, its PE link time and
         its PE CheckSum, e.g.:
             MicrosoftWindows.Client.CBS_..._cw5n1h2txyewy!SoftLanding!SoftLandingTask.exe!2026/07/28:21:01:46!e276f!

    The old parser ran os.path.basename over form 3. Because the link
    timestamp is written 'YYYY/MM/DD:HH:MM:SS', basename split on those forward
    slashes and returned '28:21:01:46!e276f!' as the application name on ~18% of
    timeline rows - a timestamp fragment where an executable belongs. A real
    filesystem path never contains '!', so the '!' composite is decoded
    structurally instead: the token that ends in '.exe' is the executable, the
    bracketed tokens are the hosted service list, and the first token (the
    package family name) is the closest thing to a path the record carries.

    The two tokens after the executable identify the BUILD that ran, and were
    proven against this machine's own files (146 of 146 System32 and venv
    executables whose link time matched): the 'YYYY/MM/DD:HH:MM:SS' token is
    the PE header's TimeDateStamp (the link time, UTC) and the hex token is
    the PE optional header's CheckSum - not the file size, which matched none.
    They tell two builds of one name apart (python.exe from a venv, from the
    Store, from python.org) where app_path is empty. Windows' own binaries
    are linked reproducibly since Windows 10, so their link time is a hash
    and reads as a year like 2054 or 1978: a build identifier, not a date.
    """
    result = {"app_name": "", "app_path": "", "hosted_services": "",
              "pe_link_time": "", "pe_checksum": ""}
    if not raw:
        return result
    raw = str(raw).rstrip("\x00").strip()
    if not raw:
        return result

    # Forms 2 and 3 are the '!'-delimited composite; a path never contains '!'.
    body = raw[2:] if raw.startswith("!!") else raw
    if "!" in body:
        tokens = body.split("!")
        # The bracketed tokens are the service list (form 2). Joined in order so
        # a multi-group host keeps every group, not just the last.
        services = " ".join(t.strip() for t in tokens if t.strip().startswith("["))
        # The executable is the '.exe' token the link time follows. A Store
        # app's PRAID can end in '.Exe' too ('...PythonManager_...!Py.Manager.Exe!
        # py-manager.exe!2025/12/05:19:28:48!51354!'), and the first '.exe'
        # token named the PRAID, never the program that ran. Failing that, the
        # first token ending in '.exe'; failing that (a pure activity/GUID id),
        # the first token is the best identifier the record offers.
        stripped = [t.strip() for t in tokens]
        exe = next((t for i, t in enumerate(stripped)
                    if t.lower().endswith(".exe") and i + 1 < len(stripped)
                    and _LINK_TIME_RE.match(stripped[i + 1])), "")
        if not exe:
            exe = next((t for t in stripped if t.lower().endswith(".exe")), "")
        pkg = tokens[0].strip()
        if not exe:
            exe = pkg
        result["app_name"] = exe
        result["hosted_services"] = services.strip()
        result["pe_link_time"], result["pe_checksum"] = _app_id_build(tokens, exe)
        # The package family name is a real identity worth keeping; the
        # service-host form (pkg == exe, or a bracketed token 0) names no path,
        # and repeating the exe there would only pretend it did.
        if pkg and pkg != exe and not pkg.startswith("["):
            result["app_path"] = pkg
        return result

    # Form 1: a plain path. Keep it verbatim as the path, and take the display
    # name from its basename with any trailing ' [service group]' removed so the
    # name is the executable, not the executable plus a decoration.
    result["app_path"] = raw
    base = os.path.basename(raw) or raw
    base = re.sub(r"\s*\[[^\]]*\]\s*$", "", base).strip() or base
    result["app_name"] = base
    return result


_LINK_TIME_RE = re.compile(r"^\d{4}/\d{2}/\d{2}:\d{2}:\d{2}:\d{2}$")


def _app_id_build(tokens, exe):
    """The PE link time and CheckSum that follow the executable's token.

    Returns ('', '') when the AppId carries no build (a GUID-only identity, a
    malformed token), never a guess: a value read from the wrong token would
    look exactly like a real one.
    """
    try:
        i = [t.strip() for t in tokens].index(exe)
        when, checksum = tokens[i + 1].strip(), tokens[i + 2].strip()
        stamp = datetime.datetime.strptime(when, "%Y/%m/%d:%H:%M:%S")
        value = int(checksum, 16)
    except (ValueError, IndexError):
        return "", ""
    return format_forensic_timestamp(stamp), "0x%08X" % value


def auto_inc_id_of(value):
    """SRUDB.dat's AutoIncId as an int, or None."""
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def ensure_auto_inc_id_columns(cursor) -> None:
    """Add auto_inc_id to the five SRUM tables of a case that predates it.

    AutoIncId is assigned when SRUM inserts a record, so a late flush of an older
    interval still gets a higher number: Crow-Eye Sentinel marks what it has read
    by it (P4). Shared by the live and the offline parser, and written as five
    statements on purpose: a schema reader reads a list of (name,
    type) pairs in a parser as a table definition.
    """
    try:
        present = {}
        for table in ("srum_application_usage", "srum_network_connectivity",
                      "srum_network_data_usage", "srum_energy_usage", "srum_app_timeline"):
            cursor.execute("PRAGMA table_info(%s)" % table)
            present[table] = {row[1] for row in cursor.fetchall()}
        if present["srum_application_usage"] and "auto_inc_id" not in present["srum_application_usage"]:
            cursor.execute("ALTER TABLE srum_application_usage ADD COLUMN auto_inc_id INTEGER")
        if present["srum_network_connectivity"] and "auto_inc_id" not in present["srum_network_connectivity"]:
            cursor.execute("ALTER TABLE srum_network_connectivity ADD COLUMN auto_inc_id INTEGER")
        if present["srum_network_data_usage"] and "auto_inc_id" not in present["srum_network_data_usage"]:
            cursor.execute("ALTER TABLE srum_network_data_usage ADD COLUMN auto_inc_id INTEGER")
        if present["srum_energy_usage"] and "auto_inc_id" not in present["srum_energy_usage"]:
            cursor.execute("ALTER TABLE srum_energy_usage ADD COLUMN auto_inc_id INTEGER")
        if present["srum_app_timeline"] and "auto_inc_id" not in present["srum_app_timeline"]:
            cursor.execute("ALTER TABLE srum_app_timeline ADD COLUMN auto_inc_id INTEGER")
    except sqlite3.Error as e:
        logger.warning("Could not add the auto_inc_id columns: %s", e)


def ensure_timeline_build_columns(cursor) -> None:
    """Add pe_link_time and pe_checksum to a timeline table that predates them.

    Shared by the live and the offline parser. Written as two statements on
    purpose: a schema reader reads a list of (name, type) pairs
    in a parser as a table definition.
    """
    try:
        cursor.execute("PRAGMA table_info(srum_app_timeline)")
        present = {row[1] for row in cursor.fetchall()}
        if "pe_link_time" not in present:
            cursor.execute("ALTER TABLE srum_app_timeline ADD COLUMN pe_link_time TEXT")
        if "pe_checksum" not in present:
            cursor.execute("ALTER TABLE srum_app_timeline ADD COLUMN pe_checksum TEXT")
    except sqlite3.Error as e:
        logger.warning("Could not add the timeline build columns: %s", e)


# These GUIDs identify specific tables in the SRUDB.dat ESE database
SRUM_TABLE_GUIDS = {
    'APPLICATION_RESOURCE_USAGE': '{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}',
    'NETWORK_DATA_USAGE': '{973F5D5C-1D90-4944-BE8E-24B94231A174}',
    'NETWORK_CONNECTIVITY': '{DD6636C4-8929-4683-974E-22C046A43763}',
    'ENERGY_USAGE': '{FEE4E14F-02A9-4550-B5CE-5FA2DA202E37}',
    'ENERGY_USAGE_LONG_TERM': '{DA73FB89-2BEA-4DDC-86B8-6E048C6DA477}',
    'APPLICATION_TIMELINE': '{5C8CF1C7-7257-4F13-B223-970EF5939312}',
}

# Named once so the batched and the trailing insert can never drift apart.
APP_TIMELINE_INSERT = """
    INSERT INTO srum_app_timeline (
        timestamp, app_name, app_path, hosted_services, user_sid, user_name,
        end_time, duration_ms, span_ms, timeline_end, flags,
        in_focus_s, psm_foreground_s, user_input_s, keyboard_input_s,
        mouse_input_s, display_required_s, comp_rendered_s, comp_dirtied_s,
        comp_propagated_s, audio_in_s, audio_out_s,
        cycles, cycles_attr, cycles_wob,
        disk_raw, network_bytes_raw, network_tail_raw,
        in_focus_timeline, user_input_timeline, comp_rendered_timeline,
        comp_dirtied_timeline, comp_propagated_timeline, audio_in_timeline,
        audio_out_timeline, cpu_timeline, disk_timeline, network_timeline,
        mbb_timeline, display_required_timeline, keyboard_input_timeline,
        cycles_breakdown, cycles_attr_breakdown, cycles_wob_breakdown,
        mbb_tail_raw, mbb_bytes_raw, pe_link_time, pe_checksum,
        auto_inc_id
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# Named like APP_TIMELINE_INSERT so the batched and trailing inserts share one
# column order that already includes the native extras (SRUM_EXTRA_COLUMNS).
NET_DATA_INSERT = """
    INSERT INTO srum_network_data_usage (
        timestamp, app_name, app_path, user_sid, user_name,
        interface_luid, l2_profile_id, bytes_sent, bytes_received,
        wake_count, l2_profile_flags,
        auto_inc_id
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

ENERGY_INSERT = """
    INSERT INTO srum_energy_usage (
        timestamp, app_name, app_path, user_sid, user_name,
        event_timestamp, state_transition, charge_level, cycle_count,
        designed_capacity, full_charged_capacity, battery_count,
        configuration_hash, battery_charge_limited,
        auto_inc_id
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# The two inserts that were written inline in save_to_database, named beside
# the others so every table's insert lives in one place (SAVE_TABLES).
APP_USAGE_INSERT = """
    INSERT INTO srum_application_usage (
        timestamp, app_name, app_path, user_sid, user_name,
        foreground_cycle_time, background_cycle_time, face_time,
        foreground_context_switches, background_context_switches,
        foreground_bytes_read, foreground_bytes_written,
        foreground_num_read_operations, foreground_num_write_operations,
        foreground_number_of_flushes, background_bytes_read,
        background_bytes_written, background_num_read_operations,
        background_num_write_operations, background_number_of_flushes,
        auto_inc_id
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

NET_CONN_INSERT = """
    INSERT INTO srum_network_connectivity (
        timestamp, app_name, app_path, user_sid, user_name,
        interface_luid, l2_profile_id, l2_profile_flags,
        connected_time, connect_start_time,
        auto_inc_id
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# Special System IDs that don't have entries in SruDbIdMapTable
# These IDs have NULL IdBlob values and represent system-level entities
# Based on SRUM forensics research and Windows documentation
SPECIAL_APP_IDS = {
    1: ("System", "System"),  # System-level activity (Windows kernel/system processes)
    2: ("Unknown Application", "Unknown"),  # Placeholder for unknown applications
}

SPECIAL_USER_IDS = {
    1: ("S-1-0-0", "NULL SID (Nobody)"),  # NULL SID - No security principal
    2: ("S-1-5-18", "NT AUTHORITY\\SYSTEM"),  # Local System account
    3: ("S-1-5-19", "NT AUTHORITY\\LOCAL SERVICE"),  # Local Service account
    4: ("S-1-5-20", "NT AUTHORITY\\NETWORK SERVICE"),  # Network Service account
}

# Known SRUM column names (these are standard across Windows versions)
# We'll use JetGetColumnInfo to get the column IDs dynamically
SRUM_KNOWN_COLUMNS = {
    'APPLICATION_RESOURCE_USAGE': [
        'AutoIncId', 'TimeStamp', 'AppId', 'UserId',
        'ForegroundCycleTime', 'BackgroundCycleTime', 'FaceTime',
        'ForegroundContextSwitches', 'BackgroundContextSwitches',
        'ForegroundBytesRead', 'ForegroundBytesWritten',
        'ForegroundNumReadOperations', 'ForegroundNumWriteOperations',
        'ForegroundNumberOfFlushes', 'BackgroundBytesRead',
        'BackgroundBytesWritten', 'BackgroundNumReadOperations',
        'BackgroundNumWriteOperations', 'BackgroundNumberOfFlushes'
    ],
    'NETWORK_DATA_USAGE': [
        'AutoIncId', 'TimeStamp', 'AppId', 'UserId',
        'InterfaceLuid', 'L2ProfileId', 'BytesSent', 'BytesRecvd'
    ],
    'NETWORK_CONNECTIVITY': [
        'AutoIncId', 'TimeStamp', 'AppId', 'UserId',
        'InterfaceLuid', 'L2ProfileId', 'L2ProfileFlags',
        'ConnectedTime', 'ConnectStartTime'
    ],
    'ENERGY_USAGE': [
        'AutoIncId', 'TimeStamp', 'AppId', 'UserId',
        'EventTimestamp', 'StateTransition', 'ChargeLevel', 'CycleCount'
    ],
    'APPLICATION_TIMELINE': [
        'AutoIncId', 'TimeStamp', 'AppId', 'UserId',
        'Flags', 'EndTime', 'DurationMS', 'SpanMS', 'TimelineEnd',
        'InFocusS', 'PSMForegroundS', 'UserInputS', 'KeyboardInputS',
        'MouseInputS', 'DisplayRequiredS', 'CompRenderedS', 'CompDirtiedS',
        'CompPropagatedS', 'AudioInS', 'AudioOutS',
        'Cycles', 'CyclesAttr', 'CyclesWOB',
        'DiskRaw', 'NetworkBytesRaw', 'NetworkTailRaw'
    ]
}

# Every OTHER native column each provider table carries, beyond the structured
# set above - so nothing SRUM records is dropped. Each entry is
# (native ESE column name, sqlite column name); all are integer counters and are
# stored raw. Confirmed against this machine's SRUDB.dat with dissect.esedb:
# APP_RESOURCE_USAGE and NETWORK_CONNECTIVITY already carry every native column,
# so they have no extras. The energy table's battery-health columns and the
# timeline's per-window '*Timeline'/'*Breakdown' counters are the real gains.
SRUM_EXTRA_COLUMNS = {
    'NETWORK_DATA_USAGE': [
        ('WakeCount', 'wake_count'),
        ('L2ProfileFlags', 'l2_profile_flags'),
    ],
    'ENERGY_USAGE': [
        ('DesignedCapacity', 'designed_capacity'),
        ('FullChargedCapacity', 'full_charged_capacity'),
        ('BatteryCount', 'battery_count'),
        ('ConfigurationHash', 'configuration_hash'),
        ('BatteryChargeLimited', 'battery_charge_limited'),
    ],
    'APPLICATION_TIMELINE': [
        ('InFocusTimeline', 'in_focus_timeline'),
        ('UserInputTimeline', 'user_input_timeline'),
        ('CompRenderedTimeline', 'comp_rendered_timeline'),
        ('CompDirtiedTimeline', 'comp_dirtied_timeline'),
        ('CompPropagatedTimeline', 'comp_propagated_timeline'),
        ('AudioInTimeline', 'audio_in_timeline'),
        ('AudioOutTimeline', 'audio_out_timeline'),
        ('CpuTimeline', 'cpu_timeline'),
        ('DiskTimeline', 'disk_timeline'),
        ('NetworkTimeline', 'network_timeline'),
        ('MBBTimeline', 'mbb_timeline'),
        ('DisplayRequiredTimeline', 'display_required_timeline'),
        ('KeyboardInputTimeline', 'keyboard_input_timeline'),
        ('CyclesBreakdown', 'cycles_breakdown'),
        ('CyclesAttrBreakdown', 'cycles_attr_breakdown'),
        ('CyclesWOBBreakdown', 'cycles_wob_breakdown'),
        ('MBBTailRaw', 'mbb_tail_raw'),
        ('MBBBytesRaw', 'mbb_bytes_raw'),
    ],
}

# So JetGetTableColumnInfo fetches a column id for every extra, the extra native
# names are folded into the known-column lists the reader queries.
for _t, _extras in SRUM_EXTRA_COLUMNS.items():
    for _native, _sql in _extras:
        if _native not in SRUM_KNOWN_COLUMNS[_t]:
            SRUM_KNOWN_COLUMNS[_t].append(_native)


class SRUMParsingError(Exception):
    """Base exception for SRUM parsing errors."""
    pass


class SRUMFileAccessError(SRUMParsingError):
    """Raised when SRUDB.dat cannot be accessed."""
    pass


class SRUMDatabaseCorruptError(SRUMParsingError):
    """Raised when SRUDB.dat is corrupted or invalid."""
    pass


@dataclass
class SRUMApplicationRecord:
    """Represents a single application resource usage record from SRUM.
    
    Attributes:
        timestamp (datetime): Record timestamp
        app_name (str): Application executable name
        app_path (str): Full path to application
        user_sid (str): Windows Security Identifier
        user_name (str): Resolved username (or SID if resolution fails)
        foreground_cycle_time (int): CPU cycle count in foreground (a count, not a time)
        background_cycle_time (int): CPU cycle count in background (a count, not a time)
        face_time (int): Time the application was in front, in 100-nanosecond units
        foreground_context_switches (int): Context switches while in foreground
        background_context_switches (int): Context switches while in background
        foreground_bytes_read (int): Bytes read in foreground
        foreground_bytes_written (int): Bytes written in foreground
        foreground_num_read_operations (int): Number of read operations in foreground
        foreground_num_write_operations (int): Number of write operations in foreground
        foreground_number_of_flushes (int): Number of flush operations in foreground
        background_bytes_read (int): Bytes read in background
        background_bytes_written (int): Bytes written in background
        background_num_read_operations (int): Number of read operations in background
        background_num_write_operations (int): Number of write operations in background
        background_number_of_flushes (int): Number of flush operations in background
    """
    timestamp: datetime.datetime
    app_name: str = ""
    app_path: str = ""
    user_sid: str = ""
    user_name: str = ""
    foreground_cycle_time: int = 0
    background_cycle_time: int = 0
    face_time: int = 0
    foreground_context_switches: int = 0
    background_context_switches: int = 0
    foreground_bytes_read: int = 0
    foreground_bytes_written: int = 0
    foreground_num_read_operations: int = 0
    foreground_num_write_operations: int = 0
    foreground_number_of_flushes: int = 0
    background_bytes_read: int = 0
    background_bytes_written: int = 0
    background_num_read_operations: int = 0
    background_num_write_operations: int = 0
    background_number_of_flushes: int = 0


@dataclass
class SRUMNetworkConnectivityRecord:
    """Represents a network connectivity record from SRUM.
    
    Attributes:
        timestamp (datetime): Record timestamp
        app_name (str): Application executable name
        app_path (str): Full path to application
        user_sid (str): Windows Security Identifier
        user_name (str): Resolved username
        interface_luid (int): Network interface LUID
        l2_profile_id (int): Layer 2 profile identifier
        l2_profile_flags (int): Layer 2 profile flags
        connected_time (int): Duration of connection in seconds
        connect_start_time (datetime): When connection started
    """
    timestamp: datetime.datetime
    app_name: str = ""
    app_path: str = ""
    user_sid: str = ""
    user_name: str = ""
    interface_luid: int = 0
    l2_profile_id: int = 0
    l2_profile_flags: int = 0
    connected_time: int = 0
    connect_start_time: Optional[datetime.datetime] = None


@dataclass
class SRUMNetworkDataRecord:
    """Represents a network data usage record from SRUM.
    
    Attributes:
        timestamp (datetime): Record timestamp
        app_name (str): Application executable name
        app_path (str): Full path to application
        user_sid (str): Windows Security Identifier
        user_name (str): Resolved username
        interface_luid (int): Network interface LUID
        l2_profile_id (int): Layer 2 profile identifier
        bytes_sent (int): Total bytes sent
        bytes_received (int): Total bytes received
    """
    timestamp: datetime.datetime
    app_name: str = ""
    app_path: str = ""
    user_sid: str = ""
    user_name: str = ""
    interface_luid: int = 0
    l2_profile_id: int = 0
    bytes_sent: int = 0
    bytes_received: int = 0
    extra: dict = field(default_factory=dict)


@dataclass
class SRUMEnergyRecord:
    """Represents an energy usage record from SRUM.
    
    Attributes:
        timestamp (datetime): Record timestamp
        app_name (str): Application executable name
        app_path (str): Full path to application
        user_sid (str): Windows Security Identifier
        user_name (str): Resolved username
        event_timestamp (datetime): Event timestamp
        state_transition (int): Power state transition
        charge_level (int): Battery charge level percentage
        cycle_count (int): Battery cycle count
    """
    timestamp: datetime.datetime
    app_name: str = ""
    app_path: str = ""
    user_sid: str = ""
    user_name: str = ""
    event_timestamp: Optional[datetime.datetime] = None
    state_transition: int = 0
    charge_level: int = 0
    cycle_count: int = 0
    extra: dict = field(default_factory=dict)


@dataclass
class SRUMAppTimelineRecord:
    """Represents an application timeline record from SRUM.

    Where the resource usage tables record that a process ran, this provider
    records how it was used: seconds in focus, seconds of keyboard and mouse
    input. Most of those are sparse because the underlying activity is rare -
    a service accrues CPU cycles for hours and never sees a keystroke.

    Attributes:
        timestamp (datetime): Record timestamp
        app_name (str): Application executable name
        app_path (str): Full path to application, empty for the `!!` AppId form
        hosted_services (str): Service list for a shared host process
        pe_link_time (str): The PE link time the AppId names (UTC), '' if none
        pe_checksum (str): The PE header CheckSum the AppId names, '' if none
        user_sid (str): Windows Security Identifier
        user_name (str): Resolved username
        end_time (datetime): End of the measured window
        duration_ms (int): Milliseconds the application was running
        span_ms (int): Milliseconds spanned by the measured window
        in_focus_s (int): Seconds the application held foreground focus
        keyboard_input_s (int): Seconds with keyboard input
        mouse_input_s (int): Seconds with mouse input
    """
    timestamp: datetime.datetime
    app_name: str = ""
    app_path: str = ""
    hosted_services: str = ""
    user_sid: str = ""
    user_name: str = ""
    end_time: Optional[datetime.datetime] = None
    duration_ms: int = 0
    span_ms: int = 0
    timeline_end: int = 0
    flags: int = 0
    in_focus_s: int = 0
    psm_foreground_s: int = 0
    user_input_s: int = 0
    keyboard_input_s: int = 0
    mouse_input_s: int = 0
    display_required_s: int = 0
    comp_rendered_s: int = 0
    comp_dirtied_s: int = 0
    comp_propagated_s: int = 0
    audio_in_s: int = 0
    audio_out_s: int = 0
    cycles: int = 0
    cycles_attr: int = 0
    cycles_wob: int = 0
    disk_raw: int = 0
    network_bytes_raw: int = 0
    network_tail_raw: int = 0
    pe_link_time: str = ""
    pe_checksum: str = ""
    extra: dict = field(default_factory=dict)


class ESERecord:
    """Represents a single record from an ESE table."""
    
    def __init__(self, sesid, tableid, columns):
        """Initialize ESE record.
        
        Args:
            sesid: JET session ID
            tableid: JET table ID
            columns (dict): Dictionary mapping column names to column info
        """
        self.sesid = sesid
        self.tableid = tableid
        self.columns = columns
    
    def get_column(self, column_name: str, default=None):
        """Get a column value from the current record.
        
        Args:
            column_name (str): Name of the column
            default: Default value if column is null or not found
            
        Returns:
            Column value or default
        """
        if column_name not in self.columns:
            return default
        
        col_info = self.columns[column_name]
        col_id = col_info['id']
        col_type = col_info['type']
        
        return self._read_column_value(col_id, col_type, default)
    
    def _read_column_value(self, column_id, column_type, default=None):
        """Read a column value from the current record.
        
        Args:
            column_id: JET column ID
            column_type: JET column type
            default: Default value if null
            
        Returns:
            Column value or default
        """
        buffer_size = 8192
        buffer = ctypes.create_string_buffer(buffer_size)
        actual_size = wintypes.DWORD()
        
        try:
            ret = esent.JetRetrieveColumn(
                self.sesid,
                self.tableid,
                column_id,
                buffer,
                buffer_size,
                byref(actual_size),
                0,
                None
            )
            
            if ret == JET_wrnColumnNull or actual_size.value == 0:
                return default
            
            if ret != JET_errSuccess:
                return default
            
            # Parse based on column type
            if column_type == JET_coltypLongLong:  # 64-bit integer
                return struct.unpack('q', buffer.raw[:8])[0]
            elif column_type == JET_coltypLong:  # 32-bit integer
                return struct.unpack('i', buffer.raw[:4])[0]
            elif column_type == JET_coltypUnsignedLong:
                return struct.unpack('I', buffer.raw[:4])[0]
            elif column_type == JET_coltypShort:
                return struct.unpack('h', buffer.raw[:2])[0]
            elif column_type == JET_coltypUnsignedShort:
                return struct.unpack('H', buffer.raw[:2])[0]
            elif column_type == JET_coltypUnsignedByte:
                return struct.unpack('B', buffer.raw[:1])[0]
            elif column_type == JET_coltypText or column_type == JET_coltypLongText:
                return buffer.raw[:actual_size.value].decode('utf-16le', errors='ignore').rstrip('\x00')
            elif column_type == JET_coltypBinary or column_type == JET_coltypLongBinary:
                return buffer.raw[:actual_size.value]
            elif column_type == JET_coltypDateTime:
                # OLE Automation date. Returned tz-aware in UTC so it cannot be
                # compared against an aware datetime and raise - every other
                # timestamp this parser produces comes back aware.
                if actual_size.value >= 8:
                    ole_date = struct.unpack('d', buffer.raw[:8])[0]
                    return ensure_utc(datetime.datetime(1899, 12, 30)
                                      + datetime.timedelta(days=ole_date))
            else:
                return buffer.raw[:actual_size.value]
        except Exception as e:
            return default


class ESETable:
    """Represents an ESE table with methods to iterate through records."""
    
    def __init__(self, sesid, tableid, table_name):
        """Initialize ESE table.
        
        Args:
            sesid: JET session ID
            tableid: JET table ID
            table_name (str): Name of the table
        """
        self.sesid = sesid
        self.tableid = tableid
        self.table_name = table_name
        self.columns = self._get_column_info()
        self._record_count = None
    
    def _get_column_info(self):
        """Get column information for this table using known column names.
        
        Returns:
            dict: Dictionary mapping column names to column info
        """
        columns = {}
        
        # Special case for SruDbIdMapTable
        if self.table_name == 'SruDbIdMapTable':
            known_columns = ['IdIndex', 'IdBlob', 'IdType']
        else:
            # Determine which column list to use based on table GUID
            known_columns = []
            for table_type, guid in SRUM_TABLE_GUIDS.items():
                if guid == self.table_name:
                    known_columns = SRUM_KNOWN_COLUMNS.get(table_type, [])
                    break
            
            if not known_columns:
                logger.debug(f"No known columns for table {self.table_name}, will try to enumerate")
                # Fall back to trying all common column names
                known_columns = ['AutoIncId', 'TimeStamp', 'AppId', 'UserId']
        
        try:
            # Define JET_COLUMNDEF structure
            class JET_COLUMNDEF(ctypes.Structure):
                _fields_ = [
                    ("cbStruct", wintypes.DWORD),
                    ("columnid", JET_COLUMNID),
                    ("coltyp", wintypes.DWORD),
                    ("wCountry", wintypes.WORD),
                    ("langid", wintypes.WORD),
                    ("cp", wintypes.WORD),
                    ("wCollate", wintypes.WORD),
                    ("cbMax", wintypes.DWORD),
                    ("grbit", JET_GRBIT),
                ]
            
            # Get column info for each known column using JetGetTableColumnInfoW
            for col_name in known_columns:
                try:
                    columndef = JET_COLUMNDEF()
                    columndef.cbStruct = ctypes.sizeof(JET_COLUMNDEF)
                    
                    # Use JetGetTableColumnInfoW instead of JetGetColumnInfoW
                    ret = esent.JetGetTableColumnInfoW(
                        self.sesid,
                        self.tableid,
                        c_wchar_p(col_name),
                        byref(columndef),
                        ctypes.sizeof(JET_COLUMNDEF),
                        0  # JET_ColInfo
                    )
                    
                    if ret == JET_errSuccess:
                        columns[col_name] = {
                            'id': columndef.columnid,
                            'type': columndef.coltyp
                        }
                        logger.debug(f"Found column: {col_name} (id={columndef.columnid}, type={columndef.coltyp})")
                    else:
                        logger.debug(f"Column {col_name} not found in table (ret={ret})")
                
                except Exception as e:
                    logger.debug(f"Error getting info for column {col_name}: {e}")
                    continue
            
            logger.debug(f"Found {len(columns)} columns in table {self.table_name}")
        
        except Exception as e:
            logger.error(f"Error getting column info: {e}")
        
        return columns
    
    def get_number_of_records(self):
        """Get the number of records in the table.
        
        Returns:
            int: Number of records
        """
        if self._record_count is not None:
            return self._record_count
        
        try:
            # Move to first record
            ret = esent.JetMove(self.sesid, self.tableid, -2147483648, 0)  # JET_MoveFirst
            if ret != JET_errSuccess:
                self._record_count = 0
                return 0
            
            count = 0
            while True:
                count += 1
                ret = esent.JetMove(self.sesid, self.tableid, 1, 0)  # JET_MoveNext
                if ret != JET_errSuccess:
                    break
            
            self._record_count = count
            
            # Reset to first record
            esent.JetMove(self.sesid, self.tableid, -2147483648, 0)
            
            return count
        except Exception as e:
            logger.debug(f"Error counting records: {e}")
            return 0
    
    def get_record(self, index: int):
        """Get a record by index.
        
        Args:
            index (int): Record index (0-based)
            
        Returns:
            ESERecord: Record object
        """
        # Move to first record if index is 0
        if index == 0:
            ret = esent.JetMove(self.sesid, self.tableid, -2147483648, 0)  # JET_MoveFirst
            if ret != JET_errSuccess:
                raise Exception("Cannot move to first record")
        elif index > 0:
            # Move to next record for subsequent indices
            ret = esent.JetMove(self.sesid, self.tableid, 1, 0)  # JET_MoveNext
            if ret != JET_errSuccess:
                raise Exception(f"Cannot move to record {index}")
        
        return ESERecord(self.sesid, self.tableid, self.columns)
    
    def close(self):
        """Close the table."""
        try:
            if self.tableid:
                esent.JetCloseTable(self.sesid, self.tableid)
        except Exception as e:
            logger.debug(f"Error closing table: {e}")


def _parser_allows_snapshot_creation():
    """The analyst's Settings -> Parsing choice: may a parse CREATE a shadow copy?

    Same reading as Regclaw._parser_allows_snapshot_creation (config/
    global_config.json, defaulting to on); existing snapshots are used either way.
    """
    # From the file Settings actually writes (config.case_history_manager:
    # %APPDATA%\CrowEye\config, ~/.config/crow-eye). This used to open
    # <source>/config/global_config.json, which nothing writes - so the
    # setting always read as on, and switching it off changed nothing.
    try:
        from config.case_history_manager import read_global_setting
    except Exception:
        try:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            from config.case_history_manager import read_global_setting
        except Exception as exc:
            logger.debug("could not read the snapshot setting, defaulting to on: %s", exc)
            return True
    return bool(read_global_setting("parser_allow_snapshot_creation", True))


class SRUMParser:
    """Main parser class for SRUM database extraction and analysis.
    
    This class handles opening the SRUDB.dat ESE database using Windows API,
    enumerating tables, parsing records from each SRUM table type, resolving
    user SIDs, and storing the parsed data in a SQLite database for forensic analysis.
    
    Uses Windows native ESE API (esent.dll) for database access - no external dependencies.
    """
    
    def __init__(self, srudb_path: str, output_db_path: str):
        """Initialize SRUM parser.
        
        Args:
            srudb_path (str): Path to SRUDB.dat file (or will be copied from system location)
            output_db_path (str): Path to output SQLite database
            
        Raises:
            SRUMFileAccessError: If SRUDB.dat cannot be accessed
        """
        if not ESENT_AVAILABLE:
            raise ImportError(
                "Windows ESE API (esent.dll) is required for SRUM parsing. "
                "This is only available on Windows systems."
            )
        
        self.srudb_path = srudb_path
        self.output_db_path = output_db_path
        self.sid_cache = {}  # Cache for SID to username resolution
        self.temp_dir = None  # Temporary directory
        self.working_copy = None  # Working copy of SRUDB.dat
        self.id_lookup = {}  # Cache for ID to app/user lookups from SruDbIdMapTable
        # Facts about the checkpoint (SRUDB.jfm) and log set collected alongside
        # the database, and what state the database was opened in. Written to
        # srum_metadata so the recovery path is evidenced, not just performed.
        self.recovery_info = {
            'jfm_collected': 0, 'jfm_path': '', 'jfm_size': 0, 'jfm_modified': '',
            'log_files_collected': 0, 'db_state': 'clean', 'recovery_notes': '',
            # Where the set was read: 'shadow_copy' (the caller's snapshot) or
            # 'live' (FileAccessor's ladder on the running volume).
            'acquired_from': 'live',
        }
        self._recovery_files = []  # working-copy paths of the collected .jfm/.chk/logs
        self._source_path = None    # the SRUDB.dat the working copy came from
        self._retake_done = False   # the one whole-set retake has been tried
        self._file_accessor = None  # lazily-built FileAccessor (StandardCopy/VSS/RawDisk)
        self._copy_failures = {}    # source path -> why each copy method failed
        self._shadow_root = None    # the caller's shadow copy the set was read from
        
        # JET API handles
        self.instance = JET_INSTANCE()
        self.sesid = JET_SESID()
        self.dbid = JET_DBID()
        
        # Verify SRUDB.dat exists and is accessible
        if not os.path.exists(srudb_path):
            raise SRUMFileAccessError(f"SRUDB.dat not found at: {srudb_path}")
        
        if not os.access(srudb_path, os.R_OK):
            raise SRUMFileAccessError(f"Cannot read SRUDB.dat at: {srudb_path}")
        
        logger.info(f"Initialized SRUM parser for: {srudb_path}")
    
    def resolve_sid_to_username(self, sid: str) -> str:
        """Resolve Windows SID to username.
        
        Uses win32security API on Windows systems to resolve SIDs to usernames.
        Falls back to returning the SID string if resolution fails or if
        win32security is not available.
        
        Args:
            sid (str): Windows Security Identifier
            
        Returns:
            str: Username string or original SID if resolution fails
        """
        if not sid or sid == "":
            return ""
        
        # Check cache first
        if sid in self.sid_cache:
            return self.sid_cache[sid]
        
        username = sid  # Default to SID if resolution fails
        resolution_failed = False
        
        if WIN32_AVAILABLE:
            try:
                # Attempt to resolve SID to username using Windows API
                sid_obj = win32security.ConvertStringSidToSid(sid)
                name, domain, type = win32security.LookupAccountSid(None, sid_obj)
                if domain:
                    username = f"{domain}\\{name}"
                else:
                    username = name
                logger.debug(f"Resolved SID {sid} to {username}")
            except Exception as e:
                logger.debug(f"Could not resolve SID {sid}: {e}")
                username = sid
                resolution_failed = True
        else:
            logger.debug(f"win32security not available, using SID: {sid}")
            resolution_failed = True
        
        # Cache the result (including whether resolution failed)
        self.sid_cache[sid] = username
        
        # Track SID resolution failures for warning reporting
        if resolution_failed and not hasattr(self, '_sid_resolution_failures'):
            self._sid_resolution_failures = set()
        if resolution_failed:
            self._sid_resolution_failures.add(sid)
        
        return username
    
    def _filetime_to_datetime(self, filetime: int) -> Optional[datetime.datetime]:
        """Convert Windows FILETIME to Python datetime.
        
        Args:
            filetime (int): Windows FILETIME (100-nanosecond intervals since 1601-01-01)
            
        Returns:
            datetime: Converted datetime or None if invalid
        """
        if filetime == 0 or filetime is None:
            return None
        
        try:
            return filetime_to_datetime(filetime)
        except Exception as e:
            logger.debug(f"Error converting FILETIME {filetime}: {e}")
            return None
    
    def open_ese_database(self):
        """Open the SRUM database, replaying its logs first to include unsaved data.

        SRUDB.dat on disk lags the transaction logs: the SRUM service commits new
        rows to SRU*.log and only flushes them into the database at a checkpoint,
        so the newest activity (up to roughly the last hour) lives in the logs,
        not yet in the .dat. A plain read-only open with recovery off reads the
        .dat as it sits and therefore MISSES that data. So when the log set was
        collected, this replays it into the working copy first (soft recovery),
        folding the unflushed transactions in before reading - then opens
        read-only. If replay is unavailable it opens the copy as-is; if that fails
        (a genuinely dirty/corrupt database) it recovers or, as a last resort,
        repairs. `self.recovery_info['db_state']` records what happened.

        Raises:
            SRUMDatabaseCorruptError: If the database cannot be opened, recovered
                or repaired.
        """
        logger.info("Opening SRUM database with Windows ESE API")

        # A read-only, recovery-off open succeeds only on a CONSISTENT database.
        # This is the whole mechanism for "data not yet saved in SRUDB.dat": a
        # copy that still has transactions sitting in SRU*.log - the newest
        # activity, committed but not yet flushed - is a *dirty-shutdown*
        # database, and this open fails on it. That failure is what triggers the
        # log replay below, which folds those unflushed rows in. A copy that
        # opens clean genuinely has nothing left in the logs (its checkpoint is
        # current), so there is nothing to replay.
        try:
            self._jet_open_readonly()
            self.recovery_info['db_state'] = 'clean'
            # Record the header proof that nothing was left in the logs: a
            # database that opens read-only is in clean shutdown with no log
            # required, so every committed row is already in SRUDB.dat.
            state, log_required = self._ese_header_state()
            self.recovery_info['recovery_notes'] = (
                "Clean open: ESE header State=%s, Log Required=%s - all committed "
                "activity was already flushed into SRUDB.dat, so there was nothing "
                "in the transaction logs to recover." % (state or 'Clean Shutdown',
                                                         log_required or '0-0'))
            logger.info("Successfully opened SRUM database (clean; State=%s, "
                        "Log Required=%s - nothing unflushed)", state, log_required)
            return
        except SRUMDatabaseCorruptError as first_error:
            logger.warning(f"Read-only open failed (database not consistent): "
                           f"{first_error}")
            self._jet_teardown()

        # Dirty shutdown: replay the collected logs to recover the transactions
        # that were committed to SRU*.log but never flushed into SRUDB.dat, then
        # reopen. Repair (which can discard damaged pages) is the last resort.
        if self._esentutl_recover():
            self.recovery_info['db_state'] = 'recovered'
            self.recovery_info['recovery_notes'] = (
                'Database was in dirty shutdown; the collected transaction logs '
                '(SRU*.log) were replayed to recover activity not yet flushed '
                'into SRUDB.dat before reading.')
        elif self._retake_set_by_extents() and self._esentutl_recover():
            # The files were first copied one by one while the service kept
            # writing, so the logs could miss a generation the database needs.
            # Read once more as one set, back to back from the clusters, before
            # /p is allowed to discard pages (Sentinel P5).
            self.recovery_info['db_state'] = 'recovered'
            self.recovery_info['recovery_notes'] = (
                'Database was in dirty shutdown and the first copy of its logs '
                'could not be replayed; the whole set (SRUDB.dat, SRU.chk, '
                'SRU*.log, reserves) was read again in one pass from its clusters '
                'and replayed, before any repair.')
        elif self._esentutl_repair():
            self.recovery_info['db_state'] = 'repaired'
            self.recovery_info['recovery_notes'] = (
                'Database was dirty and soft recovery was unavailable or '
                'insufficient; repaired with esentutl /p, which can discard '
                'damaged pages.')
        else:
            self.recovery_info['db_state'] = 'dirty'
            raise SRUMDatabaseCorruptError(
                "SRUDB.dat is dirty and could not be recovered or repaired")

        # Retry the read-only open on the now-consistent working copy.
        self._jet_open_readonly()
        logger.info("Successfully opened SRUM database (%s)",
                    self.recovery_info['db_state'])

    def _jet_open_readonly(self):
        """Initialise JET and open the working copy read-only, recovery off."""
        # Initialize JET instance
        ret = esent.JetCreateInstanceW(byref(self.instance), c_wchar_p("SRUMParser"))
        if ret != JET_errSuccess:
            raise SRUMDatabaseCorruptError(f"JetCreateInstance failed: {ret}")

        # Set parameters for read-only access
        esent.JetSetSystemParameterW(byref(self.instance), 0, 64, 0, None)  # JET_paramDatabasePageSize (0: from the file)
        esent.JetSetSystemParameterW(byref(self.instance), 0, 0, 8192, None)  # JET_paramSystemPath, no string: no effect
        # ESE writes a checkpoint (edb.chk), a log (edb.log), reserve logs
        # (edbres*.jrs) and a temp database (edbtmp.log) into its system, log
        # and temp paths - which default to the CURRENT WORKING FOLDER. They
        # were landing beside Crow Eye.py, or on the examined machine wherever
        # Crow-Eye was started. Point all three at the working copy's folder,
        # which is removed with it. The comments above said Recovery was being
        # turned off; parameter 64 is the page size, and Recovery is 34.
        work = os.path.dirname(self.working_copy) if self.working_copy else None
        if not work:
            if not self.temp_dir:
                self.temp_dir = tempfile.mkdtemp(prefix="srum_parse_")
            work = self.temp_dir
        work = work.rstrip("\\/") + "\\"
        for _param in (0, 1, 2):        # JET_paramSystemPath, TempPath, LogFilePath
            esent.JetSetSystemParameterW(byref(self.instance), 0, _param, 0, c_wchar_p(work))
        esent.JetSetSystemParameterW(byref(self.instance), 0, 34, 0, c_wchar_p("Off"))  # JET_paramRecovery

        # Initialize instance
        ret = esent.JetInit(byref(self.instance))
        if ret != JET_errSuccess:
            raise SRUMDatabaseCorruptError(f"JetInit failed: {ret}")

        # Begin session
        ret = esent.JetBeginSessionW(self.instance, byref(self.sesid), None, None)
        if ret != JET_errSuccess:
            raise SRUMDatabaseCorruptError(f"JetBeginSession failed: {ret}")

        # Attach database (read-only)
        db_path = self.working_copy if self.working_copy else self.srudb_path
        ret = esent.JetAttachDatabaseW(self.sesid, c_wchar_p(db_path), 1)  # JET_bitDbReadOnly
        if ret != JET_errSuccess:
            raise SRUMDatabaseCorruptError(f"JetAttachDatabase failed: {ret}")

        # Open database
        ret = esent.JetOpenDatabaseW(self.sesid, c_wchar_p(db_path), None, byref(self.dbid), 1)
        if ret != JET_errSuccess:
            raise SRUMDatabaseCorruptError(f"JetOpenDatabase failed: {ret}")

    def _jet_teardown(self):
        """Best-effort tear-down of a partial JET open so a retry can re-init.

        A failed open can leave the session or instance half-created; ending and
        terminating them (ignoring errors) and resetting the handles lets
        _jet_open_readonly start from a clean slate after recovery.
        """
        for call in (lambda: esent.JetEndSession(self.sesid, 0),
                     lambda: esent.JetTerm(self.instance)):
            try:
                call()
            except Exception:
                pass
        self.instance = JET_INSTANCE()
        self.sesid = JET_SESID()
        self.dbid = JET_DBID()

    def get_table_by_guid(self, table_guid: str):
        """Open a SRUM table by its GUID identifier.
        
        Args:
            table_guid (str): GUID of the table (e.g., '{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}')
            
        Returns:
            ESETable: Table object or None if table not found
        """
        try:
            tableid = JET_TABLEID()
            ret = esent.JetOpenTableW(
                self.sesid,
                self.dbid,
                c_wchar_p(table_guid),
                None,
                0,
                1,  # JET_bitTableReadOnly
                byref(tableid)
            )
            
            if ret != JET_errSuccess:
                logger.debug(f"Table {table_guid} not found or cannot be opened")
                return None
            
            logger.debug(f"Opened table: {table_guid}")
            return ESETable(self.sesid, tableid, table_guid)
            
        except Exception as e:
            logger.debug(f"Error opening table {table_guid}: {e}")
            return None
    
    def _get_column_value(self, record, column_name: str, default=None):
        """Get a column value from an ESE record.
        
        This is a helper method used by the parsing methods to extract
        column values from ESE table records.
        
        Args:
            record: ESE record object
            column_name (str): Name of the column to retrieve
            default: Default value if column is null or not found
            
        Returns:
            Column value or default if not found/null
        """
        try:
            return record.get_column(column_name, default)
        except Exception as e:
            logger.debug(f"Error getting column {column_name}: {e}")
            return default

    def _read_extra_columns(self, record, table_type: str) -> dict:
        """Read every native column beyond the structured set (SRUM_EXTRA_COLUMNS).

        Keeps the promise that nothing SRUM records is dropped: the columns the
        structured record does not name are read here by their native ESE name
        and stored raw under their sqlite name. A column absent on this Windows
        build simply reads 0, so an older or newer schema degrades cleanly.
        """
        extras = {}
        for native, sql in SRUM_EXTRA_COLUMNS.get(table_type, ()):  # () -> no extras
            value = self._get_column_value(record, native, 0)
            extras[sql] = value if value is not None else 0
        return extras

    def load_id_lookup_table(self):
        """Load the SruDbIdMapTable which maps IDs to application paths and user SIDs.
        
        This table is critical for resolving the numeric IDs in SRUM tables to
        actual application names/paths and user SIDs.
        """
        logger.info("Loading SruDbIdMapTable for ID resolution")
        
        try:
            # Open the SruDbIdMapTable
            table = self.get_table_by_guid('SruDbIdMapTable')
            if not table:
                logger.warning("SruDbIdMapTable not found - IDs will not be resolved")
                return
            
            num_records = table.get_number_of_records()
            logger.info(f"Found {num_records} entries in SruDbIdMapTable")
            
            for i in range(num_records):
                try:
                    record = table.get_record(i)
                    
                    # Get the ID (IdIndex column)
                    id_index = self._get_column_value(record, 'IdIndex', 0)
                    if not id_index:
                        continue
                    
                    # Get the IdType to determine what kind of data this is
                    id_type = self._get_column_value(record, 'IdType', 0)
                    
                    # Get the blob data (IdBlob column) which contains the actual string
                    id_blob = self._get_column_value(record, 'IdBlob')
                    
                    if not id_blob or id_blob is None:
                        continue
                    
                    value_str = None
                    
                    # IdType 3 is binary SID data.
                    #
                    # Decoded from the structure, NOT through win32security.
                    # str(win32security.SID(...)) returns "PySID:S-1-5-21-..."
                    # - a Python repr, not a SID - and 123322 of 221259 rows
                    # were stored that way while the rest, coming from the
                    # hardcoded special IDs, were clean. One artifact held the
                    # same user in two forms, and neither the PySID ones nor
                    # anything downstream could join against the clean SIDs the
                    # registry parser writes.
                    #
                    # The structural decode is deterministic, needs no
                    # dependency, and was verified against this machine's SRUM
                    # data before being relied on.
                    if id_type == 3 and isinstance(id_blob, bytes):
                        value_str = decode_binary_sid(id_blob)
                        if not value_str:
                            logger.debug(f"Could not decode SID for ID {id_index}")

                    # IdTypes 0, 1 and 2 all carry application identities.
                    # Only type 0 used to get this handling, so types 1 and 2 -
                    # 557 of the first 4000 entries on a live machine - were
                    # stored in a different shape than the same kind of entity
                    # under type 0.
                    #
                    # The string is stored RAW. Splitting happens in
                    # parse_srum_app_id at resolve time, so the service list and
                    # the recorded timestamp survive instead of being discarded
                    # here.
                    elif id_type in (0, 1, 2) and isinstance(id_blob, bytes):
                        try:
                            value_str = id_blob.decode('utf-16le', errors='ignore').rstrip('\x00')
                        except Exception as decode_error:
                            logger.debug(f"Could not decode app string for ID {id_index}: {decode_error}")
                            value_str = None
                    
                    # For other types, try generic UTF-16LE decoding
                    elif isinstance(id_blob, bytes):
                        try:
                            value_str = id_blob.decode('utf-16le', errors='ignore').rstrip('\x00')
                        except:
                            try:
                                value_str = id_blob.decode('utf-8', errors='ignore').rstrip('\x00')
                            except:
                                pass
                    
                    # If it's already a string
                    elif isinstance(id_blob, str):
                        value_str = id_blob.rstrip('\x00')
                    
                    # Store the mapping if we got a valid string
                    if value_str and len(value_str) > 0:
                        self.id_lookup[id_index] = value_str
                        if i < 20:  # Log first 20 for debugging
                            logger.debug(f"ID {id_index} (type {id_type}) -> {value_str[:100]}")
                
                except Exception as e:
                    if i < 10:  # Only log first 10 errors
                        logger.debug(f"Error reading ID map record {i}: {e}")
                    continue
            
            table.close()
            logger.info(f"Loaded {len(self.id_lookup)} ID mappings")
        
        except Exception as e:
            logger.error(f"Error loading ID lookup table: {e}")
            # Don't raise - we can continue without ID resolution
    
    def resolve_app_id(self, app_id: int) -> Tuple[str, str]:
        """Resolve application ID to (app_name, app_path).

        Args:
            app_id (int): Application ID from SRUM table

        Returns:
            tuple: (app_name, app_path)
        """
        name, path, _services = self.resolve_app_identity(app_id)
        return (name, path)

    def resolve_app_identity(self, app_id: int) -> Tuple[str, str, str]:
        """Resolve application ID including any hosted service list.

        Returns:
            tuple: (app_name, app_path, hosted_services)

        hosted_services is only ever set by the `!!` AppId form, which on this
        format appears solely in the application timeline provider - the tables
        keyed on a device path never carry one.
        """
        if not app_id:
            return ("Unknown", "Unknown", "")

        # Check special system IDs first
        if app_id in SPECIAL_APP_IDS:
            name, path = SPECIAL_APP_IDS[app_id]
            return (name, path, "")

        # Look up in ID table
        if app_id in self.id_lookup:
            parts = parse_srum_app_id(self.id_lookup[app_id])
            return (parts["app_name"] or str(app_id), parts["app_path"],
                    parts["hosted_services"])

        # Not found - return descriptive text
        return (f"Unknown App (ID:{app_id})", f"Unknown (ID:{app_id})", "")

    def resolve_app_build(self, app_id: int) -> Tuple[str, str]:
        """(pe_link_time, pe_checksum) the AppId names, ('', '') when none.

        Kept apart from resolve_app_identity so its three-value callers are
        unchanged; only the timeline provider uses the composite AppId.
        """
        if app_id and app_id in self.id_lookup:
            parts = parse_srum_app_id(self.id_lookup[app_id])
            return (parts["pe_link_time"], parts["pe_checksum"])
        return ("", "")
    
    def resolve_user_id(self, user_id: int) -> Tuple[str, str]:
        """Resolve user ID to SID and username.
        
        Args:
            user_id (int): User ID from SRUM table
            
        Returns:
            tuple: (user_sid, user_name) - SID from lookup, name from Windows API
        """
        if not user_id:
            return ("", "")
        
        # Check special system IDs first
        if user_id in SPECIAL_USER_IDS:
            return SPECIAL_USER_IDS[user_id]
        
        # Look up SID in ID table
        if user_id in self.id_lookup:
            user_sid = self.id_lookup[user_id]
            # Now resolve SID to username
            user_name = self.resolve_sid_to_username(user_sid)
            return (user_sid, user_name)
        
        # Not found - return descriptive text
        return (f"Unknown SID (ID:{user_id})", f"Unknown User (ID:{user_id})")

    def _robust_copy(self, src: str, dst: str) -> bool:
        """Copy one locked file using Crow-Eye's own file-access strategies.

        Routes through FileAccessor (StandardCopy -> VSS -> RawDisk, with retry),
        the same chain the image collector uses, so a file the running SRUM
        service holds open is copied the way the rest of the product copies
        locked files rather than through a hand-rolled path. Falls back to the
        raw backup-semantics copy and then a plain copy if FileAccessor is
        unavailable (e.g. a trimmed build) or declines the file.

        Each copy goes into the open custody record (source times before the
        copy, method, copy hash); why every method failed is kept in
        ``self._copy_failures`` for the error the parse reports.
        """
        reasons = []
        self._copy_failures[src] = reasons
        times = None
        try:
            from utils import custody as _custody
            if _custody.active() is not None:
                times = _custody.file_times(src)
        except Exception:
            _custody = None

        def _record(method, result=None):
            if times is None or _custody is None or _custody.active() is None:
                return
            if self._shadow_root and os.path.normcase(src).startswith(os.path.normcase(self._shadow_root)):
                method = "vss"      # read from the caller's frozen snapshot
            try:
                _custody.active().add_source(
                    src, copy=dst, method=method, times=times,
                    read_from=getattr(result, "read_path", None),
                    shadow_copy_id=getattr(result, "vss_shadow_copy_id", None),
                    shadow_copy_created_utc=getattr(result, "vss_shadow_copy_created", None),
                    note="acquired for the live SRUM parse; the copy was temporary")
            except Exception as exc:
                logger.debug("custody entry for %s not written: %s", src, exc)

        try:
            if self._file_accessor is None:
                from Artifacts_Collectors.crow_claw.core.file_accessor import FileAccessor
                self._file_accessor = FileAccessor(is_admin=self._is_admin())
                # Settings -> Parsing "allow snapshot creation" governs SRUM
                # too. The registry parse honoured it; this copy created a
                # shadow copy on the target whatever the analyst had chosen.
                if not _parser_allows_snapshot_creation():
                    for strategy in getattr(self._file_accessor, "strategies", []):
                        if type(strategy).__name__ == "VSSAccessStrategy":
                            strategy.allow_snapshot_creation = False
            result = self._file_accessor.access_file_with_retry(src, dst, "SRUM")
            if getattr(result, "success", False) and os.path.exists(dst):
                _record((getattr(result, "strategy_used", "") or "standard").lower(), result)
                return True
            for attempt in getattr(result, "attempts", None) or []:
                err = getattr(attempt, "error", None)
                if not err:
                    continue
                name = getattr(attempt, "strategy_used", "") or "copy"
                logger.info("SRUM copy of %s: %s failed: %s", os.path.basename(src), name, err)
                if "standard" in name.lower():
                    # Expected - the service holds the file - and its text
                    # (WinError 32) would make the report read Access denied.
                    err = "the file is in use by the SRUM service"
                reasons.append("%s: %s" % (name, err))
        except Exception as e:
            logger.debug(f"FileAccessor copy unavailable for {os.path.basename(src)}: {e}")
            reasons.append("file access: %s" % e)
        # Fallbacks: raw backup-semantics, then a plain copy.
        try:
            if copy_locked_file_raw(src, dst) and os.path.exists(dst):
                _record("raw_disk")
                return True
        except Exception:
            pass
        try:
            shutil.copy2(src, dst)
            if os.path.exists(dst):
                _record("standard")
                return True
            return False
        except Exception as e:
            logger.debug(f"All copy methods failed for {os.path.basename(src)}: {e}")
            reasons.append("plain copy: %s" % e)
            return False

    @staticmethod
    def _is_admin() -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _collect_recovery_set(self, source_path: str) -> None:
        """Copy the ESE checkpoint, flush map and transaction logs next to the DB.

        A SRUDB.dat that was not cleanly closed cannot be read until its logs
        are replayed. The sru directory holds everything that replay needs -
        SRUDB.jfm (flush map), SRU.chk (checkpoint), SRU*.log (the generations),
        SRUtmp.log and the SRUres*.jrs reserves - so the whole set is copied into
        the same temp directory as the database. Soft recovery then has real logs
        to replay instead of esentutl /p, which discards what it cannot repair.

        Best-effort: a missing or locked sibling is logged and skipped, never
        fatal - a clean database opens without any of them.
        """
        try:
            src_dir = os.path.dirname(source_path)
            if not src_dir or not os.path.isdir(src_dir):
                return
            siblings = []
            for name in os.listdir(src_dir):
                low = name.lower()
                if low == 'srudb.dat':
                    continue  # already copied
                if (low.endswith('.jfm') or low.endswith('.chk') or
                        low.endswith('.log') or low.endswith('.jrs')):
                    siblings.append(name)
            log_count = 0
            for name in siblings:
                src = os.path.join(src_dir, name)
                dst = os.path.join(self.temp_dir, name)
                if not self._robust_copy(src, dst):
                    logger.debug(f"Could not collect recovery file {name}")
                    continue
                self._recovery_files.append(dst)
                low = name.lower()
                if low.endswith('.log') or low.endswith('.jrs'):
                    log_count += 1
                if low == 'srudb.jfm':
                    self.recovery_info['jfm_collected'] = 1
                    self.recovery_info['jfm_path'] = src
                    try:
                        st = os.stat(dst)
                        self.recovery_info['jfm_size'] = st.st_size
                        self.recovery_info['jfm_modified'] = format_forensic_timestamp(
                            datetime.datetime.utcfromtimestamp(os.stat(src).st_mtime))
                    except Exception:
                        pass
            self.recovery_info['log_files_collected'] = log_count
            logger.info("Collected recovery set: %d file(s) (jfm=%s, logs/reserves=%d)",
                        len(self._recovery_files),
                        bool(self.recovery_info['jfm_collected']), log_count)
        except Exception as e:
            logger.debug(f"Recovery-set collection skipped: {e}")

    def _retake_set_by_extents(self) -> bool:
        """Read SRUDB.dat and its whole recovery set again, in one pass.

        Every file is read from its clusters (utils.locked_file_extents), back
        to back, into a fresh folder; only when all of them were read are they
        moved over the first copies, so a failed retake leaves those as they
        were. Needs administrator rights (a volume read). Each copy is written
        to the custody record. Returns True when the set was replaced."""
        src = getattr(self, "_source_path", None)
        if self._retake_done or not src or not self.temp_dir or not self.working_copy:
            return False
        self._retake_done = True
        try:
            from utils.locked_file_extents import copy_by_extents
        except Exception as exc:
            logger.info("SRUM set not read again: %s", exc)
            return False
        src_dir = os.path.dirname(src)
        names = [os.path.basename(src)] + sorted(
            n for n in os.listdir(src_dir)
            if n.lower() != os.path.basename(src).lower()
            and n.lower().endswith(('.jfm', '.chk', '.log', '.jrs')))
        stage = tempfile.mkdtemp(prefix="retake_", dir=self.temp_dir)
        taken = []
        try:
            for name in names:
                copy_by_extents(os.path.join(src_dir, name), os.path.join(stage, name))
                taken.append(name)
        except Exception as exc:
            logger.info("SRUM set not read again from its clusters (%s): %s",
                        taken and names[len(taken)] or names[0], exc)
            shutil.rmtree(stage, ignore_errors=True)
            return False
        try:
            from utils import custody as _custody
            rec = _custody.active()
        except Exception:
            rec = None
        self._recovery_files = []
        for name in names:
            dst = self.working_copy if name == names[0] else os.path.join(self.temp_dir, name)
            os.replace(os.path.join(stage, name), dst)
            if name != names[0]:
                self._recovery_files.append(dst)
            if rec is not None:
                try:
                    rec.add_source(os.path.join(src_dir, name), copy=dst, method="raw_disk:extents",
                                   note="SRUM set read again in one pass after soft recovery "
                                        "failed; the copy was temporary")
                except Exception as exc:
                    logger.debug("custody entry for %s not written: %s", name, exc)
        shutil.rmtree(stage, ignore_errors=True)
        logger.info("SRUM set read again in one pass from its clusters: %d file(s)", len(names))
        return True

    def _esentutl_recover(self) -> bool:
        """Soft-recover the working copy by replaying the collected logs.

        Uses the log base name 'SRU' (SRU.log / SRU*.log / SRU.chk), pointing the
        log, system and database paths at the temp directory the whole set was
        copied into. Preferred over /p repair because replay restores committed
        rows rather than discarding damaged pages.
        """
        if not self._recovery_files or not self.temp_dir:
            return False
        try:
            cmd = ('esentutl /r SRU /l"{d}" /s"{d}" /d"{d}" /i'
                   .format(d=self.temp_dir))
            # A plain string goes to CreateProcess as written (esentutl wants
            # /l"dir" exactly), and no cmd.exe is started for it.
            result = subprocess.run(cmd, capture_output=True,
                                    text=True, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ok = result.returncode == 0
            logger.info("esentutl soft recovery %s (rc=%s)",
                        "succeeded" if ok else "failed", result.returncode)
            if not ok:
                logger.debug("esentutl /r output: %s %s", result.stdout, result.stderr)
            return ok
        except Exception as e:
            logger.warning(f"esentutl soft recovery error: {e}")
            return False

    def _ese_header_state(self):
        """Read the ESE database header via `esentutl /mh`.

        Returns (state, log_required) - e.g. ('Clean Shutdown', '0-0') - so a
        clean parse can prove in its own metadata that nothing was left behind:
        'Clean Shutdown' with 'Log Required: 0-0' means every committed
        transaction is already in SRUDB.dat and there is nothing in the logs to
        recover. Best-effort; returns (None, None) if the header cannot be read.
        """
        target = self.working_copy or self.srudb_path
        if not target:
            return (None, None)
        try:
            result = subprocess.run(["esentutl", "/mh", target],
                                    capture_output=True, text=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            state = log_required = None
            for line in result.stdout.splitlines():
                s = line.strip()
                if s.startswith("State:"):
                    state = s.split(":", 1)[1].strip()
                elif s.startswith("Log Required:"):
                    log_required = s.split(":", 1)[1].strip().split()[0]
            return (state, log_required)
        except Exception as e:
            logger.debug(f"Could not read ESE header: {e}")
            return (None, None)

    def _esentutl_repair(self) -> bool:
        """Last-resort /p repair when no logs are available or recovery failed.

        Repair can discard unrecoverable pages, so it runs only after soft
        recovery has been tried; db_state records that it happened.
        """
        if not self.working_copy:
            return False
        try:
            before = _custody_sha256(self.working_copy)
            result = subprocess.run(['esentutl', '/p', self.working_copy, '/o'],
                                    capture_output=True, text=True, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ok = result.returncode == 0
            logger.info("esentutl repair %s (rc=%s)",
                        "succeeded" if ok else "failed", result.returncode)
            _custody_repair_note(self.working_copy, before, ok)
            return ok
        except Exception as e:
            logger.warning(f"esentutl repair error: {e}")
            return False

    def _copy_from_shadow(self, source_path: str, dest_path: str, shadow_root: str) -> bool:
        """SRUDB.dat and its recovery set from the caller's shadow copy.

        A shadow copy is frozen and flushed: nothing holds its files open, and
        the database and its logs are one consistent moment, which a copy of
        the running volume - the database first, the logs after - is not. It
        is still crash-consistent, so soft recovery (/r) runs as for any copy.
        False when the snapshot does not hold the file or it cannot be read;
        the live ladder is then used.
        """
        tail = os.path.splitdrive(source_path)[1].lstrip("\\/")
        shadow_src = os.path.join(shadow_root, tail)
        if not os.path.isfile(shadow_src):
            logger.info("SRUM: the shadow copy holds no %s; reading the live volume", tail)
            return False
        self._shadow_root = shadow_root
        if not self._robust_copy(shadow_src, dest_path):
            logger.info("SRUM: %s could not be read from the shadow copy; reading the live volume",
                        shadow_src)
            self._shadow_root = None
            return False
        self.recovery_info['acquired_from'] = 'shadow_copy'
        self.recovery_info['shadow_root'] = shadow_root
        self._collect_recovery_set(shadow_src)
        return True

    def copy_srum_database(self, source_path: str = None, windows_partition: str = "C:",
                           shadow_root: str = None) -> str:
        """Copy SRUDB.dat from its system location to a temporary working copy.

        The file is held open by the DPS service, so it is copied through
        Crow-Eye's own FileAccessor - the same StandardCopy -> VSS -> RawDisk
        chain (with retry) the image collector uses - rather than a bespoke path
        (see _robust_copy). The checkpoint/flush-map/log set is collected next to
        it so a dirty database can be soft-recovered.

        Args:
            source_path (str, optional): Path to SRUDB.dat. Defaults to system location.
            windows_partition (str, optional): Windows partition letter. Defaults to "C:".

        Returns:
            str: Path to the copied SRUDB.dat.

        Raises:
            SRUMFileAccessError: If every access strategy fails.
        """
        if source_path is None:
            source_path = f"{windows_partition}\\Windows\\System32\\sru\\SRUDB.dat"

        self.temp_dir = tempfile.mkdtemp(prefix="srum_parse_")
        dest_path = os.path.join(self.temp_dir, "SRUDB.dat")
        logger.info(f"Copying SRUDB.dat from {source_path} to {dest_path}")

        # The caller's shadow copy first (Sentinel P5): one frozen moment for
        # the database and its logs. `_source_path` stays the live file, so
        # the one whole-set retake by extents still reads the volume.
        if shadow_root and self._copy_from_shadow(source_path, dest_path, shadow_root):
            self.working_copy = dest_path
            self._source_path = source_path
            logger.info("Copied SRUDB.dat and its recovery set from the shadow copy (%s bytes)",
                        format(os.path.getsize(dest_path), ","))
            return dest_path

        if self._robust_copy(source_path, dest_path):
            size = os.path.getsize(dest_path)
            logger.info(f"Successfully copied SRUDB.dat ({size:,} bytes)")
            self.working_copy = dest_path
            self._source_path = source_path
            self._collect_recovery_set(source_path)
            return dest_path

        # Say what actually failed. This used to end "may be locked by
        # Windows ... Try running as Administrator" whatever happened, and
        # Parse Status reads 'locked' / 'administrator' as Access denied - so an
        # elevated run that only lacked a current shadow copy was reported as
        # a permissions problem. Stopping the SRUM service, which it also
        # advised, changes the machine under examination.
        reasons = self._copy_failures.get(source_path) or []
        detail = "; ".join(dict.fromkeys(reasons)) or "no method returned a copy"
        if self._is_admin():
            raise SRUMFileAccessError(
                "SRUDB.dat could not be copied. It is held open by the SRUM "
                "service, and no copy method succeeded: " + detail)
        raise SRUMFileAccessError(
            "SRUDB.dat could not be copied: it is held open by the SRUM service, "
            "and reading it without a shadow copy needs administrator rights. "
            "Restart Crow-Eye as Administrator. (" + detail + ")")
    
    def export_table_to_csv(self, table_guid: str, table_name: str) -> Optional[str]:
        """Export a SRUM table to CSV using esentutl.exe.
        
        Args:
            table_guid (str): GUID of the table to export
            table_name (str): Friendly name for the table
            
        Returns:
            str: Path to exported CSV file, or None if export failed
        """
        if not self.working_copy:
            logger.error("No working copy of SRUDB.dat available")
            return None
        
        # Create CSV output path
        csv_filename = f"{table_name.replace(' ', '_')}.csv"
        csv_path = os.path.join(self.temp_dir, csv_filename)
        
        logger.info(f"Exporting table {table_guid} to CSV")
        
        try:
            # Use esentutl to dump table to text format
            # We'll use /mh to get table info first, then parse the database directly
            # Since esentutl doesn't have direct CSV export, we'll read the table using a different approach
            
            # For now, return None to indicate we need to use alternative parsing
            # This will be handled by the parse methods which will read directly
            logger.debug(f"Table export for {table_name} will use direct parsing")
            return None
            
        except Exception as e:
            logger.error(f"Error exporting table {table_guid}: {e}")
            return None
    
    def _parse_csv_file(self, csv_path: str) -> List[Dict]:
        """Parse a CSV file exported from SRUM table.
        
        Args:
            csv_path (str): Path to CSV file
            
        Returns:
            list: List of dictionaries containing row data
        """
        records = []
        try:
            with open(csv_path, 'r', encoding='utf-16le', errors='ignore') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    records.append(row)
            logger.info(f"Parsed {len(records)} records from CSV")
        except Exception as e:
            logger.error(f"Error parsing CSV file: {e}")
        
        return records

    def _read_ese_table_simple(self, table_guid: str) -> List[Dict]:
        """Read ESE table using simple approach - try to use external tools or fallback.
        
        This is a simplified approach that attempts to read SRUM data.
        For production use, this would use ctypes with esent.dll or parse
        the database format directly.
        
        Args:
            table_guid (str): GUID of the table to read
            
        Returns:
            list: List of dictionaries containing row data
        """
        # For now, return empty list - actual implementation would use
        # ctypes with esent.dll (as shown in srum_windows_api_parser.py)
        # or parse the ESE database format directly
        logger.warning(f"Direct ESE table reading not yet implemented for {table_guid}")
        logger.info("Using fallback: attempting to read from existing parsed data")
        return []
    
    def iter_application_resource_usage(self, table=None):
        """Parse Application Resource Usage table.
        
        This is the primary SRUM table containing detailed application execution
        and resource usage metrics.
        
        Args:
            table: ESE table object for Application Resource Usage
            
        Returns:
            Yields SRUMApplicationRecord objects, one at a time
        """
        count = 0
        
        if not table:
            logger.warning("Application Resource Usage table not found")
            return
        
        try:
            num_records = table.get_number_of_records()
            logger.info(f"Parsing {num_records} application resource usage records")
            
            for i in range(num_records):
                try:
                    record = table.get_record(i)
                    
                    # Extract timestamp - it's already a datetime object from JET API
                    timestamp = self._get_column_value(record, 'TimeStamp')
                    
                    # Skip records without timestamp
                    if not timestamp or not isinstance(timestamp, datetime.datetime):
                        continue
                    
                    # Extract application ID and resolve to name/path
                    app_id = self._get_column_value(record, 'AppId', 0)
                    app_name, app_path = self.resolve_app_id(app_id)
                    
                    # Extract user ID and resolve to SID/username
                    user_id = self._get_column_value(record, 'UserId', 0)
                    user_sid, user_name = self.resolve_user_id(user_id)
                    
                    # Extract resource usage metrics
                    srum_record = SRUMApplicationRecord(
                        timestamp=timestamp,
                        app_name=app_name,
                        app_path=app_path,
                        user_sid=user_sid,
                        user_name=user_name,
                        foreground_cycle_time=self._get_column_value(record, 'ForegroundCycleTime', 0) or 0,
                        background_cycle_time=self._get_column_value(record, 'BackgroundCycleTime', 0) or 0,
                        face_time=self._get_column_value(record, 'FaceTime', 0) or 0,
                        foreground_context_switches=self._get_column_value(record, 'ForegroundContextSwitches', 0) or 0,
                        background_context_switches=self._get_column_value(record, 'BackgroundContextSwitches', 0) or 0,
                        foreground_bytes_read=self._get_column_value(record, 'ForegroundBytesRead', 0) or 0,
                        foreground_bytes_written=self._get_column_value(record, 'ForegroundBytesWritten', 0) or 0,
                        foreground_num_read_operations=self._get_column_value(record, 'ForegroundNumReadOperations', 0) or 0,
                        foreground_num_write_operations=self._get_column_value(record, 'ForegroundNumWriteOperations', 0) or 0,
                        foreground_number_of_flushes=self._get_column_value(record, 'ForegroundNumberOfFlushes', 0) or 0,
                        background_bytes_read=self._get_column_value(record, 'BackgroundBytesRead', 0) or 0,
                        background_bytes_written=self._get_column_value(record, 'BackgroundBytesWritten', 0) or 0,
                        background_num_read_operations=self._get_column_value(record, 'BackgroundNumReadOperations', 0) or 0,
                        background_num_write_operations=self._get_column_value(record, 'BackgroundNumWriteOperations', 0) or 0,
                        background_number_of_flushes=self._get_column_value(record, 'BackgroundNumberOfFlushes', 0) or 0,
                    )
                    
                    count += 1
                    srum_record.auto_inc_id = auto_inc_id_of(
                        self._get_column_value(record, 'AutoIncId'))
                    yield srum_record
                
                except Exception as e:
                    logger.debug(f"Error parsing application record {i}: {e}")
                    continue
            
            logger.info(f"Successfully parsed {count} application resource usage records")
        
        except Exception as e:
            logger.error(f"Error parsing application resource usage table: {e}")

    def parse_application_resource_usage(self, table=None) -> List[SRUMApplicationRecord]:
        """Every record of the table at once (see iter_application_resource_usage)."""
        return list(self.iter_application_resource_usage(table))

    def iter_network_connectivity(self, table):
        """Parse Network Connectivity table.
        
        Args:
            table: ESE table object for Network Connectivity
            
        Returns:
            Yields SRUMNetworkConnectivityRecord objects, one at a time
        """
        count = 0
        
        if not table:
            logger.warning("Network Connectivity table not found")
            return
        
        try:
            num_records = table.get_number_of_records()
            logger.info(f"Parsing {num_records} network connectivity records")
            
            for i in range(num_records):
                try:
                    record = table.get_record(i)
                    
                    # Extract timestamp - already a datetime object
                    timestamp = self._get_column_value(record, 'TimeStamp')
                    
                    if not timestamp or not isinstance(timestamp, datetime.datetime):
                        continue
                    
                    # Extract application ID and resolve
                    app_id = self._get_column_value(record, 'AppId', 0)
                    app_name, app_path = self.resolve_app_id(app_id)
                    
                    # Extract user ID and resolve
                    user_id = self._get_column_value(record, 'UserId', 0)
                    user_sid, user_name = self.resolve_user_id(user_id)
                    
                    # Extract network connectivity metrics
                    connect_start = srum_filetime(
                        self._get_column_value(record, 'ConnectStartTime'))
                    
                    srum_record = SRUMNetworkConnectivityRecord(
                        timestamp=timestamp,
                        app_name=app_name,
                        app_path=app_path,
                        user_sid=user_sid,
                        user_name=user_name,
                        interface_luid=self._get_column_value(record, 'InterfaceLuid', 0) or 0,
                        l2_profile_id=self._get_column_value(record, 'L2ProfileId', 0) or 0,
                        l2_profile_flags=self._get_column_value(record, 'L2ProfileFlags', 0) or 0,
                        connected_time=self._get_column_value(record, 'ConnectedTime', 0) or 0,
                        connect_start_time=connect_start,
                    )
                    
                    count += 1
                    srum_record.auto_inc_id = auto_inc_id_of(
                        self._get_column_value(record, 'AutoIncId'))
                    yield srum_record
                
                except Exception as e:
                    logger.debug(f"Error parsing network connectivity record {i}: {e}")
                    continue
            
            logger.info(f"Successfully parsed {count} network connectivity records")
        
        except Exception as e:
            logger.error(f"Error parsing network connectivity table: {e}")

    def parse_network_connectivity(self, table=None) -> List[SRUMNetworkConnectivityRecord]:
        """Every record of the table at once (see iter_network_connectivity)."""
        return list(self.iter_network_connectivity(table))

    def iter_network_data_usage(self, table):
        """Parse Network Data Usage table.
        
        Args:
            table: ESE table object for Network Data Usage
            
        Returns:
            Yields SRUMNetworkDataRecord objects, one at a time
        """
        count = 0
        
        if not table:
            logger.warning("Network Data Usage table not found")
            return
        
        try:
            num_records = table.get_number_of_records()
            logger.info(f"Parsing {num_records} network data usage records")
            
            for i in range(num_records):
                try:
                    record = table.get_record(i)
                    
                    # Extract timestamp - already a datetime object
                    timestamp = self._get_column_value(record, 'TimeStamp')
                    
                    if not timestamp or not isinstance(timestamp, datetime.datetime):
                        continue
                    
                    # Extract application ID and resolve
                    app_id = self._get_column_value(record, 'AppId', 0)
                    app_name, app_path = self.resolve_app_id(app_id)
                    
                    # Extract user ID and resolve
                    user_id = self._get_column_value(record, 'UserId', 0)
                    user_sid, user_name = self.resolve_user_id(user_id)
                    
                    # Extract network data metrics
                    srum_record = SRUMNetworkDataRecord(
                        timestamp=timestamp,
                        app_name=app_name,
                        app_path=app_path,
                        user_sid=user_sid,
                        user_name=user_name,
                        interface_luid=self._get_column_value(record, 'InterfaceLuid', 0) or 0,
                        l2_profile_id=self._get_column_value(record, 'L2ProfileId', 0) or 0,
                        bytes_sent=self._get_column_value(record, 'BytesSent', 0) or 0,
                        bytes_received=self._get_column_value(record, 'BytesRecvd', 0) or 0,
                        extra=self._read_extra_columns(record, 'NETWORK_DATA_USAGE'),
                    )

                    count += 1
                    srum_record.auto_inc_id = auto_inc_id_of(
                        self._get_column_value(record, 'AutoIncId'))
                    yield srum_record

                except Exception as e:
                    logger.debug(f"Error parsing network data record {i}: {e}")
                    continue
            
            logger.info(f"Successfully parsed {count} network data usage records")
        
        except Exception as e:
            logger.error(f"Error parsing network data usage table: {e}")

    def parse_network_data_usage(self, table=None) -> List[SRUMNetworkDataRecord]:
        """Every record of the table at once (see iter_network_data_usage)."""
        return list(self.iter_network_data_usage(table))

    def iter_energy_usage(self, table):
        """Parse Energy Usage table.
        
        Args:
            table: ESE table object for Energy Usage
            
        Returns:
            Yields SRUMEnergyRecord objects, one at a time
        """
        count = 0
        
        if not table:
            logger.warning("Energy Usage table not found")
            return
        
        try:
            num_records = table.get_number_of_records()
            logger.info(f"Parsing {num_records} energy usage records")
            
            for i in range(num_records):
                try:
                    record = table.get_record(i)
                    
                    # Extract timestamp - already a datetime object
                    timestamp = self._get_column_value(record, 'TimeStamp')
                    
                    if not timestamp or not isinstance(timestamp, datetime.datetime):
                        continue
                    
                    # Extract application ID and resolve
                    app_id = self._get_column_value(record, 'AppId', 0)
                    app_name, app_path = self.resolve_app_id(app_id)
                    
                    # Extract user ID and resolve
                    user_id = self._get_column_value(record, 'UserId', 0)
                    user_sid, user_name = self.resolve_user_id(user_id)
                    
                    # Extract energy metrics
                    event_timestamp = srum_filetime(
                        self._get_column_value(record, 'EventTimestamp'))
                    
                    srum_record = SRUMEnergyRecord(
                        timestamp=timestamp,
                        app_name=app_name,
                        app_path=app_path,
                        user_sid=user_sid,
                        user_name=user_name,
                        event_timestamp=event_timestamp,
                        state_transition=self._get_column_value(record, 'StateTransition', 0) or 0,
                        charge_level=self._get_column_value(record, 'ChargeLevel', 0) or 0,
                        cycle_count=self._get_column_value(record, 'CycleCount', 0) or 0,
                        extra=self._read_extra_columns(record, 'ENERGY_USAGE'),
                    )

                    count += 1
                    srum_record.auto_inc_id = auto_inc_id_of(
                        self._get_column_value(record, 'AutoIncId'))
                    yield srum_record
                
                except Exception as e:
                    logger.debug(f"Error parsing energy record {i}: {e}")
                    continue
            
            logger.info(f"Successfully parsed {count} energy usage records")

        except Exception as e:
            logger.error(f"Error parsing energy usage table: {e}")

    def parse_energy_usage(self, table=None) -> List[SRUMEnergyRecord]:
        """Every record of the table at once (see iter_energy_usage)."""
        return list(self.iter_energy_usage(table))

    def iter_app_timeline(self, table):
        """Parse Application Timeline table.

        Args:
            table: ESE table object for the application timeline provider

        Returns:
            Yields SRUMAppTimelineRecord objects, one at a time
        """
        count = 0

        if not table:
            logger.warning("Application Timeline table not found")
            return

        try:
            num_records = table.get_number_of_records()
            logger.info(f"Parsing {num_records} application timeline records")

            for i in range(num_records):
                try:
                    record = table.get_record(i)

                    timestamp = self._get_column_value(record, 'TimeStamp')

                    if not timestamp or not isinstance(timestamp, datetime.datetime):
                        continue

                    app_id = self._get_column_value(record, 'AppId', 0)
                    app_name, app_path, hosted_services = self.resolve_app_identity(app_id)
                    pe_link_time, pe_checksum = self.resolve_app_build(app_id)

                    user_id = self._get_column_value(record, 'UserId', 0)
                    user_sid, user_name = self.resolve_user_id(user_id)

                    # EndTime is an Int64 FILETIME, not an ESE DateTime.
                    end_time = srum_filetime(self._get_column_value(record, 'EndTime'))

                    srum_record = SRUMAppTimelineRecord(
                        timestamp=timestamp,
                        app_name=app_name,
                        app_path=app_path,
                        hosted_services=hosted_services,
                        pe_link_time=pe_link_time,
                        pe_checksum=pe_checksum,
                        user_sid=user_sid,
                        user_name=user_name,
                        end_time=end_time,
                        duration_ms=self._get_column_value(record, 'DurationMS', 0) or 0,
                        span_ms=self._get_column_value(record, 'SpanMS', 0) or 0,
                        timeline_end=self._get_column_value(record, 'TimelineEnd', 0) or 0,
                        flags=self._get_column_value(record, 'Flags', 0) or 0,
                        in_focus_s=self._get_column_value(record, 'InFocusS', 0) or 0,
                        psm_foreground_s=self._get_column_value(record, 'PSMForegroundS', 0) or 0,
                        user_input_s=self._get_column_value(record, 'UserInputS', 0) or 0,
                        keyboard_input_s=self._get_column_value(record, 'KeyboardInputS', 0) or 0,
                        mouse_input_s=self._get_column_value(record, 'MouseInputS', 0) or 0,
                        display_required_s=self._get_column_value(record, 'DisplayRequiredS', 0) or 0,
                        comp_rendered_s=self._get_column_value(record, 'CompRenderedS', 0) or 0,
                        comp_dirtied_s=self._get_column_value(record, 'CompDirtiedS', 0) or 0,
                        comp_propagated_s=self._get_column_value(record, 'CompPropagatedS', 0) or 0,
                        audio_in_s=self._get_column_value(record, 'AudioInS', 0) or 0,
                        audio_out_s=self._get_column_value(record, 'AudioOutS', 0) or 0,
                        cycles=self._get_column_value(record, 'Cycles', 0) or 0,
                        cycles_attr=self._get_column_value(record, 'CyclesAttr', 0) or 0,
                        cycles_wob=self._get_column_value(record, 'CyclesWOB', 0) or 0,
                        disk_raw=self._get_column_value(record, 'DiskRaw', 0) or 0,
                        network_bytes_raw=self._get_column_value(record, 'NetworkBytesRaw', 0) or 0,
                        network_tail_raw=self._get_column_value(record, 'NetworkTailRaw', 0) or 0,
                        extra=self._read_extra_columns(record, 'APPLICATION_TIMELINE'),
                    )

                    count += 1
                    srum_record.auto_inc_id = auto_inc_id_of(
                        self._get_column_value(record, 'AutoIncId'))
                    yield srum_record

                except Exception as e:
                    logger.debug(f"Error parsing application timeline record {i}: {e}")
                    continue

            logger.info(f"Successfully parsed {count} application timeline records")

        except Exception as e:
            logger.error(f"Error parsing application timeline table: {e}")

    def parse_app_timeline(self, table=None) -> List[SRUMAppTimelineRecord]:
        """Every record of the table at once (see iter_app_timeline)."""
        return list(self.iter_app_timeline(table))

    # parsed_data key -> the generator that reads that table.
    TABLE_READERS = {
        'application_usage': iter_application_resource_usage,
        'network_connectivity': iter_network_connectivity,
        'network_data_usage': iter_network_data_usage,
        'energy_usage': iter_energy_usage,
        'app_timeline': iter_app_timeline,
    }

    def create_database_schema(self):
        """Create SQLite database schema for SRUM data storage.
        
        Creates tables for:
        - Application resource usage
        - Network connectivity
        - Network data usage
        - Energy usage
        - Parsing metadata
        
        Also creates indexes on frequently searched columns.
        """
        try:
            conn = sqlite3.connect(self.output_db_path)
            cursor = conn.cursor()
            
            # Create application resource usage table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS srum_application_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    app_name TEXT,
                    app_path TEXT,
                    user_sid TEXT,
                    user_name TEXT,
                    foreground_cycle_time INTEGER,
                    background_cycle_time INTEGER,
                    face_time INTEGER,
                    foreground_context_switches INTEGER,
                    background_context_switches INTEGER,
                    foreground_bytes_read INTEGER,
                    foreground_bytes_written INTEGER,
                    foreground_num_read_operations INTEGER,
                    foreground_num_write_operations INTEGER,
                    foreground_number_of_flushes INTEGER,
                    background_bytes_read INTEGER,
                    background_bytes_written INTEGER,
                    background_num_read_operations INTEGER,
                    background_num_write_operations INTEGER,
                    background_number_of_flushes INTEGER
                )
            """)
            
            # Create network connectivity table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS srum_network_connectivity (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    app_name TEXT,
                    app_path TEXT,
                    user_sid TEXT,
                    user_name TEXT,
                    interface_luid INTEGER,
                    l2_profile_id INTEGER,
                    l2_profile_flags INTEGER,
                    connected_time INTEGER,
                    connect_start_time TEXT
                )
            """)
            
            # Create network data usage table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS srum_network_data_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    app_name TEXT,
                    app_path TEXT,
                    user_sid TEXT,
                    user_name TEXT,
                    interface_luid INTEGER,
                    l2_profile_id INTEGER,
                    bytes_sent INTEGER,
                    bytes_received INTEGER
                )
            """)
            
            # Create energy usage table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS srum_energy_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    app_name TEXT,
                    app_path TEXT,
                    user_sid TEXT,
                    user_name TEXT,
                    event_timestamp TEXT,
                    state_transition INTEGER,
                    charge_level INTEGER,
                    cycle_count INTEGER
                )
            """)
            
            # Create application timeline table
            #
            # This is the provider that records how an application was used
            # rather than only that it ran - focus time, keyboard and mouse
            # input. It is also the only table whose AppId uses the `!!` form,
            # so hosted_services lives here and nowhere else.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS srum_app_timeline (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    app_name TEXT,
                    app_path TEXT,
                    hosted_services TEXT,
                    user_sid TEXT,
                    user_name TEXT,
                    end_time TEXT,
                    duration_ms INTEGER,
                    span_ms INTEGER,
                    timeline_end INTEGER,
                    flags INTEGER,
                    in_focus_s INTEGER,
                    psm_foreground_s INTEGER,
                    user_input_s INTEGER,
                    keyboard_input_s INTEGER,
                    mouse_input_s INTEGER,
                    display_required_s INTEGER,
                    comp_rendered_s INTEGER,
                    comp_dirtied_s INTEGER,
                    comp_propagated_s INTEGER,
                    audio_in_s INTEGER,
                    audio_out_s INTEGER,
                    cycles INTEGER,
                    cycles_attr INTEGER,
                    cycles_wob INTEGER,
                    disk_raw INTEGER,
                    network_bytes_raw INTEGER,
                    network_tail_raw INTEGER,
                    pe_link_time TEXT,
                    pe_checksum TEXT
                )
            """)

            # Create metadata table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS srum_metadata (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    parsed_at TEXT NOT NULL,
                    srudb_path TEXT,
                    total_records_parsed INTEGER,
                    parsing_duration_seconds REAL,
                    windows_version TEXT,
                    jfm_collected INTEGER,
                    jfm_path TEXT,
                    jfm_size INTEGER,
                    jfm_modified TEXT,
                    log_files_collected INTEGER,
                    db_state TEXT,
                    recovery_notes TEXT,
                    notes TEXT
                )
            """)
            self._ensure_metadata_columns(cursor)
            
            # Create indexes for performance
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_app_usage_timestamp ON srum_application_usage(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_app_usage_app_name ON srum_application_usage(app_name)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_app_usage_user_name ON srum_application_usage(user_name)")
            
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_net_conn_timestamp ON srum_network_connectivity(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_net_conn_app_name ON srum_network_connectivity(app_name)")
            
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_net_data_timestamp ON srum_network_data_usage(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_net_data_app_name ON srum_network_data_usage(app_name)")
            
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_energy_timestamp ON srum_energy_usage(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_energy_app_name ON srum_energy_usage(app_name)")

            cursor.execute("CREATE INDEX IF NOT EXISTS idx_app_timeline_timestamp ON srum_app_timeline(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_app_timeline_app_name ON srum_app_timeline(app_name)")

            self._drop_retired_columns(cursor)
            self._ensure_extra_columns(cursor)
            ensure_timeline_build_columns(cursor)
            ensure_auto_inc_id_columns(cursor)

            conn.commit()
            conn.close()

            logger.info(f"Created database schema at: {self.output_db_path}")
        
        except Exception as e:
            logger.error(f"Error creating database schema: {e}")
            raise
    
    # Columns that were added on a miscount and can never carry data on these
    # four tables: hosted_services only ever comes from the `!!` AppId form,
    # which none of them reference, and app_id_raw repeated app_path verbatim.
    RETIRED_COLUMNS = {
        'srum_application_usage': ('hosted_services', 'app_id_raw'),
        'srum_network_connectivity': ('hosted_services', 'app_id_raw'),
        'srum_network_data_usage': ('hosted_services', 'app_id_raw'),
        'srum_energy_usage': ('hosted_services', 'app_id_raw'),
    }

    def _drop_retired_columns(self, cursor) -> None:
        """Remove retired columns from a database created by an earlier build.

        Rows are appended rather than replaced on each parse, so an existing
        database cannot simply be recreated - the columns are dropped in place
        and every other column is left untouched.
        """
        for table, columns in self.RETIRED_COLUMNS.items():
            try:
                cursor.execute("PRAGMA table_info(%s)" % table)
                present = {row[1] for row in cursor.fetchall()}
            except sqlite3.Error:
                continue
            if not present:
                continue
            for column in columns:
                if column not in present:
                    continue
                try:
                    cursor.execute("ALTER TABLE %s DROP COLUMN %s" % (table, column))
                    logger.info("Removed retired column %s.%s", table, column)
                except sqlite3.Error as e:
                    # DROP COLUMN needs SQLite 3.35+. Leaving the column in
                    # place is harmless; losing the rows would not be.
                    logger.warning("Could not drop %s.%s: %s", table, column, e)

    # Columns added after srum_metadata first shipped. A database from an
    # earlier build has the table but not these, and INSERT names them, so they
    # are added in place rather than by recreating the table (which would lose
    # every prior parse's row).
    ADDED_METADATA_COLUMNS = (
        ('jfm_collected', 'INTEGER'), ('jfm_path', 'TEXT'), ('jfm_size', 'INTEGER'),
        ('jfm_modified', 'TEXT'), ('log_files_collected', 'INTEGER'),
        ('db_state', 'TEXT'), ('recovery_notes', 'TEXT'),
    )

    # table_type -> sqlite table, for the extra-column migration.
    EXTRA_COLUMN_TABLES = {
        'NETWORK_DATA_USAGE': 'srum_network_data_usage',
        'ENERGY_USAGE': 'srum_energy_usage',
        'APPLICATION_TIMELINE': 'srum_app_timeline',
    }

    def _ensure_extra_columns(self, cursor) -> None:
        """Add every SRUM_EXTRA_COLUMNS column (all INTEGER) that is missing.

        Runs for new and existing databases alike, so the full native column set
        is present whether the table was just created or carried over from an
        earlier build. Rows are appended per parse, so the table is never
        recreated - the columns are added in place.
        """
        for table_type, table in self.EXTRA_COLUMN_TABLES.items():
            try:
                cursor.execute("PRAGMA table_info(%s)" % table)
                present = {row[1] for row in cursor.fetchall()}
            except sqlite3.Error:
                continue
            for _native, sql in SRUM_EXTRA_COLUMNS.get(table_type, ()):
                if sql not in present:
                    try:
                        cursor.execute("ALTER TABLE %s ADD COLUMN %s INTEGER" % (table, sql))
                        logger.info("Added native column %s.%s", table, sql)
                    except sqlite3.Error as e:
                        logger.warning("Could not add %s.%s: %s", table, sql, e)

    def _ensure_metadata_columns(self, cursor) -> None:
        """Add any srum_metadata column a pre-recovery database is missing."""
        try:
            cursor.execute("PRAGMA table_info(srum_metadata)")
            present = {row[1] for row in cursor.fetchall()}
        except sqlite3.Error:
            return
        for column, coltype in self.ADDED_METADATA_COLUMNS:
            if column not in present:
                try:
                    cursor.execute("ALTER TABLE srum_metadata ADD COLUMN %s %s"
                                   % (column, coltype))
                    logger.info("Added srum_metadata column %s", column)
                except sqlite3.Error as e:
                    logger.warning("Could not add srum_metadata.%s: %s", column, e)

    # The tables, in the order save_to_database has always written them:
    # parsed_data key -> (what the log calls it, its INSERT).
    SAVE_TABLES = (
        ('application_usage', 'application usage', APP_USAGE_INSERT),
        ('network_connectivity', 'network connectivity', NET_CONN_INSERT),
        ('network_data_usage', 'network data usage', NET_DATA_INSERT),
        ('energy_usage', 'energy usage', ENERGY_INSERT),
        ('app_timeline', 'application timeline', APP_TIMELINE_INSERT),
    )

    @staticmethod
    def _row(key, record):
        """One parsed record as the tuple its table's INSERT takes, ending with
        SRUDB.dat's AutoIncId (set on the record by the reader)."""
        return SRUMParser._row_fields(key, record) + (getattr(record, "auto_inc_id", None),)

    @staticmethod
    def _row_fields(key, record):
        if key == 'application_usage':
            return (
                format_forensic_timestamp(record.timestamp) if record.timestamp else None,
                record.app_name,
                record.app_path,
                record.user_sid,
                record.user_name,
                record.foreground_cycle_time,
                record.background_cycle_time,
                record.face_time,
                record.foreground_context_switches,
                record.background_context_switches,
                record.foreground_bytes_read,
                record.foreground_bytes_written,
                record.foreground_num_read_operations,
                record.foreground_num_write_operations,
                record.foreground_number_of_flushes,
                record.background_bytes_read,
                record.background_bytes_written,
                record.background_num_read_operations,
                record.background_num_write_operations,
                record.background_number_of_flushes,
            )
        if key == 'network_connectivity':
            return (
                format_forensic_timestamp(record.timestamp) if record.timestamp else None,
                record.app_name,
                record.app_path,
                record.user_sid,
                record.user_name,
                record.interface_luid,
                record.l2_profile_id,
                record.l2_profile_flags,
                record.connected_time,
                format_forensic_timestamp(record.connect_start_time) if record.connect_start_time else None,
            )
        if key == 'network_data_usage':
            return (
                format_forensic_timestamp(record.timestamp) if record.timestamp else None,
                record.app_name,
                record.app_path,
                record.user_sid,
                record.user_name,
                record.interface_luid,
                record.l2_profile_id,
                record.bytes_sent,
                record.bytes_received,
                record.extra.get('wake_count', 0),
                record.extra.get('l2_profile_flags', 0),
            )
        if key == 'energy_usage':
            return (
                format_forensic_timestamp(record.timestamp) if record.timestamp else None,
                record.app_name,
                record.app_path,
                record.user_sid,
                record.user_name,
                format_forensic_timestamp(record.event_timestamp) if record.event_timestamp else None,
                record.state_transition,
                record.charge_level,
                record.cycle_count,
                record.extra.get('designed_capacity', 0),
                record.extra.get('full_charged_capacity', 0),
                record.extra.get('battery_count', 0),
                record.extra.get('configuration_hash', 0),
                record.extra.get('battery_charge_limited', 0),
            )
        # app_timeline - stored as raw integers, not through format_number. A
        # comma makes the value TEXT, and SQLite sorts every TEXT above every
        # INTEGER, so `duration_ms > 1000000` matches all 38359 formatted rows
        # whatever the threshold - and a Wing filtering on one of these would
        # be quietly wrong. Formatting belongs to the view.
        return (
            format_forensic_timestamp(record.timestamp) if record.timestamp else None,
            record.app_name,
            record.app_path,
            record.hosted_services,
            record.user_sid,
            record.user_name,
            format_forensic_timestamp(record.end_time) if record.end_time else None,
            record.duration_ms,
            record.span_ms,
            record.timeline_end,
            record.flags,
            record.in_focus_s,
            record.psm_foreground_s,
            record.user_input_s,
            record.keyboard_input_s,
            record.mouse_input_s,
            record.display_required_s,
            record.comp_rendered_s,
            record.comp_dirtied_s,
            record.comp_propagated_s,
            record.audio_in_s,
            record.audio_out_s,
            record.cycles,
            record.cycles_attr,
            record.cycles_wob,
            record.disk_raw,
            record.network_bytes_raw,
            record.network_tail_raw,
            record.extra.get('in_focus_timeline', 0),
            record.extra.get('user_input_timeline', 0),
            record.extra.get('comp_rendered_timeline', 0),
            record.extra.get('comp_dirtied_timeline', 0),
            record.extra.get('comp_propagated_timeline', 0),
            record.extra.get('audio_in_timeline', 0),
            record.extra.get('audio_out_timeline', 0),
            record.extra.get('cpu_timeline', 0),
            record.extra.get('disk_timeline', 0),
            record.extra.get('network_timeline', 0),
            record.extra.get('mbb_timeline', 0),
            record.extra.get('display_required_timeline', 0),
            record.extra.get('keyboard_input_timeline', 0),
            record.extra.get('cycles_breakdown', 0),
            record.extra.get('cycles_attr_breakdown', 0),
            record.extra.get('cycles_wob_breakdown', 0),
            record.extra.get('mbb_tail_raw', 0),
            record.extra.get('mbb_bytes_raw', 0),
            record.pe_link_time,
            record.pe_checksum,
        )

    def _begin_save(self):
        """A connection for one run's writes, and a fresh tally."""
        # Rows written vs already in the database, per table (a re-parse adds
        # only what is new).
        self.tally = Tally()
        self._empty_at_start = {}
        return sqlite3.connect(self.output_db_path)

    def _save_records(self, conn, key, records, batch_size=1000):
        """Write one table's records as they come, 1000 rows per batch.

        `records` may be any iterable - a generator straight off the ESE
        table - so a table is never held whole: its rows were built into one
        list beside the list of parsed records, and every table's records
        were held until the last table had been read (422 MB on one desk
        machine). Exact duplicates are still removed across the whole table,
        in order (ExactDeduper), and the batches are the same 1000 rows
        dedupe_exact + slicing made, so the stored rows are the same.

        Returns the number of records read.
        """
        label, sql = next((lbl, s) for k, lbl, s in self.SAVE_TABLES if k == key)
        dedupe = ExactDeduper()
        read = 0
        batch = []
        for record in records:
            read += 1
            row = self._row(key, record)
            if not dedupe.is_new(row[:-1]):     # not auto_inc_id: see dedupe_exact
                continue
            batch.append(row)
            if len(batch) >= batch_size:
                insert_srum_rows(conn, sql, batch, self.tally, self._empty_at_start)
                conn.commit()
                batch = []
        if batch:
            insert_srum_rows(conn, sql, batch, self.tally, self._empty_at_start)
            conn.commit()
        if dedupe.removed:
            logger.info("[SRUM] %s: removed %d exact-duplicate rows", key, dedupe.removed)
        logger.info(f"Saved {read} {label} records")
        return read

    def _save_metadata(self, conn, metadata, total_records):
        """The srum_metadata row of one run."""
        logger.info("Saving parsing metadata")
        try:
            conn.execute("""
                INSERT INTO srum_metadata (
                    parsed_at, srudb_path, total_records_parsed,
                    parsing_duration_seconds, windows_version,
                    jfm_collected, jfm_path, jfm_size, jfm_modified,
                    log_files_collected, db_state, recovery_notes, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                metadata.get('parsed_at', get_current_forensic_timestamp()),
                metadata.get('srudb_path', self.srudb_path),
                metadata.get('total_records', total_records),
                metadata.get('parsing_duration_seconds', 0.0),
                metadata.get('windows_version', 'Unknown'),
                self.recovery_info.get('jfm_collected', 0),
                self.recovery_info.get('jfm_path', ''),
                self.recovery_info.get('jfm_size', 0),
                self.recovery_info.get('jfm_modified', ''),
                self.recovery_info.get('log_files_collected', 0),
                self.recovery_info.get('db_state', 'clean'),
                self.recovery_info.get('recovery_notes', ''),
                metadata.get('notes', 'Parsed by Crow Eye SRUM Parser') + (
                    '; SRUDB.dat and its logs read from a shadow copy (%s)'
                    % self.recovery_info.get('shadow_root', '')
                    if self.recovery_info.get('acquired_from') == 'shadow_copy' else '')
            ))
            conn.commit()
            logger.info("Metadata saved successfully")
        except Exception as meta_error:
            logger.warning(f"Could not save metadata: {meta_error}")
            # Don't raise - metadata is non-critical

    def save_to_database(self, parsed_data: Dict[str, List], metadata: Optional[Dict[str, any]] = None) -> None:
        """Save parsed SRUM data to SQLite database.

        Batches of 1000 rows, each committed (see _save_records). Stores
        parsing metadata including timestamp, duration, and record counts.
        The live parse does not come through here: parse_and_save writes each
        table while it is read.

        Args:
            parsed_data (dict): parsed records by type (lists, or any iterables)
            metadata (dict, optional): Parsing metadata (timestamp, duration, record counts)

        Raises:
            Exception: If database write operations fail
        """
        conn = None
        try:
            conn = self._begin_save()
            total_records = 0
            for key, _label, _sql in self.SAVE_TABLES:
                if key in parsed_data:
                    total_records += self._save_records(conn, key, parsed_data[key])
            if metadata:
                self._save_metadata(conn, metadata, total_records)
            conn.close()
            logger.info(f"Successfully saved all SRUM data to database (Total: {total_records} records)")

        except sqlite3.Error as db_error:
            logger.error(f"Database error while saving data: {db_error}")
            try:
                conn.close()
            except:
                pass
            raise Exception(f"Failed to save SRUM data to database: {db_error}")

        except Exception as e:
            logger.error(f"Error saving data to database: {e}")
            try:
                conn.close()
            except:
                pass
            raise

    def _walk_tables(self, consume, progress_callback: Optional[Callable] = None) -> List[str]:
        """Open SRUDB.dat and hand each table's records to
        ``consume(key, records) -> count`` as a generator, in turn.

        One walk for both callers: parse_srum_database collects the records
        into lists, parse_and_save writes them while they are read.

        Returns the warnings of the walk.
        """
        warnings = []
        tables_to_close = []

        def one(key, table, label):
            count = consume(key, self.TABLE_READERS[key](self, table))
            if progress_callback:
                progress_callback(count, count, label)

        try:
            # Open ESE database
            logger.info("Opening SRUDB.dat ESE database")
            self.open_ese_database()

            # Load ID lookup table first (maps IDs to app paths and user SIDs)
            self.load_id_lookup_table()

            # Parse Application Resource Usage table (primary table)
            logger.info("Parsing Application Resource Usage table")
            app_table = self.get_table_by_guid(SRUM_TABLE_GUIDS['APPLICATION_RESOURCE_USAGE'])
            if app_table:
                tables_to_close.append(app_table)
                one('application_usage', app_table, "Application Resource Usage")
            else:
                warning_msg = "Application Resource Usage table not found in SRUDB.dat"
                logger.warning(warning_msg)
                warnings.append(warning_msg)

            # Parse Network Data Usage table
            logger.info("Parsing Network Data Usage table")
            net_data_table = self.get_table_by_guid(SRUM_TABLE_GUIDS['NETWORK_DATA_USAGE'])
            if net_data_table:
                tables_to_close.append(net_data_table)
                one('network_data_usage', net_data_table, "Network Data Usage")
            else:
                warning_msg = "Network Data Usage table not found in SRUDB.dat"
                logger.warning(warning_msg)
                warnings.append(warning_msg)

            # Parse Network Connectivity table
            logger.info("Parsing Network Connectivity table")
            net_conn_table = self.get_table_by_guid(SRUM_TABLE_GUIDS['NETWORK_CONNECTIVITY'])
            if net_conn_table:
                tables_to_close.append(net_conn_table)
                one('network_connectivity', net_conn_table, "Network Connectivity")
            else:
                warning_msg = "Network Connectivity table not found in SRUDB.dat"
                logger.warning(warning_msg)
                warnings.append(warning_msg)

            # Parse Energy Usage table (may not exist on all systems)
            logger.info("Parsing Energy Usage table")
            energy_table = self.get_table_by_guid(SRUM_TABLE_GUIDS['ENERGY_USAGE'])
            if energy_table:
                tables_to_close.append(energy_table)
                one('energy_usage', energy_table, "Energy Usage")
            else:
                # Try long-term energy usage table (Windows 10+)
                energy_table = self.get_table_by_guid(SRUM_TABLE_GUIDS['ENERGY_USAGE_LONG_TERM'])
                if energy_table:
                    tables_to_close.append(energy_table)
                    one('energy_usage', energy_table, "Energy Usage (Long Term)")
                else:
                    warning_msg = "Energy Usage tables not found (not available on Windows 8 or older systems)"
                    logger.info(warning_msg)
                    warnings.append(warning_msg)

            # Parse Application Timeline table (Windows 10+)
            logger.info("Parsing Application Timeline table")
            timeline_table = self.get_table_by_guid(SRUM_TABLE_GUIDS['APPLICATION_TIMELINE'])
            if timeline_table:
                tables_to_close.append(timeline_table)
                one('app_timeline', timeline_table, "Application Timeline")
            else:
                warning_msg = "Application Timeline table not found (not available on Windows 8 or older systems)"
                logger.info(warning_msg)
                warnings.append(warning_msg)

            # Close all opened tables
            for table in tables_to_close:
                try:
                    table.close()
                except Exception as e:
                    logger.debug(f"Error closing table: {e}")

            # Close ESE database
            try:
                if self.dbid:
                    esent.JetCloseDatabase(self.sesid, self.dbid, 0)
                if self.sesid:
                    esent.JetEndSession(self.sesid, 0)
                if self.instance:
                    esent.JetTerm(self.instance)
                logger.info("Closed ESE database")
            except Exception as e:
                logger.debug(f"Error closing database: {e}")

            # Add SID resolution warnings if any SIDs could not be resolved
            if hasattr(self, '_sid_resolution_failures') and self._sid_resolution_failures:
                num_failed = len(self._sid_resolution_failures)
                warning_msg = f"Could not resolve {num_failed} user SID(s) to usernames. SIDs will be displayed instead."
                logger.warning(warning_msg)
                warnings.append(warning_msg)

            logger.info("SRUM database parsing completed successfully")

        except Exception as e:
            logger.error(f"Error parsing SRUM database: {e}")
            # Close all opened tables
            for table in tables_to_close:
                try:
                    table.close()
                except:
                    pass
            # Close database
            try:
                if self.dbid:
                    esent.JetCloseDatabase(self.sesid, self.dbid, 0)
                if self.sesid:
                    esent.JetEndSession(self.sesid, 0)
                if self.instance:
                    esent.JetTerm(self.instance)
            except:
                pass
            raise

        return warnings

    def parse_srum_database(self, progress_callback: Optional[Callable] = None) -> Dict[str, any]:
        """Parse SRUM database and extract all tables.

        Main parsing method that orchestrates the entire SRUM parsing process:
        1. Opens the ESE database
        2. Enumerates and identifies SRUM tables
        3. Parses each table type
        4. Returns parsed data organized by table type

        Holds every table's records at once; the live parse uses
        parse_and_save, which writes each table as it is read.

        Args:
            progress_callback (callable, optional): Callback function for progress updates
                Should accept (current, total, table_name) parameters

        Returns:
            dict: Dictionary containing parsed data organized by table type
                Keys: 'application_usage', 'network_connectivity', 'network_data_usage',
                      'energy_usage', 'app_timeline', 'warnings'
                Values: Lists of corresponding record objects, and list of warning messages
        """
        parsed_data = {
            'application_usage': [],
            'network_connectivity': [],
            'network_data_usage': [],
            'energy_usage': [],
            'app_timeline': [],
            'warnings': [],  # Track warnings during parsing
        }

        def collect(key, records):
            parsed_data[key] = list(records)
            return len(parsed_data[key])

        parsed_data['warnings'].extend(self._walk_tables(collect, progress_callback))
        return parsed_data

    def parse_and_save(self, progress_callback: Optional[Callable] = None) -> Dict[str, any]:
        """Parse SRUDB.dat and write each table while it is read.

        The same rows as parse_srum_database + save_to_database, without
        holding them: one record is in memory at a time, plus the 1000-row
        batch being written and the exact-duplicate fingerprints of the
        table being read. A table finished before a later one fails stays
        written (a re-parse adds only what is new).

        Returns {key: records read, ..., 'warnings': [...]}.
        """
        counts = {key: 0 for key, _l, _s in self.SAVE_TABLES}
        conn = self._begin_save()
        try:
            def save(key, records):
                counts[key] = self._save_records(conn, key, records)
                return counts[key]

            counts['warnings'] = self._walk_tables(save, progress_callback)
        finally:
            conn.close()
        return counts

    def save_metadata(self, metadata: Dict[str, any], total_records: int) -> None:
        """Write the srum_metadata row after parse_and_save."""
        conn = sqlite3.connect(self.output_db_path)
        try:
            self._save_metadata(conn, metadata, total_records)
        finally:
            conn.close()



def parse_srum_data(case_artifacts_dir: str, progress_callback: Optional[Callable] = None,
                    windows_partition: str = "C:", shadow_root: Optional[str] = None) -> Dict[str, any]:
    """Main entry point for SRUM parsing called by Crow Eye application.
    
    This function:
    1. Locates SRUDB.dat at the default Windows location
    2. Copies SRUDB.dat to temporary location (file is locked by Windows)
    3. Creates output database path in Target_Artifacts folder
    4. Instantiates SRUMParser and executes parsing using Windows API
    5. Creates database schema and saves parsed data
    6. Cleans up temporary SRUDB.dat copy after parsing
    7. Returns dictionary with success status, statistics, and any errors
    
    Args:
        case_artifacts_dir (str): Path to Target_Artifacts folder
        progress_callback (callable, optional): Callback for progress updates
        windows_partition (str, optional): Windows partition letter (e.g., "C:", "D:"). Defaults to "C:".
        shadow_root (str, optional): the root of a shadow copy of that partition
            the caller already holds (its device path, as the shadow copy API
            returns it for HarddiskVolumeShadowCopyN).
            SRUDB.dat and its logs are read from it first; the result's
            ``acquired_from`` says which was used ('shadow_copy' or 'live').

    Returns:
        dict: Dictionary with parsing results
            Keys: 'success', 'statistics', 'errors', 'warnings', 'output_db'
    """
    result = {
        'success': False,
        'statistics': {},
        'errors': [],
        'warnings': [],
        'output_db': None,
    }
    
    start_time = get_current_utc()
    parser = None
    
    try:
        # Locate SRUDB.dat at Windows location based on partition
        srudb_path = f"{windows_partition}\\Windows\\System32\\sru\\SRUDB.dat"
        logger.info(f"Looking for SRUDB.dat at: {srudb_path} (Windows partition: {windows_partition})")
        
        if not os.path.exists(srudb_path):
            error_msg = f"SRUDB.dat not found at: {srudb_path}"
            logger.error(error_msg)
            result['errors'].append(error_msg)
            result['warnings'].append("SRUM data is only available on Windows 8 and later")
            return result
        
        # Create output database path
        output_db_path = os.path.join(case_artifacts_dir, 'srum_data.db')
        result['output_db'] = output_db_path
        
        logger.info(f"Starting SRUM parsing: {srudb_path} -> {output_db_path}")
        
        # Check for administrator privileges (SRUDB.dat typically requires admin access)
        if not os.access(srudb_path, os.R_OK):
            error_msg = "Cannot access SRUDB.dat. Administrator privileges may be required."
            logger.error(error_msg)
            result['errors'].append(error_msg)
            result['warnings'].append("Try running Crow Eye as Administrator")
            return result
        
        # Instantiate parser (this will verify file exists and is accessible)
        parser = SRUMParser(srudb_path, output_db_path)
        
        # Copy SRUDB.dat to temporary location (file is locked by Windows)
        logger.info("Copying SRUDB.dat to temporary location (file is locked by Windows)")
        try:
            temp_srudb_path = parser.copy_srum_database(srudb_path, windows_partition,
                                                        shadow_root=shadow_root)
            logger.info(f"Successfully copied SRUDB.dat to: {temp_srudb_path}")
        except SRUMFileAccessError as copy_error:
            error_msg = f"Failed to copy SRUDB.dat: {str(copy_error)}"
            logger.error(error_msg)
            result['errors'].append(error_msg)
            # Never "stop the SRUM service": that changes the machine under
            # examination. Elevated, the error already says what failed.
            if not SRUMParser._is_admin():
                result['warnings'].append("Restart Crow-Eye as Administrator to read SRUDB.dat, "
                                          "which the SRUM service holds open.")
            return result
        
        # Create database schema
        logger.info("Creating database schema")
        parser.create_database_schema()
        
        # Parse SRUM database, writing each table while it is read: holding
        # every table's records until the last one was read, and then each
        # table's rows beside them, peaked at 422 MB on one desk machine.
        logger.info("Parsing SRUM database (each table written as it is read)")
        parsed_counts = parser.parse_and_save(progress_callback)
        
        # Propagate warnings from parsing
        if parsed_counts.get('warnings'):
            result['warnings'].extend(parsed_counts['warnings'])
        
        # Calculate statistics. The duration now includes the writes, which
        # happen during the parse.
        end_time = get_current_utc()
        duration = (end_time - start_time).total_seconds()
        
        total_records = sum([
            parsed_counts.get('application_usage', 0),
            parsed_counts.get('network_connectivity', 0),
            parsed_counts.get('network_data_usage', 0),
            parsed_counts.get('energy_usage', 0),
            parsed_counts.get('app_timeline', 0),
        ])

        result['statistics'] = {
            'total_records': total_records,
            'application_usage_records': parsed_counts.get('application_usage', 0),
            'network_connectivity_records': parsed_counts.get('network_connectivity', 0),
            'network_data_usage_records': parsed_counts.get('network_data_usage', 0),
            'energy_usage_records': parsed_counts.get('energy_usage', 0),
            'app_timeline_records': parsed_counts.get('app_timeline', 0),
            'parsing_duration_seconds': duration,
            'srudb_path': srudb_path,
        }
        
        # Prepare metadata for database storage
        windows_version = 'Unknown'
        try:
            v = sys.getwindowsversion()
            windows_version = f"Windows {v.major}.{v.minor}.{v.build}"
        except Exception:
            pass
        metadata = {
            'parsed_at': get_current_forensic_timestamp(),
            'srudb_path': srudb_path,
            'total_records': total_records,
            'parsing_duration_seconds': duration,
            'windows_version': windows_version,
            'notes': 'Parsed by Crow Eye SRUM Parser v1.0'
        }
        
        # The rows are already written; the run's metadata row follows them.
        logger.info("Saving parsing metadata to database")
        parser.save_metadata(metadata, total_records)
        logger.info(f"Successfully saved all SRUM data to database (Total: {total_records} records)")
        
        result['success'] = True
        # What this run read, and of that what was new / already stored.
        _tot = parser.tally.totals()
        result['records'] = _tot['parsed']
        result['inserted'] = _tot['inserted']
        result['duplicates'] = _tot['duplicates']
        result['tables'] = parser.tally.tables
        # How the database was opened: 'clean', 'recovered' or 'repaired'. A
        # repaired copy (esentutl /p) may have lost pages, so Crow-Eye Sentinel
        # keeps its previous mark for such a run (P5).
        result['db_state'] = parser.recovery_info.get('db_state', 'clean')
        result['repaired'] = result['db_state'] == 'repaired'
        result['acquired_from'] = parser.recovery_info.get('acquired_from', 'live')
        logger.info("[SRUM] %d rows read: %d new, %d already in the database",
                    _tot['parsed'], _tot['inserted'], _tot['duplicates'])

        # Create detailed success message
        success_msg = f"SRUM parsing completed successfully! Parsed {total_records:,} total records in {duration:.2f} seconds."
        logger.info(success_msg)
        result['success_message'] = success_msg
        
        # Create detailed breakdown message
        breakdown_parts = []
        if result['statistics']['application_usage_records'] > 0:
            breakdown_parts.append(f"{result['statistics']['application_usage_records']:,} Application Usage")
        if result['statistics']['network_connectivity_records'] > 0:
            breakdown_parts.append(f"{result['statistics']['network_connectivity_records']:,} Network Connectivity")
        if result['statistics']['network_data_usage_records'] > 0:
            breakdown_parts.append(f"{result['statistics']['network_data_usage_records']:,} Network Data Usage")
        if result['statistics']['energy_usage_records'] > 0:
            breakdown_parts.append(f"{result['statistics']['energy_usage_records']:,} Energy Usage")
        if result['statistics']['app_timeline_records'] > 0:
            breakdown_parts.append(f"{result['statistics']['app_timeline_records']:,} Application Timeline")

        if breakdown_parts:
            breakdown_msg = "Records by type: " + ", ".join(breakdown_parts)
            logger.info(f"  {breakdown_msg}")
            result['breakdown_message'] = breakdown_msg
        
        # Log individual statistics for debugging
        logger.info(f"  - Application Usage: {result['statistics']['application_usage_records']}")
        logger.info(f"  - Network Connectivity: {result['statistics']['network_connectivity_records']}")
        logger.info(f"  - Network Data Usage: {result['statistics']['network_data_usage_records']}")
        logger.info(f"  - Energy Usage: {result['statistics']['energy_usage_records']}")
        logger.info(f"  - Duration: {duration:.2f} seconds")
    
    except SRUMFileAccessError as e:
        error_msg = f"File access error: {str(e)}"
        logger.error(error_msg)
        result['errors'].append(error_msg)
    
    except SRUMDatabaseCorruptError as e:
        error_msg = f"Database corruption error: {str(e)}"
        logger.error(error_msg)
        result['errors'].append(error_msg)
    
    except ImportError as e:
        error_msg = f"Missing required library: {str(e)}"
        logger.error(error_msg)
        result['errors'].append(error_msg)
        result['warnings'].append("Windows ESE API (esent.dll) is required for SRUM parsing")
    
    except Exception as e:
        error_msg = f"Unexpected error during SRUM parsing: {str(e)}"
        logger.error(error_msg, exc_info=True)
        result['errors'].append(error_msg)
    
    finally:
        # Clean up temporary SRUDB.dat copy after parsing
        if parser and parser.temp_dir:
            try:
                logger.info(f"Cleaning up temporary directory: {parser.temp_dir}")
                shutil.rmtree(parser.temp_dir, ignore_errors=True)
                logger.info("Temporary files cleaned up successfully")
            except Exception as cleanup_error:
                logger.warning(f"Could not clean up temporary directory: {cleanup_error}")
                result['warnings'].append(f"Temporary files may remain at: {parser.temp_dir}")
    
    return result


# Module test code
if __name__ == "__main__":
    # Test SRUM parser
    import sys
    
    if len(sys.argv) < 2:
        print("Usage: python SRUM_Claw.py <output_directory>")
        sys.exit(1)
    
    output_dir = sys.argv[1]
    
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
    
    print("=" * 60)
    print("Crow Eye SRUM Parser - Test Mode")
    print("=" * 60)
    
    result = parse_srum_data(output_dir)
    
    print("\nParsing Results:")
    print(f"Success: {result['success']}")
    
    if result['success']:
        print("\nStatistics:")
        for key, value in result['statistics'].items():
            print(f"  {key}: {value}")
    
    if result['errors']:
        print("\nErrors:")
        for error in result['errors']:
            print(f"  - {error}")
    
    if result['warnings']:
        print("\nWarnings:")
        for warning in result['warnings']:
            print(f"  - {warning}")
    
    print("\n" + "=" * 60)
