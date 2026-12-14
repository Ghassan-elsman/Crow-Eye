"""Replay the day and the time preference: the bridge slots the User Behavior
window's replay and its Time segments read.

getDayEvents  one day of the story, oldest first, with the story's own
              filters (event_store._build_where), bounded by the UTC instants
              of the chosen zone's midnight to midnight
getCaseTimeZone  the evidence machine's zone from the case's registry, with
              its daylight-saving rule; unknown says so
getTimePref / setTimePref  the saved {"zone", "clock"} (global settings,
              uba_time_pref); display only
"""
import json
import os
import sqlite3
import time

import pytest

from uba.engine import case_time_zone
from uba.engine.behavior_engine import BehaviorEngine
from uba.engine.evidence import EvidenceFetcher
from uba.uba_bridge import ASYNC_SLOTS, TIME_PREF_KEY, UBABridge, normalise_time_pref
from PyQt5.QtWidgets import QApplication

APP = QApplication.instance() or QApplication(["uba-tests"])


@pytest.fixture
def bridge(artifacts_dir):
    b = UBABridge(str(artifacts_dir))
    b.engine = BehaviorEngine(str(artifacts_dir))
    b.engine.run(progress_cb=lambda p, l: None)
    b.fetcher = EvidenceFetcher(b.engine.db_pool)
    b._analysis_done = True
    return b


def _async(bridge, method, *args):
    got = []
    bridge.asyncResult.connect(lambda rid, payload: got.append(payload))
    bridge.callAsync(method, "r1", json.dumps(list(args)))
    deadline = time.time() + 20
    while not got and time.time() < deadline:
        APP.processEvents()
        time.sleep(0.005)
    assert got, "no answer from %s" % method
    return json.loads(got[0])


def _busiest_day(bridge):
    row = bridge.engine.store.conn.execute(
        "SELECT substr(ts_start, 1, 10) AS d, COUNT(*) AS n FROM events WHERE ts_start IS NOT NULL "
        "GROUP BY d ORDER BY n DESC LIMIT 1").fetchone()
    return row[0], row[1]


# ---- getDayEvents ---------------------------------------------------------

def test_a_day_is_its_utc_day_oldest_first(bridge):
    """Restated 2026-12-03 (round UBA-R4, revision 8b, the lead's ruling 1 of
    revision 8): a day's events are those overlapping it (ts_start before the
    day's end and ts_end at or after its start), oldest first, so an event of
    the day before that runs past midnight is included."""
    day, _n = _busiest_day(bridge)
    start, end = day + " 00:00:00", day + " 99"
    n = bridge.engine.store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE ts_start IS NOT NULL AND ts_start < ? "
        "AND COALESCE(ts_end, ts_start) >= ?", (end, start)).fetchone()[0]
    out = json.loads(bridge.getDayEvents(json.dumps({"day": day})))
    times = [e["ts_start"] for e in out["events"]]
    assert n > 1 and out["total"] == n and len(times) == n
    assert times == sorted(times)
    assert all(t[:10] <= day and str(e.get("ts_end") or t)[:10] >= day for t, e in zip(times, out["events"]))
    assert out["start"] == day + " 00:00:00" and out["end"] > out["start"]
    assert out["cut"] is False
    # the slim row the replay reads, without the evidence
    assert {"event_id", "activity", "actor_name", "actor_sid", "operator", "severity"} <= set(out["events"][0])
    assert "evidence" not in out["events"][0] and "details_json" not in out["events"][0]


