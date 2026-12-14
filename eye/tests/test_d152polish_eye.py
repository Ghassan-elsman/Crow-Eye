"""D152-POLISH, the Eye's part: what the frozen-EXE test of 0.15.2 found.

1. (Eye's copy) `query_timeline` labels an event log row ("what") by ID
   alone, from the table the Timeline uses. Winlogon 7001 read "Service
   dependency failed". It keys on (provider, ID), and an unknown provider gets
   a neutral label.
4. Cancelling Eye setup logged ERROR "Error initializing Eye AI Window" with a
   full OnboardingCancelled traceback (eye_window.py, the __init__ handler). A
   cancel is not an error: at most INFO, and no traceback.
5. Eye setup:
   - "Test connection" to a dead local port took about 25 s (urllib3 retries
     with backoff). A refused connection fails in under 3 s.
   - Diagnostics said "[WARNING] Configured for None. API Key missing!" with
     nothing configured. They say plainly that no AI backend is set up yet.
   - Diagnostics printed the full install path. They hold no absolute path.

Synthetic data only. The connection test uses a port on 127.0.0.1 that was
just closed, so nothing leaves the machine. The window test runs Qt offscreen.
"""
import gc
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from timeline.data import artifact_map as AM  # noqa: E402

FOREIGN = "Contoso-Unrelated-Provider"


def _remove(folder):
    gc.collect()
    shutil.rmtree(folder, True)


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _capture(test):
    handler = _Records()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    test.addCleanup(root.removeHandler, handler)
    test.addCleanup(root.setLevel, level)
    return handler


# ----------------------------------------------------------------------------
# 1. Eye's event labels key on (provider, ID)
# ----------------------------------------------------------------------------

