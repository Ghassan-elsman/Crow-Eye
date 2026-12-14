"""Round UB2: the browser trees the locked
tests parse, built in a temporary folder, shaped as real machines
were (read-only audit of 2026-11-15, anonymised).

    reception(base)          one workstation's twelve profiles: 26,779
                             Chromium history rows (24,308 of them in Edge
                             Default, the profile the memory budget stopped
                             on) and 1,298 Firefox rows
    opera(base)              WORKSTATION-02's Opera and Opera GX, which keep
                             their profile at `Opera Stable\\Default` with no
                             `User Data` folder, and an older Opera whose
                             profile IS the vendor folder
    snapshots(base)          another workstation's Edge Profile 2 (914 visits) beside
                             two `Snapshots\\<version>\\Profile 2` copies, and
                             Brave with three snapshot copies
    navigation(base)         one Chrome profile whose visits carry the
                             browser's own record of who navigated:
                             visit_source rows (6, 2, 0 and none) and
                             transition qualifiers

Nothing here is anyone's evidence: the hosts are example and test names, the
users are `reception`, `ops` and `owner`.

Everything goes through the parser's own chain - discover_offline_profiles
then parse_browser_data - never a reader of our own, so the tests exercise
the product rather than going round it.
"""

import json
import os
import sqlite3
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import Artifacts_Collectors.Browser_Claw as BC  # noqa: E402

WEBKIT_EPOCH = 11644473600
DAY = 86400

# 2026-11-11 15:10:00 UTC: reception's last Chromium visit.
LAST_CHROMIUM = 1794409800
# 2026-11-06 12:00:00 UTC: its last Firefox visit.
LAST_GECKO = 1793966400

# Chromium's page-transition qualifiers (ui/base/page_transition_types.h).
BLOCKED = 0x00800000
FORWARD_BACK = 0x01000000
FROM_ADDRESS_BAR = 0x02000000
HOME_PAGE = 0x04000000
FROM_API = 0x08000000
CHAIN_START = 0x10000000
CHAIN_END = 0x20000000
CLIENT_REDIRECT = 0x40000000
SERVER_REDIRECT = 0x80000000

# The core types (the low byte), as the parser has always worded them.
LINK, TYPED, AUTO_BOOKMARK, FORM_SUBMIT, RELOAD = 0, 1, 2, 7, 8

# visit_source (components/history/core/browser/history_types.h): 0 synced,
# 1 browsed (Chromium writes no row for it), 2 extension, 3 to 5 imported,
# 6 SOURCE_ACTOR (Gemini in Chrome's agent), 7 OS migration.
SOURCE_SYNCED, SOURCE_BROWSED, SOURCE_EXTENSION, SOURCE_ACTOR = 0, 1, 2, 6


def webkit(unix):
    return int((unix + WEBKIT_EPOCH) * 1000000)


def prtime(unix):
    return int(unix * 1000000)


def _mkdirs(path):
    os.makedirs(path, exist_ok=True)
    return path


def chromium_history(path, visits, source_table=True):
    """A Chromium `History` database. `visits` are dicts: url, t (unix
    seconds), transition (the full mask), source (the visit_source row's
    value, None for no row). `source_table` False writes a History from
    before visit_source existed."""
    _mkdirs(os.path.dirname(path))
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url LONGVARCHAR,"
                " title LONGVARCHAR, visit_count INTEGER DEFAULT 0 NOT NULL,"
                " typed_count INTEGER DEFAULT 0 NOT NULL, last_visit_time"
                " INTEGER NOT NULL, hidden INTEGER DEFAULT 0 NOT NULL)")
    con.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER NOT"
                " NULL, visit_time INTEGER NOT NULL, from_visit INTEGER,"
                " transition INTEGER DEFAULT 0 NOT NULL, segment_id INTEGER,"
                " visit_duration INTEGER DEFAULT 0 NOT NULL)")
    if source_table:
        con.execute("CREATE TABLE visit_source (id INTEGER PRIMARY KEY,"
                    " source INTEGER NOT NULL)")
    con.execute("CREATE TABLE keyword_search_terms (keyword_id INTEGER NOT"
                " NULL, url_id INTEGER NOT NULL, term LONGVARCHAR NOT NULL,"
                " normalized_term LONGVARCHAR NOT NULL)")
    url_ids = {}
    for i, v in enumerate(visits, 1):
        uid = url_ids.get(v["url"])
        if uid is None:
            uid = len(url_ids) + 1
            url_ids[v["url"]] = uid
            con.execute("INSERT INTO urls (id, url, title, visit_count,"
                        " typed_count, last_visit_time) VALUES (?, ?, ?, 1,"
                        " 0, ?)", (uid, v["url"], v.get("title") or v["url"],
                                   webkit(v["t"])))
        con.execute("INSERT INTO visits (id, url, visit_time, from_visit,"
                    " transition) VALUES (?, ?, ?, 0, ?)",
                    (i, uid, webkit(v["t"]), int(v.get("transition", LINK))))
        if source_table and v.get("source") is not None:
            con.execute("INSERT INTO visit_source (id, source) VALUES (?, ?)",
                        (i, int(v["source"])))
    con.commit()
    con.close()
    return path


