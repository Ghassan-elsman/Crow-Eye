r"""Sleep, hibernation, Modern Standby, Fast Startup, shut-down and crash on the
timeline, each its own kind with its true span (timeline/data/power_cycles.py,
read by TimelineBridge.getSessionData; Crow-Eye Sentinel holds a generated
copy of the module).

    python -m unittest timeline.tests.test_power_cycles

WHAT WAS WRONG (2026-11-12, this PC's live System log: 7 hibernations, 5 Fast
Startup shut-downs, 303 Modern Standby stretches, 49 shut-downs, 7 crashes):
the session lane paired events by ID alone, so

  * every hibernation and Fast Startup shut-down was a "sleep" band of 1 to 9
    seconds: Kernel-Power 107 is stamped seconds after the 42, before the
    machine goes down, and closed the band (a 9 h 59 m hibernation drawn 3 s);
  * every boot was a "hibernate": Kernel-Boot 27 is the boot type, written at
    every boot (68 of them), BootType 0 a cold one;
  * every clock change was a "wake": event 1 of Kernel-General (and of
    IsolatedUserMode, Configuration-Change-Monitor ...), 2,241 of them;
  * Modern Standby (506/507) was not read at all.

THE FIXTURES are this PC's own events, values only (no machine or user names):
the live parse's shape (WinLog_Claw: the inserts comma-joined in Keywords) and
the offline parse's (offline_WinLog_Claw: "Name: value" in EventDescription).
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from timeline.data import power_cycles as pc  # noqa: E402

KP = "Microsoft-Windows-Kernel-Power"
KB = "Microsoft-Windows-Kernel-Boot"
KG = "Microsoft-Windows-Kernel-General"
PT = "Microsoft-Windows-Power-Troubleshooter"
EL = "EventLog"

# Field names in insert order, for the offline shape.
NAMES = {
    (KP, 42): ["TargetState", "EffectiveState", "Reason", "Flags", "TransitionsToOn"],
    (KP, 107): ["TargetState", "EffectiveState", "WakeFromState", "ProgrammedWakeTimeAc",
                "ProgrammedWakeTimeDc", "WakeRequesterTypeAc", "WakeRequesterTypeDc"],
    (PT, 1): ["SleepTime", "WakeTime", "SleepDuration", "WakeDuration", "DriverInitDuration",
              "BiosInitDuration", "HiberWriteDuration", "HiberReadDuration", "HiberPagesWritten",
              "Attributes", "TargetState", "EffectiveState", "WakeSourceType",
              "WakeSourceTextLength", "WakeSourceText"],
    (KB, 27): ["BootType", "LoadOptions"],
    (KP, 506): ["Reason", "LidOpenState", "ExternalMonitorConnectedState", "ScenarioInstanceId"],
    (KP, 507): ["EnergyDrain", "ActiveResidencyInUs", "NonDripsTimeActivatedInUs",
                "FirstDripsEntryInUs", "DripsResidencyInUs", "DurationInUs"],
    (KP, 41): ["BugcheckCode", "BugcheckParameter1", "BugcheckParameter2", "BugcheckParameter3",
               "BugcheckParameter4", "SleepInProgress", "PowerButtonTimestamp"],
    (KP, 109): ["ShutdownActionType", "ShutdownEventCode", "ShutdownReason"],
    (KG, 13): ["StopTime"],
    (KG, 12): ["MajorVersion", "MinorVersion", "BuildVersion", "QfeVersion",
               "ServiceVersion", "BootMode", "StartTime"],
    (KG, 1): ["NewTime", "OldTime", "Reason"],
}


class Log(object):
    """System log rows in either parser's shape."""

    def __init__(self, offline=False):
        self.rows = []
        self.offline = offline

    def add(self, at, provider, eid, inserts=""):
        rec = 70000 + len(self.rows)
        row = {"EventID": eid, "Source": provider, "EventType": "Information",
               "Category": "0", "EventTimestampUTC": at, "ComputerName": "HOST",
               "User": "S-1-5-18", "RecordNumber": rec,
               "EventDescription": "power event"}
        values = inserts.split(",") if inserts else []
        if self.offline:
            names = NAMES.get((provider, eid), [])
            payload = "; ".join("%s: %s" % (n, v) for n, v in zip(names, values))
            row["Keywords"] = "0x8000000000000404"
            row["EventDescription"] = "power event | " + payload if payload else "power event"
        else:
            row["Keywords"] = inserts or "N/A"
        self.rows.append(row)
        return self


