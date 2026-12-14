"""D152-PERF: the UBA reads each time and each program name once, not once per event.

The first analysis of a large case took five minutes, most of it in three places:

* labelling each event with the session it fell in walked every session from the first and
  parsed each session's times again, once per event (116k SRUM rows x 90 sessions);
* every timestamp already in the app's own form went through five failing strptime formats
  before the one that reads it (3.5 million strptime calls);
* SRUM's program name and bucket key were worked out again for every hourly record, though a
  case names a few hundred programs (a dozen regular expressions each);
* an AI agent request's gap parsed both of its times again on every step.

Each test pairs the answer (the same events, field for field, as the code before, copied or
switched back here) with a count that shows the work no longer grows with the events.
"""
import importlib
import json
import os
import random
import sqlite3
from datetime import datetime, timezone

import pytest

from uba import edition
from uba.engine import sessions as sessions_mod
from uba.engine.behavior_engine import BehaviorEngine
from uba.engine.extractors import ai_agents as ai_mod
from uba.engine.extractors import artifacts as art_mod
from uba.engine.sessions import Session, SessionIndex
from uba.utils import timeparse


# --------------------------------------------------------------------------- sessions
def _old_session_at(index, ts_epoch, sid=None):
    """SessionIndex.session_at as 0.15.2 shipped it."""
    if ts_epoch is None:
        return None
    best = None
    own = None
    want = str(sid or "").strip().upper()
    for s in index.sessions:
        if s.start_epoch is None or s.start_epoch > ts_epoch:
            break
        end = s.context_end_epoch
        if end is None or end >= ts_epoch:
            best = s
            if want and str(s.sid or "").strip().upper() == want:
                own = s
    return own or best


