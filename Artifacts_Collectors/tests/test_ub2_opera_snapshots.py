"""Round UB2, G9 and G10: Opera is found and
parsed, and a Chromium `Snapshots` copy is never a profile.

G9, THE CASE (WORKSTATION-02 = the operation laptop, 2026-11-14): OPERA.EXE
ran 130 times, the last on 11-14, and SRUM shows it in focus on 11-05, 11-10
and 11-12; the collector copied `...\\Roaming\\Opera Software\\Opera Stable\\
Default\\...`, and the parser's profile list never named Opera ("Found 27
profile(s): Brave, Chrome, Edge, VS Code, ..."). The named-vendor loop
builds `<Roaming>\\Opera Software\\Opera Stable\\User Data`
(Browser_Claw.py:456), but Opera keeps its profile at `Opera Stable\\Default`
with `Local State` beside it and no `User Data` folder, and the glob fallback
searches AppData\\Local only. Opera's cache sits at the mirror path under
AppData\\Local.

G10, THE CASE (another workstation): `_chromium_profiles_in` adds
`Snapshots\\<version>\\<profile>` as profiles of their own
(Browser_Claw.py:282-286), so Edge Profile 2's 914 visits were stored three
times and Brave's three times more; the Workday counts rows per host, so a
day the copies overlap counts two to four times.

THE CONTRACT (UB2-TEST-CONTRACT.md, G9 and G10):

  * discover_profiles finds a Chromium vendor that keeps its profiles in the
    vendor folder itself: Opera (`Opera Software\\Opera Stable`) and Opera GX
    (`Opera Software\\Opera GX Stable`), each `Default` / `Profile *` below it
    labelled "Opera" / "Opera GX", vendor "chromium", its `local_state_path`
    the vendor folder's `Local State`; an older Opera whose History sits in
    the vendor folder itself is one profile whose root is that folder. Each
    is listed once. The profile's `cache_dir` is the mirror folder under
    AppData\\Local when it exists, and the cache is read from there.
  * (Amended at the review, ruling R1.) A `Snapshots\\<version>\\<profile>`
    copy is a ProfileSource with `snapshot` = its version (None for a live
    profile), parsed like any other, and every browser_history row it gives
    carries that version in the new column `snapshot TEXT`; the live
    profile's rows have it NULL or "". A visit only a snapshot still holds
    (the live profile expired it) is kept, and survives a re-parse. Eye's
    knowledge base says what a snapshot row is and names `snapshot`.
  * The rows: Opera's history with browser "Opera", each visit once.

Each test fails on main df9e838.
"""

import os
import re
import struct

import pytest

from Artifacts_Collectors.tests import ub2_fixture as fx
from Artifacts_Collectors.tests.ub2_fixture import BC


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def _by(sources, browser):
    return [s for s in sources if s.browser == browser]


# ---------------------------------------------------------------- G9: Opera

@pytest.fixture
def opera_tree(tmp_path):
    return str(fx.opera(str(tmp_path / "evidence"), legacy_user="old")), \
        str(tmp_path / "out")


def test_opera_and_opera_gx_are_found(opera_tree):
    users, _out = opera_tree
    sources = BC.discover_offline_profiles([users])
    stable = os.path.join(users, fx.OPERA_USER, "AppData", "Roaming",
                          "Opera Software", "Opera Stable")
    opera = [s for s in _by(sources, "Opera") if s.user_name == fx.OPERA_USER]
    assert len(opera) == 1, [(s.browser, s.root_dir) for s in sources]
    ps = opera[0]
    assert ps.vendor == "chromium"
    assert ps.profile == "Default"
    assert _norm(ps.root_dir) == _norm(os.path.join(stable, "Default"))
    assert ps.local_state_path and _norm(ps.local_state_path) == \
        _norm(os.path.join(stable, "Local State"))
    gx = _by(sources, "Opera GX")
    assert len(gx) == 1, [(s.browser, s.root_dir) for s in sources]
    assert gx[0].profile == "Default"
    assert gx[0].vendor == "chromium"
    # never also picked up as an Electron app or under a folder's own name
    labels = [s.browser for s in sources]
    assert "Opera Stable" not in labels and "Opera Software" not in labels
    assert not [s for s in sources if s.vendor == "electron"
                and "opera" in s.root_dir.lower()]


