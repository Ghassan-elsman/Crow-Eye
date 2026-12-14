"""Round D152-UBATIME: an app's time, true to the evidence.

A real day tested on 12 Dec 2026 (machine zone UTC+02:00): a video meeting of about 3 hours in
the morning, with a terminal in front most of the day. The SRUM App Timeline showed the meeting
app with microphone input for about 3 h 10 min and well under an hour in front; the Workday showed
the meeting app at 6 min, and the terminal's hourly records read "in the background" in hours it
was in front for half an hour.

The day below is synthetic and shaped like that one (no value is copied from it):
  - SRUM writes the App Timeline about once an hour, often with two rows for one program in one
    write (two instances with their own spans);
  - zoom.exe: a 3-hour call (audio in and out) from 04:12 to 07:23 UTC, mostly behind other
    windows; one write with no time in front at all;
  - wezterm-gui.exe: the terminal in front, a write whose focus row ended 8 minutes before the
    write (the moment the old foreground test looked at);
  - dup.exe: two rows in one write whose focus adds up to more than the hour;
  - player.exe: sound out alone, which is never a call.
Public: it names no part of Crow-Eye Sentinel.
"""

import json
import re
import sqlite3
from datetime import datetime, timedelta

import pytest

from uba.engine import drivers, story_digest, workday, workday_input
from uba.engine.input_windows import CALL_WORDS, InputWindows, record_state, state_of, write_rows
from uba.utils.db_access import DbPool

SID = "S-1-5-21-111-222-333-1001"
DAY = "2026-12-12"
# Egypt's 12 December: 11 Dec 22:00 UTC to 12 Dec 22:00 UTC
LO, HI = "2026-12-11 22:00:00", "2026-12-12 22:00:00"
EGYPT = {"known": True, "offset_minutes": 120, "name": "Egypt Standard Time", "dst": None}

FG, BG = 0x1100102, 0x1100002          # SRUM flags: 0x100 marks the foreground row


def row(app, write, end, span_s, focus=0, kb=0, mouse=0, audio_in=0, audio_out=0, flags=None):
    """One App Timeline row: written at `write`, its stretch ends at `end` and lasted span_s."""
    return {"timestamp": DAY + " " + write if len(write) == 8 else write,
            "end_time": DAY + " " + end if len(end) == 8 else end,
            "span_ms": int(span_s * 1000), "duration_ms": int(span_s * 1000),
            "app_name": app, "app_path": "C:\\Program Files\\X\\" + app,
            "user_sid": SID, "user_name": "analyst",
            "in_focus_s": focus, "user_input_s": kb + mouse, "keyboard_input_s": kb, "mouse_input_s": mouse,
            "audio_in_s": audio_in, "audio_out_s": audio_out, "psm_foreground_s": 0,
            "flags": flags if flags is not None else (FG if focus else BG),
            "timeline_end": 0, "user_input_timeline": 0, "in_focus_timeline": 0, "keyboard_input_timeline": 0}


ROWS = [
    # zoom.exe: in front a little before the call
    row("zoom.exe", "03:23:00", "02:43:00", 480, focus=171, mouse=61),
    # the write of 04:23: the call starts about 04:12 (two instances, 211 + 410 s of microphone)
    row("zoom.exe", "04:23:00", "04:23:00", 3600, audio_in=211, audio_out=210),
    row("zoom.exe", "04:23:00", "04:23:00", 1740, focus=460, mouse=227, audio_in=410, audio_out=412),
    # 05:23: a whole hour of call; the two instances add up past the hour (1661 + 1949)
    row("zoom.exe", "05:23:00", "05:17:00", 1680, focus=1661, kb=19, mouse=13, audio_in=1661, audio_out=1661),
    row("zoom.exe", "05:23:00", "05:23:00", 3600, audio_in=1949, audio_out=1949),
    # 06:23: a whole hour of call, never in front
    row("zoom.exe", "06:23:00", "05:33:00", 480, audio_in=34, audio_out=34),
    row("zoom.exe", "06:23:00", "06:23:00", 3600, audio_in=3578, audio_out=3578),
    # 07:23: a whole hour of call, 13 s in front
    row("zoom.exe", "07:23:00", "07:23:00", 3600, audio_in=3601, audio_out=3601),
    row("zoom.exe", "07:23:00", "07:23:00", 3540, focus=13, mouse=6, audio_in=13, audio_out=13),
    # 08:24: the call ends about 07:23:21
    row("zoom.exe", "08:24:00", "07:24:00", 60, focus=22, mouse=6, audio_in=20, audio_out=20),
    row("zoom.exe", "08:24:00", "08:24:00", 3660, audio_in=1, audio_out=1),

    # wezterm-gui.exe: the terminal in front
    row("wezterm-gui.exe", "2026-12-11 22:23:00", "2026-12-11 22:23:00", 3600, focus=3370),
    row("wezterm-gui.exe", "02:23:00", "02:15:00", 3120, focus=1636, kb=5, mouse=21),
    row("wezterm-gui.exe", "02:23:00", "02:23:00", 2280),
    row("wezterm-gui.exe", "03:23:00", "03:22:00", 3180, focus=1969, kb=453, mouse=213),
    row("wezterm-gui.exe", "03:23:00", "03:23:00", 3600),
    row("wezterm-gui.exe", "04:23:00", "04:17:00", 2400, focus=1077, kb=113, mouse=104),
    row("wezterm-gui.exe", "04:23:00", "04:23:00", 3600),

    # dup.exe: two rows of one write, 3000 + 2000 s in front over one hour
    row("dup.exe", "09:23:00", "09:23:00", 3600, focus=3000, kb=400),
    row("dup.exe", "09:23:00", "09:20:00", 3420, focus=2000, kb=300),

    # player.exe: sound out alone
    row("player.exe", "10:23:00", "10:23:00", 3600, focus=600, mouse=100, audio_out=3500),
]

COLS = list(ROWS[0])


def case(tmp_path, rows=ROWS):
    d = tmp_path / "Target_Artifacts"
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(d / "srum_data.db"))
    conn.execute("CREATE TABLE srum_app_timeline (%s)" % ", ".join(COLS))
    conn.executemany("INSERT INTO srum_app_timeline VALUES (%s)" % ", ".join("?" for _ in COLS),
                     [[r[c] for c in COLS] for r in rows])
    conn.commit()
    conn.close()
    return str(d)


@pytest.fixture
def pool(tmp_path):
    p = DbPool(case(tmp_path))
    yield p
    p.cleanup_thread_connections()
    p.close()


# the figures, worked out by hand from ROWS ---------------------------------------------------
ZOOM_FRONT = 171 + 460 + 1661 + 0 + 13 + 22                  # 2327 s, 38.8 min
ZOOM_CALL = (211 + 410) + 3600 + 3600 + 3600 + (20 + 1)      # each write capped at its hour: 11442 s
# each write once: the longer of its time in front and its call, at most its hour
ZOOM_USED = 171 + max(460, 621) + 3600 + 3600 + 3600 + max(22, 21)    # 11614 s
# the 11 Dec 22:23 UTC write covers 21:23-22:23 UTC: only its last 23 minutes are 12 Dec in Egypt
WEZ_FRONT = 3370 * 23 / 60 + 1636 + 1969 + 1077            # 5973.8 s
ZOOM_ACTIVE = 171 + 460 + 13 + 22                           # 666 s: the 1661 s window had 32 s of input


def program(layer, app):
    return next(p for p in layer["programs"] if p["app"] == app)


# ------------------------------------------------------------------ time in front, in a call
def test_time_in_front_is_the_focus_of_each_write_capped_at_its_hour(pool):
    layer = drivers.input_layer(pool, DAY, LO, HI)
    assert program(layer, "wezterm-gui.exe")["focus_s"] == pytest.approx(WEZ_FRONT)
    assert program(layer, "zoom.exe")["focus_s"] == ZOOM_FRONT
    # two instances of one write never count more than the hour they cover
    dup = program(layer, "dup.exe")
    assert dup["focus_s"] == 3600
    assert dup["active_s"] + dup["idle_s"] == pytest.approx(3600)


def test_a_call_is_use_even_behind_other_windows(pool):
    zoom = program(drivers.input_layer(pool, DAY, LO, HI), "zoom.exe")
    assert zoom["call_s"] == ZOOM_CALL                  # 3 h 11 min in a call
    assert zoom["used_s"] == ZOOM_USED                  # in front or in a call, each hour once
    assert zoom["focus_s"] == ZOOM_FRONT                # in front stays its own figure
    assert ZOOM_USED <= ZOOM_CALL + ZOOM_FRONT          # never both counted for one hour


def test_sound_out_alone_is_playing_sound_never_a_call(pool):
    player = program(drivers.input_layer(pool, DAY, LO, HI), "player.exe")
    assert player["call_s"] == 0
    assert player["sound_s"] == 3500
    assert player["used_s"] == player["focus_s"] == 600     # not counted as use


def test_a_terminal_has_no_call(pool):
    wez = program(drivers.input_layer(pool, DAY, LO, HI), "wezterm-gui.exe")
    assert wez["call_s"] == 0 and wez["used_s"] == pytest.approx(WEZ_FRONT)


# ------------------------------------------------------------------ the Workday
def workday_day(pool, zone, events=()):
    z = workday_input.zone_of({"zone": zone}, EGYPT)
    lo, hi = workday.Zone(z).day_bounds(DAY)
    inp = {"day": DAY, "machine": "PC", "account": "analyst", "zone": z,
           "sessions": [], "locks": [], "events": list(events), "correlation": [], "drift": [],
           "input": workday_input._input(pool, lo, hi, SID), "settings": {"clock": "12"}}
    return workday.build_workday(inp, workday.load_work_kinds({}))


