"""Round UB2, G8 and G10 in UBA: the
browser's own record of who navigated reaches the Behaviour analysis, and a
Chromium Snapshots copy never counts a visit twice.

G8: the parser now keeps `visit_source`, `transition_raw` and
`transition_qualifiers` on browser_history (Artifacts_Collectors/tests/
test_ub2_visit_source.py). UBA reads them into the events it already makes,
so the story can say a visit was the browser's AI agent's (visit_source 6),
an extension's (2), another program's (FROM_API) or typed in the address bar
(typed with FROM_ADDRESS_BAR). Who-drove's verdict from them is round UA2's
(the research's D5); this round passes them on.

G10: databases already parsed hold `Snapshots\\<version>\\<profile>` rows
(another workstation: Edge Profile 2's 914 visits three times; Sentinel's server
materialises the same rows for the engine), and web_history counted each
row, so a day the copies overlap counted two to four times.

THE CONTRACT (Artifacts_Collectors/tests/UB2-TEST-CONTRACT.md, "UBA"):

  uba.engine.extractors.browser.navigation_origin(visit_source,
      transition_raw, transition) -> one of
      "browser_ai" (visit_source 6), "extension" (2), "synced" (0),
      "imported" (3, 4, 5, 7), "program" (the FROM_API bit, 0x08000000),
      "typed" (core "typed" or 1 with FROM_ADDRESS_BAR, 0x02000000), or ""
      (anything else, None and NULLs included) - visit_source first.
  web_history and browser_site_visits: details["origins"], {origin: visits}
      of the event's visits whose origin is not "" (absent or {} when none);
      a database without the three columns still gives its events.
  A visit is counted once (amended at the review, rulings R1 and R2): every
      live row counts, two in one second included; a Snapshots row (its
      source_path or profile a Snapshots copy, or its `snapshot` column set)
      is dropped only where a live row, or a snapshot row already kept, has
      the same browser, sid, user_name, url and visit_time, and is never
      preferred as the evidence. A visit only snapshots hold counts once.

Each test fails on main df9e838.

AMENDED AT ROUND UBX (2026-11-24): keep UBA's words and add UB2's extras;
the test author took ownership. Round UA's
round 12 reached main first: browser_history's `visit_source` is UA's TEXT
word ("agent", "extension", "synced", "browsed", "imported_*") and
Chromium's number moved to `visit_source_raw INTEGER`; the origin is read
from the number (navigation_origin keeps its signature and its answers).
UA's web_history and browser_site_visits split a day's visits by their
`visit_source` (UA's R12-7, locked), so a day of agent, extension and
browsed visits is three events, each with its own `visit_source` detail;
`origins` sits beside UA's details on each, and the day's origins, summed
over its events, are what the one event carried before.
"""

import sqlite3
import types

from uba.engine.extractors import browser as B

ACTOR, EXTENSION, SYNCED = 6, 2, 0
FROM_API, FROM_ADDRESS_BAR = 0x08000000, 0x02000000
CHAIN = 0x30000000
SID = "S-1-5-21-111-222-333-1001"

COLS = ("browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, url TEXT, title TEXT, visit_count "
        "INTEGER, typed_count INTEGER, last_visit_time TEXT, visit_time TEXT, "
        "transition TEXT, from_visit_url TEXT, visit_id INTEGER")
NEW_COLS = ", visit_source TEXT, visit_source_raw INTEGER, " \
           "transition_raw INTEGER, transition_qualifiers TEXT"
# UA's words for Chromium's VisitSource values (round UBX).
WORDS = {0: "synced", 1: "browsed", 2: "extension", 3: "imported_firefox",
         4: "imported_ie", 5: "imported_safari", 6: "agent",
         7: "imported_os_migration"}

LIVE = "C:\\Users\\owner\\AppData\\Local\\Microsoft\\Edge\\User Data\\" \
       "Profile 2\\History"


def snap(version):
    return "C:\\Users\\owner\\AppData\\Local\\Microsoft\\Edge\\User Data\\" \
           "Snapshots\\%s\\Profile 2\\History" % version