def gecko_places(path, visits):
    _mkdirs(os.path.dirname(path))
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url"
                " LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER"
                " DEFAULT 0, typed INTEGER DEFAULT 0, last_visit_date"
                " INTEGER)")
    con.execute("CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY,"
                " from_visit INTEGER, place_id INTEGER, visit_date INTEGER,"
                " visit_type INTEGER, session INTEGER)")
    ids = {}
    for i, v in enumerate(visits, 1):
        pid = ids.get(v["url"])
        if pid is None:
            pid = len(ids) + 1
            ids[v["url"]] = pid
            con.execute("INSERT INTO moz_places (id, url, title, visit_count,"
                        " typed, last_visit_date) VALUES (?, ?, ?, 1, 0, ?)",
                        (pid, v["url"], v["url"], prtime(v["t"])))
        con.execute("INSERT INTO moz_historyvisits (id, from_visit, place_id,"
                    " visit_date, visit_type, session) VALUES (?, 0, ?, ?, 1,"
                    " 0)", (i, pid, prtime(v["t"])))
    con.commit()
    con.close()
    return path


def preferences(profile_dir):
    _mkdirs(profile_dir)
    with open(os.path.join(profile_dir, "Preferences"), "w",
              encoding="utf-8") as handle:
        json.dump({"profile": {"name": os.path.basename(profile_dir)}},
                  handle)


def local_state(folder):
    _mkdirs(folder)
    with open(os.path.join(folder, "Local State"), "w",
              encoding="utf-8") as handle:
        json.dump({"os_crypt": {}}, handle)


def visits(n, last, host, step=None, transition=LINK | CHAIN_START
           | CHAIN_END, source=None):
    """`n` visits ending at `last`, one host, `step` seconds apart (spread
    over 98 days by default), each a distinct page."""
    step = step or max(1, int(98 * DAY / max(n, 1)))
    return [{"url": "https://%s/p%d" % (host, i), "t": last - i * step,
             "transition": transition, "source": source}
            for i in range(n)]


# One workstation (reception), 2026-11-15: "Found 12 profile(s): Brave,
# Chrome, Cursor, Edge, Firefox, VS Code"; the memory budget stopped the
# parse on profile 7 of 12, Edge Default, which holds 24,308 history rows;
# the server held 26,779 Chromium and 1,298 Firefox history rows.
RECEPTION_USER = "reception"
RECEPTION_CHROMIUM = (
    # (browser, vendor folder under Local, profile, history rows or None)
    ("Chrome", ("Google", "Chrome"), "Default", 2000),
    ("Chrome", ("Google", "Chrome"), "Profile 1", 300),
    ("Chrome", ("Google", "Chrome"), "Profile 4", 100),
    ("Chrome", ("Google", "Chrome"), "Profile 5", 50),
    ("Chrome", ("Google", "Chrome"), "System Profile", None),
    ("Chrome", ("Google", "Chrome"), "Guest Profile", None),
    ("Edge", ("Microsoft", "Edge"), "Default", 24308),
    ("Edge", ("Microsoft", "Edge"), "Guest Profile", None),
    ("Brave", ("BraveSoftware", "Brave-Browser"), "Default", 21),
)
RECEPTION_GECKO_ROWS = 1298
RECEPTION_CHROMIUM_ROWS = 26779
RECEPTION_PROFILES = 12
EDGE_DEFAULT_ROWS = 24308


