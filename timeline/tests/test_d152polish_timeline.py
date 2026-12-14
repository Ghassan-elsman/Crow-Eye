"""D152-POLISH, the Timeline's part: what the frozen-EXE test of 0.15.2 found.

1. An event label is looked up by ID alone. System 7001 from
   Microsoft-Windows-Winlogon read "Service dependency failed", which is
   Service Control Manager's 7001. Labels key on (provider, ID). An unknown
   provider with a known ID gets a neutral label ("Event 7001"), and the
   session lane's logon/lock types are read the same way.
2. The heatmap's Day Details has no Imported Evidence line. Every family with
   marks that day is counted and labelled.
3. At 1920 px the pill bar scrolls sideways, so Live Processes sits off the
   right edge (shot 18_pills_scrolled.png). Every pill is visible at 1920 px.
4. (the bridge's part) A sparse case logged about 304 "Database not found"
   WARNINGs. Each missing database is one INFO/DEBUG line per session.

Synthetic databases in temporary folders only. The event log tables are built
from WinLog_Claw's own DDL.
"""
import gc
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from timeline.data import artifact_map as AM  # noqa: E402
from timeline.timeline_bridge import TimelineBridge  # noqa: E402

UI = os.path.join(ROOT, "timeline", "react-timeline", "src")
LOGS = ("SystemLogs", "ApplicationLogs", "SecurityLogs")
FOREIGN = "Contoso-Unrelated-Provider"
DAY_START, DAY_END = "2026-03-05T00:00:00Z", "2026-03-06T00:00:00Z"


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


def _case(test):
    case = tempfile.mkdtemp(prefix="d152pol_")
    test.addCleanup(_remove, case)
    return case


def _log_db(case, rows):
    """Log_Claw.db from WinLog_Claw's DDL; rows: (table, EventID, Source, ts)."""
    with open(os.path.join(ROOT, "Artifacts_Collectors", "WinLog_Claw.py"),
              encoding="utf-8") as fh:
        src = fh.read()
    con = sqlite3.connect(os.path.join(case, "Log_Claw.db"))
    for t in LOGS:
        m = re.search(r"CREATE TABLE IF NOT EXISTS %s \(.*?\)'''" % t, src, re.S)
        if not m:
            raise AssertionError("control: %s DDL not found in WinLog_Claw.py" % t)
        con.execute(m.group(0)[:-3])
    for table, eid, source, ts in rows:
        con.execute('INSERT INTO "%s" (EventID, Source, EventTimestampUTC, '
                    'Keywords, EventDescription) VALUES (?, ?, ?, ?, ?)'
                    % table, (eid, source, ts, "", "synthetic"))
    con.commit()
    con.close()