def _ts(sec):
    return datetime.fromtimestamp(sec, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


SIDS = ["S-1-5-21-1-1001", "s-1-5-21-1-1001 ", "S-1-5-21-1-1002", "", None, "S-1-5-18"]


def _random_sessions(rnd, n):
    base = 1780000000
    out = []
    for i in range(n):
        start = base + rnd.randrange(0, 40 * 86400, rnd.choice([1, 60, 3600]))
        kind = rnd.random()
        end_ts = ctx_ts = None
        if kind < 0.45:
            end_ts = _ts(start + rnd.randrange(0, 9 * 3600))
        elif kind < 0.85:
            ctx_ts = _ts(start + rnd.randrange(0, 30 * 86400))
        # else: open and unbounded
        out.append(Session(username="u%d" % i, sid=rnd.choice(SIDS), logon_type="2",
                           logon_type_label="sign-in", start_ts=_ts(start), end_ts=end_ts,
                           end_basis="logoff" if end_ts else "open", context_end_ts=ctx_ts))
    # equal starts, so the order among them matters
    for _ in range(n // 5):
        twin = rnd.choice(out)
        out.append(Session(username="twin", sid=rnd.choice(SIDS), logon_type="10",
                           logon_type_label="remote sign-in", start_ts=twin.start_ts,
                           context_end_ts=_ts(sessions_mod.epoch_seconds(twin.start_ts) + rnd.randrange(1, 7200))))
    return out


def _moments(rnd, index, k):
    lo = min(s.start_epoch for s in index.sessions) - 3600
    hi = max(s.start_epoch for s in index.sessions) + 40 * 86400
    ms = [rnd.uniform(lo, hi) for _ in range(k)]
    for s in index.sessions:                       # every boundary, exactly
        ms.append(s.start_epoch)
        if s.context_end_epoch is not None:
            ms += [s.context_end_epoch, s.context_end_epoch + 1]
    return ms + [None]


@pytest.mark.parametrize("seed", range(12))
def test_session_lookup_answers_as_before(seed):
    rnd = random.Random(seed)
    index = SessionIndex(_random_sessions(rnd, rnd.choice([1, 3, 20, 90])))
    for ts in _moments(rnd, index, 400):
        for sid in SIDS + ["S-1-5-21-9-9"]:
            want = _old_session_at(index, ts, sid)
            got = index.session_at(ts, sid=sid)
            assert got is want, (ts, sid, got, want)
            assert index.user_at(ts, sid=sid) == (want.username if want else "")
            assert index.context_for(ts, sid=sid) == (
                "during {}'s {}".format(want.username, want.logon_type_label) if want else "")


def test_a_session_changed_in_place_is_read_anew():
    rnd = random.Random(99)
    index = SessionIndex(_random_sessions(rnd, 30))
    moments = _moments(rnd, index, 200)
    for ts in moments:
        assert index.session_at(ts) is _old_session_at(index, ts)
    for s in index.sessions[::3]:
        s.context_end_ts = None                    # now open: reaches every later moment
        s.end_ts = None
    for s in index.sessions[1::3]:
        s.sid = "S-1-5-21-1-1002"
    index.sessions.append(Session(username="late", sid="", logon_type="2", logon_type_label="sign-in",
                                  start_ts="2099-01-01 00:00:00"))
    for ts in moments:
        for sid in (None, "S-1-5-21-1-1002"):
            assert index.session_at(ts, sid=sid) is _old_session_at(index, ts, sid)


def test_session_times_are_parsed_once_not_once_per_event(monkeypatch):
    rnd = random.Random(5)
    index = SessionIndex(_random_sessions(rnd, 90))
    calls = []
    real = sessions_mod.epoch_seconds
    monkeypatch.setattr(sessions_mod, "epoch_seconds", lambda ts: calls.append(ts) or real(ts))
    for i in range(20000):
        index.session_at(rnd.uniform(1780000000, 1780000000 + 40 * 86400), sid=rnd.choice(SIDS))
    # at most a start and an end per session, ever: the code before parsed ~2 per session per event
    assert len(calls) <= 2 * len(index.sessions), len(calls)


# --------------------------------------------------------------------------- time strings
def _old_normalize(value, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(timeparse, "_canonical", lambda v: None)
        return timeparse.normalize_ts(value)


def _old_to_datetime(value, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(timeparse, "_canonical", lambda v: None)
        return timeparse.to_datetime(value)


def _time_strings(rnd):
    out = ["2026-06-12 08:00:00", "2026-02-29 00:00:00", "2024-02-29 23:59:59", "2026-13-01 00:00:00",
           "2026-00-10 10:00:00", "2026-04-31 10:00:00", "2026-01-01 24:00:00", "2026-01-01 23:60:00",
           "2026-01-01 23:59:60", "1999-12-31 23:59:59", "2100-01-01 00:00:00", "0000-01-01 00:00:00",
           " 2026-06-12 08:00:00 ", "2026-06-12 08:00:00Z", "2026-06-12T08:00:00", "2026-06-12 8:00:00",
           "2026-6-12 08:00:00", "2026-06-12 08:00:00.5", "2026-06-12 08:00", "2026-06-12",
           "\uff12026-06-12 08:00:00", "2026-06-12 08:00:0\u0661", "2026-06-12\t08:00:00",
           "2026-06-12 08:00:00\n", "12/06/2026 08:00:00", "1780000000", "", "N/A", None,
           "2026-06-12 08:00:00+03:00", "+026-06-12 08:00:00", "-2026-06-12 08:00:0",
           # one of each of _parse_string's eleven formats, then fromisoformat's and a number's
           "2026-06-12T08:00:00.123+02:00", "2026-06-12T08:00:00-0500", "2026-06-12T08:00:00.5",
           "2026-06-12T08:00:00", "2026-06-12 08:00:00.250", "2026-06-12 08:00:00", "2026-06-12",
           "06/12/2026 08:00:00", "06/12/2026", "12-Jun-2026 08:00:00", "12-jun-2026",
           "2026-06-12T08:00:00Z", "2026-06-12 08:00:00.123456789", "1780000000.5", "13370000000000000"]
    for _ in range(3000):
        y = rnd.choice([1999, 2000, 2015, 2026, 2027, 2028, 2029, 9999])
        mo, d = rnd.randrange(0, 14), rnd.randrange(0, 33)
        h, mi, s = rnd.randrange(0, 26), rnd.randrange(0, 62), rnd.randrange(0, 62)
        out.append("%04d-%02d-%02d %02d:%02d:%02d" % (y, mo, d, h, mi, s))
    return out


def test_time_strings_read_as_before(monkeypatch):
    rnd = random.Random(3)
    for v in _time_strings(rnd):
        assert timeparse.normalize_ts(v) == _old_normalize(v, monkeypatch), repr(v)
        assert timeparse.to_datetime(v) == _old_to_datetime(v, monkeypatch), repr(v)
        assert timeparse.epoch_seconds(v) == _with_old(timeparse.epoch_seconds, v, monkeypatch), repr(v)
    for v in (datetime(2026, 6, 12, 8), 1780000000, 1780000000.5, 133700000000000000, 0, True):
        assert timeparse.normalize_ts(v) == _old_normalize(v, monkeypatch)
        assert timeparse.to_datetime(v) == _old_to_datetime(v, monkeypatch)


def _with_old(fn, v, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(timeparse, "_canonical", lambda x: None)
        return fn(v)


def test_a_time_in_the_apps_own_form_skips_the_format_search(monkeypatch):
    seen = []
    real = timeparse._parse_string
    monkeypatch.setattr(timeparse, "_parse_string", lambda v: seen.append(v) or real(v))
    for i in range(500):
        assert timeparse.normalize_ts("2026-06-12 08:%02d:%02d" % (i // 60 % 60, i % 60))
    assert seen == []
    timeparse.normalize_ts("2026-06-12T08:00:00Z")
    assert seen == ["2026-06-12T08:00:00Z"]


# --------------------------------------------------------------------------- the whole analysis
def _all_events(store):
    cols = [r[1] for r in store.conn.execute("PRAGMA table_info(events)")]
    rows = store.conn.execute("SELECT * FROM events ORDER BY event_id").fetchall()
    return [dict(zip(cols, r)) for r in rows]


SRUM_PATHS = ["C:\\Windows\\System32\\notepad.exe", "\\Device\\HarddiskVolume3\\Windows\\System32\\notepad.exe",
              "c:/windows/system32/NOTEPAD.EXE", '"C:\\Program Files\\App\\app.exe" --flag', "", None, "  ",
              "C:\\Users\\Alice\\AppData\\Local\\Discord\\app-1.0\\Discord.exe", "Microsoft.Windows.Photos_8wekyb3d8bbwe",
              "C:\\Windows\\System32\\svchost.exe [wuauserv]", "570", 1234, "\\", '""']
SRUM_NAMES = ["notepad.exe", "Notepad", "", None, "OneDrive.exe", "Discord", 1234]


def _add_srum(d, rnd, n):
    conn = sqlite3.connect(os.path.join(str(d), "srum_data.db"))
    rows = []
    for i in range(n):
        ts = "2026-06-12 %02d:00:00" % (8 + i % 12)
        rows.append((i, ts, rnd.choice(SRUM_NAMES), rnd.choice(SRUM_PATHS),
                     rnd.choice(["S-1-5-21-111-222-333-1001", "S-1-5-18", ""]), "Alice",
                     rnd.choice([0, 10 ** 9, 5 * 10 ** 10]), 0, rnd.choice([0, 0, 60000, 600000])))
    conn.executemany("INSERT INTO srum_application_usage VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.executemany("INSERT INTO srum_network_data_usage VALUES (?,?,?,?,?,?,?)",
                     [(r[0], r[1], r[2], r[3], r[4], rnd.randrange(10 ** 7), rnd.randrange(10 ** 8)) for r in rows])
    conn.commit()
    conn.close()


def _add_ai_steps(d, rnd, n):
    conn = sqlite3.connect(os.path.join(str(d), "ai_agents.db"))
    times = ["2026-06-12 14:%02d:%02d" % (m, s) for m in range(0, 59, 7) for s in (0, 30)]
    times += ["2026-06-12T15:00:00Z", "2026-06-12T15:20:00.250+02:00", "", "garbage", "2026-06-12 16:00:00"]
    for i in range(n):
        conn.execute("INSERT INTO ai_agent_steps (agent, user_name, session_id, step_id, ts, role, kind, command,"
                     " text) VALUES (?,?,?,?,?,?,?,?,?)",
                     ("Claude Code", "Alice", "perf-%d" % (i // 40), "perf-step-%d" % i, rnd.choice(times),
                      rnd.choice(["user", "assistant", "assistant"]),
                      rnd.choice(["prompt", "command", "text", "file_write"]), "git status", "please %d" % i))
    conn.commit()
    conn.close()


def test_the_analysis_is_the_same_event_for_event(artifacts_dir, monkeypatch):
    """The whole slim pass on the shared fixture plus SRUM and AI agent rows built to repeat and to
    disagree: once as now, once with every D152-PERF shortcut switched back to the code before."""
    rnd = random.Random(11)
    _add_srum(artifacts_dir, rnd, 600)
    _add_ai_steps(artifacts_dir, rnd, 400)

    srum_app_calls = []
    real_app = art_mod._srum_app
    monkeypatch.setattr(art_mod, "_srum_app", lambda p, n: srum_app_calls.append((p, n)) or real_app(p, n))
    now = _all_events(BehaviorEngine(str(artifacts_dir)).run(progress_cb=lambda p, l: None))
    per_pair = {}
    for p, n in srum_app_calls:
        k = (type(p), p, type(n), n)
        per_pair[k] = per_pair.get(k, 0) + 1
    # each (path, name) named once by each of the two SRUM rules; 1,200 rows were named one by one
    assert max(per_pair.values()) <= 2, max(per_pair.values())
    assert len(srum_app_calls) <= 2 * len(SRUM_PATHS) * len(SRUM_NAMES) < 1200

    class Before(art_mod._SrumNames):
        def app(self, p, n):
            return art_mod._srum_app(p, n)

        def path_key(self, p):
            return art_mod._srum_path_key(self.ctx, p)

    with monkeypatch.context() as m:
        m.setattr(art_mod, "_SrumNames", Before)
        m.setattr(ai_mod._Epochs, "gap", lambda self, a, b: ai_mod._gap(a, b))
        m.setattr(timeparse, "_canonical", lambda v: None)
        m.setattr(SessionIndex, "session_at", _old_session_at)
        before = _all_events(BehaviorEngine(str(artifacts_dir)).run(progress_cb=lambda p, l: None))

    by_rule = {}
    for e in now:
        by_rule[e["rule_id"]] = by_rule.get(e["rule_id"], 0) + 1
    assert by_rule.get("app_foreground_usage", 0) > 20, by_rule      # SRUM folds an hour's rows per program
    assert by_rule.get("background_network_usage", 0) > 5, by_rule
    assert by_rule.get("ai_agent_turn", 0) > 20, by_rule
    assert now == before


def test_turn_gaps_read_as_before_and_parse_each_time_once():
    rnd = random.Random(8)
    pool = ["2026-06-12 14:00:00", "2026-06-12 14:00:00", "2026-06-12T14:20:00Z", "2026-06-12 14:30:00+01:00",
            "", None, "x", 1780000000, 1780000000.0, True, "2026-06-12 15:00:00"]
    steps = []
    for _ in range(3000):
        steps.append(rnd.choice(pool) if rnd.random() < 0.3 else (steps[-1] if steps else pool[0]))
    ep = ai_mod._Epochs()
    last = None
    changes = 0
    for ts in steps:
        if last is not None or ts is not None:
            assert ep.gap(last, ts) == ai_mod._gap(last, ts), (last, ts)
        changes += 1 if ts != last or type(ts) is not type(last) else 0
        last = ts
    # sorted steps repeat their times: a parse per change of time, never two per step
    assert ep.parsed <= changes + 2, (ep.parsed, changes)
    assert ep.parsed < len(steps) / 2


# --------------------------------------------------------------------------- private modules
class _Blocker:
    """A finder that makes the private modules absent, as in the slim edition, and counts asks.

    `fail` makes them present but failing to import instead: an exception
    class, raised as ``fail(name)`` -> the error the import gives."""

    def __init__(self, fail=None):
        self.asked = 0
        self.fail = fail

    def find_spec(self, name, path=None, target=None):
        if name in edition.FULL_MODULES:
            self.asked += 1
            if self.fail is not None:
                raise self.fail(name)
            raise ModuleNotFoundError("No module named %r" % name, name=name)
        return None


def _without_private_modules(monkeypatch, blocker):
    import sys
    import uba.engine as pkg
    for n in edition.FULL_MODULES:
        monkeypatch.delitem(sys.modules, n, raising=False)
    monkeypatch.setattr(sys, "meta_path", [blocker] + list(sys.meta_path))
    monkeypatch.setattr(edition, "_ABSENT", {})
    for n in [m.rsplit(".", 1)[1] for m in edition.FULL_MODULES]:
        monkeypatch.delattr(pkg, n, raising=False)


def test_a_private_module_that_fails_to_import_is_asked_again(monkeypatch):
    """Only an absence is kept: a module that is there but fails to import
    (its own missing dependency, any other ImportError) answers None and is
    imported again next time."""
    name = edition.FULL_MODULES[0].rsplit(".", 1)[1]
    failures = {
        "its own dependency missing":
            lambda full: ModuleNotFoundError("No module named 'some_dependency'", name="some_dependency"),
        "a broken import inside it": lambda full: ImportError("cannot import name 'x'"),
    }
    for what, fail in failures.items():
        blocker = _Blocker(fail)
        with monkeypatch.context() as m:
            _without_private_modules(m, blocker)
            for _ in range(3):
                assert edition.private_module(name) is None, what
            assert blocker.asked == 3, (what, blocker.asked)
            assert edition._ABSENT == {}, what
    # the absent module itself, or its package: kept
    for missing in ("uba.engine." + name, "uba.engine"):
        blocker = _Blocker(lambda full, missing=missing: ModuleNotFoundError("absent", name=missing))
        with monkeypatch.context() as m:
            _without_private_modules(m, blocker)
            for _ in range(3):
                assert edition.private_module(name) is None
            assert blocker.asked == 1, (missing, blocker.asked)


def test_an_absent_private_module_is_looked_for_once(monkeypatch):
    import sys
    from uba import edition
    from uba.engine import input_windows, path_geometry
    saved = {n: sys.modules.get(n) for n in edition.FULL_MODULES}
    blocker = _Blocker()
    _without_private_modules(monkeypatch, blocker)
    try:
        # the slim edition's answers, as the try/except gave them
        assert path_geometry.reader() is path_geometry
        assert input_windows._family("C:\\Program Files\\WindowsApps\\Microsoft.WindowsCalculator_11.0_x64__8wekyb3d8bbwe\\calc.exe") \
            == path_geometry.family_of("C:\\Program Files\\WindowsApps\\Microsoft.WindowsCalculator_11.0_x64__8wekyb3d8bbwe\\calc.exe")
        assert art_mod._is_dual_use("certutil.exe") is False
        first = blocker.asked
        assert first == 2, first                    # each module looked for once
        for _ in range(500):
            path_geometry.reader()
            input_windows._family("C:\\x\\y.exe")
            art_mod._is_dual_use("certutil.exe")
        assert blocker.asked == first, "an absent module was looked for again"
    finally:
        sys.meta_path.remove(blocker)
    # the finders changed: asked again, and found again where present
    for n, mod in saved.items():
        if mod is not None:
            assert edition.private_module(n.rsplit(".", 1)[1]) is not None
    if saved[edition.FULL_MODULES[0]] is not None:     # the module reader() reads through
        assert path_geometry.reader() is not path_geometry


def test_a_present_private_module_is_the_imported_one():
    from uba import edition
    for name in [m.rsplit(".", 1)[1] for m in edition.FULL_MODULES]:
        try:
            mod = importlib.import_module("uba.engine." + name)
        except ImportError:
            mod = None
        assert edition.private_module(name) is mod


# --------------------------------------------------------------------------- AI turns, a step with no time
def _ai_turns(artifacts_dir, steps):
    """The ai_agent_turn events of the whole (public) analysis over the shared fixture with
    `steps` [(step_id, ts, role, kind, command)] added as one Claude Code session."""
    conn = sqlite3.connect(os.path.join(str(artifacts_dir), "ai_agents.db"))
    conn.executemany("INSERT INTO ai_agent_steps (agent, user_name, session_id, step_id, ts, role, kind, command,"
                     " text, cwd) VALUES ('Claude Code', 'Alice', 'null-ts', ?, ?, ?, ?, ?, 'do it',"
                     " 'C:\\work\\proj')", steps)
    conn.commit()
    conn.close()
    events = _all_events(BehaviorEngine(str(artifacts_dir)).run(progress_cb=lambda p, l: None))
    return [e for e in events if e["rule_id"] == "ai_agent_turn" and "null-ts" in (e.get("details_json") or "")]


def test_null_first_ts_then_a_timed_step(artifacts_dir):
    """The reviewer's probe: a turn whose first step has no time (NULL ts). The turn's last time
    started as None and the next timed step compared a string with it (TypeError), which lost
    every AI turn of the case. Not a D152-PERF change: on base too."""
    turns = _ai_turns(artifacts_dir, [("n1", None, "user", "prompt", ""),
                                      ("n2", "2026-11-29 10:01:00", "assistant", "command", "git status")])
    assert len(turns) == 1, turns
    assert (turns[0]["ts_start"], turns[0]["ts_end"]) == ("2026-11-29 10:01:00", "2026-11-29 10:01:00")


def test_steps_without_a_time_anywhere_in_a_turn(artifacts_dir):
    """NULL times at the start, in the middle and at the end of a turn: the turn spans its timed
    steps and keeps every command."""
    turns = _ai_turns(artifacts_dir, [("m1", None, "user", "prompt", ""),
                                      ("m2", None, "assistant", "command", "dir"),
                                      ("m3", "2026-11-29 10:02:00", "assistant", "command", "git status"),
                                      ("m4", None, "assistant", "command", "git diff"),
                                      ("m5", "2026-11-29 10:04:00", "assistant", "command", "git log"),
                                      ("m6", None, "assistant", "command", "git show")])
    assert len(turns) == 1, turns
    assert (turns[0]["ts_start"], turns[0]["ts_end"]) == ("2026-11-29 10:02:00", "2026-11-29 10:04:00")
    assert json.loads(turns[0]["details_json"])["command_count"] == 5, turns[0]


# --------------------------------------------------------------------------- the change count
def test_the_change_count_moves_after_the_value(monkeypatch):
    """A Session's indexed field is set first and the change count bumped after: a reader that
    saw the new count also sees the new value, so tables built from the old value are never kept
    under the new count."""
    from uba.engine.sessions import Session
    s = Session(username="u", sid="S-1-5-21-1", logon_type="2", logon_type_label="sign-in",
                start_ts="2026-11-01 08:00:00", end_ts="2026-11-01 09:00:00")
    seen = []

    class Count(list):
        def __setitem__(self, i, v):
            seen.append(s.__dict__.get("end_ts"))
            list.__setitem__(self, i, v)

    monkeypatch.setattr(sessions_mod, "_CHANGES", Count([5]))
    s.end_ts = "2026-11-01 10:00:00"
    assert seen == ["2026-11-01 10:00:00"]
    assert sessions_mod._CHANGES[0] == 6
    s.username = "v"                                   # not indexed: no bump
    assert sessions_mod._CHANGES[0] == 6
