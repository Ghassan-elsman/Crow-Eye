"""LO10 (round MX42): a file event names the file's NTFS owner where the MFT
parse read it from $Secure (mft_standard_info.security_id ->
ntfs_secure_owners). The owner is a fact about the file, never the actor:
owning a file is not changing it. An event about a record's earlier occupant
(another sequence) and a case parsed before owners were read name none."""

import json
import os
import sqlite3

from uba.engine.behavior_engine import BehaviorEngine

ALICE = "S-1-5-21-1-2-3-1001"


def _mft(artifacts_dir, owners=True, seq_300=0):
    conn = sqlite3.connect(os.path.join(str(artifacts_dir), "mft_claw_analysis.db"))
    conn.executescript("""
        CREATE TABLE mft_records (record_number INTEGER, file_name TEXT, volume_letter TEXT,
            mft_sequence_number INTEGER, PRIMARY KEY (record_number, volume_letter));
        CREATE TABLE mft_standard_info (record_number INTEGER, file_name TEXT,
            volume_letter TEXT, security_id INTEGER);
    """)
    conn.executemany("INSERT INTO mft_records VALUES (?, ?, 'C', ?)",
                     [(100, "report.docx", 0), (300, "movie.mp4", seq_300), (500, "c.txt", 0)])
    # record 100 changed hands once: the newest standard-info row is the current file's
    conn.executemany("INSERT INTO mft_standard_info VALUES (?, ?, 'C', ?)",
                     [(100, "report.docx", 0x200), (100, "report.docx", 0x100),
                      (300, "movie.mp4", 0x100), (500, "c.txt", 0x100)])
    if owners:
        conn.executescript("""
            CREATE TABLE ntfs_secure_owners (volume_letter TEXT, security_id INTEGER,
                owner_sid TEXT, owner_name TEXT, sds_offset INTEGER, source TEXT, parsed_at TEXT);
        """)
        conn.executemany("INSERT INTO ntfs_secure_owners VALUES ('C', ?, ?, ?, 0, '$SII', '')",
                         [(0x100, ALICE, ""), (0x200, "S-1-5-18", "NT AUTHORITY\\SYSTEM")])
    conn.commit()
    conn.close()


def _file_events(artifacts_dir):
    eng = BehaviorEngine(str(artifacts_dir))
    eng.run()
    rows = eng.store.conn.execute(
        "SELECT rule_id, actor_sid, actor_name, details_json FROM events "
        "WHERE rule_id IN ('file_created', 'file_renamed', 'file_soft_deleted')").fetchall()
    return [(r[0], r[1], r[2], json.loads(r[3] or "{}")) for r in rows]


def test_a_file_event_names_the_files_owner(artifacts_dir):
    _mft(artifacts_dir)
    events = _file_events(artifacts_dir)
    created = [d for rule, _s, _n, d in events if rule == "file_created"]
    assert created and created[0]["owner_sid"] == ALICE
    assert "not who changed it" in created[0]["owner_basis"]
    assert created[0]["owner"]


def test_the_owner_never_becomes_the_actor(artifacts_dir):
    baseline = {(r, s, n) for r, s, n, _d in _file_events(artifacts_dir)}
    _mft(artifacts_dir)
    after = {(r, s, n) for r, s, n, _d in _file_events(artifacts_dir)}
    assert after == baseline


def test_an_earlier_occupant_of_the_record_names_no_owner(artifacts_dir):
    # the soft-deleted file's journal reference is sequence 0; the record now
    # holds sequence 5 - another file, whose owner is not this event's
    _mft(artifacts_dir, seq_300=5)
    soft = [d for rule, _s, _n, d in _file_events(artifacts_dir) if rule == "file_soft_deleted"]
    assert soft and "owner_sid" not in soft[0]


def test_a_case_parsed_before_owners_were_read_still_runs(artifacts_dir):
    _mft(artifacts_dir, owners=False)
    events = _file_events(artifacts_dir)
    assert events and all("owner_sid" not in d for _r, _s, _n, d in events)
