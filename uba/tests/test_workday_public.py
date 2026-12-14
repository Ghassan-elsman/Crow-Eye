"""The Workday on a public synthetic day (round D152-SLIM2, M3).

A test author's file, locked by uba/tests/D152-SLIM-LOCK.sha256; the terms are the "SLIM2 (12-11)"
section of uba/tests/D152-SLIM-TEST-CONTRACT.md. Public: it names no Sentinel-only part, so the
public repository keeps it.

fixtures/workday_public_day.json is a synthetic morning: an analyst signs in at 8:26 AM machine
time (UTC+02:00) and works in Word and Chrome until 11:39 AM. `expected` is the slim edition's
answer. The day itself (its hours, sessions, kinds of work and the text of its first two lines) is
the same in both editions; only the lanes and their numbers differ, and those are the editions'
own (the slim edition's are pinned by round D152-SLIM's R tests).

Round UA's locked Workday test and its real-day fixture stay with Crow-Eye Sentinel.
"""

import copy
import json
import os

from uba.engine import workday

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "workday_public_day.json")
# The parts of the answer that do not depend on who did the work
SAME_IN_BOTH = ("day", "date_words", "machine", "account", "zone", "bounds", "hours", "sessions", "kinds",
                "not_work", "blocks", "web", "files", "worth_a_look")


def fixture():
    with open(FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)


def line(w, lid):
    return next(x for x in w["lines"] if x["id"] == lid)


def test_the_public_day_gives_its_expected_day():
    doc = fixture()
    w = workday.build_workday(copy.deepcopy(doc["input"]))
    for key in SAME_IN_BOTH:
        assert w[key] == doc["expected"][key], key
    for lid in ("hours", "apps"):
        assert line(w, lid) == line(doc["expected"], lid), lid


def test_the_public_day_reads_as_a_working_morning():
    w = workday.build_workday(fixture()["input"])
    hours = line(w, "hours")["text"]
    # Re-taken 2026-12-13 by round D152-UBAFACTS's test author: a sign-in is the person's act, so the
    # first activity is the 8:26 AM sign-in, before the first input at 8:31 AM
    assert hours.startswith("Actual work time: 51 min. First activity at 8:26 AM, last at 11:39 AM.")
    assert "Signed in at 8:26 AM" in hours
    # Re-taken 2026-12-13 by round D152-UBATIME3's test author (ruling B): the apps line
    # gives Time in front's own figures. Word: focus 3500 + 500 = 4000 s in front (each write under
    # its span), both writes' keyboard and mouse >= 10% of focus, so 4000 s active; Chrome: 2500 s,
    # 1000 >= 250, active. The work time (33 and 16 min) stays in `seconds` and the headline.
    assert line(w, "apps")["text"] == ("Time in each app: Documents: Word 1 h 7 min in front, 1 h 7 min active. "
                                       "Web: Chrome 42 min in front, 42 min active.")
    assert w["zone"]["words"] == "computer time, Egypt, UTC+02:00"
    assert w["date_words"].startswith("Thursday 12 November")
    assert len(w["sessions"]) == 1 and w["sessions"][0]["open"]
    assert w["worth_a_look"] == []