class EyesEventLabelsKeyOnTheProvider(unittest.TestCase):

    def what(self, rows):
        case = tempfile.mkdtemp(prefix="d152pol_")
        self.addCleanup(_remove, case)
        with open(os.path.join(ROOT, "Artifacts_Collectors", "WinLog_Claw.py"),
                  encoding="utf-8") as fh:
            src = fh.read()
        con = sqlite3.connect(os.path.join(case, "Log_Claw.db"))
        for t in ("SystemLogs", "ApplicationLogs", "SecurityLogs"):
            m = re.search(r"CREATE TABLE IF NOT EXISTS %s \(.*?\)'''" % t, src, re.S)
            con.execute(m.group(0)[:-3])
        for n, (table, eid, source) in enumerate(rows):
            con.execute('INSERT INTO "%s" (EventID, Source, EventTimestampUTC) '
                        'VALUES (?, ?, ?)' % table,
                        (eid, source, "2026-03-05 10:%02d:%02d" % (n // 60, n % 60)))
        con.commit()
        con.close()
        from eye.services.database_service import SqliteCaseDataSource
        from eye.services.forensic_handlers import ForensicHandlers
        h = ForensicHandlers.__new__(ForensicHandlers)
        h.cm = types.SimpleNamespace(database_service=SqliteCaseDataSource(case))
        out = h.handle_query_timeline({
            "start_time": "2026-03-05 09:00:00", "end_time": "2026-03-05 12:00:00",
            "artifact_types": ["Logs"], "include_routine_events": True})
        self.assertTrue(out.get("success"), out)
        return [(e.get("EventID"), e.get("Source"), e.get("what"))
                for e in out["events"]]

    def test_winlogon_7001_is_not_a_service_dependency_failure(self):
        got = self.what([("SystemLogs", 7001, "Microsoft-Windows-Winlogon")])
        self.assertEqual(1, len(got), "control: the row is read")
        what = got[0][2]
        self.assertNotEqual("Service dependency failed", what)
        self.assertIn("7001", what, "a neutral label names the ID: %r" % what)

    def test_an_unknown_provider_with_a_known_id_is_neutral(self):
        rows = [(log, eid, FOREIGN) for eid, (log, _l)
                in sorted(AM.SIGNIFICANT_EVENT_IDS.items())]
        meanings = {lab for _log, lab in AM.SIGNIFICANT_EVENT_IDS.values()}
        got = self.what(rows)
        self.assertEqual(len(rows), len(got), "control: every row read")
        wrong = sorted((e, w) for e, _s, w in got if w in meanings)
        self.assertEqual([], wrong, "Eye labels these by ID alone: %s" % wrong)

    def test_control_a_known_provider_keeps_its_label(self):
        got = self.what([("SystemLogs", 7045, "Service Control Manager"),
                         ("SecurityLogs", 4688, "Microsoft-Windows-Security-Auditing")])
        self.assertEqual(sorted([(7045, "Service installed"),
                                 (4688, "Process created")]),
                         sorted((e, w) for e, _s, w in got))


# ----------------------------------------------------------------------------
# 4. Cancelling Eye setup is not an error
# ----------------------------------------------------------------------------

class CancellingSetupIsNotAnError(unittest.TestCase):

    def test_a_cancel_is_info_with_no_traceback(self):
        from PyQt5 import QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertIsNotNone(app)
        from eye.ui import eye_window as EW
        case = tempfile.mkdtemp(prefix="d152pol_")
        self.addCleanup(_remove, case)

        def cancel(self_):
            raise EW.OnboardingCancelled("Eye AI onboarding was cancelled "
                                         "before configuration was saved.")

        saved = (EW.ConfigManager.is_configured,
                 EW.EYEAssistantWindow._show_onboarding_wizard)
        EW.ConfigManager.is_configured = lambda self_: False
        EW.EYEAssistantWindow._show_onboarding_wizard = cancel

        def restore():
            EW.ConfigManager.is_configured = saved[0]
            EW.EYEAssistantWindow._show_onboarding_wizard = saved[1]
        self.addCleanup(restore)

        records = _capture(self)
        with self.assertRaises(EW.OnboardingCancelled):
            EW.EYEAssistantWindow(case_directory=case)
        loud = [(r.name, logging.getLevelName(r.levelno), r.getMessage()[:90])
                for r in records.records if r.levelno >= logging.WARNING]
        traced = [(r.name, r.getMessage()[:90]) for r in records.records
                  if r.exc_info]
        self.assertEqual([], loud, "cancelling setup is logged as a problem: "
                         "%s" % loud)
        self.assertEqual([], traced, "cancelling setup logs a traceback: %s"
                         % traced)


# ----------------------------------------------------------------------------
# 5. Eye setup: the connection test and the diagnostics
# ----------------------------------------------------------------------------

def _closed_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _NoCredentials:
    def get_credential(self, *a, **k):
        return None

    def has_cached_credential(self, *a, **k):
        return False


class ARefusedConnectionFailsFast(unittest.TestCase):

    def test_a_dead_local_port_fails_in_under_3_seconds(self):
        from eye.services.model_router import ModelRouter
        config = {"backend": "ollama", "integration_type": "local_server",
                  "api_endpoint": "http://127.0.0.1:%d" % _closed_port(),
                  "model_name": "synthetic-none"}
        router = ModelRouter(config, _NoCredentials())
        started = time.monotonic()
        ok = router.validate_connectivity()
        took = time.monotonic() - started
        self.assertFalse(ok, "control: a closed port is not a connection")
        self.assertLess(took, 3.0, "the connection test to a refused local "
                        "port took %.1f s" % took)


class _Config:
    def __init__(self, config):
        self._config = config

    def load_config(self):
        return dict(self._config)


_ABSOLUTE = re.compile(r"(?i)(\b[a-z]:[\\/])|(^/(?:home|usr|users|opt|tmp|var)/)"
                       r"|(\\\\[^\\]+\\)")


class TheDiagnosticsSpeakPlainly(unittest.TestCase):

    def full_check(self, config):
        from eye.services.diagnostics import SystemDiagnostics
        return SystemDiagnostics(_Config(config), _NoCredentials()).run_full_check()

    def test_nothing_set_up_is_said_plainly(self):
        got = self.full_check({})["config"]
        message = got.get("message", "")
        self.assertNotIn("None", message, "the diagnostics name a backend "
                         "called None: %r" % message)
        self.assertNotIn("API Key missing", message, message)
        self.assertRegex(message, r"(?i)\bno\b.*\b(AI )?backend\b|\bnot\b.*\bset up\b",
                         "the diagnostics do not say that no AI backend is "
                         "set up yet: %r" % message)

    def test_no_absolute_path_is_shown(self):
        got = self.full_check({})

        def strings(v, where):
            if isinstance(v, dict):
                for k, x in v.items():
                    yield from strings(x, "%s.%s" % (where, k))
            elif isinstance(v, (list, tuple)):
                for i, x in enumerate(v):
                    yield from strings(x, "%s[%d]" % (where, i))
            elif isinstance(v, str):
                yield where, v

        shown = [(w, s[:80]) for w, s in strings(got, "diagnostics")
                 if _ABSOLUTE.search(s) or ROOT.lower() in s.lower()
                 or os.getcwd().lower() in s.lower()]
        self.assertEqual([], shown, "the diagnostics show absolute paths: %s"
                         % shown)

    def test_control_a_configured_backend_is_named(self):
        got = self.full_check({"backend": "ollama", "model_name": "m",
                               "integration_type": "local_server"})["config"]
        self.assertIn("ollama", json.dumps(got).lower())


if __name__ == "__main__":
    unittest.main()