def test_an_older_opera_whose_profile_is_the_vendor_folder(opera_tree):
    users, _out = opera_tree
    sources = BC.discover_offline_profiles([users])
    old = [s for s in _by(sources, "Opera") if s.user_name == "old"]
    assert len(old) == 1, [(s.browser, s.user_name, s.root_dir)
                           for s in sources]
    assert _norm(old[0].root_dir) == _norm(os.path.join(
        users, "old", "AppData", "Roaming", "Opera Software", "Opera Stable"))
    assert old[0].profile


def test_operas_history_is_parsed_as_opera(opera_tree):
    users, out = opera_tree
    result, _sources = fx.parse(users, out)
    assert result["success"], result
    assert fx.count(out, "browser_history", "WHERE browser = ?",
                    ("Opera",)) == fx.OPERA_ROWS + fx.OPERA_LEGACY_ROWS
    assert fx.count(out, "browser_history", "WHERE browser = ?",
                    ("Opera GX",)) == fx.OPERA_GX_ROWS
    hosts = fx.rows(out, "SELECT DISTINCT browser, profile FROM "
                         "browser_history WHERE url LIKE "
                         "'https://opera.example/%'")
    assert hosts == [{"browser": "Opera", "profile": "Default"}], hosts


def test_operas_cache_is_read_from_appdata_local(opera_tree):
    users, out = opera_tree
    cache = os.path.join(users, fx.OPERA_USER, "AppData", "Local",
                         "Opera Software", "Opera Stable", "Default",
                         "Cache", "Cache_Data")
    key = b"https://opera.example/app.js"
    with open(os.path.join(cache, "0123456789abcdef_0"), "wb") as handle:
        handle.write(struct.pack("<QIII", BC._SIMPLE_CACHE_MAGIC64, 5,
                                 len(key), 0) + key + b"\x00" * 64)
    sources = BC.discover_offline_profiles([users])
    ps = [s for s in _by(sources, "Opera") if s.user_name == fx.OPERA_USER][0]
    assert ps.cache_dir and _norm(ps.cache_dir) == _norm(os.path.dirname(
        os.path.dirname(cache))), ps.cache_dir
    fx.parse(users, out)
    got = fx.rows(out, "SELECT browser, url FROM browser_cache")
    assert {"browser": "Opera", "url": "https://opera.example/app.js"} in got, \
        got


def test_negative_an_empty_opera_folder_is_no_profile(tmp_path):
    users = tmp_path / "Users"
    (users / "nobody" / "AppData" / "Roaming" / "Opera Software"
     / "Opera Stable" / "Crash Reports").mkdir(parents=True)
    sources = BC.discover_offline_profiles([str(users)])
    assert [s for s in sources if "opera" in s.root_dir.lower()] == []


# ------------------------------------------------------------ G10: Snapshots
# Amended at the review (R1): a forensic tool
# never drops evidence. A Snapshots copy IS parsed, every row of it marked
# with the snapshot it came from, and it is left out of counts only (UBA and
# the Workday: uba/tests/test_ub2_uba_browser.py and the server's suites).

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


@pytest.fixture
def snap_tree(tmp_path):
    return (str(fx.snapshots(str(tmp_path / "evidence"))),
            str(tmp_path / "out"))


def _snapshot_of(s):
    return getattr(s, "snapshot", "missing")


