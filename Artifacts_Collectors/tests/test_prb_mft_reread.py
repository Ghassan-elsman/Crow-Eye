"""Round PR-B, P8 (the ruling of
2026-11-16): the MFT parser version is bumped, so a fixed agent re-reads the
MFT once and the rows the server refused until now land.

THE CASE: until round PR-B the server refused a record's VolumeName,
Reparse:* and EA rows whose attribute_name is empty, because they claimed
the unnamed $DATA row's identity (duplicate_identity_in_run). The MFT parse
is a DELTA parse (ntfs_integrity.IntegrityRun): an unchanged record is not
parsed again, so on a machine whose MFT records have not changed since,
those rows are never sent again - the identity fixed on the server and the
evidence still never landing. And the extent rule (P6) changes what a
record gives. docs/changing-a-parser.md: a change to what a record stores
must bump ntfs_integrity.PARSER_VERSION, which forces one full parse
(`parser_version_changed`).

THE CONTRACT (PRB-TEST-CONTRACT.md, P8):

  * ntfs_integrity.PARSER_VERSION is no longer the version before the round
    ("MFT_Claw 2.0.0; digest map <n>; semantic 3").
  * A digest map written by the parser before the round makes the next
    parse a FULL one, reason `parser_version_changed`, which re-reads every
    record: the run gives record 3's VolumeName row and a record's
    Reparse:WOF and EA rows (each with an empty attribute_name) beside their
    Default rows, as the agent's per-cycle database receives them
    (db_rows_check False, the map kept in its own folder).
  * The parse after that is a delta parse that re-reads nothing, and on a
    case database adds nothing.

Driven through offline_MFTClaw.run_offline_mft on a synthetic $MFT
(correlation_engine/tests/ntfs_fixtures.py), as test_ntfs_integrity_m2 is.
"""

import json
import os
import shutil
import sqlite3
import struct
import sys

import pytest

CROW = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
for p in (CROW, os.path.join(CROW, "correlation_engine", "tests"),
          os.path.join(CROW, "Artifacts_Collectors", "MFT and USN journal"),
          os.path.join(CROW, "Artifacts_Collectors", "offline_parsers")):
    if p not in sys.path:
        sys.path.insert(0, p)

import ntfs_fixtures as fx  # noqa: E402
import ntfs_digest_map as dm  # noqa: E402
import ntfs_integrity as ni  # noqa: E402
from config import case_history_manager as CHM  # noqa: E402

BEFORE_THE_ROUND = "MFT_Claw 2.0.0; digest map %d; semantic 3" % dm.FORMAT_VERSION
REPARSE_RECORD = 30
SECRET = b"p" * 32