def app_of(w, name):
    return next((a, k) for k in w["kinds"] for a in k["apps"] if a["name"].lower().startswith(name))


def test_the_workday_counts_a_call_and_its_time_in_front_once_per_hour(pool):
    w = workday_day(pool, "machine")
    zoom, kind = app_of(w, "zoom")
    assert zoom["call_seconds"] == ZOOM_CALL
    assert zoom["front_seconds"] == ZOOM_FRONT
    assert zoom["seconds"] == ZOOM_USED                 # the union, each hour at most 60 min
    assert kind["seconds"] >= ZOOM_USED
    line = next(x for x in w["lines"] if x["id"] == "apps")["text"]
    # Time in front's figures (round D152-UBATIME3): active = the windows with keyboard and mouse at
    # least 10% of their focus, 171 + 460 + 13 + 22 = 666 s (the 1661 s window had 32 s of input)
    assert zoom["active_seconds"] == ZOOM_ACTIVE
    assert "Zoom 39 min in front, 11 min active (in a call 3 h 11 min)" in line, line


def test_the_workday_places_the_call_in_the_machines_zone(pool):
    w = workday_day(pool, "machine")
    zoom, _kind = app_of(w, "zoom")
    assert zoom["calls"] == [{"start": "2026-12-12 04:12:39", "end": "2026-12-12 07:23:21",
                              "seconds": ZOOM_CALL}]
    line = next(x for x in w["lines"] if x["id"] == "apps")["text"]
    # 04:12-07:23 UTC is 6:12 AM-9:23 AM in Egypt
    assert "In a call: Zoom from about 6:12 AM to about 9:23 AM." in line, line
    # the work-block strip's row of the kind holds the call
    assert any(zoom["name"] in b["apps"] and b["start"] <= "2026-12-12 04:12:39"
               and b["end"] >= "2026-12-12 07:23:21" for b in w["blocks"]), w["blocks"]
    utc = workday_day(pool, "utc")
    line = next(x for x in utc["lines"] if x["id"] == "apps")["text"]
    assert "In a call: Zoom from about 4:12 AM to about 7:23 AM." in line, line


def test_an_app_without_a_call_keeps_the_workdays_own_measure(pool):
    w = workday_day(pool, "machine")
    wez, kind = app_of(w, "wezterm")
    assert "call_seconds" not in wez and "calls" not in wez
    assert kind["label"] != "AI agent"


def test_the_terminals_time_is_never_the_ai_agents_lane(pool):
    """An AI agent that runs inside the terminal does not make the terminal's time the agent's:
    the terminal's records are the Other lane; only the agent's own session records are the AI
    agent's."""
    events = [
        {"event_id": "e1", "rule_id": "app_foreground_usage", "activity": "app_usage",
         "ts_start": "2026-12-12 03:23:00", "actor_type": "User", "actor_name": "analyst", "actor_sid": SID,
         "app_name": "wezterm-gui", "description": "analyst had a window of 'wezterm-gui' on the session",
         "severity": "routine", "details": {"application": "wezterm-gui"}},
        {"event_id": "e2", "rule_id": "input_activity", "activity": "input",
         "ts_start": "2026-12-12 02:29:00", "actor_type": "User", "actor_name": "analyst", "actor_sid": SID,
         "app_name": "", "description": "analyst used the keyboard or mouse", "severity": "routine",
         "details": {"programs": [{"app": "wezterm-gui.exe", "focus_s": 1969, "keyboard_s": 453}]}},
        {"event_id": "e3", "rule_id": "ai_agent_turn", "activity": "ai_agent_turn",
         "ts_start": "2026-12-12 03:00:00", "actor_type": "User", "actor_name": "analyst", "actor_sid": SID,
         "app_name": "claude", "description": "Claude Code ran a command", "severity": "routine",
         "details": {}},
    ]
    w = workday_day(pool, "machine", events)
    assert w["numbers"]["ai"] == 1
    if "lanes" in w:                                     # the slim edition's two lanes
        assert {x["key"]: x["count"] for x in w["lanes"]} == {"ai": 1, "other": 2}


# ------------------------------------------------------------------ foreground or background
def usage(app, ts):
    return {"event_id": "u", "rule_id": "app_foreground_usage", "activity": "app_usage", "app_name": app,
            "ts_start": DAY + " " + ts, "actor_sid": SID,
            "details_json": json.dumps({"application": app})}


def test_an_hourly_record_is_in_front_when_its_hour_had_focus(pool):
    """The terminal's write of 02:23: its focus row ended at 02:15, the moment 02:23 is covered only
    by its background row and the next hour's: it was in front 27 min of that hour."""
    windows = InputWindows.load(pool)
    state, basis = state_of(usage("wezterm-gui", "02:23:00"), windows)
    assert state == "foreground", basis
    assert "27 min" in basis and "hour" in basis, basis
    assert "computer's own records" not in basis


def test_a_call_behind_other_windows_is_background_and_says_the_call(pool):
    windows = InputWindows.load(pool)
    state, basis = state_of(usage("Zoom", "06:23:00"), windows)
    assert state == "background", basis
    assert "in a call" in basis and "60 min" in basis, basis
    state, basis = state_of(usage("Zoom", "05:23:00"), windows)
    assert state == "foreground", basis


def test_no_app_timeline_row_says_so(pool):
    windows = InputWindows.load(pool)
    state, basis = state_of(usage("notepad", "05:23:00"), windows)
    assert state == ""
    assert "not known" in basis and "App Timeline" in basis, basis


def test_face_time_never_decides_the_foreground(pool):
    """The SRUM usage record's face_time (100-ns units, time a window was on screen) is not focus:
    the label follows the App Timeline whatever face_time says."""
    windows = InputWindows.load(pool)
    row_ = usage("wezterm-gui", "02:23:00")
    row_["details_json"] = json.dumps({"application": "wezterm-gui", "face_s": 0.0})
    assert state_of(row_, windows)[0] == "foreground"
    row_ = usage("Zoom", "06:23:00")
    row_["details_json"] = json.dumps({"application": "Zoom", "face_s": 3600.0})
    assert state_of(row_, windows)[0] == "background"


def test_old_rows_without_audio_or_write_time_still_load(tmp_path):
    """A parse from before the audio columns: no call, and nothing else changes."""
    old = [dict((k, v) for k, v in r.items() if k not in ("audio_in_s", "audio_out_s")) for r in ROWS]
    d = tmp_path / "old" / "Target_Artifacts"
    d.mkdir(parents=True)
    cols = list(old[0])
    conn = sqlite3.connect(str(d / "srum_data.db"))
    conn.execute("CREATE TABLE srum_app_timeline (%s)" % ", ".join(cols))
    conn.executemany("INSERT INTO srum_app_timeline VALUES (%s)" % ", ".join("?" for _ in cols),
                     [[r[c] for c in cols] for r in old])
    conn.commit()
    conn.close()
    p = DbPool(str(d))
    try:
        zoom = program(drivers.input_layer(p, DAY, LO, HI), "zoom.exe")
    finally:
        p.cleanup_thread_connections()
        p.close()
    assert zoom["call_s"] == 0 and zoom["focus_s"] == ZOOM_FRONT


def test_the_hours_of_use_are_pure():
    """workday.hours_of_use: one bucket per write, never past the span its rows cover."""
    t = lambda s: datetime.strptime(DAY + " " + s, "%Y-%m-%d %H:%M:%S")
    rec = t("05:23:00")
    buckets = workday.hours_of_use([
        {"start": t("04:49:00"), "end": t("05:17:00"), "focus": 1661, "call": 1661, "sound": 0, "record": rec},
        {"start": t("04:23:00"), "end": t("05:23:00"), "focus": 0, "call": 1949, "sound": 0, "record": rec}])
    assert len(buckets) == 1
    b = buckets[0]
    assert (b["front"], b["call"], b["used"]) == (1661, 3600, 3600)


# ------------------------------------------------------------------ a write across the day's midnight
# One hour-long write that crosses midnight in the chosen zone, in front and in a call for the
# whole hour: each day keeps only its own half, and the two halves add up to the hour.
ZONES = {
    # zone: (the day's UTC bounds, the next day's UTC bounds, the crossing write's UTC end)
    "machine": (("2026-12-11 22:00:00", "2026-12-12 22:00:00"), ("2026-12-12 22:00:00", "2026-12-13 22:00:00"),
                "2026-12-12 22:30:00"),                           # Egypt, UTC+02:00
    "utc": (("2026-12-12 00:00:00", "2026-12-13 00:00:00"), ("2026-12-13 00:00:00", "2026-12-14 00:00:00"),
            "2026-12-13 00:30:00"),
    "mine": (("2026-12-12 05:00:00", "2026-12-13 05:00:00"), ("2026-12-13 05:00:00", "2026-12-14 05:00:00"),
             "2026-12-13 05:30:00"),                              # a reader at UTC-05:00
}


@pytest.mark.parametrize("zone", sorted(ZONES))
def test_a_write_across_midnight_counts_only_its_share_of_each_day(tmp_path, zone):
    (lo, hi), (lo2, hi2), end = ZONES[zone]
    late = row("zoom.exe", end, end, 3600, focus=3600, mouse=600, audio_in=3600, audio_out=3600)
    p = DbPool(case(tmp_path / zone, [late]))
    try:
        first = program(drivers.input_layer(p, DAY, lo, hi), "zoom.exe")
        second = program(drivers.input_layer(p, "2026-12-13", lo2, hi2), "zoom.exe")
    finally:
        p.cleanup_thread_connections()
        p.close()
    for day in (first, second):
        assert day["focus_s"] == pytest.approx(1800)          # half the hour in front
        assert day["call_s"] == pytest.approx(1800)           # half the hour in a call
        assert day["used_s"] == pytest.approx(1800)           # the union, never past the half
        assert day["active_s"] + day["idle_s"] == pytest.approx(1800)
        assert day["mouse_s"] == pytest.approx(300)
    assert first["focus_s"] + second["focus_s"] == pytest.approx(3600)