def test_the_chosen_zones_bounds_are_used(bridge):
    day, _n = _busiest_day(bridge)
    all_day = json.loads(bridge.getDayEvents(json.dumps({"day": day})))["events"]
    times = sorted({e["ts_start"] for e in all_day})
    assert len(times) > 2
    # a zone whose midnight falls between the first and the last activity
    cut = times[1]
    later = json.loads(bridge.getDayEvents(json.dumps({"day": day, "start": cut, "end": times[-1]})))
    got = [e["ts_start"] for e in later["events"]]
    # Restated 2026-12-03 (round UBA-R4, revision 8d, the lead's ruling): the
    # window is the chosen zone's day, and it lists every event overlapping
    # it (revision 8c), so an event that began before the cut and runs past it
    # is listed too; it asserted min(listed ts_start) == cut before. Every
    # listed event starts before the end and starts at the cut or ends after
    # it; the half-open end still holds (nothing starting at the end).

    def overlaps(e):
        start, end = e["ts_start"], e.get("ts_end") or e["ts_start"]
        return start < times[-1] and (start >= cut or max(start, end) > cut)

    assert got and all(overlaps(e) for e in later["events"]), later["events"][:3]
    assert cut in got and times[-1] not in got
    assert later["total"] == sum(1 for e in all_day if overlaps(e))
    # an empty or backwards window is refused, not widened
    edge = json.loads(bridge.getDayEvents(json.dumps({"day": day, "start": cut, "end": cut})))
    assert edge["events"] == [] and "error" in edge


def test_the_storys_filters_apply(bridge):
    day, _n = _busiest_day(bridge)
    rows = json.loads(bridge.getDayEvents(json.dumps({"day": day})))["events"]
    kinds = sorted({e["activity"] for e in rows})
    one = kinds[0]
    only = json.loads(bridge.getDayEvents(json.dumps({"day": day, "filters": {"activities": [one]}})))
    assert only["events"] and all(e["activity"] == one for e in only["events"])
    assert only["total"] == sum(1 for e in rows if e["activity"] == one)
    none = json.loads(bridge.getDayEvents(json.dumps({"day": day, "filters": {"activities": ["no_such_kind"]}})))
    assert none["events"] == [] and none["total"] == 0
    # the same filter the story pages with gives the same activities
    story = json.loads(bridge.getBehaviorEvents(json.dumps(
        {"activities": [one], "start": day + " 00:00:00", "end": day + " 23:59:59", "order": "asc",
         "page_size": 500})))["events"]
    assert {e["event_id"] for e in story if e["ts_start"][:10] == day} == {e["event_id"] for e in only["events"]}


def test_a_day_is_required(bridge):
    out = json.loads(bridge.getDayEvents(json.dumps({})))
    assert out["events"] == [] and "error" in out
    out = json.loads(bridge.getDayEvents("not json"))
    assert out["events"] == []


def test_the_replay_reads_off_the_gui_thread(bridge):
    assert {"getDayEvents", "getCaseTimeZone"} <= ASYNC_SLOTS
    day, _n = _busiest_day(bridge)
    arg = json.dumps({"day": day, "filters": {"order": "desc"}})
    assert _async(bridge, "getDayEvents", arg) == json.loads(bridge.getDayEvents(arg))
    assert _async(bridge, "getCaseTimeZone") == json.loads(bridge.getCaseTimeZone())


def test_before_the_analysis_it_waits(artifacts_dir):
    b = UBABridge(str(artifacts_dir))
    assert json.loads(b.getDayEvents(json.dumps({"day": "2026-06-12"})))["pending"] is True


# ---- getCaseTimeZone ------------------------------------------------------

def test_the_fixture_case_zone_is_read_from_timezoneinfo(bridge):
    tz = json.loads(bridge.getCaseTimeZone())
    assert tz["known"] is True
    assert tz["name"] == "Egypt Standard Time"
    assert tz["offset_minutes"] == 120
    assert tz["source"] == "registry/TimeZoneInfo"
    assert tz["dst"] is None and tz["dst_note"]


def _registry(path, schema, rows):
    conn = sqlite3.connect(str(path))
    conn.executescript(schema)
    for sql, values in rows:
        conn.executemany(sql, values)
    conn.commit()
    return conn


