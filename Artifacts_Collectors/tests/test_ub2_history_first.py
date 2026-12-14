"""Round UB2, G2: the browser's HISTORY is
parsed first, as a piece of its own, and the heavy cache and storage after.

THE CASE (one real workstation): the
agent's browser child peaked at 1,535 MB of its 1,536 MB budget on profile 7
of 12 (Edge Default, 24,308 history rows and 1.65 M IndexedDB rows on the
server) and was ended; the agent dropped the whole segment, so the six Chrome
profiles already parsed were thrown away with it, and no history reached the
server after 11-11 (the server held 26,779 Chromium and 1,298 Firefox rows).
Browser_Claw parses every profile's history, cookies, cache, IndexedDB and
storage one profile at a time, so a stop anywhere loses all of it.

THE CONTRACT (Artifacts_Collectors/tests/UB2-TEST-CONTRACT.md, G2):

  Browser_Claw.PARTS = ("history", "heavy")
  Browser_Claw.HEAVY_STEPS   the step labels of the heavy part (the label
                             `_parse_one_profile`'s run() gives each parser):
                             cache, service_worker, local_storage, indexeddb,
                             extension_storage (Chromium and Electron) and
                             cache, storage_idb, localstorage (Gecko); never
                             history or places
  Browser_Claw.HEAVY_TABLES  the tables only the heavy part writes:
                             browser_cache, browser_indexeddb,
                             browser_local_storage, browser_service_worker,
                             browser_extension_storage, browser_files; never
                             a history, download or bookmark table
  parse_browser_data(..., part=None)
      part="history": every profile, every parser that is not heavy, and no
                      heavy parser at all;
      part="heavy":   every profile's heavy parsers and nothing else;
      part=None:      both, as the desktop always did, with EVERY profile's
                      history part parsed and committed before the first
                      heavy parser starts;
      any other value raises ValueError before anything is written.
      The result carries "part" (the value given) and "profiles", one entry
      ({"browser", "user_name", "profile"}) per profile the call parsed.
  The parsers stay called through the module's own names (as
  `_parse_one_profile` calls them today), so a test can stand in for one.

Each test fails on main df9e838: parse_browser_data takes no `part`, and the
history of profile 8 is parsed after the heavy parsers of profiles 1 to 7.
"""

import sqlite3

import pytest

from Artifacts_Collectors.tests import ub2_fixture as fx
from Artifacts_Collectors.tests.ub2_fixture import BC

HEAVY_CHROMIUM = ("_parse_chromium_cache", "_parse_chromium_service_worker",
                  "_parse_chromium_localstorage", "_parse_chromium_indexeddb",
                  "_parse_chromium_extension_storage")
HEAVY_GECKO = ("_parse_gecko_cache", "_parse_gecko_storage_idb",
               "_parse_gecko_localstorage")
HISTORY_FUNCS = ("_parse_chromium_history", "_parse_gecko_places")


class Calls(object):
    """Stands in for the heavy parsers (each writes one IndexedDB row so a
    test can see where heavy rows land) and wraps the history parsers, in
    call order: [(kind, function, browser, profile)]."""

    def __init__(self, monkeypatch, on_heavy=None):
        self.seen = []
        self.on_heavy = on_heavy
        for name in HEAVY_CHROMIUM + HEAVY_GECKO:
            monkeypatch.setattr(BC, name, self._heavy(name))
        for name in HISTORY_FUNCS:
            monkeypatch.setattr(BC, name, self._history(name,
                                                         getattr(BC, name)))

    def _heavy(self, name):
        def stand_in(ps, writer, now, *rest):
            self.seen.append(("heavy", name, ps.browser, ps.profile))
            if self.on_heavy is not None:
                self.on_heavy(name, ps)
            prov = BC._prov_tuple(ps, ps.root_dir, now)
            writer.add("browser_indexeddb", BC._PROV_COLS + [
                "origin", "database_name", "object_store", "key"],
                [prov + ("https://heavy.example", "db", name,
                         "%s|%s" % (ps.profile, name))])
        return stand_in

    def _history(self, name, original):
        def wrapped(ps, *rest):
            self.seen.append(("history", name, ps.browser, ps.profile))
            return original(ps, *rest)
        return wrapped

    def kinds(self, kind):
        return [c for c in self.seen if c[0] == kind]


@pytest.fixture
def reception(tmp_path):
    return str(fx.reception(str(tmp_path / "evidence"))), str(tmp_path / "out")


def test_the_parts_are_named_as_data():
    assert tuple(BC.PARTS) == ("history", "heavy")
    steps = set(BC.HEAVY_STEPS)
    assert {"cache", "service_worker", "local_storage", "indexeddb",
            "extension_storage", "storage_idb", "localstorage"} <= steps
    assert not steps & {"history", "places", "cookies", "sessions",
                        "bookmarks", "top_sites"}, steps
    tables = set(BC.HEAVY_TABLES)
    assert {"browser_cache", "browser_indexeddb", "browser_local_storage",
            "browser_service_worker", "browser_extension_storage",
            "browser_files"} <= tables
    assert not tables & {"browser_history", "browser_gecko_history",
                         "browser_downloads", "browser_bookmarks"}, tables
    for table in tables:
        assert table in BC.TABLE_SCHEMAS, table