def reception(base):
    """The users folder of reception's tree; returns its path."""
    users = _mkdirs(os.path.join(base, "Users"))
    home = os.path.join(users, RECEPTION_USER)
    local = os.path.join(home, "AppData", "Local")
    roaming = os.path.join(home, "AppData", "Roaming")
    for browser, vendor, profile, rows in RECEPTION_CHROMIUM:
        user_data = os.path.join(local, *vendor + ("User Data",))
        local_state(user_data)
        prof = os.path.join(user_data, profile)
        preferences(prof)
        if rows:
            chromium_history(os.path.join(prof, "History"),
                             visits(rows, LAST_CHROMIUM,
                                    "%s-%s.example" % (
                                        browser.lower(),
                                        profile.replace(" ", "").lower())))
    ff = os.path.join(roaming, "Mozilla", "Firefox")
    _mkdirs(os.path.join(ff, "Profiles", "rcpt0001.default-release"))
    with open(os.path.join(ff, "profiles.ini"), "w") as handle:
        handle.write("[Profile0]\nName=default-release\nIsRelative=1\n"
                     "Path=Profiles/rcpt0001.default-release\n")
    gecko_places(os.path.join(ff, "Profiles", "rcpt0001.default-release",
                              "places.sqlite"),
                 visits(RECEPTION_GECKO_ROWS, LAST_GECKO, "firefox.example"))
    # Two Electron apps, each with a Local Storage store (Cursor, VS Code).
    for app in ("Cursor", "Code"):
        _mkdirs(os.path.join(roaming, app, "Local Storage", "leveldb"))
    return users


# WORKSTATION-02: OPERA.EXE 130 runs, the last on 11-14; the collector
# copied ...\Roaming\Opera Software\Opera Stable\Default\... and the parser's
# profile list never named Opera.
OPERA_USER = "ops"
OPERA_ROWS = 37
OPERA_GX_ROWS = 12
OPERA_LEGACY_ROWS = 5


def opera(base, gx=True, legacy_user=None):
    users = _mkdirs(os.path.join(base, "Users"))
    roaming = os.path.join(users, OPERA_USER, "AppData", "Roaming",
                           "Opera Software")
    stable = os.path.join(roaming, "Opera Stable")
    local_state(stable)
    preferences(os.path.join(stable, "Default"))
    chromium_history(os.path.join(stable, "Default", "History"),
                     visits(OPERA_ROWS, LAST_CHROMIUM, "opera.example"))
    # Opera keeps its cache under Local, at the mirror path.
    _mkdirs(os.path.join(users, OPERA_USER, "AppData", "Local",
                         "Opera Software", "Opera Stable", "Default",
                         "Cache", "Cache_Data"))
    if gx:
        gx_root = os.path.join(roaming, "Opera GX Stable")
        local_state(gx_root)
        preferences(os.path.join(gx_root, "Default"))
        chromium_history(os.path.join(gx_root, "Default", "History"),
                         visits(OPERA_GX_ROWS, LAST_CHROMIUM, "operagx.example"))
    if legacy_user:
        # An older Opera: History and Preferences in the vendor folder itself.
        old = os.path.join(users, legacy_user, "AppData", "Roaming",
                           "Opera Software", "Opera Stable")
        local_state(old)
        preferences(old)
        chromium_history(os.path.join(old, "History"),
                         visits(OPERA_LEGACY_ROWS, LAST_CHROMIUM,
                                "opera-legacy.example"))
    return users


# Another workstation: "Edge Profile 2 with 914 rows appears 3 times", and Brave has
# three snapshot copies.
SNAP_USER = "owner"
EDGE_PROFILE2_ROWS = 914
EDGE_SNAPSHOTS = ("128.0.2739.79", "129.0.2792.65")
BRAVE_ROWS = 40
BRAVE_SNAPSHOTS = ("1.68.141", "1.69.153", "1.70.117")
# 2026-10-22: the owner's last browsing.
LAST_OWNER = 1792670400
# A visit only the oldest Edge snapshot holds (round UB2's review, R1).
EDGE_EXPIRED = {"url": "https://edge-p2.example/expired-only-in-snapshot",
                "t": LAST_OWNER - 200 * DAY, "transition": LINK | CHAIN_START
                | CHAIN_END, "source": None}


