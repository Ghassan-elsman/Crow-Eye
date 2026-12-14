"""D152-TL3: same-second processes have distinct ids, and an answer cached by
the previous build is not served.

M1, by behaviour. TL2 put the row in the lane's dedupe key and in the text
handed to `getForensicId`. That text goes through `normalizeForensicName`,
which drops everything from the last '.' and from the first '(', so
"svchost.exe#2", "#3" and "#4" all became "svchost", and a "(listening)"
connection lost its key too. One id for three processes: selecting one selects
all three, and links (`posMap`, `linkedIds`) cannot tell them apart.

The marks here are made by the lane's own code. `d152tl3_lane_marks.mjs`
takes `addPoint` as written in TimelineView.jsx and runs it under Node with
the real utils/formatters.js and utils/laneSources.js. The rows are the
bridge's own `getProcessData` output for a synthetic `processes.db`.
  * Three svchost.exe started in the same second are three ids.
  * Two same-second "(listening)" connections with one label are two ids.
  * Selecting a process mark finds that mark. `posMap` is keyed on the mark's
    id (TimelineView: `pm.set(id, ...)`, `id = p.id || ...`), and the
    selection's first lookup is `posMap.get(selectedEvent.id)`. The
    `endsWith(normalizeForensicName(...))` fallbacks cannot tell the three
    apart, so the first lookup must find each one itself.
  * Every other family's id is byte-identical to the ids at e1d5e1a93.

L, the answer cache. `<case>/Timeline/answers.json` was keyed only on the
case's database signatures, so an answer the previous build computed (the
bounds without processes.db, the counts with every connection in them) is
served by this one.
  * An answer stored in today's shape (today's key names, today's signature
    of the same databases) is not served.

Synthetic databases in temporary folders only. Node is required for the mark
pins; they are SKIPPED, and say so, where no `node` is on PATH.
"""
import gc
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from Artifacts_Collectors import Process_Claw as PC  # noqa: E402
from timeline.timeline_bridge import TimelineBridge  # noqa: E402
from utils import case_cache as STORE  # noqa: E402

UI = os.path.join(ROOT, "timeline", "react-timeline", "src")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "d152tl3_lane_marks.mjs")
NODE = shutil.which("node")
START, END = "2026-03-01T00:00:00Z", "2026-03-10T00:00:00Z"
SAME_SECOND = "2026-03-05 10:00:00"
LISTEN_SECOND = "2026-03-05 11:00:00"


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


def _process_case(folder):
    """lsass.exe (rowid 1), then three svchost.exe started in the same second
    (rowids 2-4); two svchosts each listening on 0.0.0.0:445, opened in the
    same second (one label for both)."""
    con = sqlite3.connect(os.path.join(folder, "processes.db"))
    for ddl in PC.DDL.values():
        con.execute(ddl)
    con.execute("INSERT INTO processes (pid, ppid, process_create_time, "
                "image_path, image_name) VALUES (700, 4, '2026-03-05 09:00:00', "
                "'C:\\Windows\\System32\\lsass.exe', 'lsass.exe')")
    for pid in (101, 102, 103):
        con.execute("INSERT INTO processes (pid, ppid, process_create_time, "
                    "image_path, image_name) VALUES (?, 4, ?, "
                    "'C:\\Windows\\System32\\svchost.exe', 'svchost.exe')",
                    (pid, SAME_SECOND))
    for pid in (101, 102):
        con.execute("INSERT INTO process_connections (pid, process_create_time, "
                    "protocol, local_address, local_port, remote_address, "
                    "remote_port, state, connection_create_time) VALUES (?, ?, "
                    "'tcp', '0.0.0.0', 445, '0.0.0.0', 0, 'LISTEN', ?)",
                    (pid, SAME_SECOND, LISTEN_SECOND))
    con.commit()
    con.close()


def _marks(rows):
    """The lane's marks for `rows` ([{"type", "p"}]), by the lane's code."""
    proc = subprocess.run([NODE, HARNESS, UI], input=json.dumps({"rows": rows}),
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=60)
    try:
        got = json.loads(proc.stdout)
    except ValueError:
        raise AssertionError("control: the harness answered %r / %r"
                             % (proc.stdout[-400:], proc.stderr[-400:]))
    if "error" in got:
        raise AssertionError("control: the lane's code did not run - the test "
                             "author re-takes this pin if it moved:\n%s"
                             % got["error"])
    return got["marks"]