class Pool(object):
    def __init__(self, conn):
        self.conn = conn

    def get(self, db):
        return self.conn if db == B.DB else None

    def has_table(self, db, table):
        return db == B.DB and bool(self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone())


class Resolver(object):
    def from_sid(self, sid, label):
        return ("user", "owner", "sid %s (%s)" % (sid, label))

    def from_user_hive(self, label, owner=None):
        return ("user", owner or "", label)

    def from_account_name(self, name, label):
        return ("user", name, label)


def ctx_for(rows, new_columns=True):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE browser_history (%s%s)"
                 % (COLS, NEW_COLS if new_columns else ""))
    for r in rows:
        if not new_columns:
            r = dict((k, v) for k, v in r.items()
                     if k not in ("visit_source", "visit_source_raw",
                                  "transition_raw", "transition_qualifiers"))
        conn.execute("INSERT INTO browser_history (%s) VALUES (%s)" % (
            ", ".join(r), ", ".join("?" * len(r))), list(r.values()))
    return types.SimpleNamespace(pool=Pool(conn), resolver=Resolver(),
                                 session_context=lambda ts: "")


def row(url, t, source_path=LIVE, profile="Profile 2", visit_id=1,
        transition="link", raw=CHAIN, source=1, browser="Edge"):
    return {"browser": browser, "vendor": "chromium", "user_name": "owner",
            "sid": SID, "profile": profile, "source_path": source_path,
            "url": url, "visit_time": t, "transition": transition,
            "visit_id": visit_id, "visit_source": WORDS[source],
            "visit_source_raw": source,
            "transition_raw": raw, "transition_qualifiers": ""}


RULE = {"id": "browser_web_history", "behavior_class": "user",
        "activity": "web_browsing", "severity": "routine"}
AI_RULE = {"id": "browser_visit_ai_chat", "behavior_class": "user",
           "activity": "site_visit", "severity": "routine"}


def test_navigation_origin():
    o = B.navigation_origin
    assert o(ACTOR, CHAIN, "link") == "browser_ai"
    assert o(EXTENSION, CHAIN, "link") == "extension"
    assert o(SYNCED, CHAIN, "link") == "synced"
    for imported in (3, 4, 5, 7):
        assert o(imported, CHAIN, "link") == "imported"
    assert o(1, FROM_API | CHAIN, "link") == "program"
    assert o(None, FROM_API | CHAIN, "link") == "program"
    assert o(1, 1 | FROM_ADDRESS_BAR | CHAIN, "typed") == "typed"
    # visit_source first: the agent's visit is the agent's however started
    assert o(ACTOR, 1 | FROM_ADDRESS_BAR | CHAIN, "typed") == "browser_ai"
    # negatives: a clicked link, typed with no address bar, nothing known
    assert o(1, CHAIN, "link") == ""
    assert o(1, 1 | CHAIN, "typed") == ""
    assert o(None, None, None) == ""
    assert o(None, None, "typed") == ""


def _gemini_day():
    t = "2026-11-11 15:%02d:00"
    return [row("https://gemini-acted.example/a", t % 1, visit_id=1,
                source=ACTOR),
            row("https://gemini-acted.example/b", t % 2, visit_id=2,
                source=ACTOR),
            row("https://ext.example/", t % 3, visit_id=3, source=EXTENSION),
            row("https://prog.example/", t % 4, visit_id=4,
                raw=FROM_API | CHAIN),
            row("https://typed.example/", t % 5, visit_id=5,
                transition="typed", raw=1 | FROM_ADDRESS_BAR | CHAIN),
            row("https://clicked.example/", t % 6, visit_id=6)]


def _summed_origins(events):
    total = {}
    for e in events:
        for origin, n in (e.details.get("origins") or {}).items():
            total[origin] = total.get(origin, 0) + n
    return total