def test_a_snapshot_copy_is_read_and_marked(snap_tree):
    users, _out = snap_tree
    sources = BC.discover_offline_profiles([users])
    edge = [s for s in sources if s.browser == "Edge"]
    brave = [s for s in sources if s.browser == "Brave"]
    seen = [(s.profile, _snapshot_of(s)) for s in edge]
    assert sorted(p for p in seen if not p[1]) == [("Profile 2", None)], seen
    assert sorted(p[1] for p in seen if p[1]) == sorted(fx.EDGE_SNAPSHOTS), \
        [(s.root_dir, _snapshot_of(s)) for s in edge]
    assert sorted(_snapshot_of(s) for s in brave if _snapshot_of(s)) == \
        sorted(fx.BRAVE_SNAPSHOTS)
    assert len([s for s in brave if not _snapshot_of(s)]) == 1
    for s in sources:
        parts = [p.lower() for p in os.path.normpath(s.root_dir).split(os.sep)]
        assert ("snapshots" in parts) == bool(_snapshot_of(s)), \
            (s.root_dir, _snapshot_of(s))


def test_the_snapshot_column_is_in_the_schema():
    assert "snapshot TEXT" in BC.TABLE_SCHEMAS["browser_history"]
    assert "UNIQUE(source_path, visit_id)" in \
        BC.TABLE_SCHEMAS["browser_history"]


def test_every_snapshot_row_is_kept_and_marked(snap_tree):
    users, out = snap_tree
    result, _s = fx.parse(users, out)
    assert result["success"], result
    live = fx.count(out, "browser_history", "WHERE url LIKE ? AND "
                    "(snapshot IS NULL OR snapshot = '')",
                    ("https://edge-p2.example/%",))
    assert live == fx.EDGE_PROFILE2_ROWS
    for version in fx.EDGE_SNAPSHOTS:
        held = fx.EDGE_PROFILE2_ROWS + (1 if version == fx.EDGE_SNAPSHOTS[0]
                                        else 0)
        assert fx.count(out, "browser_history", "WHERE snapshot = ?",
                        (version,)) == held, version
    for version in fx.BRAVE_SNAPSHOTS:
        assert fx.count(out, "browser_history", "WHERE snapshot = ?",
                        (version,)) == fx.BRAVE_ROWS, version
    # a snapshot row's source_path is the snapshot's own History
    bad = fx.rows(out, "SELECT source_path FROM browser_history WHERE "
                       "snapshot IS NOT NULL AND snapshot <> '' AND "
                       "source_path NOT LIKE '%Snapshots%'")
    assert bad == [], bad[:3]


def test_a_visit_only_a_snapshot_holds_survives_a_reparse(snap_tree):
    users, out = snap_tree
    fx.parse(users, out)
    where = ("WHERE url = ?", (fx.EDGE_EXPIRED["url"],))
    got = fx.rows(out, "SELECT snapshot, source_path FROM browser_history "
                       + where[0], where[1])
    assert len(got) == 1, got
    assert got[0]["snapshot"] == fx.EDGE_SNAPSHOTS[0]
    total = fx.count(out, "browser_history")
    again, _s = fx.parse(users, out)
    assert fx.count(out, "browser_history") == total
    assert again.get("inserted", 0) == 0
    assert fx.count(out, "browser_history", *where) == 1


def test_live_discovery_takes_the_same_rule(snap_tree):
    """The live parse walks the same discover_profiles: the snapshots are
    found and marked there too, and the live profile once."""
    users, _out = snap_tree
    root = os.path.join(users, fx.SNAP_USER)
    sources = BC.discover_profiles([(fx.SNAP_USER, root,
                                     "S-1-5-21-1-2-3-1001")])
    live = sorted((s.browser, s.profile) for s in sources
                  if s.vendor == "chromium" and not _snapshot_of(s))
    assert live == [("Brave", "Default"), ("Edge", "Profile 2")], live
    marked = [s for s in sources if _snapshot_of(s)]
    assert len(marked) == len(fx.EDGE_SNAPSHOTS) + len(fx.BRAVE_SNAPSHOTS)


def test_eye_says_what_a_snapshot_row_is():
    with open(os.path.join(ROOT, "configs", "knowledge_base",
                           "browser_knowledge.md"), encoding="utf-8") as h:
        text = h.read()
    assert "snapshot" in text and "Snapshots" in text
    assert re.search(r"`snapshot`", text), "the column is not named"
