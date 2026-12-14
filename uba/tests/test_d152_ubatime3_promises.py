"""Round D152-UBATIME3: the spec's key promises, pinned by its test author (2026-12-13).

A test author's file, locked by uba/tests/D152-UBATIME3-LOCK.sha256; the terms are
uba/tests/D152-UBATIME3-TEST-CONTRACT.md. Public: it names no Sentinel-only part.

The promises (ruling B and the release owner's decisions):
  P1  the Workday's per-app front_seconds and active_seconds equal Time in front's own figures
      (focus per SRUM write, capped at the time the write's rows cover, clipped to the day;
      active under R4-11), whatever the work time;
  P2  the apps line reads "<app> <front> in front, <active> active" and never says "idle";
  P3  an entry under 30 s is not listed; an app only in front for 30 s is, by its time in front;
  P4  a UTC zone an older version saved never pins the UBA window's views: the window's one zone
      starts at machine time, and only the old setting's clock is kept.

Every day below is synthetic.
"""

import json
import sqlite3
from datetime import datetime

import pytest

from uba.engine import drivers, workday, workday_input
from uba.utils.db_access import DbPool

DAY = "2026-11-12"
SID = "S-1-5-21-1000000001-1000000002-1000000003-1001"
TIMELINE_SQL = ("CREATE TABLE srum_app_timeline (timestamp TEXT, end_time TEXT, span_ms INTEGER, "
                "duration_ms INTEGER, app_name TEXT, app_path TEXT, user_sid TEXT, user_name TEXT, "
                "in_focus_s REAL, user_input_s REAL, keyboard_input_s REAL, mouse_input_s REAL, "
                "timeline_end TEXT, user_input_timeline TEXT, flags INTEGER, in_focus_timeline TEXT, "
                "keyboard_input_timeline TEXT)")
UTC_UNKNOWN = {"known": False, "kind": "machine"}


def row(app, write, end, span_s, focus, kb=0.0, mouse=0.0):
    """One SRUM App Timeline row: written at `write` (the SRUM write), a stretch of `span_s`
    seconds ending at `end`, its focus and its keyboard and mouse seconds."""
    return (write, end, int(span_s * 1000), int(span_s * 1000), app, "", SID, "alice",
            float(focus), float(kb + mouse), float(kb), float(mouse), "", "", 256 if focus > 0 else 0, "", "")


