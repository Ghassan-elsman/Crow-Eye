"""
Offline USN Journal Parser Wrapper for Crow-eye
===============================================

This module provides a dedicated offline wrapper for the USN Journal parser,
allowing for the analysis of collected $UsnJrnl files from a case directory.
"""

import os
import re
import sys
import logging
import struct
import datetime
import sqlite3

# Add parent directory to path for imports
parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if parent_dir not in sys.path:
    sys.path.insert(0, parent_dir)

# Add utils directory to path for time_utils
utils_dir = os.path.join(os.path.dirname(parent_dir), 'utils')
if utils_dir not in sys.path:
    sys.path.insert(0, utils_dir)

from time_utils import get_current_forensic_timestamp

# Add USN parser directory to path
usn_dir = os.path.join(parent_dir, 'MFT and USN journal')
if usn_dir not in sys.path:
    sys.path.insert(0, usn_dir)

# Import reusable functions and structures from live parser
try:
    from USN_Claw import (
        # Core parsing
        parse_record,
        
        # Conversion utilities
        filetime_to_datetime,
        file_id_128_to_str,
        reason_to_text,
        sourceinfo_to_text,
        file_attributes_to_text,
        
        # Forensic filtering
        should_exclude_from_analysis,
        
        # Database
        init_db,
        DatabaseTransaction,
        
        # Memory management
        get_memory_usage,
        check_memory_usage,
        cleanup_memory,
        
        # Constants
        BUFFER_SIZE,
        BATCH_SIZE,
        
        # Structures
        USN_RECORD_V2,
        USN_RECORD_V3,
        FILE_ID_128,
    )
    _HAS_USN_CLAW = True
except Exception as e:     # not only ImportError: a Windows-only line at
                           # USN_Claw's module level raises AttributeError on Linux
    print(f"Warning: Could not import from USN_Claw: {e}")
    _HAS_USN_CLAW = False
    BUFFER_SIZE = 65536
    BATCH_SIZE = 500

# Try to import tqdm for progress bar
try:
    from tqdm import tqdm
    _HAS_TQDM = True
except ImportError:
    _HAS_TQDM = False
    print("Warning: tqdm not available - progress bar disabled")


# A USN record's length, when it is one: 8-byte aligned, at least a V2 header
# rounded up, and never longer than this. NTFS writes no record across a
# journal page, so anything longer is not a record, and waiting for the rest
# of it is what stalled the parse.
USN_MIN_RECORD_BYTES = 56
USN_MAX_RECORD_BYTES = 65536


