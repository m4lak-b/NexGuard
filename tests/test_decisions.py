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


def test_work_time_lets_staff_in_whatever_the_zone_hours():
    """👷 Work time: while it is active, staff in the zones are not reported, badge or not, also
    outside the zone's own permitted hours (work time 08:00-23:00, zone open 08:00-18:00, 19:18:
    not an alert). After work time the zone's hours and badges apply again. A zone set to stay
    watched during work time (a door no one may use) still reports."""
    work = {**CFG, "work_time": {"enabled": True, "start": "08:00", "end": "23:00", "days": [0, 1, 2, 3, 4]}}
    no_badges = AccessRecords([])
    wed = lambda h, m=0: datetime(2026, 11, 25, h, m)                                                # a Wednesday
    assert should_report_entry("human", wed(10), ZONE, no_badges, CFG)                               # off: tailgating
    assert not should_report_entry("human", wed(10), ZONE, no_badges, work)
    assert not should_report_entry("human", wed(10), ZONE, AccessRecords(None), work)
    assert not should_report_entry("human", wed(19, 18), ZONE, no_badges, work)                      # after the zone's hours
    assert not should_report_entry("human", wed(10), {**ZONE, "permitted_hours": []}, no_badges, work)
    assert should_report_entry("human", wed(23, 30), ZONE, no_badges, work)                          # after work time
    assert should_report_entry("human", datetime(2026, 11, 28, 10, 0), ZONE, no_badges, work)        # Saturday
    door = {**ZONE, "work_time_allowed": False}
    assert should_report_entry("human", wed(19, 18), door, no_badges, work)                          # watched anyway
    assert should_report_entry("human", wed(10), door, no_badges, work)                              # no badge: as usual
    assert should_report_entry("human", wed(10), {**ZONE, "permitted_hours": []}, no_badges, {**CFG, "work_time_mode": True}) is False


def test_long_stay_escalates_only_people_past_the_limit():
    from nexguard.decision_engine import escalate_long_stay, format_stay
    base = ("Notify", "No badge.", ["e"])
    assert escalate_long_stay(*base, "human", 59, 60) == base
    assert escalate_long_stay(*base, "human", None, 60) == base
    assert escalate_long_stay(*base, "human", 600, 0) == base                 # 0 = off
    assert escalate_long_stay(*base, "animal", 600, 60) == base
    rec, reason, evidence = escalate_long_stay(*base, "human", 60, 60)
    assert rec == "Escalate" and "1 min 00 s" in reason and "Recommended at first: Notify" in reason
    assert evidence[-1].startswith("time in zone")
    assert format_stay(42) == "42 s" and format_stay(3725) == "1 h 02 min"


def test_work_time_schedule_rules():
    from datetime import datetime as dt
    from nexguard.decision_engine import work_time_active, work_time_settings
    day = {"work_time": {"enabled": True, "start": "08:00", "end": "17:00", "days": [0, 1, 2, 3, 4]}}
    assert work_time_active(dt(2026, 11, 30, 15, 47), day)            # Monday 15:47
    assert not work_time_active(dt(2026, 11, 30, 17, 0), day)         # the end is not included
    assert not work_time_active(dt(2026, 11, 29, 10, 0), day)         # Sunday
    off = {"work_time": {**day["work_time"], "enabled": False}}
    assert not work_time_active(dt(2026, 11, 30, 15, 47), off)        # switched off during work time
    night = {"work_time": {"enabled": True, "start": "22:00", "end": "06:00", "days": [0]}}
    assert work_time_active(dt(2026, 11, 30, 23, 0), night)           # Monday night
    assert work_time_active(dt(2026, 12, 1, 5, 0), night)             # ...until Tuesday 06:00
    assert not work_time_active(dt(2026, 12, 1, 23, 0), night)        # Tuesday night: not a work day
    assert work_time_settings({"work_time_mode": True})["enabled"]    # older configs keep working


def test_badge_needed_during_work_time():
    """👷 "Badge needed": during work time, a valid badge swipe lets a person in; without one
    (or after a refused swipe) they are reported as a possible intruder, also outside the zone's
    own hours. Without access records every entry is reported for an officer to check."""
    from nexguard.decision_engine import work_time_rule
    work = {**CFG, "work_time": {"enabled": True, "start": "08:00", "end": "23:00", "days": [0, 1, 2, 3, 4]}}
    zone = {**ZONE, "work_time_rule": "badge"}
    at = datetime(2026, 11, 25, 19, 18)                                    # Wednesday, after the zone's hours
    swipe = lambda result, sec: AccessRecords([{"zone": zone["id"], "time": f"2026-11-25T19:17:{sec:02d}", "result": result,
                                               "badge": "B-7", "valid_until": "2026-11-25T23:00:00"}])
    assert not should_report_entry("human", at, zone, swipe("granted", 50), work)       # valid badge: staff
    assert should_report_entry("human", at, zone, AccessRecords([]), work)               # no badge: intruder
    assert should_report_entry("human", at, zone, swipe("denied", 50), work)
    assert should_report_entry("human", at, zone, AccessRecords(None), work)             # no access system
    ev = EntryEvent("E1", zone["id"], "Zone", 1, "human", "person", at.isoformat(), 0.9, False, False)
    rec, reason, _ = recommend(ev, zone, AccessRecords([]), work)
    assert rec == "Escalate" and "Possible intruder" in reason
    assert recommend(ev, zone, swipe("denied", 50), work)[0] == "Escalate"
    assert recommend(ev, zone, AccessRecords(None), work)[0] == "Request Confirmation"
    assert should_report_entry("human", datetime(2026, 11, 25, 23, 30), zone, swipe("granted", 50), work)   # after work time: zone hours
    assert [work_time_rule(z) for z in ({}, {"work_time_allowed": False}, {"work_time_rule": "badge"})] == ["allowed", "watched", "badge"]