def test_web_history_carries_the_origins():
    events = B.web_history(ctx_for(_gemini_day()), [RULE])
    # UA's R12-7: the day splits by visit_source, one event per source
    by_source = dict((e.details.get("visit_source"), e) for e in events)
    assert sorted(by_source) == ["agent", "browsed", "extension"], \
        [e.details for e in events]
    assert by_source["agent"].details.get("origins") == {"browser_ai": 2}
    assert by_source["extension"].details.get("origins") == {"extension": 1}
    assert by_source["browsed"].details.get("origins") == {
        "program": 1, "typed": 1}
    assert _summed_origins(events) == {
        "browser_ai": 2, "extension": 1, "program": 1, "typed": 1}
    assert sum(e.aggregate_count for e in events) == 6


def test_a_site_visit_carries_its_origin():
    t = "2026-11-11 15:%02d:00"
    rows = [row("https://chatgpt.com/c/%d" % i, t % i, visit_id=i,
                source=ACTOR if i < 3 else 1) for i in range(1, 6)]
    events = B.browser_site_visits(ctx_for(rows), [AI_RULE])
    by_source = dict((e.details.get("visit_source"), e) for e in events)
    assert sorted(by_source) == ["agent", "browsed"], \
        [e.details for e in events]
    assert by_source["agent"].details.get("origins") == {"browser_ai": 2}
    assert not by_source["browsed"].details.get("origins")
    assert _summed_origins(events) == {"browser_ai": 2}


def test_negative_an_older_database_still_gives_its_events():
    events = B.web_history(ctx_for(_gemini_day(), new_columns=False), [RULE])
    assert len(events) == 1
    assert events[0].aggregate_count == 6
    assert not events[0].details.get("origins")


def _with_snapshots(n=914):
    rows = []
    for i in range(n):
        t = "2026-10-22 %02d:%02d:%02d" % (8 + i // 3600, (i // 60) % 60,
                                           i % 60)
        url = "https://edge-p2.example/p%d" % i
        rows.append(row(url, t, visit_id=i + 1))
        for version in ("128.0.2739.79", "129.0.2792.65"):
            rows.append(row(url, t, visit_id=i + 1,
                            source_path=snap(version),
                            profile="Snapshots/%s/Profile 2" % version))
    return rows


def test_a_snapshot_copy_never_counts_a_visit_twice():
    ctx = ctx_for(_with_snapshots())
    events = B.web_history(ctx, [RULE])
    assert len(events) == 1
    ev = events[0]
    assert ev.aggregate_count == 914, ev.aggregate_count
    assert ev.details["visits"] == 914
    assert sum(ev.details["hosts"].values()) == 914
    ids = set(r for ref in ev.evidence for r in ref.rowids)
    live = set(r[0] for r in ctx.pool.conn.execute(
        "SELECT rowid FROM browser_history WHERE source_path = ?", (LIVE,)))
    assert ids <= live, "a Snapshots row was taken as the evidence"


def test_a_snapshot_copy_never_counts_a_site_visit_twice():
    t = "2026-10-22 09:%02d:00"
    rows = []
    for i in range(1, 4):
        rows.append(row("https://chatgpt.com/c/%d" % i, t % i, visit_id=i))
        rows.append(row("https://chatgpt.com/c/%d" % i, t % i, visit_id=i,
                        source_path=snap("128.0.2739.79"),
                        profile="Snapshots/128.0.2739.79/Profile 2"))
    events = B.browser_site_visits(ctx_for(rows), [AI_RULE])
    assert len(events) == 1
    assert events[0].aggregate_count == 3, events[0].aggregate_count


def test_negative_two_real_visits_are_two():
    """The same page visited twice, at two times, is two visits; the same
    page and second in two browsers is a visit in each."""
    rows = [row("https://same.example/", "2026-10-22 09:00:00", visit_id=1),
            row("https://same.example/", "2026-10-22 09:05:00", visit_id=2),
            row("https://same.example/", "2026-10-22 09:00:00", visit_id=7,
                browser="Chrome",
                source_path=LIVE.replace("Microsoft\\Edge", "Google\\Chrome"))]
    events = B.web_history(ctx_for(rows), [RULE])
    assert sorted((e.details["browser"], e.aggregate_count)
                  for e in events) == [("Chrome", 1), ("Edge", 2)]