def read_journal_file(file_path, cursor, conn, volume_letter="OFFLINE"):
    """
    Read and parse a USN journal file from disk.
    
    Args:
        file_path (str): Path to the $UsnJrnl file
        cursor: SQLite cursor for database operations
        conn: SQLite connection for commits
        volume_letter (str): Volume identifier for database records (default: "OFFLINE")
    
    Returns:
        int: Number of records successfully parsed
    
    Raises:
        FileNotFoundError: If file_path does not exist
        PermissionError: If file cannot be read
        ValueError: If file is empty or invalid
    """
    if not _HAS_USN_CLAW:
        raise ImportError("USN_Claw functions not available - cannot parse USN journal")
    
    # Validate file exists
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"USN file not found: {file_path}")
    
    # Validate file is not empty
    file_size = os.path.getsize(file_path)
    if file_size == 0:
        raise ValueError(f"USN file is empty (0 bytes): {file_path}")
    
    # Validate file is readable
    try:
        with open(file_path, 'rb') as test_file:
            test_file.read(1)
    except PermissionError:
        raise PermissionError(f"Permission denied reading USN file: {file_path}")
    
    print(f"[Offline USN] Parsing USN journal file: {file_path}")
    print(f"[Offline USN] File size: {file_size:,} bytes ({file_size / (1024*1024):.2f} MB)")
    
    record_count = 0
    excluded_count = 0
    failed_count = 0
    batch_records = []
    leftover_bytes = b""
    
    # Initialize progress bar if available
    if _HAS_TQDM:
        pbar = tqdm(total=file_size, unit='B', unit_scale=True, unit_divisor=1024,
                   desc="Parsing USN", bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{percentage:3.0f}%]")
    else:
        pbar = None
    
    try:
        with open(file_path, 'rb') as usn_file:
            bytes_processed = 0
            
            while True:
                # Read chunk
                chunk = usn_file.read(BUFFER_SIZE)
                if not chunk:
                    break
                
                # Prepend leftover from previous chunk
                data = leftover_bytes + chunk
                bytes_processed += len(chunk)
                # The file offset of data[0]. Records start on 8-byte
                # boundaries of the FILE, which a skip has to land on.
                base = bytes_processed - len(data)
                
                # Update progress bar
                if pbar:
                    pbar.update(len(chunk))
                
                # Parse records from data
                offset = 0
                while offset + 8 <= len(data):
                    try:
                        # Read record length
                        rec_len = struct.unpack_from("<I", data, offset)[0]

                        if rec_len == 0:
                            # A zero run, not a record: $J is sparse, and
                            # every journal page is padded with zeros to its
                            # end. Read as "an incomplete record" it was
                            # carried over for ever and nothing after it was
                            # parsed. Skip to the next non-zero byte, back to
                            # its 8-byte boundary (a 256-byte record's length
                            # is 00 01 00 00), and never backwards.
                            rest = data[offset:].lstrip(b"\x00")
                            if not rest:
                                offset = len(data)
                                continue
                            found = base + len(data) - len(rest)
                            offset = max(offset + 8, found - found % 8 - base)
                            continue

                        if (rec_len < USN_MIN_RECORD_BYTES or
                                rec_len > USN_MAX_RECORD_BYTES or rec_len % 8):
                            # A length no record has: step over it rather
                            # than wait for bytes that will never complete it.
                            failed_count += 1
                            offset += 8
                            continue

                        # Check if we have complete record
                        if offset + rec_len > len(data):
                            # Incomplete record - save for next iteration
                            leftover_bytes = data[offset:]
                            break
                        
                        # Parse the record using reusable function
                        rec = parse_record(data, offset)
                        
                        if rec:
                            # Apply forensic filtering
                            if should_exclude_from_analysis(rec["filename"]):
                                excluded_count += 1
                                offset += rec_len
                                continue
                            
                            # Add to batch
                            record_count += 1
                            parsed_at = get_current_forensic_timestamp()
                            
                            batch_records.append((
                                volume_letter,
                                rec["filename"],
                                rec["usn"],
                                rec["major_version"],
                                rec["frn"],
                                rec["parent_frn"],
                                rec["timestamp"],
                                rec["reason"],
                                rec["source_info"],
                                rec["security_id"],
                                rec["file_attributes"],
                                rec["record_length"],
                                parsed_at
                            ))
                            
                            # Batch commit when batch size reached
                            if len(batch_records) >= BATCH_SIZE:
                                try:
                                    with DatabaseTransaction(conn) as transaction:
                                        cursor.executemany(
                                            "INSERT OR IGNORE INTO journal_events "
                                            "(volume_letter, filename, usn, major_version, frn, parent_frn, "
                                            "timestamp, reason, source_info, security_id, file_attributes, "
                                            "record_length, parsed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                            batch_records
                                        )
                                    batch_records.clear()
                                    
                                    # Memory cleanup if needed
                                    if check_memory_usage(1024):
                                        cleanup_memory()
                                        
                                except Exception as e:
                                    print(f"[Offline USN] Database write error: {e}")
                                    batch_records.clear()
                        else:
                            # Parse failed
                            failed_count += 1
                        
                        offset += rec_len
                        
                    except Exception as e:
                        # Log error and try to continue
                        print(f"[Offline USN] Parse error at offset {offset}: {e}")
                        failed_count += 1
                        offset += 8  # Skip ahead and try next potential record
                        if offset >= len(data):
                            break
                else:
                    # Processed all complete records in this chunk
                    leftover_bytes = b""
        
        # Final batch commit
        if batch_records:
            try:
                with DatabaseTransaction(conn) as transaction:
                    cursor.executemany(
                        "INSERT OR IGNORE INTO journal_events "
                        "(volume_letter, filename, usn, major_version, frn, parent_frn, "
                        "timestamp, reason, source_info, security_id, file_attributes, "
                        "record_length, parsed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        batch_records
                    )
                print(f"[Offline USN] Final batch: {len(batch_records)} records committed")
            except Exception as e:
                print(f"[Offline USN] Final batch write error: {e}")
        
        if pbar:
            pbar.close()
        
        print(f"[Offline USN] Parsing complete:")
        print(f"[Offline USN]   Records parsed: {record_count:,}")
        if excluded_count > 0:
            print(f"[Offline USN]   Records excluded: {excluded_count:,}")
        if failed_count > 0:
            print(f"[Offline USN]   Parse failures: {failed_count:,}")
        
        return record_count
        
    except Exception as e:
        if pbar:
            pbar.close()
        raise