# A real case's raw TimeZoneInformation, as an older parse stored it: unsigned
# biases and the transition rules as a Python bytes repr in a `data` column.
EGYPT_RAW = [
    ("Bias", "4294967176"), ("DaylightBias", "4294967236"), ("StandardBias", "0"),
    ("DaylightName", "Egypt Daylight Time"), ("StandardName", "Egypt Standard Time"),
    ("DaylightStart", repr(b"\x00\x00\x04\x00\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x05\x00")),
    ("StandardStart", repr(b"\x00\x00\n\x00\x05\x00\x17\x00;\x00;\x00\xe7\x03\x04\x00")),
    ("TimeZoneKeyName", "Egypt Standard Time"), ("ActiveTimeBias", "4294967176"),
]


def test_the_raw_key_gives_the_daylight_saving_rule(tmp_path):
    conn = _registry(tmp_path / "r.db", "CREATE TABLE time_zone (name TEXT, data TEXT, type TEXT);",
                     [("INSERT INTO time_zone VALUES (?, ?, 'REG')", EGYPT_RAW)])
    tz = case_time_zone.from_connection(conn)
    assert tz["known"] is True and tz["source"] == "registry/time_zone"
    assert tz["name"] == "Egypt Standard Time"
    assert tz["offset_minutes"] == 120 and tz["active_offset_minutes"] == 120
    assert tz["dst"] == {
        "start": {"month": 4, "dow": 5, "occurrence": 4, "hour": 0, "minute": 0, "second": 0},
        "end": {"month": 10, "dow": 4, "occurrence": 5, "hour": 23, "minute": 59, "second": 59},
        "delta_minutes": 60}


def test_a_current_parse_row_data_column_and_hex(tmp_path):
    rows = [(n, v) for n, v in EGYPT_RAW if n not in ("DaylightStart", "StandardStart")]
    rows += [("DaylightStart", "00 00 03 00 05 00 01 00 00 00 00 00 00 00 00 00"),
             ("StandardStart", "00 00 0A 00 05 00 02 00 00 00 00 00 00 00 00 00")]
    conn = _registry(tmp_path / "r.db",
                     "CREATE TABLE time_zone (name TEXT, row_data TEXT, decoded TEXT, type TEXT);",
                     [("INSERT INTO time_zone VALUES (?, ?, '', 'REG')", rows)])
    tz = case_time_zone.from_connection(conn)
    assert tz["dst"]["start"]["month"] == 3 and tz["dst"]["end"]["month"] == 10


def test_a_zone_without_clock_changes_has_no_rule(tmp_path):
    rows = [("Bias", "4294967116"), ("DaylightBias", "0"), ("TimeZoneKeyName", "Arabian Standard Time"),
            ("DaylightStart", "00" * 16), ("StandardStart", "00" * 16)]
    conn = _registry(tmp_path / "r.db", "CREATE TABLE time_zone (name TEXT, data TEXT, type TEXT);",
                     [("INSERT INTO time_zone VALUES (?, ?, 'REG')", rows)])
    tz = case_time_zone.from_connection(conn)
    assert tz["known"] is True and tz["offset_minutes"] == 180 and tz["dst"] is None
    assert "does not change" in tz["dst_note"]


def test_no_time_zone_is_unknown_and_says_why(tmp_path):
    conn = _registry(tmp_path / "r.db", "CREATE TABLE other (x TEXT);", [])
    tz = case_time_zone.from_connection(conn)
    assert tz["known"] is False and "UTC" in tz["reason"]
    assert case_time_zone.from_connection(None)["known"] is False
    assert case_time_zone.case_time_zone(None)["known"] is False