def _at(n):
    return "2026-03-05 %02d:%02d:%02d" % (10 + n // 3600, (n // 60) % 60, n % 60)


# ----------------------------------------------------------------------------
# 1. Event labels key on (provider, ID)
# ----------------------------------------------------------------------------

class EventLabelsKeyOnTheProvider(unittest.TestCase):

    def labelled(self, rows, include_all=True):
        case = _case(self)
        _log_db(case, rows)
        return json.loads(TimelineBridge(case).getEventLogData(
            DAY_START, DAY_END, include_all))

    def test_winlogon_7001_is_not_a_service_dependency_failure(self):
        for include_all in (True, False):
            got = [r for r in self.labelled(
                [("SystemLogs", 7001, "Microsoft-Windows-Winlogon", _at(0))],
                include_all) if r.get("EventID") == 7001]
            if include_all:
                self.assertEqual(1, len(got), "control: the row is returned")
            for r in got:
                self.assertNotEqual("Service dependency failed", r["subType"],
                                    "Winlogon 7001 is labelled as Service "
                                    "Control Manager's 7001")
                self.assertIn("7001", r["subType"], "a neutral label names "
                              "the ID: %r" % r["subType"])
                self.assertFalse(r.get("significant"), r)

    def test_an_unknown_provider_with_a_known_id_is_neutral(self):
        rows = [(log, eid, FOREIGN, _at(n)) for n, (eid, (log, _l))
                in enumerate(sorted(AM.SIGNIFICANT_EVENT_IDS.items()))]
        meanings = {lab for _log, lab in AM.SIGNIFICANT_EVENT_IDS.values()}
        got = self.labelled(rows)
        self.assertEqual(len(rows), len(got), "control: every row returned")
        wrong = sorted((r["EventID"], r["subType"]) for r in got
                       if r["subType"] in meanings or r.get("significant"))
        self.assertEqual([], wrong, "IDs labelled by ID alone, whatever "
                         "provider wrote them (ID, label): %s" % wrong)

    def test_control_the_known_providers_keep_their_labels(self):
        known = [("SystemLogs", 7001, "Service Control Manager", "Service dependency failed"),
                 ("SystemLogs", 7045, "Service Control Manager", "Service installed"),
                 ("SecurityLogs", 4688, "Microsoft-Windows-Security-Auditing", "Process created"),
                 ("SystemLogs", 41, "Microsoft-Windows-Kernel-Power", "Unexpected shutdown"),
                 ("ApplicationLogs", 1000, "Application Error", "Application crash")]
        got = self.labelled([(t, e, s, _at(n)) for n, (t, e, s, _l)
                             in enumerate(known)], include_all=False)
        self.assertEqual(sorted((e, l) for _t, e, _s, l in known),
                         sorted((r["EventID"], r["subType"]) for r in got))

    def test_a_foreign_4624_is_not_a_logon_on_the_session_lane(self):
        case = _case(self)
        _log_db(case, [("SecurityLogs", 4624, FOREIGN, _at(0)),
                       ("SecurityLogs", 4800, FOREIGN, _at(5)),
                       ("SecurityLogs", 4624, "Microsoft-Windows-Security-Auditing",
                        _at(10))])
        got = json.loads(TimelineBridge(case).getSessionData(DAY_START, DAY_END))
        events = got.get("events", []) if isinstance(got, dict) else got
        typed = sorted((e.get("event_id"), e.get("type")) for e in events
                       if e.get("source") == "security")
        self.assertEqual([(4624, "login")], typed, "the session lane types "
                         "Security 4624/4800 by ID alone: %s" % typed)


# ----------------------------------------------------------------------------
# 2. Day Details lists Imported Evidence
# ----------------------------------------------------------------------------

def _source_labels():
    with open(os.path.join(UI, "components", "HeatmapView.jsx"),
              encoding="utf-8") as fh:
        text = fh.read()
    block = text[text.index("const SOURCE_LABELS"):]
    block = block[:block.index("};")]
    return dict(re.findall(r"'(\w+)':\s*'([^']+)'", block))


class DayDetailsListsImportedEvidence(unittest.TestCase):

    def setUp(self):
        self.case = _case(self)
        folder = os.path.join(self.case, "Imported_Evidence")
        os.makedirs(folder)
        con = sqlite3.connect(os.path.join(folder, "external_tool.db"))
        con.execute("CREATE TABLE events (timestamp TEXT, name TEXT)")
        con.execute("INSERT INTO events VALUES ('2026-03-05 10:00:00', 'beacon.exe')")
        con.execute("INSERT INTO events VALUES ('2026-03-05 11:00:00', 'beacon.exe')")
        con.commit()
        con.close()

    def test_control_the_imported_rows_are_marks(self):
        got = json.loads(TimelineBridge(self.case).getImportedData(
            DAY_START, DAY_END))
        self.assertEqual(2, len(got))

    def test_the_day_counts_hold_the_imported_rows_under_a_label(self):
        got = json.loads(TimelineBridge(self.case).getAggregatedCounts(
            "2026-03-01T00:00:00Z", "2026-03-10T00:00:00Z"))
        by_key = {}
        for key, rows in got.items():
            if isinstance(rows, list):
                n = sum(int(r.get("count") or 0) for r in rows
                        if r.get("day") == "2026-03-05")
                if n:
                    by_key[key] = n
        self.assertEqual(2, sum(by_key.values()), "the day's counts leave out "
                         "the imported evidence it has marks for: %s" % by_key)
        labels = _source_labels()
        self.assertEqual([], [k for k in by_key if k not in labels],
                         "a family counted for the day has no Day Details "
                         "label: %s" % by_key)


# ----------------------------------------------------------------------------
# 3. Every pill is visible at 1920 px
# ----------------------------------------------------------------------------

def _css_block(css, selector):
    m = re.search(r"(?m)^%s\s*\{([^}]*)\}" % re.escape(selector), css)
    if not m:
        raise AssertionError("control: %s not found in timeline.css" % selector)
    return m.group(1)


class EveryPillIsVisibleAt1920(unittest.TestCase):
    """Read from the source: no browser is available to lay the bar out. The
    bar passes if it wraps onto more rows (flex-wrap: wrap, and no fixed
    height to clip them), or if one row of what it renders fits in 1920 px.

    A row's width is estimated from the labels, measured on the EXE shots at
    1920 px:
    - the bar's 16 px padding each side, and 6 px between pills;
    - each pill is 60 px plus 4.2 px per label character. That is measured
      from "LNK / Jump Lists" (126 px) and "Registry key times (<=)"
      (155 px), and it predicts "Recycle Bin" (100 px) within 5 px;
    - the SRUM legend (Foreground, Background, Face Time) is 170 px.

    That gives about 2,250 px for the 18 pills at 9e6f39a. Shot
    18_pills_scrolled.png shows about 340 px hidden, which is 2,260 in all."""

    def setUp(self):
        with open(os.path.join(UI, "styles", "timeline.css"), encoding="utf-8") as fh:
            self.css = fh.read()
        with open(os.path.join(UI, "components", "PillBar.jsx"), encoding="utf-8") as fh:
            self.bar = fh.read()
        with open(os.path.join(UI, "utils", "formatters.js"), encoding="utf-8") as fh:
            text = fh.read()
        block = text[text.index("export const ARTIFACT_CONFIG"):]
        block = block[:block.index("};")]
        self.labels = re.findall(r"label:\s*'([^']*)'", block)
        self.assertGreater(len(self.labels), 10, "control: the pills read")

    def row_width(self):
        pills = sum(60 + 4.2 * len(l) for l in self.labels)
        return int(32 + pills + 6 * (len(self.labels) - 1) + 170)

    def test_every_pill_fits_or_the_bar_wraps(self):
        if "Object.entries(ARTIFACT_CONFIG).map" not in self.bar:
            self.fail("control: PillBar no longer renders ARTIFACT_CONFIG in "
                      "one map - the test author re-takes this pin")
        bar = _css_block(self.css, ".pillbar")
        wraps = (re.search(r"flex-wrap\s*:\s*wrap", bar)
                 and not re.search(r"(?m)^\s*height\s*:", bar))
        if wraps:
            return
        self.assertLessEqual(self.row_width(), 1920, "the pill bar is one "
                             "row of about %d px that scrolls sideways at "
                             "1920 px, so pills sit off screen"
                             % self.row_width())


# ----------------------------------------------------------------------------
# 4. A missing database is one quiet line per session
# ----------------------------------------------------------------------------

def _db_names():
    names = set(AM.ARTIFACT_DB_MAPPING.values())
    for alts in getattr(AM, "ARTIFACT_DB_ALTERNATIVES", {}).values():
        names.update(alts)
    return {n for n in names if n.lower().endswith(".db")}


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class AMissingDatabaseIsOneQuietLine(unittest.TestCase):
    """A case holding only processes.db (a sparse case): every other
    database the Timeline asks for is missing."""

    def setUp(self):
        self.case = _case(self)
        sqlite3.connect(os.path.join(self.case, "processes.db")).close()
        self.handler = _Records()
        root = logging.getLogger()
        self.level = root.level
        root.addHandler(self.handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, self.handler)
        self.addCleanup(root.setLevel, self.level)

    def open_timeline(self):
        b = TimelineBridge(self.case)
        for _ in range(2):
            b.getTimeBounds()
            b.getAggregatedCounts(DAY_START, DAY_END)
            b.getSessionData(DAY_START, DAY_END)
            b.getPrefetchData(DAY_START, DAY_END)
            b.getBamData(DAY_START, DAY_END)
            b.getRegistryData(DAY_START, DAY_END)
            b.getAmcacheData(DAY_START, DAY_END)
            b.getEventLogData(DAY_START, DAY_END, False)
            b.getSrumAppData(DAY_START, DAY_END)
            b.getLnkData(DAY_START, DAY_END)

    def about_missing(self):
        out = {}
        for r in self.handler.records:
            msg = r.getMessage()
            for name in _db_names():
                if name in msg and name != "processes.db":
                    out.setdefault(name, []).append(r)
        return out

    def test_each_missing_database_is_named_once(self):
        self.open_timeline()
        many = {n: len(rs) for n, rs in self.about_missing().items()
                if len(rs) > 1}
        self.assertEqual({}, many, "missing databases named more than once "
                         "(%d lines in all): %s"
                         % (sum(len(r) for r in self.about_missing().values()),
                            many))

    def test_a_missing_database_is_not_a_warning(self):
        self.open_timeline()
        loud = sorted({(n, logging.getLevelName(r.levelno))
                       for n, rs in self.about_missing().items() for r in rs
                       if r.levelno >= logging.WARNING})
        self.assertEqual([], loud, "a missing optional database is logged "
                         "at WARNING or above: %s" % loud[:6])

    def test_a_second_opening_in_the_session_says_nothing_new(self):
        self.open_timeline()
        before = sum(len(r) for r in self.about_missing().values())
        self.open_timeline()
        after = sum(len(r) for r in self.about_missing().values())
        self.assertEqual(before, after, "opening the Timeline again in the "
                         "same session reports the missing databases again")


if __name__ == "__main__":
    unittest.main()
