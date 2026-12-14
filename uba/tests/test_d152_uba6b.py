"""Round D152-UBA6B: the summary a reopened User Behavior window asks first is
kept across windows, per stored analysis and filter, only while nothing has
written to the store since it was loaded, and never for an analysis that is
not current; at most SUMMARY_CACHE_MAX answers, the oldest dropped first."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from uba import uba_bridge
from uba.uba_bridge import UBABridge


class _Store:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("CREATE TABLE t (x)")
        self.lock = None
        self.asked = 0

    def summary(self, filters):
        self.asked += 1
        return {"total_events": 7, "filters": filters, "asked": self.asked}


def _bridge(path="C:/store/uba_events.db", built="2026-12-12 10:00:00", stamp=None):
    store = _Store()
    engine = SimpleNamespace(store=store, store_path=path, built_at_utc=built,
                             stamp={"rules": "abc"} if stamp is None else stamp)
    b = SimpleNamespace(engine=engine, _ensure_ready=lambda: True, _parse=UBABridge._parse,
                        _dumps=lambda o: json.dumps(o))
    b._store_changes = store.conn.total_changes
    return b


def _summary(b, filters=None):
    return json.loads(UBABridge.getSummary(b, json.dumps(filters or {})))


@pytest.fixture(autouse=True)
def _empty_cache(monkeypatch):
    monkeypatch.setattr(uba_bridge, "_SUMMARY_CACHE", {})


def test_a_reopen_on_the_same_stored_analysis_is_answered_from_the_kept_summary():
    first = _bridge()
    assert _summary(first)["asked"] == 1
    # a new window, a new engine on the same store file, analysis and stamp
    again = _bridge()
    assert _summary(again)["asked"] == 1
    assert again.engine.store.asked == 0


def test_each_filter_is_kept_on_its_own():
    b = _bridge()
    assert _summary(b, {"actors": ["Dana"]})["filters"] == {"actors": ["Dana"]}
    assert _summary(b, {})["filters"] == {}
    assert b.engine.store.asked == 2
    _summary(b, {"actors": ["Dana"]})
    assert b.engine.store.asked == 2


def test_a_rebuilt_or_other_analysis_is_not_answered_from_the_kept_one():
    _summary(_bridge())
    for other in (_bridge(built="2026-12-12 11:00:00"), _bridge(stamp={"rules": "def"}),
                  _bridge(path="C:/other/uba_events.db")):
        assert _summary(other)["asked"] == 1
        assert other.engine.store.asked == 1


def test_no_key_and_nothing_kept_once_the_store_was_written_to():
    b = _bridge()
    b.engine.store.conn.execute("INSERT INTO t VALUES (1)")
    assert uba_bridge._summary_key(b, {}) is None
    _summary(b)
    _summary(b)
    assert b.engine.store.asked == 2
    assert uba_bridge._SUMMARY_CACHE == {}


@pytest.mark.parametrize("change", [
    {"stamp": None}, {"built_at_utc": ""}, {"store": SimpleNamespace(conn=None, lock=None)},
])
def test_no_key_for_an_analysis_that_is_not_current(change):
    b = _bridge()
    for k, v in change.items():
        setattr(b.engine, k, v)
    assert uba_bridge._summary_key(b, {}) is None


def test_no_key_before_the_store_was_loaded():
    b = _bridge()
    b._store_changes = None
    assert uba_bridge._summary_key(b, {}) is None
    _summary(b)
    assert uba_bridge._SUMMARY_CACHE == {}


def test_at_most_summary_cache_max_answers_the_oldest_dropped_first():
    b = _bridge()
    n = uba_bridge.SUMMARY_CACHE_MAX
    for i in range(n + 2):
        _summary(b, {"start": "day %d" % i})
    assert len(uba_bridge._SUMMARY_CACHE) == n
    kept = {json.loads(k[3])["start"] for k in uba_bridge._SUMMARY_CACHE}
    assert kept == {"day %d" % i for i in range(2, n + 2)}
    asked = b.engine.store.asked
    _summary(b, {"start": "day 0"})            # dropped: asked again
    assert b.engine.store.asked == asked + 1
    _summary(b, {"start": "day %d" % (n + 1)})  # kept: not asked
    assert b.engine.store.asked == asked + 1


def test_a_pending_analysis_is_never_kept():
    b = _bridge()
    b._ensure_ready = lambda: False
    assert _summary(b) == {"pending": True}
    assert uba_bridge._SUMMARY_CACHE == {}