def usn_read_path(path):
    """The path to READ a collected journal from.

    A Crow-Claw collection made before round 20 wrote the journal into an NTFS
    alternate data stream: "$UsnJrnl" is 0 bytes and the data is in
    "$UsnJrnl:$J". Returns that stream when the file itself is empty and the
    stream holds data; the path itself otherwise."""
    try:
        if path and os.path.getsize(path) == 0 and os.name == "nt":
            stream = str(path) + ":$J"
            if os.path.getsize(stream) > 0:
                return stream
    except OSError:
        pass
    return path


# The share of a journal's rows another label must hold, row for row, for its
# rows to be taken as this journal's stored under the wrong volume. Two real
# volumes' journals never share a USN + file reference + time + reason + name.
RELABEL_SHARE = 0.9

_SAME_EVENT = ("m.usn = t.usn AND m.frn IS t.frn AND m.parent_frn IS t.parent_frn "
               "AND m.timestamp IS t.timestamp AND m.reason IS t.reason AND m.filename IS t.filename")


_MFT_NAME = re.compile(r"^\$MFT(_\d+)?$", re.I)


def _collected_metafiles(case_path):
    """([journal copies], [$MFT copies]) in the case's collection folders."""
    la = os.path.join(case_path, 'live_acquisition')
    journals, mfts = [], []
    for folder in (la, os.path.join(la, 'MFT_USN'), os.path.join(la, 'MFT'), os.path.join(la, 'USN'),
                   os.path.join(la, 'USN_Journal'), os.path.join(la, 'usn_journal')):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if ':' in name or not os.path.isfile(path):
                continue
            if _MFT_NAME.match(name):
                mfts.append(path)
            elif name.lower().startswith('$usnjrnl') or name.lower() == '$j':
                journals.append(path)
    return journals, mfts


def _image_of(volume_tag):
    """The image id of an image volume tag (vol_<partition>_<image id>)."""
    return str(volume_tag).rsplit('_', 1)[-1] if volume_tag else None


def _relabel_sources(case_path, usn_file_path, volume_label, others, mft_db):
    """The labels among `others` this journal's stranded rows may be moved
    from (lead's ruling, IMGFIX revision 2): a label that NO collected journal
    of the case resolves to (it has no journal of its own), and whose $MFT
    copies were read from the SAME image as this journal (the extraction's
    custody record: image_volume, with the image id). A journal not read from
    an image moves nothing."""
    try:
        import volume_identity as vi
    except ImportError:
        from Artifacts_Collectors.offline_parsers import volume_identity as vi
    try:
        entries = list(vi._image_entries(case_path))
    except Exception:
        return []
    volumes_of = {}
    for _rec, copy, volume, _name in entries:
        volumes_of.setdefault(copy, set()).add(volume)
    mine = {_image_of(v) for v in volumes_of.get(vi._key(usn_file_path), ())}
    if not mine:
        return []
    journals, mfts = _collected_metafiles(case_path)
    with_journal = set()
    for path in journals:
        try:
            with_journal.add(vi.resolve_usn_volume(path, case_path, mft_db)[0])
        except Exception:
            continue
    images_of_label = {}
    for path in mfts:
        try:
            label = vi.resolve_volume(path, case_path, mft_db)[0]
        except Exception:
            continue
        images_of_label.setdefault(label, set()).update(
            _image_of(v) for v in volumes_of.get(vi._key(path), ()))
    out = []
    for other in others:
        if other in with_journal:
            print(f"[Offline USN] {other} has a journal of its own in the case: its rows stay")
            continue
        if not (images_of_label.get(other, set()) & mine):
            print(f"[Offline USN] {other} is not a volume of this journal's image: its rows stay")
            continue
        out.append(other)
    return out