# ------------------------------------------------------------------ the day card agrees with Time in front
_CARD = re.compile(r"(?P<app>[^;:]+?) (?:(?P<on>\d+) min active)?(?:, )?"
                   r"(?:(?P<off>\d+) min left open in front, idle)?(?:, )?(?:in a call (?P<mic>\d+) min)?$")


def card_minutes(card):
    """{program: (active, idle, in a call)} in whole minutes, read from the card's "In front" line."""
    (line,) = [ln["text"] for ln in card["lines"] if ln["text"].startswith("In front")]
    out = {}
    for part in line.split(": ", 1)[1].split("; "):
        m = _CARD.match(part)
        assert m, part
        out[m["app"]] = tuple(int(m[k] or 0) for k in ("on", "off", "mic"))
    return out


@pytest.mark.parametrize("zone", ["machine", "utc"])
def test_the_day_card_says_the_same_minutes_as_time_in_front(pool, zone):
    from uba.uba_bridge import UBABridge

    class _Bridge:                       # the bridge's own helper, on this case's pool
        def _on_own_pool(self, fn):
            return fn(pool)

    z = workday.Zone(workday_input.zone_of({"zone": zone}, EGYPT))
    lo, hi = (t.strftime("%Y-%m-%d %H:%M:%S") for t in z.day_bounds(DAY))
    shown = drivers.input_layer(pool, DAY, lo, hi)["programs"]           # what Time in front shows
    front = UBABridge._front_layer(_Bridge(), DAY, z, None)              # what the card is given
    card = card_minutes(story_digest.day_summary([], DAY, zone=z, front_layer=front))
    for p in shown:
        if p["used_s"] >= 60:
            assert card[p["label"]] == (round(p["active_s"] / 60), round(p["idle_s"] / 60),
                                        round(p["call_s"] / 60)), p["label"]
    # the evening before is not the machine's day: its share only
    wez = card["wezterm-gui.exe"]
    assert sum(wez) == round(WEZ_FRONT / 60) if zone == "machine" else sum(wez) == round(
        (1636 + 1969 + 1077) / 60)
    assert card["zoom.exe"][2] == round(ZOOM_CALL / 60)                   # a call is use on the card too


# ------------------------------------------------------------------ review: only a meetings or messaging app is in a call
def _layer(tmp_path, rows, lo=LO, hi=HI, person=""):
    p = DbPool(case(tmp_path, rows))
    try:
        return drivers.input_layer(p, DAY, lo, hi, person=person)
    finally:
        p.cleanup_thread_connections()
        p.close()


def test_a_recorder_that_used_the_microphone_is_never_in_a_call(tmp_path):
    rows = [row("obs64.exe", "%02d:00:00" % h, "%02d:00:00" % h, 3600, audio_in=3599) for h in range(1, 21)]
    rows.append(row("obs64.exe", "09:00:00", "08:40:00", 1200, focus=600, mouse=60))
    obs = program(_layer(tmp_path, rows), "obs64.exe")
    assert obs["call_s"] == 0
    assert obs["mic_s"] == pytest.approx(20 * 3599)          # shown: used the microphone
    assert obs["used_s"] == obs["focus_s"] == 600             # never counted as use
    zoom = program(_layer(tmp_path / "z", ROWS), "zoom.exe")
    assert zoom["call_s"] == ZOOM_CALL and zoom["mic_s"] == 0  # a meetings app keeps its call


def _workday(inp):
    w = workday.build_workday(inp, workday.load_work_kinds({}))
    return {ln["id"]: ln["text"] for ln in w["lines"]}, w


def test_the_workday_counts_a_recorder_as_using_the_microphone_only_while_signed_in():
    inp = {"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0},
           "input": [{"app": "obs64.exe", "start": DAY + " %02d:00:00" % h, "end": DAY + " %02d:59:59" % h,
                      "keyboard_s": 0, "mouse_s": 0, "focus_s": 0, "audio_in_s": 3599, "audio_out_s": 0,
                      "record": DAY + " %02d:59:59" % h} for h in range(24)]
           + [{"app": "code.exe", "start": DAY + " 09:00:00", "end": DAY + " 09:59:59", "keyboard_s": 900,
               "mouse_s": 300, "focus_s": 3000, "record": DAY + " 09:59:59"}],
           "sessions": [{"account": "u", "start": DAY + " 08:55:00", "end": DAY + " 10:10:00"}],
           "locks": [], "events": []}
    lines, w = _workday(inp)
    assert "in a call" not in lines["apps"].lower() and "obs64" not in lines["hours"]
    assert "Used the microphone, not counted as work time: obs64 1 h 15 min." in lines["apps"], lines["apps"]
    assert w["microphone"] == [{"name": "obs64", "seconds": pytest.approx(75 * 60, abs=2)}]
    assert not [a for k in w["kinds"] for a in k["apps"] if a["name"] == "obs64"]


def test_a_call_counts_only_while_signed_in_and_unlocked():
    inp = {"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0},
           "input": [{"app": "zoom.exe", "start": DAY + " 10:00:00", "end": DAY + " 11:00:00", "keyboard_s": 0,
                      "mouse_s": 0, "focus_s": 0, "audio_in_s": 3600, "audio_out_s": 3600,
                      "record": DAY + " 11:00:00"},
                     {"app": "code.exe", "start": DAY + " 09:00:00", "end": DAY + " 10:00:00", "keyboard_s": 900,
                      "mouse_s": 300, "focus_s": 3000, "record": DAY + " 10:00:00"}],
           "sessions": [{"account": "u", "start": DAY + " 08:55:00", "end": DAY + " 12:00:00"}],
           "locks": [{"ts": DAY + " 10:30:00", "kind": "lock"}, {"ts": DAY + " 10:45:00", "kind": "unlock"}],
           "events": []}
    _lines, w = _workday(inp)
    zoom = next(a for k in w["kinds"] for a in k["apps"] if a["name"] == "Zoom")
    assert zoom["call_seconds"] == pytest.approx(45 * 60)       # the locked quarter hour is no call
    no_session = dict(inp, sessions=[], locks=[])                # no sign-in recorded: nothing is cut
    _lines, w = _workday(no_session)
    assert next(a for k in w["kinds"] for a in k["apps"] if a["name"] == "Zoom")["call_seconds"] == 3600


def _hourly(app, stamp, sid=SID, **details):
    return {"rule_id": "app_foreground_usage", "activity": "app_usage", "app_name": app,
            "ts_start": stamp, "actor_sid": sid, "details": dict({"application": app}, **details)}


def W(app, record, end, span_s, focus=0.0, audio_in=0.0, path=None):
    from uba.engine import input_windows as iw
    end = datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
    return {"rowid": 1, "end": end, "start": end - timedelta(seconds=span_s),
            "record": datetime.strptime(record, "%Y-%m-%d %H:%M:%S") if record else None,
            "audio_in": audio_in, "audio_out": 0.0, "app": app.lower(), "app_label": app,
            "app_path": path or ("C:\\X\\" + app), "family": iw._family(path or ""), "sid": SID, "user": "u",
            "focus": focus, "input": 0.0, "keyboard": 0.0, "mouse": 0.0, "runs": [], "keyboard_runs": [],
            "fg": focus > 0, "focus_end": None, "focus_bits": 0, "focus_runs": []}


def test_an_hourly_record_of_a_recorder_says_it_used_the_microphone():
    ws = InputWindows([W("obs64.exe", "2026-12-12 10:00:00", "2026-12-12 10:00:00", 3600, audio_in=3500)])
    state, basis = state_of(_hourly("obs64.exe", "2026-12-12 10:00:00"), ws)
    assert state == "background" and "used the microphone for 58 min" in basis, basis
    assert CALL_WORDS not in basis


# ------------------------------------------------------------------ review: a Store app's write
def test_a_store_apps_record_finds_its_program_among_that_writes_rows():
    pkg = ("C:\\Program Files\\WindowsApps\\Microsoft.WindowsTerminal_1.21.3231.0_x64__8wekyb3d8bbwe\\"
           "WindowsTerminal.exe")
    # its row ended 30 min before the write: no row covers the stamp's moment
    ws = InputWindows([W("WindowsTerminal.exe", "2026-12-12 10:00:00", "2026-12-12 09:30:00", 1800,
                         focus=1500, path=pkg)])
    state, basis = state_of(_hourly("Microsoft.WindowsTerminal_8wekyb3d8bbwe", "2026-12-12 10:00:00"), ws)
    assert state == "foreground" and "25 min" in basis, basis


# ------------------------------------------------------------------ review: the hour is never more than 60 min
def test_an_hourly_record_never_claims_more_than_its_hour():
    ws = InputWindows([W("b.exe", "2026-12-12 %02d:10:00" % h, "2026-12-12 %02d:10:00" % h, 3600, focus=3500)
                       for h in (10, 11, 12)])
    state, basis = record_state("b.exe", SID, datetime(2026, 12, 12, 11, 0, 0), ws)
    # no write at 11:00: the rows of 10:00-11:00, each for its part of that hour
    assert state == "foreground" and "58 min" in basis, basis
    old = InputWindows([W("b.exe", None, "2026-12-12 %02d:30:00" % h, 3600, focus=3500) for h in (10, 11)])
    _state, basis = record_state("b.exe", SID, datetime(2026, 12, 12, 11, 0, 0), old)
    assert int(re.search(r"for (\d+) min", basis).group(1)) <= 60, basis


