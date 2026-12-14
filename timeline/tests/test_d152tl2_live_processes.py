"""D152-TL2: the live process snapshot on the Timeline.

The bridge is driven on synthetic cases (L1, L3, L4, M1's data). The front
end (M1's marks, L2's colour and icon, L4's Week view) is read as source: no
react-timeline node_modules exists in any worktree, and nothing is installed.

L1. `processes.db` was not in `TimelineBridge._BOUNDS_SOURCES`: a case
    holding only the snapshot opened on "No forensic data available", and a
    process row outside the other sources' span could not be reached.
      * The bounds read both process tables, at the times the map plots.
      * A processes-only case has a span, from its first process start to
        its last connection.
      * Beside an event log that ends earlier, the span reaches the
        connection after it.
L2. The Live Processes pill's colour #fb923c is `--dot-modify` (and
    `--srum-bg`), and its gear is BAM's.
      * Its colour is no other pill's, and no colour token's in the
        timeline's style sheets; and it is not red (red is urgent only).
      * Its icon is no other pill's, and LaneIcon knows it.
L3. A connection's label was "TCP 203.0.113.9:4444": `owner_image` was sent
    and never shown.
      * The label (e.g. "TCP 203.0.113.9:4444 · evil.exe") or the hover
        tooltip names the owning process's image; without a known owner the
        label has no dangling separator and no "None".
L4. The per-day counts (getAggregatedCounts "processes", which the Week view
    counts as executions) held every connection opening too.
      * "processes" counts process starts only.
M1 (data). The bridge sends each process and each connection as its own
    row with its own row_id - the guard behind the front end's pin.

Synthetic databases in a temporary folder only (Process_Claw's own DDL).
"""
import gc
import json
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

from Artifacts_Collectors import Process_Claw as PC  # noqa: E402
from timeline.timeline_bridge import TimelineBridge  # noqa: E402

UI = os.path.join(ROOT, "timeline", "react-timeline", "src")
START, END = "2026-03-01T00:00:00Z", "2026-03-10T00:00:00Z"
SAME_SECOND = "2026-03-05 10:00:00"
EVIL = "evil.exe"


def _remove(folder):
    """A bridge query that fails leaves its SQLite connection to the
    collector, and Windows will not delete an open database: collect first."""
    gc.collect()
    shutil.rmtree(folder, True)


def _process_case(folder, svchosts=(101, 102, 103)):
    """processes.db: three svchost.exe started in the same second, evil.exe,
    two same-second connections to one address from two svchosts, one from
    evil.exe, and one whose owner is not in the snapshot."""
    con = sqlite3.connect(os.path.join(folder, "processes.db"))
    for ddl in PC.DDL.values():
        con.execute(ddl)
    for pid in svchosts:
        con.execute("INSERT INTO processes (pid, ppid, process_create_time, "
                    "image_path, image_name) VALUES (?, 4, ?, "
                    "'C:\\Windows\\System32\\svchost.exe', 'svchost.exe')",
                    (pid, SAME_SECOND))
    con.execute("INSERT INTO processes (pid, ppid, process_create_time, "
                "image_path, image_name) VALUES (666, 4, '2026-03-05 09:00:00', "
                "'C:\\Users\\Public\\evil.exe', ?)", (EVIL,))
    conn = ("INSERT INTO process_connections (pid, process_create_time, "
            "protocol, local_address, local_port, remote_address, remote_port, "
            "state, connection_create_time) VALUES (?, ?, 'tcp', '10.0.0.2', ?, "
            "'203.0.113.9', 4444, 'ESTABLISHED', ?)")
    con.execute(conn, (101, SAME_SECOND, 50000, "2026-03-05 11:00:00"))
    con.execute(conn, (102, SAME_SECOND, 50001, "2026-03-05 11:00:00"))
    con.execute(conn, (666, "2026-03-05 09:00:00", 50002, "2026-03-05 11:30:00"))
    con.execute(conn, (999, "2026-03-04 08:00:00", 50003, "2026-03-05 11:45:00"))
    con.commit()
    con.close()


class _Case(unittest.TestCase):

    def setUp(self):
        self.case = tempfile.mkdtemp(prefix="d152tl2_")
        self.addCleanup(_remove, self.case)
        _process_case(self.case)

    def bridge(self):
        return TimelineBridge(self.case)


# ----------------------------------------------------------------------------
# L1. The case span
# ----------------------------------------------------------------------------

