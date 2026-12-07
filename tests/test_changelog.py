"""📜 Change log: plain-language entries built from the append-only logs."""
from nexguard.changelog import build

LAB = {"id": "lab", "name": "Lab", "polygon": [[0, 0], [1, 0], [1, 1]], "permitted_hours": [["08:00", "18:00"]],
       "requires_access_record": True}


def test_zone_changes_are_listed_one_by_one():
    after = [{**LAB, "name": "Chemistry lab", "permitted_hours": [], "kind": "door"},
             {**LAB, "id": "hall", "name": "Hall", "requires_access_record": False}]
    [e] = build([{"changed_at": "2026-12-07T10:00:00", "changed_by": "admin",
                  "before": {"zones": [LAB]}, "after": {"zones": after}}], [], [])
    assert (e["area"], e["by"], e["title"]) == ("Zones", "admin", "Restricted zones: 4 changes")
    assert e["details"] == ["Renamed “Lab” to “Chemistry lab”", "“Chemistry lab”: now a door",
                            "“Chemistry lab”: allowed hours 08:00–18:00 → never open",
                            "Added area “Hall”: 08:00–18:00, no badge needed"]


def test_timings_only_when_they_really_changed():
    same = {"zones": [LAB], "stay_escalate_seconds": 60, "reminder_minutes": 5}
    changed = {**same, "stay_escalate_seconds": 90}
    log = [{"changed_at": "2026-12-07T10:00:00", "changed_by": "admin", "before": same, "after": same},
           {"changed_at": "2026-12-07T11:00:00", "changed_by": "chief1", "before": same, "after": changed}]
    entries = build(log, [], [])
    assert [e["area"] for e in entries] == ["Timings", "Settings"]           # newest first; the first save changed nothing
    assert entries[0]["details"] == ["Escalate a long stay after: 60 → 90 s"]


def test_older_records_without_after_timings_are_completed():
    old = {"changed_at": "2026-12-01T10:00:00", "changed_by": "admin",
           "before": {"zones": [LAB], "reminder_minutes": 5}, "after": {"zones": [LAB]}}
    assert build([old], [], [], {"reminder_minutes": 5})[0]["area"] == "Settings"    # no "5 → new value"
    assert build([old], [], [], {"reminder_minutes": 10})[0]["details"] == ["Reminder after: 5 → 10 min"]


def test_cameras_work_time_and_passwords():
    maintenance = [
        {"type": "camera_changed", "changed_at": "2026-12-07T09:00:00", "username": "chief1", "camera": "Hall",
         "changes": ["name: Cam 1 → Hall"]},
        {"type": "work_time_changed", "changed_at": "2026-12-07T08:00:00", "username": "chief1", "enabled": True,
         "schedule": {"start": "08:00", "end": "17:00", "days": [0, 1, 2, 3, 4]}},
        {"type": "something_unknown", "changed_at": "2026-12-07T07:00:00", "username": "x"},
    ]
    accounts = [{"type": "password_changed", "changed_at": "2026-12-07T12:00:00", "username": "admin"}]
    entries = build([], maintenance, accounts)
    assert [(e["area"], e["title"]) for e in entries] == [
        ("Accounts", "Password changed"), ("Cameras", "Camera changed: Hall"), ("Work time", "Work time ON")]
    assert entries[1]["details"] == ["name: Cam 1 → Hall"]
    assert entries[2]["details"] == ["Work time switched ON", "Work hours 08:00–17:00, Mon Tue Wed Thu Fri"]


def test_profile_changes_show_which_fields():
    accounts = [{"type": "profile_changed", "changed_at": "2026-12-07T12:00:00", "username": "officer1",
                 "fields": ["full name", "staff ID"]},
                {"type": "profile_photo_removed", "changed_at": "2026-12-07T12:01:00", "username": "officer1"}]
    entries = build([], [], accounts)
    assert [(e["title"], e["details"]) for e in entries] == [("Profile photo removed", []),
                                                             ("Profile updated", ["changed: full name, staff ID"])]