def test_the_history_part_reads_every_profile_and_nothing_heavy(
        reception, monkeypatch):
    users, out = reception
    calls = Calls(monkeypatch)
    result, sources = fx.parse(users, out, part="history")
    assert len(sources) == fx.RECEPTION_PROFILES
    assert result["success"], result
    assert result["part"] == "history"
    assert calls.kinds("heavy") == [], (
        "the history part ran heavy parsers: %s" % calls.kinds("heavy")[:5])
    assert fx.count(out, "browser_history") == fx.RECEPTION_CHROMIUM_ROWS
    assert fx.count(out, "browser_gecko_history") == fx.RECEPTION_GECKO_ROWS
    for table in BC.HEAVY_TABLES:
        assert fx.count(out, table) == 0, table
    done = result["profiles"]
    assert len(done) == fx.RECEPTION_PROFILES, done
    assert {"browser", "user_name", "profile"} <= set(done[0])
    assert ("Edge", "Default") in [(p["browser"], p["profile"]) for p in done]


def test_the_heavy_part_writes_no_history(reception, monkeypatch):
    users, out = reception
    calls = Calls(monkeypatch)
    result, _sources = fx.parse(users, out, part="heavy")
    assert result["success"], result
    assert result["part"] == "heavy"
    assert calls.kinds("history") == [], calls.kinds("history")
    assert fx.count(out, "browser_history") == 0
    assert fx.count(out, "browser_gecko_history") == 0
    heavy = calls.kinds("heavy")
    profiles = set((c[2], c[3]) for c in heavy)
    # nine Chromium profiles, two Electron apps, one Firefox profile
    assert len(profiles) == fx.RECEPTION_PROFILES, sorted(profiles)
    assert fx.count(out, "browser_indexeddb") == len(heavy)


def test_history_then_heavy_into_one_database_is_the_whole(
        reception, monkeypatch):
    users, out = reception
    calls = Calls(monkeypatch)
    fx.parse(users, out, part="history")
    fx.parse(users, out, part="heavy")
    assert fx.count(out, "browser_history") == fx.RECEPTION_CHROMIUM_ROWS
    assert fx.count(out, "browser_gecko_history") == fx.RECEPTION_GECKO_ROWS
    assert fx.count(out, "browser_indexeddb") == len(calls.kinds("heavy"))
    # a second history part adds nothing (a re-parse adds only new rows)
    again, _s = fx.parse(users, out, part="history")
    assert fx.count(out, "browser_history") == fx.RECEPTION_CHROMIUM_ROWS
    assert again.get("inserted", 0) == 0, again.get("inserted")


def test_a_whole_parse_commits_every_history_before_any_heavy(
        reception, monkeypatch):
    """The desktop's single call: when the first heavy parser starts, every
    profile's history is already on disk, so a stop in the heavy part (the
    memory budget on Edge Default's 1.65 M IndexedDB rows) can lose no
    history. A separate connection reads what is committed."""
    users, out = reception
    committed = []

    def look(name, ps):
        if committed:
            return
        con = sqlite3.connect(fx.db_path(out))
        try:
            committed.append((
                con.execute("SELECT COUNT(*) FROM browser_history")
                .fetchone()[0],
                con.execute("SELECT COUNT(*) FROM browser_gecko_history")
                .fetchone()[0]))
        finally:
            con.close()

    calls = Calls(monkeypatch, on_heavy=look)
    result, _s = fx.parse(users, out)
    assert result["success"], result
    assert result.get("part") is None
    order = [c[0] for c in calls.seen]
    assert "heavy" in order and "history" in order
    last_history = max(i for i, k in enumerate(order) if k == "history")
    first_heavy = order.index("heavy")
    assert last_history < first_heavy, (
        "a profile's history was parsed after a heavy parser had started: "
        "%s" % calls.seen[first_heavy:last_history + 1][:6])
    assert committed == [(fx.RECEPTION_CHROMIUM_ROWS,
                          fx.RECEPTION_GECKO_ROWS)], committed
    # the desktop still gets everything from one call
    assert fx.count(out, "browser_history") == fx.RECEPTION_CHROMIUM_ROWS
    assert fx.count(out, "browser_indexeddb") == len(calls.kinds("heavy"))


def test_negative_a_heavy_failure_loses_no_history(reception, monkeypatch):
    users, out = reception

    def die_on_edge(name, ps):
        if ps.browser == "Edge" and ps.profile == "Default":
            raise MemoryError("1.65 M IndexedDB rows")

    Calls(monkeypatch, on_heavy=die_on_edge)
    result, _s = fx.parse(users, out)
    assert fx.count(out, "browser_history") == fx.RECEPTION_CHROMIUM_ROWS
    assert fx.count(out, "browser_gecko_history") == fx.RECEPTION_GECKO_ROWS
    assert any("Edge/Default" in w for w in result["warnings"]), \
        result["warnings"]


def test_negative_an_unknown_part_is_refused(reception):
    users, out = reception
    with pytest.raises(ValueError):
        fx.parse(users, out, part="cache")