@unittest.skipUnless(NODE, "D152-TL3 mark pins need node on PATH")
class SameSecondProcessesHaveDistinctIds(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        case = tempfile.mkdtemp(prefix="d152tl3_")
        try:
            _process_case(case)
            data = json.loads(TimelineBridge(case).getProcessData(START, END))
        finally:
            _remove(case)
        cls.svchosts = [p for p in data["processes"]
                        if p.get("image_name") == "svchost.exe"]
        cls.listening = [c for c in data["connections"]
                         if c.get("local_port") == 445]
        rows = ([{"type": "processes", "p": p} for p in data["processes"]]
                + [{"type": "process_connections", "p": c}
                   for c in data["connections"]])
        cls.rows = rows
        cls.marks = _marks(rows)

    def marks_of(self, picked):
        index = {id(r["p"]): i for i, r in enumerate(self.rows)}
        wanted = {index[id(p)] for p in picked}
        return [m for m in self.marks if m["i"] in wanted]

    def test_control_the_rows_are_the_bridges(self):
        self.assertEqual(3, len(self.svchosts))
        self.assertEqual(3, len({p["row_id"] for p in self.svchosts}))
        self.assertEqual(2, len(self.listening))
        self.assertEqual(1, len({c["filename"] for c in self.listening}),
                         "control: the two connections share one label")
        self.assertIn("(listening)", self.listening[0]["filename"])

    def test_three_same_second_svchosts_are_three_ids(self):
        marks = self.marks_of(self.svchosts)
        self.assertEqual(3, len(marks), marks)
        self.assertEqual(3, len({m["id"] for m in marks}), "three svchost.exe "
                         "started in one second share an id: %s"
                         % sorted({m["id"] for m in marks}))

    def test_two_same_second_listening_connections_are_two_ids(self):
        marks = self.marks_of(self.listening)
        self.assertEqual(2, len(marks), marks)
        self.assertEqual(2, len({m["id"] for m in marks}), "two connections "
                         "listening since one second share an id: %s"
                         % sorted({m["id"] for m in marks}))

    def test_selecting_a_process_mark_finds_that_mark(self):
        # posMap as TimelineView builds it: one entry per mark, keyed on the
        # mark's id, the last one written winning.
        pos = {}
        for n, m in enumerate(self.marks):
            pos[m["id"]] = n
        wrong = []
        for n, m in enumerate(self.marks):
            if m["type"] not in ("processes", "process_connections"):
                continue
            same = [k for k, o in enumerate(self.marks) if o["id"] == m["id"]]
            if pos.get(m["id"]) != n or same != [n]:
                wrong.append((m["id"], n, pos.get(m["id"]), same))
        self.assertEqual([], wrong, "selecting a process mark finds another "
                         "mark, or selects several (id, mark, found, "
                         "selected): %s" % wrong)

    def test_the_ids_keep_the_lanes_shape(self):
        # type-ms-field-... : the type prefix and the time are what links and
        # the selection fallbacks read.
        for m in self.marks_of(self.svchosts):
            self.assertTrue(m["id"].startswith(
                "processes-1772704800000-process_create_time-"), m["id"])
        for m in self.marks_of(self.listening):
            self.assertTrue(m["id"].startswith(
                "process_connections-1772708400000-connection_create_time-"),
                m["id"])


# Every other family the artifacts lane draws, with a row id on every row
# (it must not reach their ids) and names with dots and parentheses.
OTHER_ROWS = [
    {"type": "prefetch", "p": {"executable_name": "SVCHOST.EXE", "last_executed": "2026-03-05 10:00:00", "run_times": ["2026-03-05 10:00:00", "2026-03-04 09:00:00"], "row_id": 1, "id": 1}},
    {"type": "lnk", "p": {"file_name": "report (final).docx.lnk", "created_date": "2026-03-05 10:00:00", "modified_date": "2026-03-05 10:01:00", "accessed_date": "2026-03-05 10:02:00", "row_id": 2, "id": 2}},
    {"type": "bam", "p": {"program_path": "\\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe", "last_execution": "2026-03-05 10:00:00", "row_id": 3, "id": 3}},
    {"type": "dam", "p": {"program_path": "\\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe", "last_execution": "2026-03-05 10:00:00", "row_id": 4, "id": 4}},
    {"type": "shimcache", "p": {"path": "C:\\Tools\\a.b.c.exe", "last_modified": "2026-03-05 10:00:00", "row_id": 5, "id": 5}},
    {"type": "recyclebin", "p": {"original_filename": "C:\\Users\\x\\notes (1).txt", "deletion_time": "2026-03-05 10:00:00", "row_id": 6, "id": 6}},
    {"type": "amcache", "p": {"file_name": "setup.exe", "install_date": "2026-03-05 10:00:00", "link_date": "2026-03-01 08:00:00", "row_id": 7, "id": 7}},
    {"type": "imported", "p": {"name": "evidence.item", "timestamp": "2026-03-05 10:00:00", "row_id": 8, "id": 8}},
    {"type": "event_logs", "p": {"Source_Name": "Service Control Manager", "EventID": 7045, "EventTimestampUTC": "2026-03-05 10:00:00", "row_id": 9, "id": 9}},
    {"type": "userassist", "p": {"program_name": "notepad.exe", "last_run": "2026-03-05 10:00:00", "row_id": 10, "id": 10}},
    {"type": "scheduled_tasks", "p": {"name": "Updater (daily)", "task_registered": "2026-03-05 10:00:00", "last_run": "2026-03-05 11:00:00", "row_id": 11, "id": 11}},
    {"type": "usb_storage", "p": {"device_name": "SanDisk Ultra", "first_connected": "2026-03-05 10:00:00", "last_removed": "2026-03-05 12:00:00", "row_id": 12, "id": 12}},
    {"type": "key_times", "p": {"path": "HKLM\\Software\\Vendor.App", "last_written": "2026-03-05 10:00:00", "row_id": 13, "id": 13}},
]

# Their ids at e1d5e1a93 (and 2d5082a42), byte for byte.
OTHER_IDS = [
    (0, "prefetch-1772704800000-last_executed-svchost"),
    (0, "prefetch-1772704800000-run_times-svchost"),
    (0, "prefetch-1772614800000-run_times-svchost"),
    (1, "lnk-1772704800000-created_date-report"),
    (1, "lnk-1772704860000-modified_date-report"),
    (1, "lnk-1772704920000-accessed_date-report"),
    (2, "bam-1772704800000-last_execution-svchost"),
    (3, "dam-1772704800000-last_execution-svchost"),
    (4, "shimcache-1772704800000-last_modified-a.b.c"),
    (5, "recyclebin-1772704800000-deletion_time-notes"),
    (6, "amcache-1772704800000-install_date-setup"),
    (6, "amcache-1772352000000-link_date-setup"),
    (7, "imported-1772704800000-timestamp-evidence"),
    (8, "event_logs-1772704800000-eventtimestamputc-service control manager"),
    (9, "userassist-1772704800000-last_run-notepad"),
    (10, "scheduled_tasks-1772704800000-task_registered-updater"),
    (10, "scheduled_tasks-1772708400000-last_run-updater"),
    (11, "usb_storage-1772704800000-first_connected-sandisk ultra"),
    (11, "usb_storage-1772712000000-last_removed-sandisk ultra"),
    (12, "key_times-1772704800000-last_written-vendor"),
]


@unittest.skipUnless(NODE, "D152-TL3 mark pins need node on PATH")
class EveryOtherFamilysIdIsUnchanged(unittest.TestCase):

    def test_every_other_familys_id_is_as_before(self):
        got = [(m["i"], m["id"]) for m in _marks(OTHER_ROWS)]
        self.assertEqual(OTHER_IDS, got)


# ----------------------------------------------------------------------------
# The answer cache
# ----------------------------------------------------------------------------

OLD_BOUNDS = json.dumps({"start": "1999-01-01 00:00:00",
                         "end": "1999-01-02 00:00:00"})
OLD_COUNTS = json.dumps({"processes": [{"day": "1999-01-01", "hour": "00",
                                        "count": 999}]})


def _old_signature(case):
    """The signature the previous build stored: {file: db_signature} of every
    database in the case folder."""
    return {name: STORE.db_signature(os.path.join(case, name))
            for name in sorted(os.listdir(case))
            if name.lower().endswith((".db", ".sqlite"))}


class AnAnswerFromThePreviousBuildIsNotServed(unittest.TestCase):

    def setUp(self):
        self.case = tempfile.mkdtemp(prefix="d152tl3_")
        self.addCleanup(_remove, self.case)
        _process_case(self.case)
        sig = json.loads(json.dumps(_old_signature(self.case)))
        folder = os.path.join(self.case, "Timeline")
        os.makedirs(folder)
        with open(os.path.join(folder, "answers.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"bounds": {"sig": sig, "answer": OLD_BOUNDS},
                       "counts|%s|%s" % (START, END):
                           {"sig": sig, "answer": OLD_COUNTS}}, fh)

    def test_the_old_bounds_are_not_served(self):
        got = TimelineBridge(self.case).getTimeBounds()
        self.assertNotEqual(OLD_BOUNDS, got, "the bounds the previous build "
                            "cached are served by this one")
        self.assertTrue(str(json.loads(got).get("start")).startswith(
            "2026-03-05"), got)

    def test_the_old_day_counts_are_not_served(self):
        got = TimelineBridge(self.case).getAggregatedCounts(START, END)
        self.assertNotEqual(OLD_COUNTS, got, "the day counts the previous "
                            "build cached are served by this one")
        total = sum(int(r.get("count") or 0)
                    for r in json.loads(got).get("processes") or [])
        self.assertEqual(4, total, got)


if __name__ == "__main__":
    unittest.main()