# ---------------------------------------------------------------------------
# Round UB2's review (the lead's rulings R1 and R2, decisions 3687 and 3696):
# a Snapshots copy is parsed and kept, and left out of counts only where it
# repeats a visit; every LIVE row counts, two visits in one second included.
# The counting is uba.engine.extractors.browser._visits_once(rows): rows are
# dicts with browser, sid, user_name, url, t, source_path and profile (and
# snapshot where the table has it); a live row is never dropped; a snapshot
# row is dropped when a live row, or a snapshot row already kept, has its
# browser, sid, user_name, url and t.


def _d(url, t, source_path=LIVE, profile="Profile 2", visit_id=1):
    return {"rowid": visit_id, "browser": "Edge", "sid": SID,
            "user_name": "owner", "url": url, "t": t,
            "source_path": source_path, "profile": profile,
            "visit_id": visit_id}


def test_two_live_visits_in_one_second_stay_two():
    """Chromium records a page loaded twice in one second as two visits (a
    reload, a second tab); both are the person's and both count."""
    same = ("https://same-second.example/", "2026-10-22 09:00:00")
    kept = B._visits_once([_d(*same, visit_id=1), _d(*same, visit_id=2)])
    assert len(kept) == 2, kept
    rows = [row(same[0], same[1], visit_id=1),
            row(same[0], same[1], visit_id=2)]
    events = B.web_history(ctx_for(rows), [RULE])
    assert [e.aggregate_count for e in events] == [2]


def test_negative_a_snapshot_copy_of_a_live_visit_counts_once():
    same = ("https://same-second.example/", "2026-10-22 09:00:00")
    snap_path = snap("128.0.2739.79")
    kept = B._visits_once([
        _d(*same, visit_id=1),
        _d(*same, visit_id=1, source_path=snap_path,
           profile="Snapshots/128.0.2739.79/Profile 2")])
    assert len(kept) == 1
    assert kept[0]["source_path"] == LIVE, "the snapshot row was kept"


def test_a_visit_only_snapshots_hold_counts_once():
    """The live profile expired it; two snapshot copies still hold it. It is
    a visit, so it counts, once."""
    old = ("https://expired.example/", "2026-04-05 10:00:00")
    kept = B._visits_once([
        _d(*old, source_path=snap(v), profile="Snapshots/%s/Profile 2" % v)
        for v in ("128.0.2739.79", "129.0.2792.65")])
    assert len(kept) == 1
    rows = [row(old[0], old[1], visit_id=7, source_path=snap(v),
                profile="Snapshots/%s/Profile 2" % v)
            for v in ("128.0.2739.79", "129.0.2792.65")]
    events = B.web_history(ctx_for(rows), [RULE])
    assert [e.aggregate_count for e in events] == [1]


def test_live_twins_and_their_snapshot_copies():
    """Two live visits in one second, each copied into a snapshot: two."""
    same = ("https://same-second.example/", "2026-10-22 09:00:00")
    rows = []
    for vid in (1, 2):
        rows.append(row(same[0], same[1], visit_id=vid))
        rows.append(row(same[0], same[1], visit_id=vid,
                        source_path=snap("128.0.2739.79"),
                        profile="Snapshots/128.0.2739.79/Profile 2"))
    events = B.web_history(ctx_for(rows), [RULE])
    assert [e.aggregate_count for e in events] == [2]


# ---------------------------------------------------------------------------
# Round UB2's re-review, finding 2 (the lead's ruling): on a row whose
# `snapshot` is NULL (an older parse) the fallback reads it as a Snapshots
# copy ONLY by Chromium's own layout - `\User Data\Snapshots\<version>\` in
# its source_path, case-insensitive - or by the old profile label
# `Snapshots/...`. A path that merely contains a folder called Snapshots (a
# Windows account named Snapshots, an offline case kept under a folder of
# that name) is a live row: it counts, two visits in one second as two.

USER_SNAPSHOTS = ("C:\\Users\\Snapshots\\AppData\\Local\\Google\\Chrome\\"
                  "User Data\\Default\\History")
