"""Round UBX: rounds UA (round 12) and UB2 reconciled on browser_history.

THE CASE: both rounds added Chromium's visit source and transition
qualifiers to browser_history, in two shapes. UA (on main since af69272)
stored words: `visit_source TEXT` ("browsed", "synced", "extension",
"imported_*", "agent", "source_<n>"; "" with no visit_source table) and
`transition_qualifiers TEXT` (","-joined), which UBA's attribution, who
drove and the computer's-own pass read. UB2 (approved 2026-11-15, branch
ub2) stored Chromium's number in `visit_source INTEGER`, the whole mask in
`transition_raw INTEGER`, ", "-joined qualifiers, and `snapshot TEXT`.
Merged as either alone, one round's readers read the other's values.

THE DECISION: keep UBA's words and add UB2's extras.

  * `visit_source TEXT`: UA's word, exactly as UA's attribution reads it.
  * `transition_qualifiers TEXT`: UA's ","-joined words.
  * `visit_source_raw INTEGER`: Chromium's number (1 for a visit with no
    row where the table exists; NULL where the History has no table).
  * `transition_raw INTEGER`: the whole mask, unsigned 32-bit.
  * `snapshot TEXT`: the Snapshots copy's version; NULL or "" when live.

Pinned here: the schema as declared and as stored (column types), the
offline route (offline_BrowserClaw.run_offline_browser), the live route
(discover_profiles then parse_browser_data), the one row writer both use
(_parse_chromium_history, as UA's locked test calls it), an older case of
either earlier shape gaining the columns with the declared types, the
ALTERs a schema reader reads, and Eye's three documents
(browser_knowledge.md, Global_schema_database_Reference.md,
parser_mappings.json).

UBX-TEST-CONTRACT.md (beside this file) says the rest. Each test fails on
main af69272 or on ub2 bc23feb (most on both).
"""

import json
import os
import re
import sqlite3
import tempfile

import pytest

from Artifacts_Collectors.tests import ub2_fixture as fx
from Artifacts_Collectors.tests.ub2_fixture import BC

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KB = os.path.join(ROOT, "configs", "knowledge_base")

# The merged columns and the types the ruling gives them.
MERGED = (("visit_source", "TEXT"), ("visit_source_raw", "INTEGER"),
          ("transition_raw", "INTEGER"), ("transition_qualifiers", "TEXT"),
          ("snapshot", "TEXT"))
WORDS = {0: "synced", 1: "browsed", 2: "extension", 3: "imported_firefox",
         4: "imported_ie", 5: "imported_safari", 6: "agent",
         7: "imported_os_migration"}
QUALIFIERS = ((0x00800000, "blocked"), (0x01000000, "forward_back"),
              (0x02000000, "from_address_bar"), (0x04000000, "home_page"),
              (0x08000000, "from_api"), (0x10000000, "chain_start"),
              (0x20000000, "chain_end"), (0x40000000, "client_redirect"),
              (0x80000000, "server_redirect"))
SID = "S-1-5-21-111-222-333-1001"


def _quals(mask):
    return ",".join(w for b, w in QUALIFIERS if mask & b)


def _expected():
    """{url: (visit_source, visit_source_raw, transition_raw,
    transition_qualifiers, transition)} for ub2_fixture.NAVIGATION."""
    out = {}
    for url, mask, source, _w in fx.NAVIGATION:
        raw = fx.SOURCE_BROWSED if source is None else source
        core = {fx.LINK: "link", fx.TYPED: "typed"}[mask & 0xFF]
        out[url] = (WORDS[raw], raw, mask, _quals(mask), core)
    return out


def _types(db, table="browser_history"):
    con = sqlite3.connect(db)
    try:
        return dict((r[1], (r[2] or "").upper())
                    for r in con.execute("PRAGMA table_info(%s)" % table))
    finally:
        con.close()