def _volume():
    """The standard synthetic volume with record 3 ($Volume) holding an
    unlabelled $VOLUME_NAME and $VOLUME_INFORMATION, and one file holding a
    WOF reparse point (no target) and an $EA with no named entry."""
    recs = fx.standard_volume(12)
    info = bytearray(12)
    info[8], info[9] = 3, 1
    recs[3] = fx.file_record(3, "$Volume", seq=3, data=b"", lsn=503,
                             extra_attrs=(fx._resident(0x60, b""), fx._resident(0x70, bytes(info))))
    wof = struct.pack("<IHH", 0x80000017, 8, 0) + b"\x01\x00\x00\x00\x01\x00\x00\x00"
    recs[REPARSE_RECORD] = fx.file_record(
        REPARSE_RECORD, "notepad.exe", lsn=2030,
        si=fx.si_content(fx.FT_2020 + REPARSE_RECORD * fx.SECOND),
        fns=[fx.fn_content("notepad.exe", created=fx.FT_2020 + REPARSE_RECORD * fx.SECOND)],
        data=b"MZ" + bytes(30),
        extra_attrs=(fx._resident(0xC0, wof), fx._resident(0xE0, bytes(8))))
    return recs


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """The agent's way: a fresh case folder every cycle, the digest map in a
    folder of its own that outlives the cycle, the key given."""
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setattr(CHM, "default_config_dir", lambda: str(cfg))
    src = tmp_path / "src"
    src.mkdir()
    mft = str(src / "$MFT")
    fx.mft_file(mft, _volume())
    maps = str(tmp_path / "maps")

    class Agent:
        cycles = 0

        def parse(self, case=None):
            from offline_MFTClaw import run_offline_mft
            if case is None:
                Agent.cycles += 1
                case = str(tmp_path / ("cycle%d" % Agent.cycles))
            os.makedirs(case, exist_ok=True)
            out = run_offline_mft(case, mft, correlate=False, integrity={
                "map_dir": maps, "secret": SECRET, "db_rows_check": False,
                "settings": dict(ni.SETTING_DEFAULTS)})
            assert out.get("success"), out
            return case, out

        @staticmethod
        def kinds(case):
            con = sqlite3.connect(os.path.join(case, "Target_Artifacts", "mft_claw_analysis.db"))
            try:
                return sorted(con.execute(
                    "SELECT record_number, attribute_name, data_type FROM mft_data_attributes "
                    "WHERE record_number IN (3, ?)", (REPARSE_RECORD,)).fetchall())
            finally:
                con.close()

        @staticmethod
        def count(case):
            con = sqlite3.connect(os.path.join(case, "Target_Artifacts", "mft_claw_analysis.db"))
            try:
                return con.execute("SELECT COUNT(*) FROM mft_data_attributes").fetchone()[0]
            finally:
                con.close()

    return Agent()


def _as_before_the_round(monkeypatch):
    """The parser as it was before the round wrote its map: its version."""
    monkeypatch.setattr(ni, "PARSER_VERSION", BEFORE_THE_ROUND)
    kw = dict(ni.IntegrityRun.__init__.__kwdefaults__ or {})
    if "parser_version" in kw:
        kw["parser_version"] = BEFORE_THE_ROUND
        monkeypatch.setattr(ni.IntegrityRun.__init__, "__kwdefaults__", kw)


WANT = {(3, "", "Default"), (3, "", "VolumeName"),
        (REPARSE_RECORD, "", "Default"), (REPARSE_RECORD, "", "Reparse:WOF"),
        (REPARSE_RECORD, "", "EA")}


def test_the_parser_version_is_bumped():
    assert ni.PARSER_VERSION != BEFORE_THE_ROUND


def test_the_first_parse_after_the_bump_rereads_and_the_rows_land(agent, monkeypatch):
    with monkeypatch.context() as m:
        _as_before_the_round(m)
        _case, first = agent.parse()
    assert first["integrity"]["mode"] == "full"           # no map yet
    case, out = agent.parse()
    assert out["integrity"]["mode"] == "full", out["integrity"]
    assert out["integrity"].get("reason") == "parser_version_changed", out["integrity"]
    assert WANT <= set(agent.kinds(case)), agent.kinds(case)


def test_the_parse_after_that_rereads_nothing(agent, monkeypatch):
    with monkeypatch.context() as m:
        _as_before_the_round(m)
        agent.parse()
    agent.parse()
    case, out = agent.parse()
    assert out["integrity"]["mode"] == "delta", out["integrity"]
    assert out["records"] == 0
    assert agent.kinds(case) == []


def test_on_a_case_database_the_parse_after_that_adds_nothing(agent, monkeypatch, tmp_path):
    case = str(tmp_path / "desktop_case")
    with monkeypatch.context() as m:
        _as_before_the_round(m)
        agent.parse(case)
    agent.parse(case)
    held = agent.count(case)
    assert WANT <= set(agent.kinds(case))
    agent.parse(case)
    assert agent.count(case) == held


def test_negative_an_unchanged_parser_parses_a_delta(agent):
    """Passes by design: with the map written by this parser, an unchanged
    MFT is a delta parse."""
    agent.parse()
    _case, out = agent.parse()
    assert out["integrity"]["mode"] == "delta", out["integrity"]
    assert out["records"] == 0