def case(tmp_path, rows):
    conn = sqlite3.connect(str(tmp_path / "srum_data.db"))
    conn.execute(TIMELINE_SQL)
    conn.executemany("INSERT INTO srum_app_timeline VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return DbPool(str(tmp_path))


def bare(windows, zone=None):
    return {"day": DAY, "account": "alice", "machine": "PC", "zone": zone or UTC_UNKNOWN,
            "sessions": [], "locks": [], "input": windows, "events": [], "settings": {}}


def workday_of(pool):
    lo, hi = datetime(2026, 11, 12), datetime(2026, 11, 13)
    return workday.build_workday(bare(workday_input._input(pool, lo, hi, "")))


def apps_of(w):
    return {a["name"]: a for k in w["kinds"] for a in k["apps"]}


def line(w, lid):
    return next(x for x in w["lines"] if x["id"] == lid)


# A UTC day (the machine's zone not known, so the Workday reads UTC, as Time in front's day does)
P1_ROWS = [
    # Chrome: two instances in one write, 3000 s of focus each in the same hour: the write covers
    # 3600 s, so 3600 s in front. The first is used (300 + 100 >= 10% of 3000), the second not.
    row("chrome.exe", DAY + " 10:00:00", DAY + " 10:00:00", 3600, 3000, kb=300, mouse=100),
    row("chrome.exe", DAY + " 10:00:00", DAY + " 10:00:00", 3600, 3000),
    # Word: a write across the day's start, half of it in the day: 1800 s in front, all active
    row("WINWORD.EXE", DAY + " 00:30:00", DAY + " 00:30:00", 3600, 3600, kb=600),
    # Edge: only in front, no keyboard or mouse: 1200 s in front, 0 active, no work time
    row("msedge.exe", DAY + " 14:00:00", DAY + " 14:00:00", 1800, 1200),
]


def test_p1_the_workday_s_figures_per_app_are_time_in_front_s(tmp_path):
    pool = case(tmp_path, P1_ROWS)
    try:
        layer = drivers.input_layer(pool, DAY)
        w = workday_of(pool)
    finally:
        pool.close()
    assert layer["available"], layer.get("reason")
    tif = {p["app"].rsplit(".", 1)[0].lower(): p for p in layer["programs"]}
    apps = apps_of(w)
    assert set(apps) == {"Chrome", "Word", "Edge"}, sorted(apps)
    for name, a in apps.items():
        (program,) = a["programs"]
        p = tif[program.lower()]
        assert a["front_seconds"] == pytest.approx(p["focus_s"], abs=0.051), (name, a, p["focus_s"])
        assert a["active_seconds"] == pytest.approx(p["active_s"], abs=0.051), (name, a, p["active_s"])
    # and by hand, from the rows
    assert apps["Chrome"]["front_seconds"] == 3600.0
    assert 0 < apps["Chrome"]["active_seconds"] < 3600.0
    assert (apps["Word"]["front_seconds"], apps["Word"]["active_seconds"]) == (1800.0, 1800.0)
    assert (apps["Edge"]["front_seconds"], apps["Edge"]["active_seconds"]) == (1200.0, 0.0)
    # the work time keeps its meaning: Edge had no keyboard or mouse, so none of it is work
    assert apps["Edge"]["seconds"] == 0.0


def test_p2_the_apps_line_says_in_front_and_active_and_never_idle(tmp_path):
    pool = case(tmp_path, P1_ROWS)
    try:
        w = workday_of(pool)
    finally:
        pool.close()
    apps = line(w, "apps")["text"]
    assert "Chrome 1 h in front, " in apps and "Word 30 min in front, 30 min active" in apps, apps
    assert "Edge 20 min in front, " in apps, apps
    for text in [x["text"] for x in w["lines"]] + [w["text"]]:
        assert "idle" not in text.lower(), text


def test_p2_the_ruling_s_own_example_reads_as_it_says(tmp_path):
    """"Web: Brave 3 h 17 min in front, 3 h 17 min active": three full hourly writes and one of
    17 min, each with keyboard and mouse over 10% of its focus (3 x 3600 + 1020 = 11820 s)."""
    pool = case(tmp_path, [
        row("brave.exe", DAY + " 16:00:00", DAY + " 16:00:00", 3600, 3600, kb=500, mouse=100),
        row("brave.exe", DAY + " 17:00:00", DAY + " 17:00:00", 3600, 3600, kb=500, mouse=100),
        row("brave.exe", DAY + " 18:00:00", DAY + " 18:00:00", 3600, 3600, kb=500, mouse=100),
        row("brave.exe", DAY + " 18:17:00", DAY + " 18:17:00", 1020, 1020, kb=100, mouse=50)])
    try:
        w = workday_of(pool)
    finally:
        pool.close()
    assert line(w, "apps")["text"] == "Time in each app: Web: Brave 3 h 17 min in front, 3 h 17 min active."
    assert "idle" not in w["text"].lower()


def test_p3_an_entry_under_30_seconds_is_not_listed_and_30_seconds_is():
    def win(app, a, b, focus):
        return {"app": app, "start": DAY + " " + a, "end": DAY + " " + b, "keyboard_s": 0, "mouse_s": 0,
                "focus_s": focus, "fg": True}
    w = workday.build_workday(bare([win("chrome.exe", "09:00:00", "09:01:00", 29),
                                    win("msedge.exe", "09:10:00", "09:11:00", 30)]))
    apps = apps_of(w)
    assert "Chrome" not in apps, apps
    assert apps["Edge"]["front_seconds"] == 30.0 and apps["Edge"]["seconds"] == 0.0, apps["Edge"]
    assert [k["id"] for k in w["kinds"]] == ["web"]
    assert "Chrome" not in line(w, "apps")["text"]
    # one app alone under 30 s: no kind, no app
    w = workday.build_workday(bare([win("chrome.exe", "09:00:00", "09:01:00", 29)]))
    assert w["kinds"] == []


def test_p4_a_utc_an_older_version_saved_does_not_pin_the_views(artifacts_dir, _isolated_settings):
    """The fixture case's machine zone is Egypt (UTC+02:00, conftest). An older version saved the
    window's zone as UTC under uba_time_pref, on a 12-hour clock."""
    from config.case_history_manager import write_global_setting
    from uba.uba_bridge import UBABridge
    assert write_global_setting("uba_time_pref", {"zone": "utc", "clock": "12"})
    b = UBABridge(str(artifacts_dir))
    assert json.loads(b.getTimePref()) == {"zone": "machine", "clock": "12"}
    # the views read the window's zone when a request names none: machine time, not UTC
    z = b._view_zone({})
    assert z is not None, "a saved UTC pinned the views"
    assert z.offset_at(datetime(2026, 11, 12, 12)) == 120
    # a request that names UTC still gets UTC, and a zone saved by this version is kept
    assert b._view_zone({"zone": "utc"}) is None
    b.setTimePref(json.dumps({"zone": "utc", "clock": "24"}))
    assert json.loads(UBABridge(str(artifacts_dir)).getTimePref()) == {"zone": "utc", "clock": "24"}
