"""Tests for the NexGuard decision engine.

Includes the three SRD test cases (Typical / Edge / I don't know) plus
animal, tailgating, denied-badge and contradictory-record cases.
Run from the project folder:  python -m pytest tests -v
"""
from datetime import datetime

from nexguard.decision_engine import (
    EntryEvent, AccessRecords, recommend, RESPONSES, category_of, should_report_entry,
)

CFG = {"uncertain_confidence": 0.55, "badge_window_seconds": 30}
ZONE = {"id": "lab", "name": "Chemistry Lab",
        "permitted_hours": [["08:00", "18:00"]],
        "requires_access_record": True, "animal_response": "Notify"}


def ev(ts, category="human", cls="person", conf=0.85, partial=False, inside=False):
    return EntryEvent("E1", "lab", "Chemistry Lab", 1, category, cls, ts,
                      conf, partial, inside)


def run(e, recs):
    r, reason, _ = recommend(e, ZONE, AccessRecords(recs), CFG)
    assert r in RESPONSES          # K1: exactly one allowed label
    return r


# ---- SRD 3.5 test cases -------------------------------------------------
def test_typical_after_hours_no_auth_escalates():          # K2
    assert run(ev("2026-11-25T22:40:00"), []) == "Escalate"


def test_edge_two_seconds_before_window_ends_ignored():
    recs = [{"zone": "lab", "time": "2026-11-25T17:59:40", "result": "granted",
             "valid_until": "2026-11-25T18:00:00"}]
    assert run(ev("2026-11-25T17:59:58"), recs) == "Ignore"


def test_valid_badge_after_hours_is_reported_for_review():
    recs = [{"zone": "lab", "time": "2026-11-25T22:39:59", "result": "granted"}]
    assert run(ev("2026-11-25T22:40:00"), recs) == "Notify"


def test_only_unauthorized_humans_or_after_hours_humans_are_reportable():
    in_hours = datetime.fromisoformat("2026-11-25T11:00:00")
    valid_records = AccessRecords([{"zone": "lab", "time": "2026-11-25T10:59:59", "result": "granted"}])
    assert not should_report_entry("human", in_hours, ZONE, valid_records, CFG)
    assert should_report_entry("human", in_hours, ZONE, valid_records, CFG)
    assert should_report_entry("human", in_hours, ZONE, AccessRecords([]), CFG)
    assert not should_report_entry("animal", in_hours, ZONE, AccessRecords([]), CFG)
    assert not should_report_entry("vehicle", in_hours, ZONE, AccessRecords([]), CFG)
    after_hours = datetime.fromisoformat("2026-11-25T22:40:00")
    assert should_report_entry("human", after_hours, ZONE, valid_records, CFG)


def test_i_dont_know_blocked_footage_missing_records():   # K3
    assert run(ev("2026-11-25T22:40:00", conf=0.40, partial=True),
               None) == "Request Confirmation"


# ---- extra cases ----------------------------------------------------------
def test_animal_notifies():
    assert run(ev("2026-11-25T23:00:00", "animal", "dog"), []) == "Notify"


def test_vehicle_after_hours_escalates():
    assert run(ev("2026-11-25T02:00:00", "vehicle", "car"), []) == "Escalate"


def test_daytime_no_record_notifies():
    assert run(ev("2026-11-25T11:00:00"), []) == "Notify"


def test_denied_badge_escalates():
    recs = [{"zone": "lab", "time": "2026-11-25T11:00:00", "result": "denied"}]
    assert run(ev("2026-11-25T11:00:10"), recs) == "Escalate"


def test_contradictory_records_request_confirmation():
    recs = [{"zone": "lab", "time": "2026-11-25T11:00:00", "result": "granted"},
            {"zone": "lab", "time": "2026-11-25T11:00:02", "result": "denied"}]
    assert run(ev("2026-11-25T11:00:10"), recs) == "Request Confirmation"


def test_tailgating_one_badge_two_people():
    records = AccessRecords([{"zone": "lab", "time": "2026-11-25T11:00:00",
                              "result": "granted"}])
    first, *_ = recommend(ev("2026-11-25T11:00:05"), ZONE, records, CFG)
    second, *_ = recommend(ev("2026-11-25T11:00:07"), ZONE, records, CFG)
    assert (first, second) == ("Ignore", "Notify")


def test_person_appearing_inside_zone_needs_confirmation():
    assert run(ev("2026-11-25T22:40:00", inside=True), []) == "Request Confirmation"


def test_categories():
    assert [category_of(c) for c in ("person", "dog", "cow", "car", "truck", "chair")] == \
        ["human", "animal", "animal", "vehicle", "vehicle", None]


def test_explanations_never_mention_identity():   # FR4 / K4
    for ts in ("2026-11-25T22:40:00", "2026-11-25T11:00:00"):
        _, reason, evidence = recommend(ev(ts), ZONE, AccessRecords([]), CFG)
        text = (reason + " ".join(evidence)).lower()
        assert "face" not in text and "name" not in text and "identit" not in text


if __name__ == "__main__":
    import sys
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t(); print("PASS", t.__name__)
        except AssertionError:
            failed += 1; print("FAIL", t.__name__)
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(failed)