class TheCaseSpan(_Case):

    def test_the_bounds_read_both_process_tables(self):
        sources = set(TimelineBridge._BOUNDS_SOURCES)
        self.assertIn(("processes.db", "processes", "process_create_time"),
                      sources)
        self.assertIn(("processes.db", "process_connections",
                       "connection_create_time"), sources)

    def test_a_processes_only_case_has_a_span(self):
        got = json.loads(self.bridge().getTimeBounds())
        self.assertIsNotNone(got.get("start"), "a case holding only the live "
                             "process snapshot has no span: the timeline opens "
                             "on 'No forensic data available'")
        self.assertTrue(str(got["start"]).startswith("2026-03-04 08:00")
                        or str(got["start"]).startswith("2026-03-05 09:00"),
                        got)
        self.assertTrue(str(got["end"]).startswith("2026-03-05 11:45"), got)

    def test_the_span_reaches_a_connection_after_the_event_log(self):
        con = sqlite3.connect(os.path.join(self.case, "Log_Claw.db"))
        con.execute("CREATE TABLE SystemLogs (EventID INTEGER, "
                    "EventTimestampUTC TEXT)")
        con.execute("INSERT INTO SystemLogs VALUES (6005, '2026-01-10 08:00:00')")
        con.execute("INSERT INTO SystemLogs VALUES (6006, '2026-01-12 18:00:00')")
        con.commit()
        con.close()
        got = json.loads(self.bridge().getTimeBounds())
        self.assertTrue(str(got.get("start")).startswith("2026-01-10"), got)
        self.assertTrue(str(got.get("end")).startswith("2026-03-05 11:45"),
                        "the span ends with the event log: every process row "
                        "after it is out of reach (%r)" % got)


# ----------------------------------------------------------------------------
# L3. The owner on the connection's label; M1's rows
# ----------------------------------------------------------------------------

class TheConnections(_Case):

    def data(self):
        return json.loads(self.bridge().getProcessData(START, END))

    def connection(self, data, local_port):
        found = [c for c in data["connections"]
                 if c.get("local_port") == local_port]
        self.assertEqual(1, len(found), data["connections"])
        return found[0]

    # Whether the owner is named on the label or on the hover is
    # TheOwnerIsShown's question; this one only keeps a label clean.

    def test_without_a_known_owner_the_label_is_clean(self):
        label = self.connection(self.data(), 50003)["filename"]
        self.assertTrue(label.startswith("TCP 203.0.113.9:4444"), label)
        self.assertNotIn("None", label)
        self.assertEqual(label, label.rstrip(" ·-|:"), "a dangling separator: "
                         "%r" % label)

    def test_control_each_process_and_connection_is_its_own_row(self):
        data = self.data()
        svchosts = [p for p in data["processes"]
                    if p.get("image_name") == "svchost.exe"]
        self.assertEqual(3, len(svchosts))
        self.assertEqual(3, len({p["row_id"] for p in svchosts}))
        same = [c for c in data["connections"]
                if c.get("local_port") in (50000, 50001)]
        self.assertEqual(2, len({c["row_id"] for c in same}))


# ----------------------------------------------------------------------------
# L4. The per-day counts
# ----------------------------------------------------------------------------

class ThePerDayCounts(_Case):

    def test_processes_counts_process_starts_only(self):
        got = json.loads(self.bridge().getAggregatedCounts(START, END))
        total = sum(int(r.get("count") or 0) for r in got.get("processes") or [])
        self.assertEqual(4, total, "the per-day 'processes' count, which the "
                         "Week view adds to executions, holds the connection "
                         "openings too: %r" % got.get("processes"))


# ----------------------------------------------------------------------------
# L2. The pill's colour and icon
# ----------------------------------------------------------------------------

_PILL = re.compile(r"^\s*(\w+):\s*\{\s*label:\s*'[^']*',\s*color:\s*'(#[0-9A-Fa-f]{6})'"
                   r",\s*icon:\s*'(\w+)'\s*\}", re.M)
_TOKEN = re.compile(r"--[\w-]+\s*:\s*(#[0-9A-Fa-f]{6})\b")


def _pills():
    with open(os.path.join(UI, "utils", "formatters.js"), encoding="utf-8") as fh:
        text = fh.read()
    block = text[text.index("export const ARTIFACT_CONFIG"):]
    block = block[:block.index("};")]
    return {m.group(1): (m.group(2).lower(), m.group(3))
            for m in _PILL.finditer(block)}


def _tokens():
    found = {}
    styles = os.path.join(UI, "styles")
    for name in sorted(os.listdir(styles)):
        if name.endswith(".css"):
            with open(os.path.join(styles, name), encoding="utf-8") as fh:
                for m in _TOKEN.finditer(fh.read()):
                    found.setdefault(m.group(1).lower(), []).append(
                        "%s %s" % (name, m.group(0).split(":")[0]))
    return found