def hibernation(log):
    """2026-10-31 on this PC: Modern Standby, then hibernation (S4) at 00:22,
    the stale 107, a clock change, the resume's boot (BootType 2) and its own
    one-second standby, then the wake record: 00:22:34 to 02:53:39."""
    (log.add("2026-10-31 00:21:58", KP, 506, "12,true,false,97,2613,86564,97,135")
        .add("2026-10-31 00:22:34", KP, 507, "45988,36165747,0,0,0,36165747,0,96")
        .add("2026-10-31 00:22:35", KG, 1, "2026-10-31T00:22:28.5000000Z,2026-10-31T00:22:35.3973716Z,-6897")
        .add("2026-10-31 00:22:35", KP, 42, "5,5,2,0,34")
        .add("2026-10-31 00:22:38", KP, 107, "5,5,5,2026-10-31T10:59:30.9239632Z,1601-01-01T00:00:00.0000000Z,2,0")
        .add("2026-10-31 02:53:23", KG, 1, "2026-10-31T02:53:23.5000000Z,2026-10-31T00:22:38.4986160Z,9045001")
        .add("2026-10-31 02:53:35", KP, 506, "20,true,false,100,40510,86197,100,135")
        .add("2026-10-31 02:53:35", KB, 27, "2,?")
        .add("2026-10-31 02:53:39", PT, 1, "2026-10-31T00:22:34.2722376Z,2026-10-31T02:53:39.0574518Z,1118,15556,12083,40387,35705,6533,1227308,1979728005,5,5,0,0,")
        .add("2026-10-31 02:53:39", KP, 507, "0,3571006,0,0,0,3571006,0,95"))
    return log


def fast_startup(log):
    """2026-06-12 on this PC: TargetState 6 (S5), EffectiveState 5 (S4): a
    Fast Startup shut-down, no 13 or 6006, the next boot BootType 1."""
    (log.add("2026-06-12 08:35:08", KP, 42, "6,5,4,0,3")
        .add("2026-06-12 08:35:13", KP, 107, "6,5,5,1601-01-01T00:00:00.0000000Z,1601-01-01T00:00:00.0000000Z,0,0")
        .add("2026-06-12 17:51:49", KB, 27, "1,")
        .add("2026-06-12 17:51:50", PT, 1, "2026-06-12T08:35:07.8018308Z,2026-06-12T17:51:49.6651991Z,1557,1164,1030,18917,7612,2362,427876,1979728129,6,5,0,0,"))
    return log


def shutdown_and_boot(log):
    """2026-06-10 on this PC: 6006, 109, 13; off; 12 and 27 (BootType 0) at
    one second and 6005 twenty seconds later."""
    (log.add("2026-06-10 03:29:34", EL, 6006, "")
        .add("2026-06-10 03:29:39", KP, 109, "5,0,5")
        .add("2026-06-10 03:29:39", KG, 13, "2026-06-10T03:29:39.4244570Z")
        .add("2026-06-10 05:15:37", KG, 12, "10,0,26100,8655,0,0,2026-06-10T05:15:37.5000000Z")
        .add("2026-06-10 05:15:37", KB, 27, "0, NOEXECUTE=OPTIN")
        .add("2026-06-10 05:15:58", EL, 6005, ""))
    return log


def crash(log):
    """2026-11-11 on this PC: a boot, then 41 and 6008 for the crash before."""
    (log.add("2026-11-11 11:29:20", KG, 12, "10,0,26100,9818,0,0,2026-11-11T11:29:19.5000000Z")
        .add("2026-11-11 11:29:20", KB, 27, "0, FLIGHTSIGNING")
        .add("2026-11-11 11:29:24", KP, 41, "10,0x2a0,0x2,0x0,0xfffff803ec115fe0,0,0")
        .add("2026-11-11 11:29:38", EL, 6008, "7:04:52 PM,\u200e11/\u200e8/\u200e2026,,,17,,"))
    return log


def kinds(cycles):
    return [c["kind"] for c in cycles]


def only(cycles, kind):
    got = [c for c in cycles if c["kind"] == kind]
    assert len(got) == 1, "%d %s cycles: %r" % (len(got), kind, cycles)
    return got[0]