@pytest.mark.parametrize("record", ["2026-12-12 09:58:40", "2026-12-12 10:02:20"])
def test_a_write_within_the_slack_two_minutes_away_is_found(record):
    """85 s either side of the stamp falls two minutes away: the write's own rows, never the hour's."""
    stamp = datetime(2026, 12, 12, 10, 0, 5) if record < "2026-12-12 10" else datetime(2026, 12, 12, 10, 0, 55)
    w = W("a.exe", record, record, 3600, focus=1200)
    assert write_rows("a.exe", stamp, InputWindows([w])) == [w]


# ------------------------------------------------------------------ review: no App Timeline, no clock times
def test_a_case_with_no_app_timeline_says_nothing_of_a_program():
    assert state_of(_hourly("zoom.exe", "2026-12-12 10:00:00"), InputWindows([])) == ("", "")


def test_a_stored_basis_names_no_clock_time(pool):
    windows = InputWindows.load(pool)
    for app, ts in (("wezterm-gui", "02:23:00"), ("Zoom", "06:23:00"), ("Zoom", "05:23:00"),
                    ("notepad", "05:23:00")):
        _state, basis = state_of(usage(app, ts), windows)
        assert basis and not re.search(r"\b\d{2}:\d{2}\b", basis), basis


# ------------------------------------------------------------------ review: the day card
def test_a_call_with_no_time_in_front_has_its_own_line_on_the_day_card():
    front = [{"app": "zoom.exe", "label": "Zoom.exe", "focus_s": 10, "active_s": 0, "idle_s": 10,
              "call_s": 11442, "used_s": 11442},
             {"app": "code.exe", "label": "Code.exe", "focus_s": 3000, "active_s": 3000, "idle_s": 0,
              "call_s": 0, "used_s": 3000}]
    texts = [ln["text"] for ln in story_digest.day_summary([], DAY, front_layer=front)["lines"]]
    (in_front,) = [t for t in texts if t.startswith("In front")]
    (in_call,) = [t for t in texts if t.startswith("In a call")]
    assert "Zoom" not in in_front and "Code.exe 50 min active" in in_front
    assert in_call == "In a call, its window not in front: Zoom.exe 191 min"


def _bridge_stub(pool, zone, rows=()):
    from uba.uba_bridge import UBABridge
    import threading

    class _Store:
        lock = threading.Lock()

        def events_for_day(self, day):
            return [r for r in rows if r["ts_start"][:10] == day]

    class _Stub:
        engine = type("E", (), {"store": _Store()})()
        _parse = staticmethod(UBABridge._parse)
        _dumps = UBABridge._dumps
        _front_layer = UBABridge._front_layer
        _day_summary = UBABridge._day_summary
        _person_sid = UBABridge._person_sid
        _day_rows = UBABridge._day_rows
        getDaySummary = UBABridge.getDaySummary

        def _ensure_ready(self):
            return True

        def _view_zone(self, request):
            return zone

        def _on_own_pool(self, fn):
            return fn(pool)
    return _Stub()


def test_a_card_for_one_person_reads_that_persons_time_in_front(pool):
    z = workday.Zone(workday_input.zone_of({"zone": "machine"}, EGYPT))
    b = _bridge_stub(pool, z)
    mine = b._front_layer(DAY, z, SID)
    assert mine and {p["app"] for p in mine} >= {"zoom.exe", "wezterm-gui.exe"}
    assert b._front_layer(DAY, z, "analyst") == mine                       # by the account's name too
    assert b._front_layer(DAY, z, "S-1-5-21-9-9-9-1002") is None          # no row of that account: fall back


def test_the_card_reads_time_in_front_outside_the_store_lock_and_once(pool, monkeypatch):
    z = workday.Zone(workday_input.zone_of({"zone": "machine"}, EGYPT))
    b = _bridge_stub(pool, z)
    held, real = [], drivers.input_layer

    def watched(*a, **k):
        held.append(b.engine.store.lock.locked())
        return real(*a, **k)
    monkeypatch.setattr(drivers, "input_layer", watched)
    first = json.loads(b.getDaySummary(json.dumps({"day": DAY})))
    again = json.loads(b.getDaySummary(json.dumps({"day": DAY})))
    assert held == [False]                       # read once, and never under the store's lock
    assert first == again and any(ln["text"].startswith("In front") for ln in first["lines"])


# ------------------------------------------------------------------ review: a frozen build's stored analysis
def test_a_frozen_build_folds_its_own_build_into_the_stamp(tmp_path):
    from uba.engine import persisted_store as ps
    exe = tmp_path / "CrowEye.exe"
    exe.write_bytes(b"x" * 10)
    first = ps.build_fingerprint(str(exe), frozen=True)
    assert first and ps.build_fingerprint(str(exe), frozen=False) == ""
    exe.write_bytes(b"x" * 11)                   # a new build
    assert ps.build_fingerprint(str(exe), frozen=True) != first
    assert ps.FORMAT_VERSION == 7                # the layout itself is unchanged


# ------------------------------------------------------------------ re-review: the overrides decide a call everywhere
def test_an_app_added_to_messaging_is_in_a_call_everywhere(tmp_path, monkeypatch):
    """L1: the administrator adds a program to Messaging: Time in front, the hourly label, the day
    card and the Workday all count its microphone input as a call, and a change is read at once."""
    overrides = {"apps": []}
    sig = [1]
    monkeypatch.setattr(workday_input, "read_overrides", lambda: json.loads(json.dumps(overrides)))
    monkeypatch.setattr(workday_input, "_settings_sig", lambda: sig[0])
    monkeypatch.setattr(workday_input, "_KEPT", [None, None, 0.0])
    monkeypatch.setattr(workday_input, "CHECK_SECONDS", 0.0)
    rows = [row("ringer.exe", "10:00:00", "10:00:00", 3600, audio_in=3000)]
    assert program(_layer(tmp_path / "a", rows), "ringer.exe")["call_s"] == 0      # shipped kinds: no call
    overrides["apps"] = [{"name": "Ringer", "kind": "messaging", "programs": ["ringer.exe"]}]
    sig[0] = 2                                                                      # the settings file changed
    ringer = program(_layer(tmp_path / "b", rows), "ringer.exe")
    assert ringer["call_s"] == 3000 and ringer["mic_s"] == 0
    ws = InputWindows([W("ringer.exe", "2026-12-12 10:00:00", "2026-12-12 10:00:00", 3600, audio_in=3000)])
    _state, basis = state_of(_hourly("ringer.exe", "2026-12-12 10:00:00"), ws)
    assert CALL_WORDS in basis, basis
    card = story_digest.day_summary([], DAY, front_layer=[dict(ringer, label="ringer.exe")])
    assert any(ln["text"].startswith("In a call") and "ringer.exe 50 min" in ln["text"] for ln in card["lines"])
    inp = {"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0}, "sessions": [], "locks": [],
           "events": [], "input": [{"app": "ringer.exe", "start": DAY + " 09:00:00", "end": DAY + " 10:00:00",
                                    "focus_s": 0, "audio_in_s": 3000, "record": DAY + " 10:00:00"}]}
    w = workday.build_workday(inp, workday.load_work_kinds(workday_input.current_overrides()))
    assert next(a for k in w["kinds"] for a in k["apps"] if a["name"] == "Ringer")["call_seconds"] == 3000


# ------------------------------------------------------------------ re-review: a call broken by a lock
def test_a_call_broken_by_a_lock_is_two_calls_at_their_own_times():
    inp = {"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0},
           "input": [{"app": "zoom.exe", "start": DAY + " 10:00:00", "end": DAY + " 11:00:00", "focus_s": 0,
                      "audio_in_s": 3600, "record": DAY + " 11:00:00"},
                     {"app": "code.exe", "start": DAY + " 09:00:00", "end": DAY + " 10:00:00", "keyboard_s": 900,
                      "mouse_s": 300, "focus_s": 3000, "record": DAY + " 10:00:00"}],
           "sessions": [{"account": "u", "start": DAY + " 08:55:00", "end": DAY + " 12:00:00"}],
           "locks": [{"ts": DAY + " 10:30:00", "kind": "lock"}, {"ts": DAY + " 10:45:00", "kind": "unlock"}],
           "events": []}
    lines, w = _workday(inp)
    zoom = next(a for k in w["kinds"] for a in k["apps"] if a["name"] == "Zoom")
    assert [(c["start"][11:16], c["end"][11:16], c["seconds"]) for c in zoom["calls"]] == [
        ("10:00", "10:30", 1800.0), ("10:45", "11:00", 900.0)]
    assert zoom["call_seconds"] == pytest.approx(45 * 60)
    assert "Zoom from about 10:00 AM to about 10:30 AM; Zoom from about 10:45 AM to about 11:00 AM" in lines["apps"]
    meet = [(b["start"][11:16], b["end"][11:16]) for b in w["blocks"] if b["kind"] == "meetings"]
    assert meet == [("10:00", "10:30"), ("10:45", "11:00")]


