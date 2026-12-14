"""LO6 (round MX42): four rules written as data - the address-bar text the
network predictor keeps, the most-visited tiles, the reading list, and the
camera / microphone / location last-use times of the ConsentStore - read by
one extractor (extractors/data_rules.py) from each rule's "data" block."""

import json
import os

import pytest

from uba.engine.behavior_engine import BehaviorEngine

RULES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "behavior_rules.json")
NEW = ("browser_typed_address", "browser_top_sites", "browser_reading_list", "app_capability_use")


def _rules():
    with open(RULES, encoding="utf-8") as f:
        return {r["id"]: r for r in json.load(f)["rules"]}


@pytest.fixture
def events(artifacts_dir):
    eng = BehaviorEngine(str(artifacts_dir))
    eng.run()
    rows = eng.store.conn.execute(
        "SELECT rule_id, activity, actor_name, actor_sid, ts_start, ts_end, description, "
        "details_json, aggregate_count FROM events WHERE rule_id IN (%s)"
        % ",".join("?" * len(NEW)), NEW).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r[0], []).append(r)
    return out


def test_the_four_rules_are_data():
    rules = _rules()
    for rid in NEW:
        assert rules[rid]["extractor"] == "data_rule", rid
        assert rules[rid]["data"]["table"], rid


def test_typed_address_text_is_one_card_per_person_and_browser(events):
    (e,) = events["browser_typed_address"]
    assert e[2] == "Alice" and e[3].startswith("S-1-5-21-111-222-333-1001")
    assert "typed 2 entries into Chrome's address bar" in e[6]
    assert "intra" in e[6] and "payroll export" in e[6]
    assert e[4] is None                      # the predictor keeps no time
    assert e[8] == 2                         # the empty text is not an entry


def test_top_sites_follow_the_browsers_own_rank(events):
    (e,) = events["browser_top_sites"]
    assert e[6].index("intranet.example.com") < e[6].index("mail.example.com")
    assert "/inbox" not in e[6]              # hosts, not whole addresses


def test_the_reading_list_is_timed_by_when_a_page_was_added(events):
    (e,) = events["browser_reading_list"]
    assert e[4] == "2026-06-11 10:15:00"
    assert "saved 1 pages to Edge's reading list (docs.example.org)" in e[6]
    assert json.loads(e[7])["read_status"] == "unread"


def test_camera_use_names_the_user_and_the_machine_record_names_nobody(events):
    got = {json.loads(e[7])["capability"]: e for e in events["app_capability_use"]}
    assert set(got) == {"camera", "location"}      # unused microphone, and contacts, give nothing
    cam = got["camera"]
    assert cam[2] == "Alice" and cam[4] == "2026-06-12 09:05:00" and cam[5] == "2026-06-12 09:41:00"
    assert "used the camera for Alice" in cam[6]
    loc = got["location"]
    assert loc[2] == "" and "the machine's record, no person named" in loc[6]


def test_a_case_without_the_tables_reports_nothing_and_no_error(tmp_path):
    from uba.engine.extractors import data_rules

    class Pool:
        def has_table(self, db, t):
            return False
    class Ctx:
        pool = Pool()
    assert data_rules.data_rule(Ctx(), [_rules()[r] for r in NEW]) == []