class TestTheCycles(unittest.TestCase):

    def check_hibernation(self, offline):
        got = pc.read(hibernation(Log(offline)).rows)["cycles"]
        h = only(got, "hibernate")
        # the wake record's own pair, never the 42 to the stale 107
        self.assertEqual("2026-10-31 00:22:34", pc.iso(h["start"]))
        self.assertEqual("2026-10-31 02:53:39", pc.iso(h["end"]))
        self.assertAlmostEqual(9064.8, h["seconds"], delta=1)
        self.assertEqual(("asleep", "S4", "hibernate_resume", True),
                         (h["state"], h["power_state"], h["boot_type"], h["end_exact"]))
        self.assertNotIn("sleep", kinds(got))
        # the standby before it stays its own; the resume's one-second
        # standby inside the wake record's span is not a second cycle
        self.assertEqual(["modern_standby", "hibernate"], kinds(got))

    def test_a_hibernation_is_one_hibernation_with_its_true_span(self):
        self.check_hibernation(offline=False)

    def test_the_offline_shape_reads_the_same(self):
        self.check_hibernation(offline=True)
        live = pc.read(fast_startup(Log()).rows)["cycles"]
        off = pc.read(fast_startup(Log(offline=True)).rows)["cycles"]
        self.assertEqual([(c["kind"], c["start"], c["end"]) for c in live],
                         [(c["kind"], c["start"], c["end"]) for c in off])

    def test_fast_startup_is_its_own_kind_and_off(self):
        got = pc.read(fast_startup(Log()).rows)["cycles"]
        f = only(got, "fast_startup")
        self.assertEqual(("off", "S5", "fast_startup"),
                         (f["state"], f["power_state"], f["boot_type"]))
        self.assertEqual("2026-06-12 17:51:49", pc.iso(f["end"]))
        self.assertGreater(f["seconds"], 9 * 3600)
        self.assertEqual(["fast_startup"], kinds(got))

    def test_a_sleep_is_s3_from_target_state_4(self):
        log = Log()
        (log.add("2026-03-02 10:00:05", KP, 42, "4,4,0,0,1")
            .add("2026-03-02 10:00:07", KP, 107, "4,4,4,1601-01-01T00:00:00.0000000Z,1601-01-01T00:00:00.0000000Z,0,0")
            .add("2026-03-02 11:30:01", PT, 1, "2026-03-02T10:00:04.9000000Z,2026-03-02T11:30:00.2000000Z,1,1,1,1,0,0,0,1,4,4,0,0,"))
        s = only(pc.read(log.rows)["cycles"], "sleep")
        self.assertEqual(("asleep", "S3"), (s["state"], s["power_state"]))
        self.assertAlmostEqual(5395.3, s["seconds"], delta=1)

    def test_modern_standby_pairs_506_with_507_in_record_order(self):
        log = Log()
        # a 507 and the next 506 in one second: the record number orders them
        (log.add("2026-06-10 00:00:00", KP, 506, "12,true,true,1")
            .add("2026-06-10 00:06:44", KP, 507, "0,0,0,0,0,404000000")
            .add("2026-06-10 00:06:44", KP, 506, "28,true,true,12")
            .add("2026-06-10 00:06:52", KP, 507, "46762,7390547,0,0,0,7390547"))
        got = pc.read(log.rows)["cycles"]
        self.assertEqual(["modern_standby", "modern_standby"], kinds(got))
        self.assertEqual([404.0, 8.0], [c["seconds"] for c in got])
        self.assertTrue(all(c["state"] == "asleep" for c in got))

    def test_a_shutdown_is_one_cycle_from_6006_to_the_boot(self):
        res = pc.read(shutdown_and_boot(Log()).rows)
        s = only(res["cycles"], "shutdown")
        self.assertEqual(("2026-06-10 03:29:34", "2026-06-10 05:15:37"),
                         (pc.iso(s["start"]), pc.iso(s["end"])))
        self.assertEqual(["shutdown"], kinds(res["cycles"]))
        self.assertEqual(1, len(res["boots"]))    # 12, 27 and 6005: one boot

    def test_a_crash_is_one_mark_at_its_boot_with_no_start(self):
        got = pc.read(crash(Log()).rows)["cycles"]
        c = only(got, "crash")
        self.assertIsNone(c["start"])
        self.assertEqual("2026-11-11 11:29:20", pc.iso(c["end"]))

    # -- the negatives --------------------------------------------------------

    def test_a_resume_with_no_enter_draws_nothing(self):
        log = Log()
        log.add("2026-03-02 11:30:01", KP, 107, "4,4,4,1601-01-01T00:00:00.0000000Z,1601-01-01T00:00:00.0000000Z,0,0")
        res = pc.read(log.rows)
        self.assertEqual([], res["cycles"])
        self.assertEqual(["Kernel-Power 107"], [o["event"] for o in res["orphans"]])

    def test_a_wake_record_whose_enter_rolled_out_carries_its_own_span(self):
        log = Log()
        log.add("2026-10-31 02:53:39", PT, 1, "2026-10-31T00:22:34.2722376Z,2026-10-31T02:53:39.0574518Z,1118,15556,12083,40387,35705,6533,1227308,1979728005,5,5,0,0,")
        h = only(pc.read(log.rows)["cycles"], "hibernate")
        self.assertEqual("wake_record_only", h["from"])
        self.assertAlmostEqual(9064.8, h["seconds"], delta=1)

    def test_overlapping_events_never_make_overlapping_cycles(self):
        # standby still open (no 507) when the 42 of a hibernation comes
        log = Log()
        (log.add("2026-06-18 02:43:40", KP, 506, "12,true,false,53")
            .add("2026-06-18 02:53:20", KP, 42, "5,5,4,0,20")
            .add("2026-06-18 02:53:29", KP, 107, "5,5,5,1601-01-01T00:00:00.0000000Z,1601-01-01T00:00:00.0000000Z,0,0")
            .add("2026-06-18 05:11:33", KB, 27, "2,")
            .add("2026-06-18 05:11:35", PT, 1, "2026-06-18T02:53:14.0032891Z,2026-06-18T05:11:34.5307244Z,6538,3029,2215,20814,6194,3681,1252221,1979728129,5,5,0,0,"))
        got = pc.read(log.rows)["cycles"]
        self.assertEqual(["modern_standby", "hibernate"], kinds(got))
        for a, b in zip(got, got[1:]):
            self.assertLessEqual(a["end"], b["start"])

    def test_a_crash_during_sleep_ends_the_sleep_and_is_one_crash(self):
        log = Log()
        (log.add("2026-03-02 22:00:00", KP, 42, "4,4,0,0,1")
            .add("2026-03-02 22:00:02", KP, 107, "4,4,4,1601-01-01T00:00:00.0000000Z,1601-01-01T00:00:00.0000000Z,0,0")
            .add("2026-03-03 07:10:00", KG, 12, "10,0,26100,1,0,0,2026-03-03T07:10:00.0000000Z")
            .add("2026-03-03 07:10:00", KB, 27, "0,")
            .add("2026-03-03 07:10:05", KP, 41, "0,0x0,0x0,0x0,0x0,4,0")
            .add("2026-03-03 07:10:20", EL, 6008, "11:59:00 PM,3/2/2026,,,1,,"))
        got = pc.read(log.rows)["cycles"]
        self.assertEqual(["sleep", "crash"], kinds(got))
        s = got[0]
        self.assertEqual("crash", s["ended_by"])
        self.assertEqual("2026-03-03 07:10:00", pc.iso(s["end"]))
        self.assertEqual("S3", got[1]["sleep_in_progress"])

    def test_a_sleep_shorter_than_a_minute_is_kept_exactly(self):
        log = Log()
        (log.add("2026-03-02 10:00:05", KP, 42, "4,4,0,0,1")
            .add("2026-03-02 10:00:07", KP, 107, "4,4,4,1601-01-01T00:00:00.0000000Z,1601-01-01T00:00:00.0000000Z,0,0")
            .add("2026-03-02 10:00:36", PT, 1, "2026-03-02T10:00:05.0000000Z,2026-03-02T10:00:35.0000000Z,1,1,1,1,0,0,0,1,4,4,0,0,")
            .add("2026-03-02 10:05:00", KP, 42, "4,4,0,0,2")
            .add("2026-03-02 10:05:01", PT, 1, "2026-03-02T10:05:00.0000000Z,2026-03-02T10:05:20.0000000Z,1,1,1,1,0,0,0,1,4,4,0,0,"))
        got = pc.read(log.rows)["cycles"]
        self.assertEqual(["sleep", "sleep"], kinds(got))
        self.assertEqual([30.0, 20.0], [c["seconds"] for c in got])

    def test_event_1_and_27_of_other_meanings_are_no_cycle(self):
        log = Log()
        (log.add("2026-10-31 07:36:10", KG, 1, "2026-10-31T07:36:10.4561688Z,2026-10-31T07:36:10.4558545Z,0")
            .add("2026-10-31 07:40:00", "Microsoft-Windows-IsolatedUserMode", 1, "5,33416,0,C:\\x.exe")
            .add("2026-10-31 07:41:00", "e1dexpress", 27, "Intel(R) Ethernet,,"))
        res = pc.read(log.rows)
        self.assertEqual(([], []), (res["cycles"], res["boots"]))
        self.assertEqual([None, None, None], [pc.event_type(r) for r in log.rows])

    def test_kernel_boot_27_types_the_boot_never_a_hibernation(self):
        rows = Log().add("x", KB, 27, "0, NOEXECUTE").add("x", KB, 27, "1,").add("x", KB, 27, "2,?").rows
        self.assertEqual(["power_on", "fast_startup_boot", "hibernate_resume"],
                         [pc.event_type(r) for r in rows])


