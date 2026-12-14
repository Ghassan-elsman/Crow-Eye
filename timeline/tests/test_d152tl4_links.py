"""D152-TL4: a process mark keeps its links.

High. TL3 gave each live process its own mark id,
`getForensicId(type, ts, field, name) + rowKeyOf(type, p)`. But
hooks/useLinks.js still built each link end's id the old way, with no row
key. A link is drawn between the marks its ends name (`posMap.get(lk.source.id)`),
so every link to or from a Live Processes mark named a mark that does not
exist: no line, no "Analytical Links" panel, `linked=[]`. The three
same-second svchosts also gave one end id, so the link dedupe kept one link
for the three.

These run the real code under Node (`d152tl3_lane_marks.mjs`):
- the real `addPoint` makes the marks;
- the real `useLinks` makes the links, with a `react` whose useMemo just runs
  its function.

The process rows are the bridge's own `getProcessData` output: evil.exe, and
three svchost.exe started in the same second. Beside them are Prefetch rows
inside the link window (EVIL.EXE, SVCHOST.EXE), and a cmd.exe seen by Prefetch,
BAM and ShimCache.
  * Every link end's id is the id of a mark the lane made, from the same row
    at the same time.
  * evil.exe links to EVIL.EXE, by both marks' ids.
  * Each svchost links to SVCHOST.EXE on its own: three links.
  * Every other family's links are byte-identical to the links at
    `c874a4600`.

Low. `markIdTail` (TimelineView.jsx) is `normalizeForensicName(name) +
rowKeyOf(type, item)`. `rowKeyOf` fell back to `p.id`, and a link end's `id`
is its forensic-id string, so a link end's tail read
"svchost#processes-...".
  * `rowKeyOf` gives a row key only for a real row id. A forensic-id string
    is never used as one.
  * A link end's `markIdTail` holds no forensic id.

Synthetic data only. These are SKIPPED, and say so, where no `node` is on
PATH.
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

UI = os.path.join(ROOT, "timeline", "react-timeline", "src")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "d152tl3_lane_marks.mjs")
NODE = shutil.which("node")
START, END = "2026-03-01T00:00:00Z", "2026-03-10T00:00:00Z"
ACTIVE = {"prefetch": True, "bam": True, "lnk": True, "processes": True,
          "registry": True, "amcache": True, "shimcache": True,
          "recyclebin": True, "event_logs": True}
FORENSIC_ID = "processes-1772704800000-process_create_time-svchost"


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


def _harness(payload):
    proc = subprocess.run([NODE, HARNESS, UI], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=60)
    try:
        got = json.loads(proc.stdout)
    except ValueError:
        raise AssertionError("control: the harness answered %r / %r"
                             % (proc.stdout[-400:], proc.stderr[-400:]))
    if "error" in got:
        raise AssertionError("control: the Timeline's code did not run - the "
                             "test author re-takes this pin if it moved:\n%s"
                             % got["error"])
    return got


def _process_rows():
    """getProcessData for evil.exe (rowid 1) and three svchost.exe started in
    the same second (rowids 2-4)."""
    case = tempfile.mkdtemp(prefix="d152tl4_")
    try:
        con = sqlite3.connect(os.path.join(case, "processes.db"))
        for ddl in PC.DDL.values():
            con.execute(ddl)
        con.execute("INSERT INTO processes (pid, ppid, process_create_time, "
                    "image_path, image_name) VALUES (666, 4, "
                    "'2026-03-05 09:00:00', 'C:\\Users\\Public\\evil.exe', "
                    "'evil.exe')")
        for pid in (101, 102, 103):
            con.execute("INSERT INTO processes (pid, ppid, process_create_time, "
                        "image_path, image_name) VALUES (?, 4, "
                        "'2026-03-05 10:00:00', "
                        "'C:\\Windows\\System32\\svchost.exe', 'svchost.exe')",
                        (pid,))
        con.commit()
        con.close()
        return json.loads(TimelineBridge(case).getProcessData(START, END))[
            "processes"]
    finally:
        _remove(case)


# The other families: one cmd.exe seen by Prefetch, BAM and ShimCache inside
# the window, and an LNK beside it.
OTHERS = {
    "prefetch": [
        {"executable_name": "EVIL.EXE", "last_executed": "2026-03-05 09:00:05", "id": 1},
        {"executable_name": "SVCHOST.EXE", "last_executed": "2026-03-05 10:00:03", "id": 2},
        {"executable_name": "CMD.EXE", "last_executed": "2026-03-05 12:00:00", "id": 3},
    ],
    "bam": [
        {"program_path": "\\Device\\HarddiskVolume3\\Windows\\System32\\cmd.exe", "last_execution": "2026-03-05 12:00:10", "id": 1},
    ],
    "shimcache": [
        {"path": "C:\\Windows\\System32\\cmd.exe", "last_modified": "2026-03-05 12:00:15", "id": 1},
    ],
    "lnk": [
        {"file_name": "cmd.exe.lnk", "accessed_date": "2026-03-05 12:00:20", "id": 1},
    ],
}

# The links among the other families at c874a4600 (and e1d5e1a93), each as
# its two end ids, sorted.
OTHER_LINKS = sorted([
    sorted(["prefetch-1772712000000-last_executed-cmd",
            "bam-1772712010000-last_execution-cmd"]),
    sorted(["prefetch-1772712000000-last_executed-cmd",
            "shimcache-1772712015000-last_modified-cmd"]),
    sorted(["bam-1772712010000-last_execution-cmd",
            "shimcache-1772712015000-last_modified-cmd"]),
])


@unittest.skipUnless(NODE, "D152-TL4 link pins need node on PATH")
class AProcessMarkKeepsItsLinks(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        data = dict(OTHERS)
        data["processes"] = _process_rows()
        cls.data = data
        got = _harness({"data": data, "active": ACTIVE, "range": [START, END]})
        cls.marks = got["marks"]
        cls.links = got["links"]
        cls.by_row = {}
        for m in cls.marks:
            cls.by_row.setdefault(m["row"], []).append(m)

    def row(self, name):
        rows = [n for n, p in enumerate(self.data["processes"])
                if p.get("image_name") == name]
        return ["processes:%d" % n for n in rows]

    def mark_id(self, row):
        ids = [m["id"] for m in self.by_row.get(row, [])]
        self.assertEqual(1, len(ids), (row, ids))
        return ids[0]

    def process_links(self):
        return [lk for lk in self.links
                if any(e["type"] == "processes" for e in lk)]

    def test_control_the_marks_are_the_lanes(self):
        self.assertEqual(1, len(self.row("evil.exe")))
        svchosts = self.row("svchost.exe")
        self.assertEqual(3, len(svchosts))
        self.assertEqual(3, len({self.mark_id(r) for r in svchosts}),
                         "control: TL3 gives each svchost its own mark")
        self.assertTrue(self.process_links(), "control: useLinks links the "
                        "process starts to Prefetch")

    def test_every_link_end_is_a_mark(self):
        orphans = []
        for lk in self.links:
            for e in lk:
                made = [m["id"] for m in self.by_row.get(e["row"], [])
                        if m["field"] == e["field"]]
                if e["id"] not in made:
                    orphans.append((e["row"], e["id"], made))
        self.assertEqual([], orphans, "a link end names no mark the lane made, "
                         "so the link is never drawn (row, end id, the row's "
                         "marks): %s" % orphans)

    def test_evil_links_to_its_prefetch(self):
        want = sorted([self.mark_id(self.row("evil.exe")[0]),
                       self.mark_id("prefetch:0")])
        got = [sorted(e["id"] for e in lk) for lk in self.links]
        self.assertIn(want, got, "evil.exe's start and EVIL.EXE's Prefetch "
                      "run are not linked by their marks' ids: %s"
                      % self.process_links())

    def test_each_svchost_links_on_its_own(self):
        pf = self.mark_id("prefetch:1")
        linked = set()
        for lk in self.links:
            ids = {e["id"] for e in lk}
            if pf in ids:
                linked |= {e["row"] for e in lk if e["type"] == "processes"
                           and e["id"] == self.mark_id(e["row"])}
        self.assertEqual(set(self.row("svchost.exe")), linked,
                         "each svchost.exe is not linked to SVCHOST.EXE by "
                         "its own mark: %s" % self.process_links())

    def test_other_families_links_are_as_before(self):
        got = sorted(sorted(e["id"] for e in lk) for lk in self.links
                     if not any(e["type"] == "processes" for e in lk))
        self.assertEqual(OTHER_LINKS, got)


@unittest.skipUnless(NODE, "D152-TL4 row-key pins need node on PATH")
class ARowKeyIsARowId(unittest.TestCase):

    def test_row_key_only_for_a_real_row_id(self):
        cases = [
            (["processes", {"row_id": 2}], "#2"),
            (["processes", {"_src_rowid": 3}], "#3"),
            (["processes", {"id": 4}], "#4"),
            (["process_connections", {"row_id": 5}], "#5"),
            # A mark: the row spread, its id replaced by the mark's id.
            (["processes", {"row_id": 2, "id": FORENSIC_ID + "#2"}], "#2"),
            # A link end: its id is the forensic id, and no row id.
            (["processes", {"id": FORENSIC_ID}], ""),
            (["processes", {"id": FORENSIC_ID, "type": "processes"}], ""),
            (["prefetch", {"row_id": 2, "id": 2}], ""),
        ]
        got = _harness({"rowKeyOf": [c for c, _ in cases]})["rowKeyOf"]
        wrong = [(c, w, g) for (c, w), g in zip(cases, got) if g != w]
        self.assertEqual([], wrong, "rowKeyOf (args, wanted, got): %s" % wrong)

    def test_a_link_ends_tail_holds_no_forensic_id(self):
        end = {"id": FORENSIC_ID, "type": "processes",
               "timestamp": 1772704800000, "field": "process_create_time",
               "normalized": "svchost", "rawName": "svchost.exe",
               "source": {"row_id": 2, "id": 2, "image_name": "svchost.exe"}}
        tail = _harness({"markIdTail": [["processes", end, "svchost.exe"]]})[
            "markIdTail"][0]
        self.assertTrue(tail.startswith("svchost"), tail)
        self.assertNotIn("processes-", tail, "a link end's markIdTail carries "
                         "its forensic id as a row key: %r" % tail)


if __name__ == "__main__":
    unittest.main()
