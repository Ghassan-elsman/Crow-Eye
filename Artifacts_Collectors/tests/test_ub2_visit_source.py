"""Round UB2, G8: the browser's own record of
who navigated is kept, as columns.

THE CASE: Chromium records, per visit, where the visit came from
(`visit_source`: 0 synced, 1 browsed - no row is written for it - 2 an
extension, 3 to 5 imported, 6 SOURCE_ACTOR, Gemini in Chrome's agent, 7 OS
migration; components/history/core/browser/history_types.h) and, in the
high bits of `transition`, how it was started (FROM_ADDRESS_BAR, FROM_API -
another program opened the URL -, FORWARD_BACK, the redirect and chain
bits; ui/base/page_transition_types.h). Browser_Claw keeps `transition &
0xFF` only (Browser_Claw.py:1105-1110) and never reads `visit_source`
(:1428-1434), so on the server a visit Gemini's agent made, one an extension
made and one a person typed read the same: on WORKSTATION-02 the stored
values are the core words only (link 9,925, typed 237, form_submit 766).

THE CONTRACT (UB2-TEST-CONTRACT.md, G8):

  * browser_history gains three columns, in TABLE_SCHEMAS as written
    (a schema reader reads them from the source): `visit_source INTEGER`
    (the visit_source row's value; 1 when the table exists and holds no row
    for the visit, Chromium's own reading; NULL when the History has no
    visit_source table), `transition_raw INTEGER` (the whole mask, read as
    unsigned 32-bit: an older History's negative value is the same mask) and
    `transition_qualifiers TEXT` (the qualifier bits' words, lower case, in
    ascending bit order, joined by ", "; "" for none). `transition` keeps
    its core word, unchanged. The UNIQUE key stays (source_path, visit_id).
  * Browser_Claw.TRANSITION_QUALIFIERS {bit: word} and
    Browser_Claw.VISIT_SOURCES {value: word}, as data.
  * A database an older parse wrote gains the columns on the next parse,
    every row it held kept; a second parse adds nothing.
  * Eye: configs/knowledge_base/browser_knowledge.md and
    Global_schema_database_Reference.md name the three columns.

Each test fails on main df9e838.

AMENDED AT ROUND UBX (2026-11-24): keep UBA's words and add UB2's extras;
the test author took ownership of these locked tests. Round UA's round 12
reached main first with the same two columns in its own shape, and its
locked tests stand. So:

  * `visit_source` is UA's TEXT word - browsed, synced, extension,
    imported_firefox, imported_ie, imported_safari, agent,
    imported_os_migration, source_<n> for a value newer than the list;
    "" when the History has no visit_source table.
  * `visit_source_raw INTEGER` is Chromium's own number, the value this
    file asserted on `visit_source` before (1 where the table exists and
    holds no row for the visit; NULL where there is no such table).
  * `transition_qualifiers` is UA's ","-joined words (no space), in
    ascending bit order; `transition_raw INTEGER` stays UB2's.
  * Browser_Claw.VISIT_SOURCES {value: word} holds UA's words: 6 is
    "agent", 3 to 5 and 7 the imported_* words.
"""

import os
import sqlite3

import pytest

from Artifacts_Collectors.tests import ub2_fixture as fx
from Artifacts_Collectors.tests.ub2_fixture import BC

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

QUALIFIERS = {0x00800000: "blocked", 0x01000000: "forward_back",
              0x02000000: "from_address_bar", 0x04000000: "home_page",
              0x08000000: "from_api", 0x10000000: "chain_start",
              0x20000000: "chain_end", 0x40000000: "client_redirect",
              0x80000000: "server_redirect"}
NEW = ("visit_source", "visit_source_raw", "transition_raw",
       "transition_qualifiers")
# UA's words for Chromium's VisitSource values (round UBX).
SOURCE_WORDS = {0: "synced", 1: "browsed", 2: "extension",
                3: "imported_firefox", 4: "imported_ie", 5: "imported_safari",
                6: "agent", 7: "imported_os_migration"}


def _words(mask):
    return ",".join(QUALIFIERS[b] for b in sorted(QUALIFIERS) if mask & b)


@pytest.fixture
def nav(tmp_path):
    return str(fx.navigation(str(tmp_path / "evidence"))), \
        str(tmp_path / "out")


def _visits(out):
    return dict((r["url"], r) for r in fx.rows(
        out, "SELECT * FROM browser_history"))


def test_the_columns_are_in_the_schema_as_written():
    ddl = BC.TABLE_SCHEMAS["browser_history"]
    for decl in ("visit_source TEXT", "visit_source_raw INTEGER",
                 "transition_raw INTEGER", "transition_qualifiers TEXT"):
        assert decl in ddl, decl
    assert "visit_source INTEGER" not in ddl
    assert "UNIQUE(source_path, visit_id)" in ddl


