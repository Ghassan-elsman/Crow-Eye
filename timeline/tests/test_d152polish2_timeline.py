"""D152-POLISH2, the Timeline's part: an event with an empty or legacy Source.

D152-POLISH keyed event labels on (provider, ID). The default Timeline view
then hid a curated-ID event whose Source is empty or NULL (an import or an
old parse that kept no provider), the legacy "Security", or Event Viewer's
display name "Microsoft Windows security auditing.". The intended behaviour:
- an empty or NULL Source falls back to the ID-only label, and the event is
  shown;
- "Security" and "Microsoft Windows security auditing." are
  Microsoft-Windows-Security-Auditing;
- a real foreign provider stays hidden (Winlogon's 7001 is not Service
  Control Manager's).
The session lane reads Security 4624 the same way.

Synthetic Log_Claw.db built from WinLog_Claw's own DDL, in a temporary folder.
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

from timeline.data import artifact_map as AM  # noqa: E402
from timeline.timeline_bridge import TimelineBridge  # noqa: E402

DAY_START, DAY_END = "2026-03-05T00:00:00Z", "2026-03-06T00:00:00Z"
DISPLAY_NAME = "Microsoft Windows security auditing."


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


def _case(test, rows):
    """rows: (table, EventID, Source or None)."""
    case = tempfile.mkdtemp(prefix="d152pol2_")
    test.addCleanup(_remove, case)
    with open(os.path.join(ROOT, "Artifacts_Collectors", "WinLog_Claw.py"),
              encoding="utf-8") as fh:
        src = fh.read()
    con = sqlite3.connect(os.path.join(case, "Log_Claw.db"))
    for t in ("SystemLogs", "ApplicationLogs", "SecurityLogs"):
        m = re.search(r"CREATE TABLE IF NOT EXISTS %s \(.*?\)'''" % t, src, re.S)
        if not m:
            raise AssertionError("control: %s DDL not found in WinLog_Claw.py" % t)
        con.execute(m.group(0)[:-3])
    for n, (table, eid, source) in enumerate(rows):
        con.execute('INSERT INTO "%s" (EventID, Source, EventTimestampUTC, '
                    'Keywords, EventDescription) VALUES (?, ?, ?, ?, ?)' % table,
                    (eid, source, "2026-03-05 10:%02d:%02d" % (n // 60, n % 60),
                     "", "synthetic"))
    con.commit()
    con.close()
    return case


def _order(t):
    return tuple("" if v is None else str(v) for v in t)


def _label(eid):
    return AM.SIGNIFICANT_EVENT_IDS[eid][1]


class AnEmptyOrLegacySourceIsShown(unittest.TestCase):

    def shown(self, rows):
        case = _case(self, rows)
        got = json.loads(TimelineBridge(case).getEventLogData(
            DAY_START, DAY_END, False))
        return sorted(((r.get("EventID"), r.get("Source"), r.get("subType"))
                      for r in got), key=_order)

    def test_an_empty_or_null_source_falls_back_to_the_id_label(self):
        rows = [("SecurityLogs", 4688, ""), ("SecurityLogs", 4688, None),
                ("SystemLogs", 7045, ""), ("SystemLogs", 7045, None),
                ("SystemLogs", 41, "  ")]
        got = self.shown(rows)
        want = sorted(((e, s, _label(e)) for _t, e, s in rows), key=_order)
        self.assertEqual(want, got, "a curated event with no provider is "
                         "hidden or mislabelled in the default view")

    def test_legacy_security_names_are_security_auditing(self):
        rows = [("SecurityLogs", 4688, "Security"),
                ("SecurityLogs", 4624, "Security"),
                ("SecurityLogs", 4688, DISPLAY_NAME),
                ("SecurityLogs", 4720, DISPLAY_NAME)]
        got = self.shown(rows)
        want = sorted(((e, s, _label(e)) for _t, e, s in rows), key=_order)
        self.assertEqual(want, got, "the legacy Security source names are "
                         "not read as Microsoft-Windows-Security-Auditing")

    def test_control_a_real_foreign_provider_stays_hidden(self):
        got = self.shown([("SystemLogs", 7001, "Microsoft-Windows-Winlogon"),
                          ("SecurityLogs", 4688, "Contoso-Unrelated-Provider"),
                          ("SystemLogs", 7045, "Service Control Manager")])
        self.assertEqual([(7045, "Service Control Manager", _label(7045))], got)

    def test_the_session_lane_reads_4624_the_same_way(self):
        case = _case(self, [("SecurityLogs", 4624, ""),
                            ("SecurityLogs", 4624, None),
                            ("SecurityLogs", 4624, "Security"),
                            ("SecurityLogs", 4624, DISPLAY_NAME),
                            ("SecurityLogs", 4624, "Contoso-Unrelated-Provider")])
        got = json.loads(TimelineBridge(case).getSessionData(DAY_START, DAY_END))
        events = got.get("events", []) if isinstance(got, dict) else got
        logins = [e for e in events if e.get("source") == "security"
                  and e.get("type") == "login"]
        self.assertEqual(4, len(logins), "the session lane drops logons with "
                         "an empty or legacy Source, or keeps a foreign one: %s"
                         % logins)


if __name__ == "__main__":
    unittest.main()
