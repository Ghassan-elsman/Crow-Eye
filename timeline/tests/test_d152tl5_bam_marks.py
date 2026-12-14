"""D152-TL5: one BAM row is one mark.

ONE row of `registry_data.db`'s BAM table drew TWO "notepad.exe" marks on the
Timeline, and both stood in the Analytical Links panel.

The cause: the row reaches the artifacts lane twice, under one type.
  * `getBamData` sends it as `bam` (process_path, last_execution, app_name).
    App.jsx puts that in `data.bam`, which laneSources types 'bam'.
  * `getRegistryData` sends the same row again as its `bam` table, renamed:
    rowid AS id, process_path AS filename, last_execution AS access_date.
    App.jsx puts it in `data.registry.bam`, and laneSources spreads every
    registry table under its own name, so it is typed 'bam' too.
  * The lane's dedupe key is type-time-field-name. The two copies differ in
    the field (`last_execution`, `access_date`), so both are drawn, both at
    10:00:00 and both "notepad". useLinks reads the same sources, so each copy
    is a link end.

One BAM row holds one time: BAM records one last-run time per program. Its
`last_written` is the key's write time, which is the Key times pill's, off by
default, and a different mark. So it is one mark and one link end.

The data:
  * the bridge's own getBamData and getRegistryData answers, for a synthetic
    `registry_data.db` built from the BAM parser's own DDL
    (offline_RegClaw.py);
  * assembled as App.jsx assembles them: `bam`/`dam` from getBamData, and
    `registry` from getRegistryData with lower-cased table names;
  * beside them, synthetic Prefetch rows: NOTEPAD.EXE 4 s after the BAM time,
    and a cmd.exe seen by Prefetch and ShimCache.

The marks are made by the real `addPoint` with the lane's own `const sig`
dedupe, and the links by the real `useLinks`
(`d152tl3_lane_marks.mjs`). These are SKIPPED, and say so, where no `node` is
on PATH.
"""
import gc
import json
import os
import re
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

from timeline.timeline_bridge import TimelineBridge  # noqa: E402

UI = os.path.join(ROOT, "timeline", "react-timeline", "src")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "d152tl3_lane_marks.mjs")
PARSER = os.path.join(ROOT, "Artifacts_Collectors", "offline_parsers",
                      "offline_RegClaw.py")
NODE = shutil.which("node")
START, END = "2026-03-01T00:00:00Z", "2026-03-10T00:00:00Z"
# The Timeline's default pills (hooks/useTimelineState.js): Key times off.
ACTIVE = {"prefetch": True, "bam": True, "lnk": True, "processes": True,
          "registry": True, "amcache": True, "shimcache": True,
          "recyclebin": True, "event_logs": True, "key_times": False}
BAM_TIME = "2026-03-05T10:00:00Z"


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


def _bam_ddl():
    with open(PARSER, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r"CREATE TABLE IF NOT EXISTS BAM \(.*?\)'''", text, re.S)
    if not m:
        raise AssertionError("control: the BAM DDL not found in %s" % PARSER)
    return m.group(0)[:-3]


def _lane_data():
    """getBamData and getRegistryData for one BAM row, assembled as App.jsx
    does, beside synthetic Prefetch and ShimCache rows."""
    case = tempfile.mkdtemp(prefix="d152tl5_")
    try:
        con = sqlite3.connect(os.path.join(case, "registry_data.db"))
        con.execute(_bam_ddl())
        path = "\\Device\\HarddiskVolume3\\Windows\\System32\\notepad.exe"
        con.execute("INSERT INTO BAM (subkey, name, type, app_name, "
                    "process_path, sid, last_execution, last_written, "
                    "time_basis) VALUES (?, ?, 'REG_BINARY', 'notepad.exe', "
                    "?, ?, '2026-03-05 10:00:00', '2026-03-05 10:00:02', "
                    "'key')", ("S-1-5-21-1-2-3-1001", path, path,
                               "S-1-5-21-1-2-3-1001"))
        con.commit()
        con.close()
        bridge = TimelineBridge(case)
        bam_dam = json.loads(bridge.getBamData(START, END))
        registry = json.loads(bridge.getRegistryData(START, END))
    finally:
        _remove(case)
    data = {
        "bam": bam_dam.get("bam") or [],
        "dam": bam_dam.get("dam") or [],
        "registry": {k.lower(): v for k, v in (registry or {}).items()
                     if isinstance(v, list)},
        "prefetch": [
            {"executable_name": "NOTEPAD.EXE", "last_executed": "2026-03-05 10:00:04", "id": 1},
            {"executable_name": "CMD.EXE", "last_executed": "2026-03-05 12:00:00", "id": 2},
        ],
        "shimcache": [
            {"path": "C:\\Windows\\System32\\cmd.exe", "last_modified": "2026-03-05 12:00:15", "id": 1},
        ],
    }
    return data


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


def _is_bam_row(item):
    """A mark or link end of the BAM row: 'notepad', and not Prefetch's."""
    return item["id"].endswith("-notepad") and item["type"] != "prefetch"


# What every other family drew and linked at 7042165, byte for byte.
OTHER_MARKS = [
    "prefetch-1772704804000-last_executed-notepad",
    "prefetch-1772712000000-last_executed-cmd",
    "shimcache-1772712015000-last_modified-cmd",
]
OTHER_LINKS = [
    ["prefetch-1772712000000-last_executed-cmd",
     "shimcache-1772712015000-last_modified-cmd"],
]


@unittest.skipUnless(NODE, "D152-TL5 BAM pins need node on PATH")
class OneBamRowIsOneMark(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.data = _lane_data()
        got = _harness({"data": cls.data, "active": ACTIVE,
                        "range": [START, END]})
        cls.marks = got["marks"]
        cls.links = got["links"]

    def test_control_the_bridge_sends_the_bam_row(self):
        self.assertEqual(1, len(self.data["bam"]), self.data["bam"])
        self.assertEqual("notepad.exe", self.data["bam"][0].get("app_name"))

    def test_one_bam_row_is_one_mark(self):
        bam = [m for m in self.marks if _is_bam_row(m)]
        self.assertEqual(1, len(bam), "one BAM row draws %d marks: %s"
                         % (len(bam), bam))

    def test_its_mark_is_the_bam_execution(self):
        bam = [m for m in self.marks if _is_bam_row(m)]
        self.assertTrue(bam, "control: the BAM row draws a mark")
        for m in bam:
            self.assertEqual(("bam", BAM_TIME), (m["type"], m["ts"]), m)

    def test_one_bam_row_is_one_link_end(self):
        ends = [e for lk in self.links for e in lk if _is_bam_row(e)]
        self.assertEqual(1, len(ends), "one BAM row is %d link ends: %s"
                         % (len(ends), ends))
        marks = {m["id"] for m in self.marks if _is_bam_row(m)}
        self.assertIn(ends[0]["id"], marks, "the BAM link end names no mark")

    def test_other_families_are_as_before(self):
        marks = sorted(m["id"] for m in self.marks if not _is_bam_row(m))
        links = sorted(sorted(e["id"] for e in lk) for lk in self.links
                       if not any(_is_bam_row(e) for e in lk))
        self.assertEqual(OTHER_MARKS, marks)
        self.assertEqual(OTHER_LINKS, links)


if __name__ == "__main__":
    unittest.main()