def snapshots(base):
    users = _mkdirs(os.path.join(base, "Users"))
    local = os.path.join(users, SNAP_USER, "AppData", "Local")
    edge = os.path.join(local, "Microsoft", "Edge", "User Data")
    local_state(edge)
    rows = visits(EDGE_PROFILE2_ROWS, LAST_OWNER, "edge-p2.example")
    for prof in [os.path.join(edge, "Profile 2")] + [
            os.path.join(edge, "Snapshots", v, "Profile 2")
            for v in EDGE_SNAPSHOTS]:
        preferences(prof)
        # The oldest snapshot still holds a visit the live profile has
        # since expired (Chromium keeps 90 days): evidence only it has.
        held = rows + ([EDGE_EXPIRED] if EDGE_SNAPSHOTS[0] in prof else [])
        chromium_history(os.path.join(prof, "History"), held)
    brave = os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data")
    local_state(brave)
    brows = visits(BRAVE_ROWS, LAST_OWNER, "brave.example")
    for prof in [os.path.join(brave, "Default")] + [
            os.path.join(brave, "Snapshots", v, "Default")
            for v in BRAVE_SNAPSHOTS]:
        preferences(prof)
        chromium_history(os.path.join(prof, "History"), brows)
    return users


# One Chrome profile, each visit's own record of who navigated.
NAV_USER = "ops"
T0 = LAST_CHROMIUM - 3600
NAVIGATION = (
    # (url, transition mask, visit_source row, what the browser recorded)
    ("https://gemini-acted.example/", LINK | CHAIN_START | CHAIN_END,
     SOURCE_ACTOR, "Gemini in Chrome's agent navigated"),
    ("https://extension-opened.example/", LINK | CHAIN_START | CHAIN_END,
     SOURCE_EXTENSION, "an extension added the visit"),
    ("https://synced.example/", LINK | CHAIN_START | CHAIN_END,
     SOURCE_SYNCED, "synced from another device"),
    ("https://typed.example/", TYPED | FROM_ADDRESS_BAR | CHAIN_START
     | CHAIN_END, None, "typed in the address bar"),
    ("https://from-program.example/", LINK | FROM_API | CHAIN_START
     | CHAIN_END, None, "opened by another program"),
    ("https://clicked.example/", LINK | CHAIN_START | CHAIN_END, None,
     "a link clicked"),
    ("https://redirected.example/", LINK | SERVER_REDIRECT | CHAIN_END,
     None, "the end of a server redirect"),
    ("https://back.example/", LINK | FORWARD_BACK | CHAIN_START | CHAIN_END,
     None, "the back button"),
)


def navigation(base, source_table=True, signed_redirect=True):
    """`signed_redirect`: the redirect's mask is written as Chromium wrote it
    in older Histories, a signed 32-bit integer (negative)."""
    users = _mkdirs(os.path.join(base, "Users"))
    user_data = os.path.join(users, NAV_USER, "AppData", "Local", "Google",
                             "Chrome", "User Data")
    local_state(user_data)
    prof = os.path.join(user_data, "Default")
    preferences(prof)
    rows = []
    for i, (url, mask, source, _words) in enumerate(NAVIGATION):
        stored = mask
        if signed_redirect and mask & 0x80000000:
            stored = mask - (1 << 32)
        rows.append({"url": url, "t": T0 + i * 60, "transition": stored,
                     "source": source})
    chromium_history(os.path.join(prof, "History"), rows,
                     source_table=source_table)
    return users


def parse(users_dir, out_dir, **kwargs):
    """discover_offline_profiles then parse_browser_data, as Crow-Eye's
    offline route and Sentinel's preserved route both call them."""
    sources = BC.discover_offline_profiles([users_dir])
    return BC.parse_browser_data(out_dir, offline_mode=True,
                                 source_roots=sources, **kwargs), sources


def db_path(out_dir):
    return os.path.join(out_dir, BC.OUTPUT_DB_NAME)


def count(out_dir, table, where="", args=()):
    con = sqlite3.connect(db_path(out_dir))
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                           "AND name=?", (table,)).fetchone():
            return 0
        return con.execute("SELECT COUNT(*) FROM %s %s" % (table, where),
                           args).fetchone()[0]
    finally:
        con.close()


def rows(out_dir, sql, args=()):
    con = sqlite3.connect(db_path(out_dir))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def columns(out_dir, table):
    con = sqlite3.connect(db_path(out_dir))
    try:
        return [r[1] for r in con.execute("PRAGMA table_info(%s)" % table)]
    finally:
        con.close()