def test_the_words_are_data():
    assert dict(BC.TRANSITION_QUALIFIERS) == QUALIFIERS
    sources = dict(BC.VISIT_SOURCES)
    assert sources[0] == "synced" and sources[1] == "browsed"
    assert sources[2] == "extension" and sources[6] == "agent"
    assert set(sources) >= set(range(8))
    for value, word in SOURCE_WORDS.items():
        assert sources[value] == word, (value, sources[value])


def test_each_visit_keeps_who_navigated(nav):
    users, out = nav
    result, _s = fx.parse(users, out)
    assert result["success"], result
    got = _visits(out)
    assert len(got) == len(fx.NAVIGATION)
    for url, mask, source, words in fx.NAVIGATION:
        row = got[url]
        expected_source = fx.SOURCE_BROWSED if source is None else source
        assert row["visit_source_raw"] == expected_source, (url, words, row)
        assert row["visit_source"] == SOURCE_WORDS[expected_source], \
            (url, words, row)
        assert row["transition_raw"] == mask, (url, words, row)
        assert row["transition_qualifiers"] == _words(mask), (url, row)
    # the core word is what it always was
    assert got["https://typed.example/"]["transition"] == "typed"
    assert got["https://gemini-acted.example/"]["transition"] == "link"
    assert got["https://from-program.example/"]["transition"] == "link"
    assert got["https://typed.example/"]["transition_qualifiers"] == \
        "from_address_bar,chain_start,chain_end"
    assert got["https://from-program.example/"]["transition_qualifiers"] == \
        "from_api,chain_start,chain_end"
    assert got["https://gemini-acted.example/"]["visit_source"] == "agent"
    assert got["https://gemini-acted.example/"]["visit_source_raw"] == 6


def test_a_signed_mask_reads_as_the_same_mask(nav):
    users, out = nav
    fx.parse(users, out)
    row = _visits(out)["https://redirected.example/"]
    assert row["transition_raw"] == fx.LINK | fx.SERVER_REDIRECT | fx.CHAIN_END
    assert row["transition_raw"] > 0
    assert row["transition_qualifiers"] == "chain_end,server_redirect"
    assert row["transition"] == "link"


def test_negative_a_history_without_visit_source_says_unknown(tmp_path):
    users = fx.navigation(str(tmp_path / "evidence"), source_table=False)
    out = str(tmp_path / "out")
    fx.parse(users, out)
    got = _visits(out)
    assert len(got) == len(fx.NAVIGATION)
    assert set(r["visit_source_raw"] for r in got.values()) == {None}
    assert set(r["visit_source"] for r in got.values()) == {""}
    assert got["https://typed.example/"]["transition_raw"] == \
        fx.TYPED | fx.FROM_ADDRESS_BAR | fx.CHAIN_START | fx.CHAIN_END


# The browser_history table as main df9e838 creates it, before this round.
_OLD = ("browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
        "source_path TEXT, parsed_at TEXT, url TEXT, title TEXT, visit_count "
        "INTEGER, typed_count INTEGER, last_visit_time TEXT, visit_time TEXT, "
        "transition TEXT, from_visit_url TEXT, visit_id INTEGER, "
        "UNIQUE(source_path, visit_id)")


def test_an_older_database_gains_the_columns_and_keeps_its_rows(nav):
    users, out = nav
    os.makedirs(out)
    con = sqlite3.connect(fx.db_path(out))
    con.execute("CREATE TABLE browser_history (%s)" % _OLD)
    con.execute("INSERT INTO browser_history (browser, profile, source_path,"
                " url, visit_time, transition, visit_id) VALUES ('Chrome',"
                " 'Default', 'C:\\old\\History', 'https://kept.example/',"
                " '2026-06-01 10:00:00', 'link', 999)")
    con.commit()
    con.close()
    result, _s = fx.parse(users, out)
    assert result["success"], result
    cols = fx.columns(out, "browser_history")
    for name in NEW:
        assert name in cols, cols
    got = _visits(out)
    assert "https://kept.example/" in got, "a row an older parse kept was lost"
    assert len(got) == len(fx.NAVIGATION) + 1
    assert got["https://gemini-acted.example/"]["visit_source_raw"] == \
        fx.SOURCE_ACTOR
    assert got["https://gemini-acted.example/"]["visit_source"] == "agent"
    again, _s = fx.parse(users, out)
    assert fx.count(out, "browser_history") == len(fx.NAVIGATION) + 1
    assert again.get("inserted", 0) == 0


def test_eye_knows_the_columns():
    kb = os.path.join(ROOT, "configs", "knowledge_base")
    for name in ("browser_knowledge.md", "Global_schema_database_Reference.md"):
        with open(os.path.join(kb, name), encoding="utf-8") as handle:
            text = handle.read()
        for column in NEW:
            assert column in text, "%s does not name %s" % (name, column)