def test_an_unsigned_bias_is_signed(tmp_path):
    """A bias stored as text (Bias 480: UTC-8) is read as signed minutes,
    -480, and the active offset -420.

    Re-owned 2026-12-01 by round UBA-R2's test author, with the lead's ruling
    (revision 14, F1 read literally): TimeZoneInfo's bias is the standard
    offset only when the row shows it agrees with active_time_bias (equal, or
    equal once its daylight_bias is added), and a missing daylight_bias does
    NOT default to -60 - else an older parse's artefact bias 0 beside an
    active -60 would be accepted as the standard. This fixture had no
    daylight_bias column, so nothing showed 480 and 420 agree. It now carries
    daylight_bias -60 (Pacific's own: 480 - 60 = 420), the agreement holds,
    and the test stays about signedness: -480 standard, -420 active."""
    conn = _registry(tmp_path / "r.db",
                     "CREATE TABLE TimeZoneInfo (time_zone_name TEXT, bias TEXT, active_time_bias TEXT, "
                     "daylight_bias TEXT);",
                     [("INSERT INTO TimeZoneInfo VALUES (?, ?, ?, ?)",
                       [("Pacific Standard Time", "480", "420", "-60")])])
    tz = case_time_zone.from_connection(conn)
    assert tz["offset_minutes"] == -480 and tz["active_offset_minutes"] == -420
    assert "standard offset" in tz["dst_note"]


# ---- the time preference ----------------------------------------------------

def test_the_time_preference_is_saved_in_global_settings(artifacts_dir, _isolated_settings):
    b = UBABridge(str(artifacts_dir))
    # Re-taken 2026-12-13 by round D152-UBATIME3's test author (the release owner's ruling: the UBA
    # window's one zone defaults to the evidence machine's time; was UTC under UBAR4 revision 1, Q2)
    assert json.loads(b.getTimePref()) == {"zone": "machine", "clock": "24"}
    out = json.loads(b.setTimePref(json.dumps({"zone": "machine", "clock": "12"})))
    assert out == {"zone": "machine", "clock": "12", "saved": True}
    assert json.loads(b.getTimePref()) == {"zone": "machine", "clock": "12"}
    from config.case_history_manager import read_global_setting
    assert read_global_setting(TIME_PREF_KEY) == {"zone": "machine", "clock": "12"}
    # a new window reads it back
    assert json.loads(UBABridge(str(artifacts_dir)).getTimePref())["zone"] == "machine"


def test_a_time_preference_that_is_not_one_is_the_default(artifacts_dir):
    b = UBABridge(str(artifacts_dir))
    out = json.loads(b.setTimePref(json.dumps({"zone": "Europe/Paris", "clock": "13"})))
    # Re-taken 2026-12-13 by round D152-UBATIME3's test author: the default zone is machine time
    assert out["zone"] == "machine" and out["clock"] == "24"
    assert normalise_time_pref(None) == {"zone": "machine", "clock": "24"}
    assert normalise_time_pref({"zone": "mine", "clock": 12}) == {"zone": "mine", "clock": "12"}


# ---- Dynamic DST: the zone's rule year by year (LO4) ----------------------
# Egypt's TZI values as this machine's SOFTWARE hive holds them under
# Time Zones\Egypt Standard Time\Dynamic DST: no daylight saving 2015-2022,
# the last Thursday of April to the last Thursday of October from 2023.

def _tzi(start_month, start_dow, start_occ, end_month, end_dow, end_occ):
    import struct
    head = struct.pack("<3l", -120, 0, -60)
    std = struct.pack("<8H", 0, end_month, end_dow, end_occ, 23, 59, 59, 999)
    dlt = struct.pack("<8H", 0, start_month, start_dow, start_occ, 23, 59, 59, 999)
    return head + std + dlt


EGYPT_DYNAMIC = [
    ("Dynamic DST\\FirstEntry", "2014"), ("Dynamic DST\\LastEntry", "2023"),
    ("Dynamic DST\\2014", repr(_tzi(5, 4, 3, 9, 4, 5))),
    ("Dynamic DST\\2015", repr(b"\x88\xff\xff\xff\x00\x00\x00\x00\xc4\xff\xff\xff" + b"\x00" * 32)),
    ("Dynamic DST\\2016", repr(b"\x88\xff\xff\xff\x00\x00\x00\x00\xc4\xff\xff\xff" + b"\x00" * 32)),
    ("Dynamic DST\\2023", repr(_tzi(4, 4, 5, 10, 4, 5))),
]


