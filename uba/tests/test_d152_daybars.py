"""Round D152-DAYBARS (Crow-Eye desktop 0.15.2), the Python half: the Workday day card's words.

The day card's text is the engine's (uba/engine/workday.py: seconds_words, duration_words and
_app_words); the window's app bars (react-uba WorkdayPanel.jsx AppBars) must say the same words.
uba/tests/fixtures/d152_daybars_words.json holds the engine's words at the boundaries and the
card text of every app of workday_public_day.json and of six synthetic apps; this module keeps
that table equal to workday.py, and react-uba/test/daybars.test.mjs holds the window to it.

Locked before any fix on 2026-12-14 by the round's test author, by
uba/tests/D152-DAYBARS-LOCK.sha256; the terms are uba/tests/D152-DAYBARS-TEST-CONTRACT.md.
A locked test changes only through its test author. Synthetic data only.

Run alone, from Crow-Eye/: python -m pytest uba/tests/test_d152_daybars.py
"""

import json
import os

import pytest

from uba.engine import workday

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "fixtures", "d152_daybars_words.json"), encoding="utf-8") as _fh:
    TABLE = json.load(_fh)
with open(os.path.join(HERE, "fixtures", "workday_public_day.json"), encoding="utf-8") as _fh:
    PUBLIC_DAY = json.load(_fh)

BOUNDARIES = [0, 0.4, 0.5, 1.5, 2.5, 29.5, 30, 31, 59.4, 59.5, 60, 89.9, 90, 3599.6, 11460]
PROBE_HEAD = "Probe 1 h in front, "


def _active_words(seconds):
    """_app_words' own active phrase for an app an hour in front ('2 s active', 'not active')."""
    text = workday._app_words({"name": "Probe", "front_seconds": 3600.0, "active_seconds": seconds})
    assert text.startswith(PROBE_HEAD), text
    return text[len(PROBE_HEAD):]


def test_1_the_table_holds_every_boundary_once():
    assert [row["seconds"] for row in TABLE["words"]] == BOUNDARIES


@pytest.mark.parametrize("row", TABLE["words"], ids=lambda r: str(r["seconds"]))
def test_1_the_table_says_what_workday_py_says(row):
    s = row["seconds"]
    assert workday.seconds_words(s) == row["seconds_words"], s
    assert workday.duration_words(s) == row["duration_words"], s
    assert _active_words(s) == row["active_words"], s


def test_1_the_table_keeps_pythons_rounding():
    """The table is the engine's, half to even and all: what the window must mirror."""
    by = {row["seconds"]: row for row in TABLE["words"]}
    assert by[2.5]["seconds_words"] == "2 s" and by[1.5]["seconds_words"] == "2 s"
    assert by[0.5]["active_words"] == "not active" and by[1.5]["active_words"] == "2 s active"
    assert by[29.5]["active_words"] == "30 s active"
    assert by[31]["seconds_words"] == "31 s" and by[59.4]["seconds_words"] == "59 s"
    assert by[89.9]["seconds_words"] == "2 min" and by[89.9]["duration_words"] == "1 min"


def test_2_every_card_text_is_app_words():
    for card in TABLE["cards"]:
        assert workday._app_words(card["app"]) == card["text"], card["app"]["name"]


def test_2_the_cards_hold_every_app_of_the_public_day():
    public = [(k["id"], a) for k in PUBLIC_DAY["expected"]["kinds"] for a in k["apps"]]
    held = [(c["kind"], c["app"]) for c in TABLE["cards"] if c["from"] == "workday_public_day.json"]
    assert public and held == public


def test_2_the_synthetic_cards_are_the_rounds_shapes():
    texts = {c["app"]["name"]: c["text"] for c in TABLE["cards"] if c["from"] == "synthetic"}
    assert texts["REDlauncher"] == "REDlauncher 31 s in front, not active"
    assert texts["Settings"] == "Settings 39 min in front, 2 s active"
    assert texts["Zoom"] == "Zoom 39 min in front, 12 min active (in a call 3 h 11 min)"
    for c in TABLE["cards"]:
        a = c["app"]
        # every card names the app's time in front (an app under APP_MIN_SECONDS in front with a
        # call reads "in a call" only, a shape this round does not pin)
        assert (a.get("front_seconds") or 0) >= workday.APP_MIN_SECONDS, a["name"]