# ------------------------------------------------------------------ re-review: the day card's cache
def test_the_day_cards_cache_is_locked_and_follows_the_wal_file(pool, monkeypatch):
    import threading
    from uba import uba_bridge
    assert isinstance(uba_bridge._FRONT_LOCK, type(threading.Lock()))
    z = workday.Zone(workday_input.zone_of({"zone": "machine"}, EGYPT))
    b = _bridge_stub(pool, z)
    calls, real = [], drivers.input_layer
    monkeypatch.setattr(drivers, "input_layer", lambda *a, **k: calls.append(1) or real(*a, **k))
    wal = [None]
    sig = uba_bridge._file_sig
    monkeypatch.setattr(uba_bridge, "_file_sig", lambda p: wal[0] if str(p).endswith("-wal") else sig(p))
    b._front_layer(DAY, z, None)
    b._front_layer(DAY, z, None)
    assert len(calls) == 1
    wal[0] = (4096, 1)                           # a write sits in the -wal file, the main file unchanged
    b._front_layer(DAY, z, None)
    assert len(calls) == 2
    # many threads over a full cache: never a KeyError from two evicting the same day
    b._front_cache = {("old", i): None for i in range(uba_bridge.FRONT_CACHE_MAX)}
    errors = []

    def one(i):
        try:
            # eight spellings of the one account: each a key of its own, each with an answer
            got.append(b._front_layer(DAY, z, NAMES[i]))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    got = []
    NAMES = ["analyst", "Analyst", "DESKTOP-1\\analyst", "CORP\\Analyst", "analyst@corp", ".\\analyst",
             "ANALYST", "desktop-1/analyst"]
    ts = [threading.Thread(target=one, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors and len(b._front_cache) <= uba_bridge.FRONT_CACHE_MAX
    assert len(got) == 8 and all(g is not None for g in got)


# ------------------------------------------------------------------ re-review: one person's card
def test_a_person_by_domain_name_matches_and_no_row_falls_back(tmp_path, pool):
    lay = _layer(tmp_path / "a", ROWS, person="DESKTOP-1\\Analyst")  # the rows' account is "analyst"
    assert lay["available"] and {p["app"] for p in lay["programs"]} >= {"zoom.exe", "wezterm-gui.exe"}
    assert _layer(tmp_path / "b", ROWS, person="analyst@corp")["available"]
    none = _layer(tmp_path / "c", ROWS, person="someone-else")
    assert none["available"] is False and none["programs"] == []
    z = workday.Zone(workday_input.zone_of({"zone": "machine"}, EGYPT))
    assert _bridge_stub(pool, z)._front_layer(DAY, z, "someone-else") is None     # the card keeps its rows


# ------------------------------------------------------------------ re-review 2: a call's pieces and a call inside a lock
def _zoom_day(windows, pauses):
    inp = {"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0}, "input": windows,
           "sessions": [{"account": "u", "start": DAY + " 07:00:00", "end": DAY + " 13:00:00", "pauses": pauses}],
           "locks": [], "events": []}
    w = workday.build_workday(inp)
    return next(a for k in w["kinds"] for a in k["apps"] if a["name"] == "Zoom")


def _zoom(h, call):
    return {"app": "zoom.exe", "start": DAY + " %02d:00:00" % h, "end": DAY + " %02d:59:59" % h, "focus_s": 0,
            "audio_in_s": call, "record": DAY + " %02d:59:59" % h}


def _locked(a, b):
    return [{"start": DAY + " " + a, "end": DAY + " " + b, "kind": "locked"}]


@pytest.mark.parametrize("windows, lock", [
    ([_zoom(8, 1800)], ("08:40:00", "08:59:59")),                       # a half-hour call, the lock ends the hour
    ([_zoom(9, 600)], ("09:00:00", "09:55:00")),                        # a 10-min call, most of its hour locked
    ([_zoom(8, 1200), _zoom(9, 3599), _zoom(10, 300)], ("08:00:00", "08:50:00")),
    ([_zoom(8, 3599), _zoom(9, 3599), _zoom(10, 3599)], ("09:00:00", "09:30:00")),
])
def test_a_calls_pieces_never_claim_more_than_they_span_or_the_call(windows, lock):
    """The pieces only say where the call was: each at most its own length, all together at most
    the call counted (less where the placement is shorter than the call)."""
    zoom = _zoom_day(windows, _locked(*lock))
    assert zoom["call_seconds"] > 0
    for c in zoom["calls"]:
        span = (datetime.strptime(c["end"], "%Y-%m-%d %H:%M:%S")
                - datetime.strptime(c["start"], "%Y-%m-%d %H:%M:%S")).total_seconds()
        assert c["seconds"] <= span + 0.5, c
    assert sum(c["seconds"] for c in zoom["calls"]) <= zoom["call_seconds"] + 0.5
    for c in zoom["calls"]:                                             # no piece inside the lock
        assert not (DAY + " " + lock[0] < c["start"] < DAY + " " + lock[1]), c


def test_a_piece_shorter_than_the_call_is_capped_at_its_length():
    # a half-hour call placed 08:29:59-08:59:59, the lock from 08:40 ends the hour: 10 min of the
    # 20 min counted fall in the piece left, 08:29:59-08:40, which is only 10 min long
    zoom = _zoom_day([_zoom(8, 1800)], _locked("08:40:00", "08:59:59"))
    assert zoom["call_seconds"] == pytest.approx(1200, abs=1)
    (piece,) = zoom["calls"]
    assert (piece["start"][11:16], piece["end"][11:16]) == ("08:29", "08:40")
    assert piece["seconds"] == pytest.approx(601, abs=1)          # its own length, not the 20 min


def test_a_call_placed_wholly_inside_a_lock_keeps_its_place_and_figures():
    # 10 min of microphone in the hour to 10:00, placed 09:49-09:59; locked 09:30-10:30, so half its
    # hour is signed in and unlocked: the call is 5 min, still listed, at its placed time
    zoom = _zoom_day([_zoom(9, 600)], _locked("09:30:00", "10:30:00"))
    assert zoom["call_seconds"] == pytest.approx(300, abs=0.5)
    assert [(c["start"][11:16], c["end"][11:16]) for c in zoom["calls"]] == [("09:49", "09:59")]
    assert sum(c["seconds"] for c in zoom["calls"]) == pytest.approx(300, abs=0.5)


# ------------------------------------------------------------------ re-review 2: the overrides in the store's stamp
def test_the_work_kind_overrides_are_in_the_stored_analysis_stamp(tmp_path, monkeypatch):
    from uba.engine import persisted_store as ps
    overrides = {"apps": []}
    monkeypatch.setattr(workday_input, "current_overrides", lambda: overrides)
    plain = ps.compute_stamp(str(tmp_path), {"rules": []})
    assert "work_kinds_hash" not in plain                     # none: a store with none is never rebuilt for it
    overrides["apps"] = [{"name": "Ringer", "kind": "messaging", "programs": ["ringer.exe"]}]
    edited = ps.compute_stamp(str(tmp_path), {"rules": []})
    assert edited["work_kinds_hash"] and not ps.stamp_matches(plain, edited)
    assert "work_kinds_hash" in ps.stamp_differences(plain, edited)
    assert ps.FORMAT_VERSION == 7


# ------------------------------------------------------------------ re-review 2: a person named by name
def test_a_card_for_a_person_by_name_reads_time_in_front_by_their_sid(pool):
    z = workday.Zone(workday_input.zone_of({"zone": "machine"}, EGYPT))
    # the store names the person "Pat"; the App Timeline names the account "analyst": the SID joins them
    rows = [{"event_id": "p", "rule_id": "file_opened", "activity": "file_opened", "behavior_class": "user",
             "ts_start": DAY + " 08:00:00", "actor_type": "User", "actor_name": "Pat", "actor_sid": SID,
             "severity": "routine", "description": "Pat opened a file", "details_json": "{}"}]
    b = _bridge_stub(pool, z, rows)
    assert b._person_sid(DAY, z, "Pat") == SID
    card = json.loads(b.getDaySummary(json.dumps({"day": DAY, "person": "Pat"})))
    (line,) = [ln["text"] for ln in card["lines"] if ln["text"].startswith("In front")]
    assert "wezterm-gui.exe" in line, line
    two = rows + [dict(rows[0], event_id="q", actor_sid="S-1-5-21-9-9-9-1002")]
    assert _bridge_stub(pool, z, two)._person_sid(DAY, z, "Pat") is None    # two accounts of that name: no SID


# ------------------------------------------------------------------ round D152-UBATIME3: ruling B, F3, F4, F5, F2
def test_the_workday_shows_time_in_fronts_own_figures_for_every_app(pool):
    """Ruling B: each app's front_seconds and active_seconds are exactly Time in front's, for the
    same day and zone; its work time (seconds) and the work-time headline are unchanged."""
    w = workday_day(pool, "machine")
    layer = {p["app"]: p for p in drivers.input_layer(pool, DAY, LO, HI)["programs"]}
    listed = [a for k in w["kinds"] for a in k["apps"]]
    assert {a["name"] for a in listed} >= {"Zoom", "wezterm-gui", "dup", "player"}
    for a in listed:
        progs = [layer[p.lower() + ".exe"] for p in a["programs"]]
        assert a["front_seconds"] == pytest.approx(sum(p["focus_s"] for p in progs), abs=0.1), a
        assert a["active_seconds"] == pytest.approx(sum(p["active_s"] for p in progs), abs=0.1), a
    wez, _k = app_of(w, "wezterm")
    assert wez["front_seconds"] == pytest.approx(WEZ_FRONT, abs=0.1)     # never cut to the work time
    assert wez["seconds"] < wez["front_seconds"]                          # the work time stays its own
    dup, _k = app_of(w, "dup")
    assert dup["front_seconds"] == 3600                                   # two instances, one hour
    line = next(x for x in w["lines"] if x["id"] == "apps")["text"]
    assert "dup 1 h in front, 1 h active" in line, line
    assert "idle" not in line.lower()


def _bare(inp_windows, **kw):
    return dict({"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0},
                 "input": inp_windows, "sessions": [], "locks": [], "events": []}, **kw)


def _win(app, a, b, focus=0.0, kb=0.0, mouse=0.0, **kw):
    return dict({"app": app, "start": DAY + " " + a, "end": DAY + " " + b, "focus_s": focus,
                 "keyboard_s": kb, "mouse_s": mouse}, **kw)


def test_an_app_only_in_front_is_listed_by_its_time_in_front_and_its_kind_stays_work_time():
    lines, w = _workday(_bare([_win("chrome.exe", "09:00:00", "09:05:00", focus=300),
                               _win("code.exe", "10:00:00", "10:30:00", focus=1800, kb=900, mouse=300)]))
    chrome, kind = next((a, k) for k in w["kinds"] for a in k["apps"] if a["name"] == "Chrome")
    assert (chrome["seconds"], chrome["front_seconds"], chrome["active_seconds"]) == (0.0, 300.0, 0.0)
    assert kind["seconds"] == 0.0                     # the kind's seconds stay work time
    assert "Chrome 5 min in front, not active" in lines["apps"], lines["apps"]
    assert "idle" not in lines["apps"].lower()
    # the headline is unchanged: 1200 s of input in a 30 min window leaves a 10 min gap, so only the input
    assert w["hours"]["worked_seconds"] == 1200


def test_an_app_under_half_a_minute_is_not_listed_and_helpers_never_are():
    lines, w = _workday(_bare([_win("grammarly.desktop.exe", "09:00:00", "09:01:00", focus=20),
                               _win("applicationframehost.exe", "09:01:00", "09:10:00", focus=500),
                               _win("code.exe", "10:00:00", "10:30:00", focus=1800, kb=900, mouse=300)]))
    names = [a["name"].lower() for k in w["kinds"] for a in k["apps"]]
    assert names == ["visual studio code"], names
    # a helper is never listed as an app; the line names the largest it
    # leaves out, after "Not listed as apps" (round D152-UBA6A review, #7)
    listed, _sep, left_out = lines["apps"].lower().partition("not listed as apps:")
    assert "grammarly" not in lines["apps"].lower() and "applicationframehost" not in listed
    assert "applicationframehost 8 min" in left_out, lines["apps"]


def test_input_with_no_focus_is_never_time_in_front():
    """F5: a window with keyboard and mouse and no focus adds work time, never time in front."""
    _lines, w = _workday(_bare([_win("chrome.exe", "09:00:00", "09:10:00", kb=300, mouse=200)]))
    assert w["hours"]["worked_seconds"] > 0
    assert w["kinds"] == []


@pytest.mark.parametrize("label, named", [("C:\\Games\\Rockstar\\Launcher.exe", "Launcher"),
                                          ("Launcher.exe", "Launcher"),
                                          ("C:\\Users\\u\\AppData\\Local\\Programs\\Opera\\launcher.exe", "Opera")])
def test_a_generic_program_name_is_the_listed_app_only_where_its_path_says_so(label, named):
    _lines, w = _workday(_bare([_win("launcher.exe", "09:00:00", "09:10:00", focus=600, mouse=100,
                                     label=label)]))
    assert [a["name"] for k in w["kinds"] for a in k["apps"]] == [named]
    # a name of its own stays the listed app
    _lines, w = _workday(_bare([_win("opera.exe", "09:00:00", "09:10:00", focus=600, mouse=100)]))
    assert [a["name"] for k in w["kinds"] for a in k["apps"]] == ["Opera"]


def test_the_workdays_active_test_is_time_in_fronts():
    from uba.engine import input_windows
    assert workday.ACTIVE_SHARE == input_windows.ACTIVE_SHARE
    for kb, mouse, total, focus in [(0, 0, 0, 600), (30, 30, 60, 600), (30, 29, 59, 600), (0, 0, 70, 600),
                                    (5, 0, 5, 0), (0, 0, 0, 0), (100, 0, 100, 3600)]:
        w = {"keyboard": kb, "mouse": mouse, "input": total, "focus": focus}
        assert workday.window_active(kb, mouse, total, focus) == input_windows.active(w), w


def test_the_workday_input_carries_the_input_total_and_the_account(pool):
    lo, hi = workday.Zone(workday_input.zone_of({"zone": "machine"}, EGYPT)).day_bounds(DAY)
    rows = workday_input._input(pool, lo, hi, SID)
    zoom = next(r for r in rows if r["app"] == "zoom.exe" and r["focus_s"] == 460)
    assert zoom["input_s"] == 227 and zoom["sid"] == SID


def test_the_uba_windows_one_zone_starts_at_machine_time_and_an_old_utc_never_pins_it(tmp_path):
    """F2: one zone for the whole UBA window, machine time by default; a UTC saved by an older
    version under the old key is not read (its clock is kept), and a choice made now is kept."""
    from config.case_history_manager import read_global_setting, write_global_setting
    from uba.uba_bridge import OLD_TIME_PREF_KEY, TIME_PREF_KEY, UBABridge
    b = UBABridge(str(tmp_path))
    assert json.loads(b.getTimePref()) == {"zone": "machine", "clock": "24"}
    write_global_setting(OLD_TIME_PREF_KEY, {"zone": "utc", "clock": "12"})
    assert json.loads(b.getTimePref()) == {"zone": "machine", "clock": "12"}
    assert json.loads(b.setTimePref(json.dumps({"zone": "utc", "clock": "24"})))["saved"] is True
    assert json.loads(UBABridge(str(tmp_path)).getTimePref()) == {"zone": "utc", "clock": "24"}
    assert read_global_setting(TIME_PREF_KEY) == {"zone": "utc", "clock": "24"}
    assert TIME_PREF_KEY != OLD_TIME_PREF_KEY


# ------------------------------------------------------------------ round D152-UBATIME3: when Time in front's call was
def test_time_in_front_says_when_the_call_was_as_the_workday_places_it(pool):
    """Time in front's Zoom row carries its calls, placed by the Workday's own call_spans: with no
    sitting recorded nothing is cut, so the two views name the same times."""
    zoom = program(drivers.input_layer(pool, DAY, LO, HI), "zoom.exe")
    assert zoom["calls"] == [{"start": "2026-12-12 04:12:39", "end": "2026-12-12 07:23:21", "seconds": ZOOM_CALL}]
    wd_zoom, _kind = app_of(workday_day(pool, "machine"), "zoom")
    assert zoom["calls"] == wd_zoom["calls"]
    # a program with no call has none
    assert program(drivers.input_layer(pool, DAY, LO, HI), "wezterm-gui.exe")["calls"] == []


def test_time_in_fronts_calls_apart_are_listed_apart():
    """Two calls with an hour between them are two ranges, each at its own write's end less its call."""
    from datetime import datetime as dt

    def win(a, b, call):
        return {"start": dt.strptime(DAY + " " + a, "%Y-%m-%d %H:%M"), "end": dt.strptime(DAY + " " + b, "%Y-%m-%d %H:%M"),
                "focus": 0.0, "call": call, "mic": 0.0, "sound": 0.0, "record": None, "sid": SID}
    p = {"active_s": 0.0, "idle_s": 0.0,
         "_windows": [win("08:00", "09:00", 1800.0), win("11:00", "12:00", 600.0), win("09:00", "10:00", 0.0)]}
    drivers._hours_of_use(p)
    assert p["calls"] == [{"start": DAY + " 08:30:00", "end": DAY + " 09:00:00", "seconds": 1800.0},
                          {"start": DAY + " 11:50:00", "end": DAY + " 12:00:00", "seconds": 600.0}]
    assert p["call_s"] == pytest.approx(2400.0)


# ------------------------------------------------------------------ review M1: several accounts
SID2 = "S-1-5-21-111-222-333-1002"


def _two_accounts(tmp_path):
    """A shared machine: a second account ran the terminal too, and two rows carry no SID, one with
    the analyst's name and one with the other account's."""
    rows = ROWS + [dict(r, user_sid=SID2, user_name="other") for r in ROWS if r["app_name"] == "wezterm-gui.exe"]
    rows += [dict(row("solo.exe", "09:23:00", "09:23:00", 600, focus=500, kb=100), user_sid=""),
             dict(row("stray.exe", "09:23:00", "09:23:00", 600, focus=400, kb=100), user_sid="",
                  user_name="other")]
    return DbPool(case(tmp_path, rows))


def _workday_of(p, sid, name):
    z = workday_input.zone_of({"zone": "machine"}, EGYPT)
    lo, hi = workday.Zone(z).day_bounds(DAY)
    inp = {"day": DAY, "machine": "PC", "account": name, "zone": z, "sessions": [], "locks": [], "events": [],
           "correlation": [], "drift": [], "input": workday_input._input(p, lo, hi, sid, name),
           "settings": {"clock": "12"}}
    return workday.build_workday(inp, workday.load_work_kinds({}))


def test_time_in_front_for_the_workdays_account_gives_the_workdays_figures(tmp_path):
    p = _two_accounts(tmp_path)
    try:
        w = _workday_of(p, SID, "analyst")
        everyone = {x["app"]: x for x in drivers.input_layer(p, DAY, LO, HI)["programs"]}
        # every account: the terminal twice over, and both rows with no SID
        assert everyone["wezterm-gui.exe"]["focus_s"] == pytest.approx(2 * WEZ_FRONT, abs=0.2)
        assert {"solo.exe", "stray.exe"} <= set(everyone)
        # the account by its SID (any case) or its name (with or without a domain): the Workday's rows
        for person in (SID, SID.lower(), "analyst", "PC\\Analyst"):
            layer = drivers.input_layer(p, DAY, LO, HI, person=person)
            mine = {x["app"]: x for x in layer["programs"]}
            assert mine["wezterm-gui.exe"]["focus_s"] == pytest.approx(WEZ_FRONT, abs=0.1), person
            assert "solo.exe" in mine and "stray.exe" not in mine, person
            assert layer["accounts"] == ["analyst"]
            for k in w["kinds"]:
                for a in k["apps"]:
                    progs = [mine.get(x.lower() + ".exe") for x in a["programs"]]
                    assert sum(x["focus_s"] for x in progs if x) == pytest.approx(a["front_seconds"], abs=0.11), a
                    assert sum(x["active_s"] for x in progs if x) == pytest.approx(a["active_seconds"], abs=0.11), a
        listed = {x.lower() for k in w["kinds"] for a in k["apps"] for x in a["programs"]}
        assert "solo" in listed and "stray" not in listed
        # the other account's Workday is its own
        other = _workday_of(p, SID2.lower(), "other")
        wez = next(a for k in other["kinds"] for a in k["apps"] if "wezterm-gui" in a["programs"])
        assert wez["front_seconds"] == pytest.approx(WEZ_FRONT, abs=0.1)
    finally:
        p.cleanup_thread_connections()
        p.close()


def test_the_bridge_reads_time_in_front_for_the_person_asked(tmp_path):
    from uba.uba_bridge import UBABridge
    p = _two_accounts(tmp_path)

    class _Stub:
        _parse = staticmethod(UBABridge._parse)
        _dumps = UBABridge._dumps
        getInputLayer = UBABridge.getInputLayer

        def _on_own_pool(self, fn):
            return fn(p)
    try:
        ask = lambda **k: {x["app"]: x for x in json.loads(_Stub().getInputLayer(json.dumps(dict(
            {"day": DAY, "start": LO, "end": HI}, **k))))["programs"]}
        assert ask()["wezterm-gui.exe"]["focus_s"] == pytest.approx(2 * WEZ_FRONT, abs=0.2)
        assert ask(person=SID)["wezterm-gui.exe"]["focus_s"] == pytest.approx(WEZ_FRONT, abs=0.1)
        assert ask(person="other")["wezterm-gui.exe"]["focus_s"] == pytest.approx(WEZ_FRONT, abs=0.1)
    finally:
        p.cleanup_thread_connections()
        p.close()


@pytest.mark.parametrize("sid,user,asked_sid,asked_name,mine", [
    ("S-1-5-21-1-1001", "analyst", "s-1-5-21-1-1001", "", True),        # a SID in any case
    ("S-1-5-21-1-1002", "analyst", "S-1-5-21-1-1001", "analyst", False),  # another SID, whatever its name
    ("", "PC\\Analyst", "S-1-5-21-1-1001", "analyst", True),             # no SID: by the account's name
    ("", "other", "S-1-5-21-1-1001", "analyst", False),
    ("", "analyst", "S-1-5-21-1-1001", "", False),                       # no SID and no name to match
    ("S-1-5-21-1-1002", "other", "", "", True),                          # no account asked: every row
    ("S-1-5-21-1-1002", "other", "other", "", True),                     # a name asked as the person
])
def test_one_rule_says_whose_row_it_is(sid, user, asked_sid, asked_name, mine):
    assert workday_input.same_account(sid, user, asked_sid, asked_name) is mine


# ------------------------------------------------------------------ review L3: the reader's own zone on a daylight-saving day
def test_the_readers_zone_changes_within_the_day_as_time_in_front_reads_it():
    """New York's 8 March 2026: 05:00 UTC is midnight at UTC-05:00; at 07:00 UTC (2 AM) the clock
    moves to UTC-04:00, so the day ends at 04:00 UTC the next day: 23 hours."""
    z = workday.Zone(workday_input.zone_of({"zone": "mine", "offset_minutes": -300,
                                            "offset_changes": [{"at": "2026-03-08 07:00:00", "minutes": -240}]}, {}))
    lo, hi = z.day_bounds("2026-03-08")
    assert (str(lo), str(hi)) == ("2026-03-08 05:00:00", "2026-03-09 04:00:00")
    assert workday.clock_words(z.local(datetime(2026, 3, 8, 6, 30))) == "1:30 AM"
    assert workday.clock_words(z.local(datetime(2026, 3, 8, 14, 0))) == "10:00 AM"
    assert z.words(datetime(2026, 3, 8, 14, 0)) == "your time, UTC-04:00"
    # a fixed offset, as before, when the page sends no change
    flat = workday.Zone(workday_input.zone_of({"zone": "mine", "offset_minutes": 330}, {}))
    assert str(flat.day_bounds("2026-03-08")[0]) == "2026-03-07 18:30:00"


# ------------------------------------------------------------------ review L5: the files' programs
def test_the_files_list_names_a_generic_launcher_by_its_own_name():
    day = workday._Day({"day": DAY, "account": "u", "zone": {"known": True, "offset_minutes": 0}},
                       workday.load_work_kinds({}), None)
    # the work kinds list launcher.exe as an app; in a folder that does not name it, it is itself
    assert day.idx.classify("launcher.exe")["app"] != "launcher"
    assert workday._listed_app(day.idx, "C:\\Games\\Foo\\launcher.exe", ["C:\\Games\\Foo\\launcher.exe"]) == "launcher"
    opera = "C:\\Users\\u\\AppData\\Local\\Programs\\Opera\\launcher.exe"
    assert workday._listed_app(day.idx, opera, [opera]) == day.idx.classify(opera)["app"]


# ------------------------------------------------------------------ re-review N1, L1, L2: the person asked, read alike
class _Eng:
    """An engine with only its profiles (engine.users()), no store."""

    def __init__(self, users):
        self._u = users

    def users(self):
        return self._u


def _views(p, users, person):
    """(Workday rows' apps, Workday, Time in front's programs) for a person, each view resolving
    them as it does: the Workday's _account / resolve_person, Time in front through the bridge's
    account."""
    eng = _Eng(users)
    name, sids = workday_input.resolve_person(workday_input.profile_users(eng), person)
    w = _workday_of(p, sids, name)
    layer = drivers.input_layer(p, DAY, LO, HI, person, account={"name": name, "sids": sids})
    return w, layer


def _front_of(w, program):
    return sum(a["front_seconds"] for k in w["kinds"] for a in k["apps"] if program in a["programs"])


def _listed(w):
    return {x.lower() for k in w["kinds"] for a in k["apps"] for x in a["programs"]}


@pytest.mark.parametrize("users,person", [
    ([{"sid": SID, "username": "analyst"}], SID2),                                           # no profile
    ([{"sid": SID, "username": "analyst"}, {"sid": SID2, "username": "other"}], SID2.lower()),  # lower case
    ([{"sid": SID, "username": "analyst"}], SID2.lower()),                                   # both
])
def test_a_sid_asked_is_that_sid_never_every_account(tmp_path, users, person):
    """A SID with no profile (a deleted user) or sent in lower case is still that one account: its
    terminal once, the row with no SID that carries its name, and nobody else's."""
    p = _two_accounts(tmp_path)
    try:
        name, sid = workday_input._account(_Eng(users), person, "", "")
        assert sid.lower() == SID2.lower()
        w, layer = _views(p, users, person)
        mine = {x["app"]: x for x in layer["programs"]}
        assert _front_of(w, "wezterm-gui") == pytest.approx(WEZ_FRONT, abs=0.1)
        assert mine["wezterm-gui.exe"]["focus_s"] == pytest.approx(WEZ_FRONT, abs=0.1)
        assert "stray" in _listed(w) and "stray.exe" in mine            # the other account's row with no SID
        assert not {"zoom", "solo"} & _listed(w) and not {"zoom.exe", "solo.exe"} & set(mine)
        assert layer["account_count"] == 1
    finally:
        p.cleanup_thread_connections()
        p.close()


def test_a_name_two_profiles_share_is_both_in_both_views(tmp_path):
    rows = ROWS + [dict(r, user_sid=SID2, user_name="PC2\\analyst") for r in ROWS
                   if r["app_name"] == "wezterm-gui.exe"]
    p = DbPool(case(tmp_path, rows))
    users = [{"sid": SID, "username": "analyst"}, {"sid": SID2, "username": "Analyst"}]
    try:
        assert workday_input.resolve_person({u["sid"]: u["username"] for u in users}, "analyst") == (
            "analyst", sorted([SID, SID2]))
        w, layer = _views(p, users, "analyst")
        assert _front_of(w, "wezterm-gui") == pytest.approx(2 * WEZ_FRONT, abs=0.2)
        assert {x["app"]: x for x in layer["programs"]}["wezterm-gui.exe"]["focus_s"] == pytest.approx(
            2 * WEZ_FRONT, abs=0.2)
        assert layer["account_count"] == 2
        z = workday_input.zone_of({"zone": "machine"}, EGYPT)
        lo, hi = workday.Zone(z).day_bounds(DAY)
        rows_in = workday_input._input(p, lo, hi, sorted([SID, SID2]), "analyst")
        assert workday_input.account_count(sorted([SID, SID2]), rows_in) == 2
    finally:
        p.cleanup_thread_connections()
        p.close()


def test_a_sids_rows_with_no_name_take_the_profiles_name_in_both_views(tmp_path):
    """The account's rows carry no user name; a row with no SID carries the profile's name: both
    views count it (the name falls back to the profile's)."""
    rows = [dict(r, user_name="") for r in ROWS]
    rows += [dict(row("solo.exe", "09:23:00", "09:23:00", 600, focus=500, kb=100), user_sid="", user_name="analyst")]
    p = DbPool(case(tmp_path, rows))
    users = [{"sid": SID, "username": "analyst"}]
    try:
        w, layer = _views(p, users, SID)
        assert "solo" in _listed(w)
        assert "solo.exe" in {x["app"] for x in layer["programs"]}
    finally:
        p.cleanup_thread_connections()
        p.close()


def test_the_bridge_reads_a_profileless_sid_for_both_views(tmp_path):
    """Through the bridge on an engine run: no profile names either SID, so the second account is a
    SID only the records know. Asked in lower case, the Workday and Time in front read that one
    account, the same minutes."""
    from uba.engine.behavior_engine import BehaviorEngine
    from uba.uba_bridge import UBABridge
    from PyQt5.QtWidgets import QApplication
    QApplication.instance() or QApplication(["ubatime3"])
    day = DAY
    other = "S-1-5-21-9-9-9-1002"
    bob = dict(user_sid=other, user_name="bob")
    folder = case(tmp_path, [row("wezterm-gui.exe", "11:00:00", "11:00:00", 3600, focus=3000, kb=600, mouse=900),
                             dict(row("wezterm-gui.exe", "12:00:00", "12:00:00", 3600, focus=1200, kb=300), **bob),
                             dict(row("brave.exe", "13:00:00", "13:00:00", 3600, focus=900, kb=100, mouse=200),
                                  **bob)])
    eng = BehaviorEngine(folder)
    eng.run()
    bridge = UBABridge(folder)
    bridge.engine = eng
    bridge._analysis_done = True
    try:
        assert other not in {u["sid"] for u in eng.users()}
        w = json.loads(bridge.getWorkday(json.dumps({"day": day, "zone": "utc", "clock": "24",
                                                     "person": other.lower()})))
        layer = json.loads(bridge.getInputLayer(json.dumps({"day": day, "person": other.lower()})))
    finally:
        try:
            eng.store.conn.close()
        except Exception:
            pass
    front = {x["app"]: x["focus_s"] for x in layer["programs"]}
    assert front == {"wezterm-gui.exe": 1200.0, "brave.exe": 900.0}
    wd = {p: a["front_seconds"] for k in w["kinds"] for a in k["apps"] for p in a["programs"]}
    assert wd == {"wezterm-gui": 1200.0, "brave": 900.0}, wd
    assert w["account_sid"].lower() == other.lower() and w["account_count"] == 1
    assert w["account"] in ("bob", "")


# ------------------------------------------------------------------ re-review L3: the reader's offsets checked
@pytest.mark.parametrize("req", [
    {"offset_minutes": float("nan")}, {"offset_minutes": float("inf")}, {"offset_minutes": 1081},
    {"offset_minutes": -2000}, {"offset_minutes": "x"}, {},
    {"offset_minutes": 60, "offset_changes": [{"at": "2026-03-29 01:00:00", "minutes": float("nan")}]},
    {"offset_minutes": 60, "offset_changes": [{"at": "not a time", "minutes": 120}]},
    {"offset_minutes": 60, "offset_changes": [{"at": "2026-03-29 01:00:00", "minutes": 5000}]},
    {"offset_minutes": 60, "offset_changes": "x"},
    {"offset_minutes": 60, "offset_changes": [{"at": "2026-03-29 01:00:00", "minutes": 120}] * 5},
])
def test_a_readers_offset_that_is_not_one_reads_the_machines_zone(req):
    z = workday_input.zone_of(dict(req, zone="mine"), EGYPT)
    assert z["kind"] == "machine" and z["offset_minutes"] == 120, z


def test_a_readers_offsets_within_bounds_are_kept():
    z = workday_input.zone_of({"zone": "mine", "offset_minutes": -1080,
                               "offset_changes": [{"at": "2026-03-29 01:00:00", "minutes": 1080}]}, EGYPT)
    assert z == {"kind": "mine", "known": True, "offset_minutes": -1080.0,
                 "changes": [{"at": "2026-03-29 01:00:00", "minutes": 1080.0}]}


def test_rows_with_parts_of_a_second_count_the_same_in_both_views(tmp_path):
    """A row's start is its end less its span in milliseconds, so it can hold part of a second; the
    Workday's input carries whole seconds. Both views read whole seconds: the same figures to the
    tenth of a second (a real case was 4 s apart over a day before)."""
    # SRUM gives a focus up to its whole-second span: here 3600 s in a 3599.6 s stretch
    rows = [row("wezterm-gui.exe", "%02d:23:00" % h, "%02d:22:59" % h, 3599.6, focus=3600, kb=50, mouse=40)
            for h in range(1, 9)]
    rows += [row("brave.exe", "%02d:23:00" % h, "%02d:23:00" % h, 1200.7, focus=1201, kb=300) for h in range(9, 12)]
    p = DbPool(case(tmp_path, rows))
    try:
        w = _workday_of(p, SID, "analyst")
        layer = {x["app"]: x for x in drivers.input_layer(p, DAY, LO, HI, SID)["programs"]}
        for prog in ("wezterm-gui", "brave"):
            a = next(a for k in w["kinds"] for a in k["apps"] if prog in a["programs"])
            assert layer[prog + ".exe"]["focus_s"] == pytest.approx(a["front_seconds"], abs=0.051), prog
            assert layer[prog + ".exe"]["active_s"] == pytest.approx(a["active_seconds"], abs=0.051), prog
    finally:
        p.cleanup_thread_connections()
        p.close()


# ------------------------------------------------------------------ final review L1, L2: whose sign-ins and locks
@pytest.mark.parametrize("session,name,sids,mine", [
    ({"username": "analyst", "sid": SID.lower()}, "", [SID], True),             # by SID, any case
    ({"username": "analyst", "sid": SID2}, "analyst", [SID], False),            # another SID, whatever its name
    ({"username": "analyst"}, "", ["S-1-5-21-111-222-333-1003"], False),  # SIDs, no name: never all
    ({"username": "DESKTOP\\Analyst"}, "analyst", [SID], True),                 # no SID: by the name, domain-free
    ({"username": "PC\\analyst", "sid": ""}, "Analyst", [], True),
    ({"username": "other"}, "analyst", [], False),
    ({"username": "other", "sid": SID2}, "", [], True),                         # no account asked: every one
])
def test_a_session_is_the_accounts_by_its_sid_else_its_domain_free_name(session, name, sids, mine):
    assert workday_input.session_is_mine(session, name, sids) is mine


class _Sessions:
    def __init__(self, listed):
        self.listed = listed

    def to_list(self):
        return self.listed


class _Store:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE events (event_id, ts_start, ts_end, actor_sid, actor_name, actor_type)")


class _CaseEng:
    """An engine with its profiles, its sign-in sessions and an empty store."""
    host = "PC"

    def __init__(self, users, sessions):
        self.resolver = type("R", (), {"known_users": users})()
        self.sessions = _Sessions(sessions)
        self.store = _Store()

    def _failed_logons_before(self, *a):
        return 0


SESSIONS = [{"username": "DESKTOP\\analyst", "sid": "", "start_ts": DAY + " 01:00:00", "end_ts": DAY + " 12:00:00",
             "pauses": [], "locks": [{"ts": DAY + " 05:30:00", "kind": "lock"}, {"ts": DAY + " 06:30:00", "kind": "unlock"}]},
            {"username": "other", "sid": SID2, "start_ts": DAY + " 13:00:00", "end_ts": DAY + " 20:00:00",
             "pauses": [], "locks": [{"ts": DAY + " 15:00:00", "kind": "lock"}]}]


def _day_input(tmp_path, users, person):
    rows = ROWS + [dict(r, user_sid="S-1-5-21-111-222-333-1003", user_name="") for r in ROWS
                   if r["app_name"] == "wezterm-gui.exe"]
    art = case(tmp_path, rows)
    p = DbPool(art)
    try:
        return workday_input.build_day_input(_CaseEng(users, SESSIONS), p, art,
                                             {"day": DAY, "zone": "machine", "person": person}, EGYPT)
    finally:
        p.cleanup_thread_connections()
        p.close()


def test_a_sid_no_record_names_gets_no_other_accounts_sign_ins_or_locks(tmp_path):
    """A SID with no profile, no event and rows that carry no user name: the Workday reads its
    rows, and no one else's sign-ins or locks; the panel names it by its SID."""
    sid3 = "S-1-5-21-111-222-333-1003"
    inp = _day_input(tmp_path, {SID: "analyst", SID2: "other"}, sid3)
    assert inp["account"] == "" and inp["account_sid"] == sid3
    assert inp["sessions"] == [] and inp["locks"] == []
    assert {r["sid"] for r in inp["input"]} == {sid3}


def test_a_profiles_sign_ins_match_its_name_with_or_without_a_domain(tmp_path):
    """The session says DESKTOP\\analyst, the profile analyst: the Workday keeps its sign-in and its
    lock, and never the other account's."""
    inp = _day_input(tmp_path, {SID: "analyst", SID2: "other"}, SID)
    assert [s["account"] for s in inp["sessions"]] == ["DESKTOP\\analyst"]
    assert inp["locks"] == [{"ts": DAY + " 05:30:00", "kind": "lock"}, {"ts": DAY + " 06:30:00", "kind": "unlock"}]
    other = _day_input(tmp_path / "o", {SID: "analyst", SID2: "other"}, SID2.lower())
    assert [s["account"] for s in other["sessions"]] == ["other"]
    assert other["locks"] == [{"ts": DAY + " 15:00:00", "kind": "lock"}]