def _hue_sat(hex_colour):
    r, g, b = (int(hex_colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    hi, lo = max(r, g, b), min(r, g, b)
    if hi == lo:
        return 0.0, 0.0
    d = hi - lo
    sat = d / hi
    if hi == r:
        hue = (60 * ((g - b) / d)) % 360
    elif hi == g:
        hue = 60 * ((b - r) / d) + 120
    else:
        hue = 60 * ((r - g) / d) + 240
    return hue, sat


class ThePillsColourAndIcon(unittest.TestCase):

    def setUp(self):
        self.pills = _pills()
        self.assertIn("processes", self.pills, "control: ARTIFACT_CONFIG read")
        self.assertGreater(len(self.pills), 10)
        self.colour, self.icon = self.pills["processes"]

    def test_its_colour_is_no_other_pills(self):
        same = [k for k, (c, _) in self.pills.items()
                if k != "processes" and c == self.colour]
        self.assertEqual([], same, "Live Processes shares %s" % self.colour)

    def test_its_colour_is_no_semantic_token(self):
        self.assertEqual([], _tokens().get(self.colour, []),
                         "Live Processes' %s is a style token's colour"
                         % self.colour)

    def test_its_colour_is_not_red(self):
        hue, sat = _hue_sat(self.colour)
        self.assertFalse(sat > 0.35 and (hue < 15 or hue > 345),
                         "%s is red: red means urgent only" % self.colour)

    def test_its_icon_is_its_own(self):
        same = [k for k, (_, i) in self.pills.items()
                if k != "processes" and i == self.icon]
        self.assertEqual([], same, "Live Processes' icon %r is also %s"
                         % (self.icon, same))
        with open(os.path.join(UI, "components", "Icons.jsx"),
                  encoding="utf-8") as fh:
            self.assertRegex(fh.read(), r"\b%s\s*:" % re.escape(self.icon),
                             "LaneIcon does not know %r" % self.icon)

    def test_control_the_tokens_are_read(self):
        self.assertIn("#fb923c", _tokens(), "control: --dot-modify is read")


# ----------------------------------------------------------------------------
# The front end's half. No react-timeline node_modules exists in any
# worktree and packages are not installed, so these read the source: the
# narrowest reading that still fails for the defect and not for a rename.
# ----------------------------------------------------------------------------

def _src(*parts):
    with open(os.path.join(UI, *parts), encoding="utf-8") as fh:
        return fh.read()


def _between(text, start, end, what):
    i = text.find(start)
    if i < 0:
        raise AssertionError("control: %s not found (%r) - the test author "
                             "re-takes this pin" % (what, start))
    j = text.find(end, i)
    if j < 0:
        raise AssertionError("control: the end of %s not found (%r)"
                             % (what, end))
    return text[i:j]


def _statements(block, lead):
    """Each `lead ... ;` statement in block (template literals included)."""
    out, pos = [], 0
    while True:
        i = block.find(lead, pos)
        if i < 0:
            return out
        j = block.find(";", i)
        out.append(block[i:j if j > 0 else len(block)])
        pos = i + len(lead)


# A row's own identity: the bridge sends `row_id` (and `id`/`_src_rowid`,
# the same SQLite rowid). The AI-agents lane already keys on it.
_ROW = re.compile(r"row_?id|_src_rowid|\b(?:p|r|row|item|ev)\.id\b|rowkey|"
                  r"rowidentity", re.I)


class EveryProcessIsItsOwnMark(unittest.TestCase):
    """M1. Three svchost.exe started in the same second are three processes;
    two same-second connections to one address from two processes are two
    connections. The artifacts lane keyed a mark on type-time-field-name, so
    each set drew one mark, and the lane's data table one row."""

    def lane(self):
        return _between(_src("components", "TimelineView.jsx"),
                        "if (activeKeys.includes('artifacts'))",
                        "allocateTracks(pts", "the artifacts lane")

    def test_the_lanes_dedupe_key_carries_the_row(self):
        for sig in _statements(self.lane(), "const sig ="):
            self.assertRegex(sig, _ROW, "the artifacts lane's dedupe key has "
                             "no row identity, so same-second rows with one "
                             "name collapse into one mark: %s" % sig.strip())

    def test_a_marks_id_carries_the_row(self):
        lane = self.lane()
        add = _between(lane, "const addPoint", "pts.push(", "addPoint")
        ids = _statements(add, "const id =")
        self.assertTrue(ids, "control: addPoint's id not found")
        for stmt in ids:
            self.assertRegex(stmt, _ROW, "a mark's id has no row identity: "
                             "same-second rows share one id, one selection, "
                             "one set of links: %s" % stmt.strip())

    def test_the_lanes_data_table_keeps_every_row(self):
        modal = _between(_src("components", "LaneDataModal.jsx"),
                         "const processedSignatures", "// 3. Salvaged",
                         "the lane data table's dedupe")
        for sig in _statements(modal, "const sig ="):
            self.assertRegex(sig, _ROW, "the lane's data table drops "
                             "same-second rows with one name: %s"
                             % sig.strip())

    def test_control_the_ai_lane_keys_on_the_row(self):
        text = _src("components", "TimelineView.jsx")
        self.assertRegex(text, r"getForensicId\('ai_agent'[^\n]*row_id")


_MARK = re.compile(r"'(\w+)':\s*\{\s*color:\s*'([^']+)'")


def _token_values():
    by_name = {}
    styles = os.path.join(UI, "styles")
    for name in sorted(os.listdir(styles)):
        if name.endswith(".css"):
            with open(os.path.join(styles, name), encoding="utf-8") as fh:
                for m in re.finditer(r"(--[\w-]+)\s*:\s*(#[0-9A-Fa-f]{6})\b",
                                     fh.read()):
                    by_name.setdefault(m.group(1), set()).add(
                        m.group(2).lower())
    return by_name


def _resolve(colour, tokens):
    m = re.match(r"var\((--[\w-]+)\)", colour.strip())
    if m:
        return tokens.get(m.group(1), set())
    return {colour.strip().lower()}


class TheMarkMeansOnlyLiveProcesses(unittest.TestCase):
    """L2, on the marks: a process start drawn in --dot-modify's colour reads
    as a file modified."""

    def setUp(self):
        block = _between(_src("components", "TimelineView.jsx"),
                         "const forensicMap = {", "};", "forensicMap")
        self.marks = {k: c for k, c in _MARK.findall(block)}
        self.tokens = _token_values()
        for k in ("processes", "process_connections", "modified", "bam"):
            self.assertIn(k, self.marks, "control: forensicMap read")

    def test_no_other_mark_shares_its_colour(self):
        mine = set()
        for k in ("processes", "process_connections"):
            mine |= _resolve(self.marks[k], self.tokens)
        clash = sorted(k for k, c in self.marks.items()
                       if k not in ("processes", "process_connections")
                       and _resolve(c, self.tokens) & mine)
        self.assertEqual([], clash, "a Live Processes mark is drawn in the "
                         "colour of %s" % clash)

    def test_the_marks_are_the_pills_colour(self):
        pill = _pills()["processes"][0]
        for k in ("processes", "process_connections"):
            self.assertEqual({pill}, _resolve(self.marks[k], self.tokens), k)


class TheOwnerIsShown(unittest.TestCase):
    """L3, the tooltip's way: the bridge label (TheConnections) or the
    hover names the owning image. Red at the base: neither does."""

    def test_the_label_or_the_tooltip_names_the_owner(self):
        text = _src("components", "TimelineView.jsx")
        self.assertIn("function Tooltip(", text, "control: the Tooltip")
        tip = text[text.index("function Tooltip("):]
        if "owner_image" in tip:
            return
        case = tempfile.mkdtemp(prefix="d152tl2_")
        self.addCleanup(_remove, case)
        _process_case(case)
        got = json.loads(TimelineBridge(case).getProcessData(START, END))
        labels = [c["filename"] for c in got["connections"]
                  if c.get("local_port") == 50002]
        self.assertEqual(1, len(labels))
        self.assertIn(EVIL, labels[0], "neither the connection's label nor "
                      "its tooltip names the owning process")


class ConnectionsAreNotExecutions(unittest.TestCase):
    """L4, the Week view: a connection opening is not a program executed."""

    def setUp(self):
        self.week = _src("components", "WeekView.jsx")

    def test_connections_are_not_counted_as_exec(self):
        hit = re.search(r"count\(\s*data\.process_connections\s*,\s*'exec'"
                        r"\s*\)", self.week)
        self.assertIsNone(hit, "the Week view counts every connection "
                          "opening as an execution: %s"
                          % (hit.group(0) if hit else ""))

    def test_process_starts_are_counted_as_exec(self):
        self.assertRegex(self.week, r"count\(\s*data\.processes\s*,\s*'exec'"
                         r"\s*\)")
        self.assertRegex(self.week, r"\[[^\]]*'processes'[^\]]*\]\.includes\("
                         r"source\)\)\s*day\.exec", "the per-day 'processes' "
                         "count (starts only) is an execution count")


if __name__ == "__main__":
    unittest.main()