CASE_SNAPSHOTS = ("D:\\Cases\\Snapshots\\2026-11-15\\Users\\ops\\AppData\\"
                  "Local\\Google\\Chrome\\User Data\\Default\\History")
CHROMIUM_COPY = ("C:\\Users\\owner\\AppData\\Local\\Google\\Chrome\\"
                 "User Data\\Snapshots\\131.0.6778.86\\Default\\History")


def test_only_chromiums_layout_or_the_old_label_is_a_snapshot():
    is_snap = B._is_snapshot_row
    assert not is_snap({"source_path": USER_SNAPSHOTS, "profile": "Default",
                        "snapshot": None})
    assert not is_snap({"source_path": CASE_SNAPSHOTS, "profile": "Default",
                        "snapshot": None})
    assert not is_snap({"source_path": CASE_SNAPSHOTS.replace("\\", "/"),
                        "profile": "Default", "snapshot": None})
    # negatives: Chromium's own copy, any case, either separator, the label
    assert is_snap({"source_path": CHROMIUM_COPY, "profile": "Default",
                    "snapshot": None})
    assert is_snap({"source_path": CHROMIUM_COPY.upper(), "profile": "",
                    "snapshot": None})
    assert is_snap({"source_path": CHROMIUM_COPY.replace("\\", "/"),
                    "profile": "", "snapshot": None})
    assert is_snap({"source_path": USER_SNAPSHOTS,
                    "profile": "Snapshots/131.0.6778.86/Default",
                    "snapshot": None})
    assert is_snap({"source_path": USER_SNAPSHOTS, "profile": "Default",
                    "snapshot": "131.0.6778.86"})


def test_an_account_named_snapshots_counts_every_visit():
    same = ("https://same-second.example/", "2026-10-22 09:00:00")
    kept = B._visits_once([_d(*same, visit_id=1, source_path=USER_SNAPSHOTS,
                              profile="Default"),
                           _d(*same, visit_id=2, source_path=USER_SNAPSHOTS,
                              profile="Default")])
    assert len(kept) == 2, kept
    rows = [row(same[0], same[1], visit_id=v, source_path=USER_SNAPSHOTS,
                profile="Default", browser="Chrome") for v in (1, 2)]
    events = B.web_history(ctx_for(rows), [RULE])
    assert [e.aggregate_count for e in events] == [2]


def test_an_offline_case_under_a_snapshots_folder_is_not_misread(tmp_path):
    """Parsed through Crow-Eye's own offline chain, then counted by UBA."""
    import os
    import sqlite3 as _sqlite3
    from Artifacts_Collectors.tests import ub2_fixture as fx
    base = tmp_path / "Snapshots" / "case-2026-11-15"
    users = base / "Users"
    user_data = os.path.join(str(users), "ops", "AppData", "Local", "Google",
                             "Chrome", "User Data")
    fx.local_state(user_data)
    fx.preferences(os.path.join(user_data, "Default"))
    t = fx.LAST_CHROMIUM - 3600
    fx.chromium_history(os.path.join(user_data, "Default", "History"), [
        {"url": "https://same-second.example/", "t": t,
         "transition": fx.LINK | fx.CHAIN_START | fx.CHAIN_END},
        {"url": "https://same-second.example/", "t": t,
         "transition": fx.LINK | fx.CHAIN_START | fx.CHAIN_END}])
    out = str(tmp_path / "out")
    _result, sources = fx.parse(str(users), out)
    assert [getattr(s, "snapshot", None) for s in sources
            if s.browser == "Chrome"] == [None]
    stored = fx.rows(out, "SELECT snapshot, source_path FROM browser_history")
    assert len(stored) == 2
    assert all(not r["snapshot"] for r in stored), stored
    conn = _sqlite3.connect(fx.db_path(out))
    conn.row_factory = _sqlite3.Row
    ctx = types.SimpleNamespace(pool=Pool(conn), resolver=Resolver(),
                                session_context=lambda ts: "")
    try:
        events = B.web_history(ctx, [RULE])
    finally:
        conn.close()
    assert [e.aggregate_count for e in events] == [2], \
        [(e.aggregate_count, e.details) for e in events]