SCHEMA = """CREATE TABLE SystemLogs (EventID INTEGER, Source TEXT, EventType TEXT,
    Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
    Keywords TEXT, EventDescription TEXT, RecordNumber INTEGER);
CREATE TABLE SecurityLogs (EventID INTEGER, Source TEXT, EventType TEXT,
    Category TEXT, EventTimestampUTC TEXT, ComputerName TEXT, User TEXT,
    Keywords TEXT, TaskCategory TEXT, EventDescription TEXT, RecordNumber INTEGER);"""


class TestTheSessionLane(unittest.TestCase):
    """TimelineBridge.getSessionData over a case holding the fixtures."""

    def setUp(self):
        try:
            from timeline.timeline_bridge import TimelineBridge
        except ImportError as exc:             # pragma: no cover
            self.skipTest("PyQt5 is not installed: %s" % exc)
        self.folder = tempfile.mkdtemp(prefix="pw-case-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        log = Log()
        for build in (shutdown_and_boot, fast_startup, hibernation, crash):
            build(log)
        conn = sqlite3.connect(os.path.join(self.folder, "Log_Claw.db"))
        conn.executescript(SCHEMA)
        cols = ["EventID", "Source", "EventType", "Category", "EventTimestampUTC",
                "ComputerName", "User", "Keywords", "EventDescription", "RecordNumber"]
        conn.executemany("INSERT INTO SystemLogs (%s) VALUES (%s)" % (
            ", ".join(cols), ", ".join("?" * len(cols))),
            [tuple(r[c] for c in cols) for r in log.rows])
        conn.commit()
        conn.close()
        import json
        bridge = TimelineBridge(self.folder)
        self.got = json.loads(bridge.getSessionData("2026-06-01T00:00:00Z",
                                                    "2026-11-12T00:00:00Z"))

    def bands(self, kind):
        """The bands of a kind, their times as 'YYYY-MM-DDTHH:MM:SS'."""
        out = []
        for b in self.got["bands"]:
            if b["type"] == kind:
                b = dict(b)
                for k in ("start", "end"):
                    if b.get(k):
                        b[k] = b[k].replace(" ", "T")
                out.append(b)
        return out

    def test_each_kind_is_its_own_band_with_its_true_span(self):
        [h] = self.bands("hibernate")
        self.assertTrue(h["start"].startswith("2026-10-31T00:22:34"), h["start"])
        self.assertTrue(h["end"].startswith("2026-10-31T02:53:39"), h["end"])
        [f] = self.bands("fast_startup")
        self.assertTrue(f["end"].startswith("2026-06-12T17:51:49"), f["end"])
        [s] = self.bands("shutdown")
        self.assertTrue(s["start"].startswith("2026-06-10T03:29:34"), s["start"])
        self.assertEqual(1, len(self.bands("modern_standby")))

    def test_no_sleep_band_closed_by_the_stale_resume(self):
        # before: 'sleep' 00:22:35 -> 00:22:38 (3 s) and 06-12 08:35:08 -> :13
        self.assertEqual([], self.bands("sleep"))

    def test_a_boot_is_never_a_hibernation_and_a_clock_change_never_a_wake(self):
        power = [e for e in self.got["events"] if e["source"] == "power"]
        by_id = {}
        for e in power:
            by_id.setdefault(e["event_id"], set()).add(e["type"])
        self.assertEqual({"power_on", "fast_startup_boot", "hibernate_resume"}, by_id[27])
        # event 1: only Power-Troubleshooter's, two of them, each a wake
        self.assertEqual({"wake"}, by_id[1])
        self.assertEqual(2, sum(1 for e in power if e["event_id"] == 1))

    def test_the_on_stretch_a_crash_cut_is_dirty(self):
        dirty = [b for b in self.bands("power") if b["is_dirty"]]
        self.assertEqual(1, len(dirty))
        self.assertTrue(dirty[0]["end"].startswith("2026-11-11T11:29:20"))

    def test_the_lane_reads_every_id_the_rule_table_names(self):
        import io
        import re
        with io.open(os.path.join(REPO, "timeline", "timeline_bridge.py"),
                     encoding="utf-8") as handle:
            text = handle.read()
        m = re.search(r"FROM SystemLogs\s+WHERE EventID IN \(([^)]*)\)", text)
        self.assertEqual(pc.EVENT_IDS, sorted(int(x) for x in m.group(1).split(",")))


if __name__ == "__main__":
    unittest.main()