def _egypt(tmp_path, extra=()):
    rows = list(EGYPT_RAW) + list(EGYPT_DYNAMIC) + list(extra)
    conn = _registry(tmp_path / "r.db", "CREATE TABLE time_zone (name TEXT, data TEXT, type TEXT);",
                     [("INSERT INTO time_zone VALUES (?, ?, 'REG')", rows)])
    return case_time_zone.from_connection(conn)


def test_dynamic_dst_years_are_read(tmp_path):
    tz = _egypt(tmp_path)
    assert tz["years"]["first"] == 2014 and tz["years"]["last"] == 2023
    assert tz["years"]["rules"]["2015"] == {"offset_minutes": 120, "dst": None}
    assert tz["years"]["rules"]["2023"]["dst"]["start"] == {
        "month": 4, "dow": 4, "occurrence": 5, "hour": 23, "minute": 59, "second": 59}
    assert "each year from 2014 to 2023" in tz["dst_note"]


def test_a_year_takes_its_own_rule_and_outside_the_range_the_nearest(tmp_path):
    tz = _egypt(tmp_path)
    assert case_time_zone.rule_for_year(tz, 2016) == (120, None)
    off, dst = case_time_zone.rule_for_year(tz, 2023)
    assert off == 120 and dst["end"]["month"] == 10
    assert case_time_zone.rule_for_year(tz, 2030)[1]["start"]["month"] == 4   # LastEntry's
    assert case_time_zone.rule_for_year(tz, 2001)[1]["start"]["month"] == 5   # FirstEntry's


def test_dynamic_dst_disabled_falls_back_to_the_static_rule(tmp_path):
    tz = _egypt(tmp_path, [("DynamicDaylightTimeDisabled", "1")])
    assert tz["years"] is None
    assert case_time_zone.rule_for_year(tz, 2016)[1] == tz["dst"]


def test_no_dynamic_rows_means_no_years(tmp_path):
    conn = _registry(tmp_path / "r.db", "CREATE TABLE time_zone (name TEXT, data TEXT, type TEXT);",
                     [("INSERT INTO time_zone VALUES (?, ?, 'REG')", EGYPT_RAW)])
    tz = case_time_zone.from_connection(conn)
    assert tz["years"] is None
    assert case_time_zone.rule_for_year(tz, 2016) == (120, tz["dst"])


def test_the_workday_reads_a_2016_summer_at_the_standard_offset(tmp_path):
    from datetime import datetime
    from uba.engine.workday import Zone
    tz = _egypt(tmp_path)
    zone = Zone({"kind": "machine", "known": True, "offset_minutes": tz["offset_minutes"],
                        "name": tz["name"], "dst": tz["dst"], "years": tz["years"]})
    assert zone.offset_at(datetime(2016, 7, 1, 12)) == 120        # no DST that year
    assert zone.offset_at(datetime(2023, 7, 1, 12)) == 180        # DST again
    assert zone.offset_at(datetime(2023, 1, 1, 12)) == 120
    # the static rule alone would have put 2016's summer an hour ahead
    static = Zone({"kind": "machine", "known": True, "offset_minutes": 120,
                          "dst": tz["dst"]})
    assert static.offset_at(datetime(2016, 7, 1, 12)) == 180


def test_the_parser_helper_names_each_year(tmp_path):
    from Artifacts_Collectors import registry_binary_parser as rbp
    rows = rbp.dynamic_dst_rows({"2015": (b"\x88\xff\xff\xff" + b"\x00" * 4 + b"\xc4\xff\xff\xff" + b"\x00" * 32, 3),
                                 "2023": (_tzi(4, 4, 5, 10, 4, 5), 3), "FirstEntry": (2015, 4)})
    names = [r[0] for r in rows]
    assert names == ["Dynamic DST\\2015", "Dynamic DST\\2023", "Dynamic DST\\FirstEntry"]
    assert rows[0][2] == "UTC+02:00, no seasonal change"
    assert rows[1][2] == ("UTC+02:00; daylight saving +60 min from the last Thursday of April "
                          "at 23:59:59 to the last Thursday of October at 23:59:59")
    assert rbp.describe_tzi(b"\x00" * 10) == ""