def _stored(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return dict((r["url"], r) for r in (dict(x) for x in con.execute(
            "SELECT * FROM browser_history")))
    finally:
        con.close()


def _who(row):
    return (row["visit_source"], row["visit_source_raw"],
            row["transition_raw"], row["transition_qualifiers"],
            row["transition"])


# --------------------------------------------------------------------------
# The schema


def test_the_merged_columns_are_declared_with_the_ruled_types():
    ddl = BC.TABLE_SCHEMAS["browser_history"]
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE browser_history (%s)" % ddl)
    cols = [(r[1], (r[2] or "").upper())
            for r in con.execute("PRAGMA table_info(browser_history)")]
    names = [c for c, _t in cols]
    assert len(names) == len(set(names)), names
    have = dict(cols)
    for name, kind in MERGED:
        assert have.get(name) == kind, (name, have.get(name))
    assert have.get("transition") == "TEXT"
    assert "UNIQUE(source_path, visit_id)" in ddl


def test_the_words_are_uas_and_the_numbers_are_chromiums():
    assert dict(BC.VISIT_SOURCES) == WORDS
    assert dict(BC.TRANSITION_QUALIFIERS) == dict(QUALIFIERS)


def test_every_alter_of_browser_history_declares_the_schemas_type():
    """A schema reader reads ADD COLUMN statements from the
    parser's source as column definitions; an ALTER that still says
    `visit_source INTEGER` would give the fleet schema UB2's type."""
    with open(os.path.join(ROOT, "Artifacts_Collectors", "Browser_Claw.py"),
              encoding="utf-8") as handle:
        source = handle.read()
    ddl = BC.TABLE_SCHEMAS["browser_history"]
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE browser_history (%s)" % ddl)
    declared = dict((r[1], (r[2] or "").upper())
                    for r in con.execute("PRAGMA table_info(browser_history)"))
    alters = re.findall(r"ALTER\s+TABLE\s+\"?browser_history\"?\s+ADD\s+"
                        r"COLUMN\s+\"?(\w+)\"?\s+(\w+)", source, re.I)
    for name, kind in alters:
        assert declared.get(name) == kind.upper(), (name, kind)


# --------------------------------------------------------------------------
# The routes


def _offline_case(tmp_path, **kwargs):
    case = tmp_path / "case"
    base = case / "live_acquisition" / "Browser" / "live"
    fx.navigation(str(base), **kwargs)
    return str(case)


def _run_offline(case):
    from Artifacts_Collectors.offline_parsers import offline_BrowserClaw as ob
    result = ob.run_offline_browser(case)
    assert result["success"], result
    return os.path.join(case, "Target_Artifacts", BC.OUTPUT_DB_NAME)


def test_the_offline_route_stores_the_merged_row(tmp_path):
    db = _run_offline(_offline_case(tmp_path))
    types = _types(db)
    for name, kind in MERGED:
        assert types.get(name) == kind, (name, types.get(name))
    got = _stored(db)
    for url, want in _expected().items():
        assert _who(got[url]) == want, (url, _who(got[url]), want)
        assert not got[url]["snapshot"], got[url]
    agent = got["https://gemini-acted.example/"]
    assert agent["visit_source"] == "agent" and agent["visit_source_raw"] == 6


def test_the_live_route_stores_the_same_row(tmp_path):
    users = fx.navigation(str(tmp_path / "evidence"))
    root = os.path.join(users, fx.NAV_USER)
    sources = BC.discover_profiles([(fx.NAV_USER, root, SID)])
    assert [s.browser for s in sources if s.vendor == "chromium"] == \
        ["Chrome"], [(s.browser, s.root_dir) for s in sources]
    out = str(tmp_path / "out")
    result = BC.parse_browser_data(out, offline_mode=False,
                                   source_roots=sources)
    assert result["success"], result
    db = fx.db_path(out)
    types = _types(db)
    for name, kind in MERGED:
        assert types.get(name) == kind, (name, types.get(name))
    got = _stored(db)
    for url, want in _expected().items():
        assert _who(got[url]) == want, (url, _who(got[url]), want)


def test_no_visit_source_table_is_an_empty_word_and_no_number(tmp_path):
    db = _run_offline(_offline_case(tmp_path, source_table=False))
    got = _stored(db)
    assert len(got) == len(fx.NAVIGATION)
    assert set(r["visit_source"] for r in got.values()) == {""}
    assert set(r["visit_source_raw"] for r in got.values()) == {None}
    typed = got["https://typed.example/"]
    assert typed["transition_qualifiers"] == \
        "from_address_bar,chain_start,chain_end"
    assert typed["transition_raw"] == \
        fx.TYPED | fx.FROM_ADDRESS_BAR | fx.CHAIN_START | fx.CHAIN_END


def test_a_value_newer_than_the_list_keeps_its_number(tmp_path):
    users = tmp_path / "evidence" / "Users"
    user_data = os.path.join(str(users), "ops", "AppData", "Local", "Google",
                             "Chrome", "User Data")
    fx.local_state(user_data)
    fx.preferences(os.path.join(user_data, "Default"))
    fx.chromium_history(os.path.join(user_data, "Default", "History"), [
        {"url": "https://newer.example/", "t": fx.T0,
         "transition": fx.LINK | fx.CHAIN_START | fx.CHAIN_END,
         "source": 9}])
    out = str(tmp_path / "out")
    fx.parse(str(users), out)
    row = _stored(fx.db_path(out))["https://newer.example/"]
    assert (row["visit_source"], row["visit_source_raw"]) == ("source_9", 9)


def test_a_snapshot_copy_carries_the_same_columns(tmp_path):
    users = tmp_path / "evidence" / "Users"
    user_data = os.path.join(str(users), "owner", "AppData", "Local",
                             "Google", "Chrome", "User Data")
    fx.local_state(user_data)
    version = "131.0.6778.86"
    visit = [{"url": "https://agent-in-a-copy.example/", "t": fx.T0,
              "transition": fx.LINK | fx.FROM_API | fx.CHAIN_START
              | fx.CHAIN_END, "source": fx.SOURCE_ACTOR}]
    for prof in (os.path.join(user_data, "Default"),
                 os.path.join(user_data, "Snapshots", version, "Default")):
        fx.preferences(prof)
        fx.chromium_history(os.path.join(prof, "History"), visit)
    out = str(tmp_path / "out")
    fx.parse(str(users), out)
    rows = fx.rows(out, "SELECT visit_source, visit_source_raw, "
                        "transition_raw, transition_qualifiers, snapshot "
                        "FROM browser_history ORDER BY snapshot")
    assert len(rows) == 2, rows
    mask = fx.LINK | fx.FROM_API | fx.CHAIN_START | fx.CHAIN_END
    for r in rows:
        assert (r["visit_source"], r["visit_source_raw"], r["transition_raw"],
                r["transition_qualifiers"]) == \
            ("agent", 6, mask, "from_api,chain_start,chain_end"), r
    assert sorted(r["snapshot"] or "" for r in rows) == ["", version]


class _Collect(object):
    def __init__(self):
        self.tables = {}

    def add(self, table, columns, rows):
        self.tables.setdefault(table, []).extend(
            dict(zip(columns, r)) for r in rows)


def test_the_one_row_writer_names_every_merged_column():
    """_parse_chromium_history(ps, writer, now, work), as UA's locked test
    calls it: the live and offline routes both write through it."""
    with tempfile.TemporaryDirectory() as tmp:
        prof = os.path.join(tmp, "Snapshots", "131.0.6778.86", "Default")
        fx.chromium_history(os.path.join(prof, "History"), [
            {"url": "https://ext.example/", "t": fx.T0,
             "transition": fx.LINK | fx.CHAIN_START | fx.CHAIN_END,
             "source": fx.SOURCE_EXTENSION},
            {"url": "https://browsed.example/", "t": fx.T0 + 60,
             "transition": fx.TYPED | fx.FROM_ADDRESS_BAR, "source": None}])
        ps = BC.ProfileSource(browser="Chrome", vendor="chromium",
                              user_name="ops", sid=SID, profile="Default",
                              root_dir=prof, snapshot="131.0.6778.86")
        out = _Collect()
        work = os.path.join(tmp, "work")
        os.makedirs(work)
        BC._parse_chromium_history(ps, out, "2026-11-24 00:00:00", work)
    rows = dict((r["url"], r) for r in out.tables.get("browser_history", []))
    ext, browsed = rows["https://ext.example/"], rows["https://browsed.example/"]
    for r in (ext, browsed):
        for name, _kind in MERGED:
            assert name in r, (name, sorted(r))
        assert r["snapshot"] == "131.0.6778.86"
    assert (ext["visit_source"], ext["visit_source_raw"]) == ("extension", 2)
    assert (browsed["visit_source"], browsed["visit_source_raw"]) == \
        ("browsed", 1)
    assert browsed["transition_qualifiers"] == "from_address_bar"
    assert browsed["transition_raw"] == fx.TYPED | fx.FROM_ADDRESS_BAR


# --------------------------------------------------------------------------
# A case an earlier Crow-Eye parsed


# browser_history as main df9e838 created it (before either round).
_BEFORE = ("browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
           "source_path TEXT, parsed_at TEXT, url TEXT, title TEXT, visit_count "
           "INTEGER, typed_count INTEGER, last_visit_time TEXT, visit_time TEXT, "
           "transition TEXT, from_visit_url TEXT, visit_id INTEGER, "
           "UNIQUE(source_path, visit_id)")
# browser_history as main af69272 creates it (round UA's round 12).
_UA = ("browser TEXT, vendor TEXT, user_name TEXT, sid TEXT, profile TEXT, "
       "source_path TEXT, parsed_at TEXT, url TEXT, title TEXT, visit_count "
       "INTEGER, typed_count INTEGER, last_visit_time TEXT, visit_time TEXT, "
       "transition TEXT, from_visit_url TEXT, visit_id INTEGER, "
       "visit_source TEXT, transition_qualifiers TEXT, "
       "UNIQUE(source_path, visit_id)")


def _older_case(tmp_path, ddl, extra_cols="", extra_vals=""):
    users = fx.navigation(str(tmp_path / "evidence"))
    out = str(tmp_path / "out")
    os.makedirs(out)
    con = sqlite3.connect(fx.db_path(out))
    con.execute("CREATE TABLE browser_history (%s)" % ddl)
    con.execute("INSERT INTO browser_history (browser, profile, source_path, "
                "url, visit_time, transition, visit_id%s) VALUES ('Chrome', "
                "'Default', 'C:\\old\\History', 'https://kept.example/', "
                "'2026-06-01 10:00:00', 'link', 999%s)"
                % (extra_cols, extra_vals))
    con.commit()
    con.close()
    return users, out


@pytest.mark.parametrize("shape", ["before_both", "ua_main"])
def test_an_older_case_gains_the_merged_columns_with_their_types(tmp_path,
                                                                 shape):
    if shape == "before_both":
        users, out = _older_case(tmp_path, _BEFORE)
    else:
        users, out = _older_case(tmp_path, _UA,
                                 ", visit_source, transition_qualifiers",
                                 ", 'synced', 'chain_start,chain_end'")
    result, _s = fx.parse(users, out)
    assert result["success"], result
    types = _types(fx.db_path(out))
    for name, kind in MERGED:
        assert types.get(name) == kind, (shape, name, types.get(name))
    got = _stored(fx.db_path(out))
    assert "https://kept.example/" in got, "a row an older parse kept was lost"
    assert len(got) == len(fx.NAVIGATION) + 1
    if shape == "ua_main":
        assert got["https://kept.example/"]["visit_source"] == "synced"
    # The lead's ruling (11-24): an old row's numbers are never invented
    # from its words; they stay empty, through a second parse too.
    kept = got["https://kept.example/"]
    assert (kept["visit_source_raw"], kept["transition_raw"]) == (None, None)
    for url, want in _expected().items():
        assert _who(got[url]) == want, (shape, url, _who(got[url]))
    again, _s = fx.parse(users, out)
    assert fx.count(out, "browser_history") == len(fx.NAVIGATION) + 1
    assert again.get("inserted", 0) == 0
    kept = _stored(fx.db_path(out))["https://kept.example/"]
    assert (kept["visit_source_raw"], kept["transition_raw"]) == (None, None)


# --------------------------------------------------------------------------
# Eye


def _read(name):
    with open(os.path.join(KB, name), encoding="utf-8") as handle:
        return handle.read()


# "`visit_source` 6", "visit_source (6 = ...", "visit_source = 6": the
# number described on the word column, so Eye would query a value the
# column never holds.
_NUMBER_ON_THE_WORD = re.compile(
    r"`?visit_source`?\s*(?:=|==|\(|:)?\s*\d", re.I)


def test_the_schema_reference_lists_the_merged_columns():
    text = _read("Global_schema_database_Reference.md")
    start = text.index("### Table: `browser_history`")
    end = text.find("### Table:", start + 10)
    section = text[start:end if end > 0 else len(text)]
    table = dict(re.findall(r"^\|\s*`(\w+)`\s*\|\s*(\w+)\s*\|", section, re.M))
    for name, kind in MERGED:
        assert table.get(name) == kind, (name, table.get(name))
    assert "`agent`" in section
    assert not _NUMBER_ON_THE_WORD.search(section), \
        _NUMBER_ON_THE_WORD.search(section).group(0)


def test_eyes_browser_knowledge_names_the_merged_columns():
    text = _read("browser_knowledge.md")
    for name, _kind in MERGED:
        assert re.search(r"`%s`" % name, text), name
    assert "`agent`" in text
    assert not _NUMBER_ON_THE_WORD.search(text), \
        _NUMBER_ON_THE_WORD.search(text).group(0)


def test_parser_mappings_names_the_merged_columns_and_moves_on():
    with open(os.path.join(KB, "parser_mappings.json"),
              encoding="utf-8") as handle:
        data = json.load(handle)
    version = tuple(int(p) for p in str(data["version"]).split("."))
    assert version > (3, 26), data["version"]
    desc = data["parser_mappings"]["browser"]["description"]
    for name, _kind in MERGED:
        assert name in desc, name
    assert "agent" in desc
    assert not _NUMBER_ON_THE_WORD.search(desc), \
        _NUMBER_ON_THE_WORD.search(desc).group(0)