def _parse_relabelling(read_path, conn, cursor, volume_label, others):
    """Parse a journal into a temporary database, move rows of THIS journal
    stored under another label to `volume_label` (re-labelled, never
    deleted; a row this volume already holds is left where it is), then add
    the journal's rows this volume does not hold. Returns (records read,
    rows added, {old label: rows moved})."""
    import shutil
    import tempfile
    work = tempfile.mkdtemp(prefix="crow_usn_relabel_")
    relabelled = {}
    try:
        tmp_path = os.path.join(work, "journal.db")
        tconn, tcur = init_db(tmp_path)
        try:
            record_count = read_journal_file(read_path, tcur, tconn, volume_letter=volume_label)
            tcur.execute("CREATE INDEX IF NOT EXISTS ix_relabel_usn ON journal_events (usn)")
            tconn.commit()
        finally:
            tconn.close()
        cursor.execute("ATTACH DATABASE ? AS j", (tmp_path,))
        try:
            total = cursor.execute("SELECT COUNT(*) FROM j.journal_events").fetchone()[0]
            cursor.execute("BEGIN")
            try:
                for other in others:
                    same = cursor.execute(
                        "SELECT COUNT(*) FROM journal_events m JOIN j.journal_events t ON " + _SAME_EVENT +
                        " WHERE m.volume_letter IS ?", (other,)).fetchone()[0]
                    if not total or same < RELABEL_SHARE * total:
                        continue
                    cur = cursor.execute(
                        "UPDATE journal_events SET volume_letter = ? WHERE volume_letter IS ? AND "
                        "EXISTS (SELECT 1 FROM j.journal_events t WHERE " +
                        _SAME_EVENT.replace("m.", "journal_events.") + ") AND NOT EXISTS "
                        "(SELECT 1 FROM journal_events y WHERE y.volume_letter = ? AND y.usn = "
                        "journal_events.usn)", (volume_label, other, volume_label))
                    if cur.rowcount:
                        relabelled[other] = cur.rowcount
                changes_before = conn.total_changes
                cursor.execute(
                    "INSERT OR IGNORE INTO journal_events (volume_letter, filename, usn, major_version, "
                    "frn, parent_frn, timestamp, reason, source_info, security_id, file_attributes, "
                    "record_length, parsed_at) SELECT volume_letter, filename, usn, major_version, frn, "
                    "parent_frn, timestamp, reason, source_info, security_id, file_attributes, "
                    "record_length, parsed_at FROM j.journal_events")
                inserted = conn.total_changes - changes_before
                cursor.execute("COMMIT")
            except Exception:
                cursor.execute("ROLLBACK")
                raise
        finally:
            cursor.execute("DETACH DATABASE j")
        return record_count, inserted, relabelled
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_offline_usn(case_path, usn_file_path=None, correlate=True):
    """
    Run USN Journal analysis in offline mode.
    
    Args:
        case_path (str): Path to the case directory
        usn_file_path (str, optional): Explicit path to $UsnJrnl file to parse. If not provided,
                                       searches in case_path/live_acquisition/Target_Artifacts/usn/
    
    Returns:
        dict: Parser results including record counts and status
    """
    print(f"[Offline USN] Starting analysis for case: {case_path}")
    
    # An existing USN_journal.db - even a live parse's - used to stop offline
    # evidence from being parsed at all; then a volume already in it was
    # skipped whole. Neither now: the (volume_letter, usn) key adds only the
    # entries not stored yet (below).

    try:
        # Import USN parser functions (already imported at module level)
        if not _HAS_USN_CLAW:
            return {
                "success": False,
                "error": "USN_Claw functions not available - cannot parse USN journal",
                "records": 0
            }
        
        # Determine USN file path
        if not usn_file_path:
            # Search for $UsnJrnl file in standard locations (input from live_acquisition)
            possible_paths = [
                # Crow-Claw's layout: live_acquisition\USN\$UsnJrnl_$J (and,
                # before round 20, a $UsnJrnl holding the journal in :$J)
                os.path.join(case_path, 'live_acquisition', 'USN', '$UsnJrnl_$J'),
                os.path.join(case_path, 'live_acquisition', 'USN', '$UsnJrnl'),
                os.path.join(case_path, 'live_acquisition', 'usn_journal', '$UsnJrnl'),
                os.path.join(case_path, 'live_acquisition', 'MFT_USN', '$UsnJrnl'),
                os.path.join(case_path, 'live_acquisition', 'MFT_USN', '$J'),
                os.path.join(case_path, 'live_acquisition', 'USN_Journal', '$UsnJrnl'),
                os.path.join(case_path, 'live_acquisition', 'USN_Journal', '$J'),
                os.path.join(case_path, 'live_acquisition', '$UsnJrnl'),
                os.path.join(case_path, 'live_acquisition', '$J'),
            ]
            
            for path in possible_paths:
                if os.path.exists(path):
                    usn_file_path = path
                    print(f"[Offline USN] Found USN file: {usn_file_path}")
                    break
            
            if not usn_file_path:
                print(f"[Offline USN] No $UsnJrnl file found in standard locations")
                return {
                    "success": False,
                    "error": "No $UsnJrnl file found. Expected locations: " + ", ".join(possible_paths),
                    "records": 0
                }
        
        # Verify USN file exists and is not empty
        if not os.path.exists(usn_file_path):
            return {
                "success": False,
                "error": f"USN file not found: {usn_file_path}",
                "records": 0
            }
        
        # The volume label comes from the file's own name; the bytes may be in
        # its alternate data stream (a collection made before round 20)
        read_path = usn_read_path(usn_file_path)
        if read_path != usn_file_path:
            print(f"[Offline USN] Reading the journal from its NTFS stream: {read_path}")
        file_size = os.path.getsize(read_path)
        if file_size == 0:
            print(f"[Offline USN] USN file is empty (0 bytes)")
            return {
                "success": False,
                "error": "USN file is empty (0 bytes). This may be expected for offline collections.",
                "records": 0
            }
        
        print(f"[Offline USN] Using USN file: {usn_file_path}")

        # The volume its $MFT is stored under (volume_identity), so the
        # correlator pairs the two: Crow-Claw's copy of C:'s journal is 'C'.
        # No "already parsed -> skip" either: journal_events is keyed on
        # (volume_letter, usn), so a journal already in the case adds only the
        # entries it did not have, and a later capture's new entries go in.
        _here = os.path.dirname(os.path.abspath(__file__))
        if _here not in sys.path:
            sys.path.insert(0, _here)
        from volume_identity import resolve_usn_volume
        mft_db = os.path.join(case_path, 'Target_Artifacts', 'mft_claw_analysis.db')
        volume_label, how = resolve_usn_volume(usn_file_path, case_path, mft_db)
        print(f"[Offline USN] Volume: {volume_label} (from {how})")

        # Configure output directory - use Target_Artifacts for parsed databases (flat structure)
        output_dir = os.path.join(case_path, 'Target_Artifacts')
        os.makedirs(output_dir, exist_ok=True)
        
        # Initialize database
        db_path = os.path.join(output_dir, 'USN_journal.db')
        conn, cursor = init_db(db_path)
        
        print(f"[Offline USN] Parsing USN journal...")
        
        # Parse the USN journal file
        relabelled = {}
        try:
            others = [r[0] for r in cursor.execute(
                "SELECT DISTINCT volume_letter FROM journal_events WHERE volume_letter IS NOT ?",
                (volume_label,))]
            if others:
                # Only a label with no journal copy of its own in the case,
                # of the same image as this journal (lead's ruling, IMGFIX
                # revision 2): a clone, a golden image or an earlier capture
                # of the same disk shares this journal's history, and its rows
                # are its own.
                others = _relabel_sources(case_path, usn_file_path, volume_label, others, mft_db)
            if others:
                # Rows stranded under such a label are THIS journal's, stored
                # under the wrong volume by an engine that paired a journal
                # with its $MFT by file name (a two-partition image: partition
                # 2's journal under partition 1's label). Read the journal
                # aside first, move those rows to this volume, then add what
                # is new.
                record_count, inserted, relabelled = _parse_relabelling(
                    read_path, conn, cursor, volume_label, others)
            else:
                changes_before = conn.total_changes
                record_count = read_journal_file(read_path, cursor, conn, volume_letter=volume_label)
                inserted = conn.total_changes - changes_before
            conn.close()
            moved_total = sum(relabelled.values())
            if moved_total:
                print(f"[Offline USN] Re-labelled {moved_total:,} row(s) of this journal stored "
                      f"under another volume ({', '.join('%s: %d' % kv for kv in sorted(relabelled.items()))}) "
                      f"to {volume_label}")

            print(f"[Offline USN] Successfully parsed {record_count:,} records")
            # What this run added vs what the database already held.
            print(f"[Offline USN] Rows read: {record_count:,} - new: {inserted:,}, "
                  f"already in the database: {max(record_count - inserted, 0):,}")
            
            # After successful USN parsing, check if we should run correlation
            print(f"[Offline USN] Checking for MFT database to run correlation...")
            
            # Check for both possible MFT database names
            mft_db_names = ['mft_claw_analysis.db', 'MFT_data.db']
            mft_db_path = None
            
            for db_name in mft_db_names:
                test_path = os.path.join(output_dir, db_name)
                if os.path.exists(test_path):
                    mft_db_path = test_path
                    break
            
            if not correlate:
                print(f"[Offline USN] Correlation is left to the caller (once per batch)")
            elif mft_db_path:
                print(f"[Offline USN] MFT database found - running correlation...")
                try:
                    # Import and run the offline correlator
                    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                    from offline_MFT_USN_Correlator import run_offline_correlation
                    
                    correlation_result = run_offline_correlation(case_path)
                    
                    if correlation_result["success"]:
                        print(f"[Offline USN] Correlation complete: {correlation_result['records']:,} correlated records")
                    else:
                        print(f"[Offline USN] Correlation skipped: {correlation_result.get('error', 'Unknown reason')}")
                        
                except Exception as e:
                    print(f"[Offline USN] Correlation failed: {e}")
                    # Don't fail the whole operation if correlation fails
            else:
                print(f"[Offline USN] MFT database not found - skipping correlation")
                print(f"[Offline USN] Run MFT parser first to enable correlation")
            
            return {
                "success": True,
                "records": record_count,
                "inserted": inserted,
                "duplicates": max(record_count - inserted, 0),
                "volume": volume_label,
                "relabelled": relabelled,
                "relabelled_rows": sum(relabelled.values()),
                "output_path": db_path
            }
        except Exception as e:
            conn.close()
            raise
        
    except ImportError as e:
        error_msg = f"Failed to import USN parser: {str(e)}"
        print(f"[Offline USN Error] {error_msg}")
        return {"success": False, "error": error_msg, "records": 0}
    except Exception as e:
        error_msg = f"USN parsing failed: {str(e)}"
        print(f"[Offline USN Error] {error_msg}")
        return {"success": False, "error": error_msg, "records": 0}

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python offline_USNClaw.py <case_path> [usn_file_path]")
        sys.exit(1)
    
    path = sys.argv[1]
    usn_file = sys.argv[2] if len(sys.argv) > 2 else None
    run_offline_usn(path, usn_file)
